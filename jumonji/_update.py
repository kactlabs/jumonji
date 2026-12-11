"""Update-document parsing and application.

The J01 subset is ``$set``, ``$unset``, ``$inc`` and ``$setOnInsert``. Other MongoDB
update operators raise :class:`~jumonji.errors.UnsupportedFeature` until spec item J05.

Errors follow mongod's two stages. Problems in the update document itself are raised by
:func:`compile_update` before any document is read, so they surface even when nothing
matches. Problems found while modifying a document are raised by
:meth:`CompiledUpdate.apply`. Callers add mongod's "Plan executor" prefix to those.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from jumonji._codes import (
    BAD_VALUE,
    CONFLICTING_UPDATE_OPERATORS,
    DOLLAR_PREFIXED_FIELD_NAME,
    EMPTY_FIELD_NAME,
    FAILED_TO_PARSE,
    IMMUTABLE_FIELD,
    PATH_NOT_VIABLE,
    TYPE_MISMATCH,
    WriteFailure,
)
from jumonji._compare import identical
from jumonji._format import bson_type_name, element_repr, typed_number_repr
from jumonji._values import Document, copy_value
from jumonji.errors import UnsupportedFeature

SUPPORTED_UPDATE_OPERATORS = ("$set", "$unset", "$inc", "$setOnInsert")
_UNSUPPORTED_UPDATE_OPERATORS = (
    "$currentDate",
    "$min",
    "$max",
    "$mul",
    "$rename",
    "$addToSet",
    "$pop",
    "$pull",
    "$push",
    "$pullAll",
    "$bit",
)
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_POSITIONAL = re.compile(r"\$(\[[^\]]*\])?")

IMMUTABLE_ID_MESSAGE = (
    "Performing an update on the path '_id' would modify the immutable field '_id'"
)


# --------------------------------------------------------------------------- client-side checks


def validate_update_spec(update: Any) -> None:
    """Client-side checks PyMongo performs before sending an update."""
    if isinstance(update, list):
        raise UnsupportedFeature("pipeline-style updates", "J06")
    if not isinstance(update, Mapping):
        raise TypeError(
            "update must be an instance of dict, bson.son.SON, or any other type that "
            "inherits from collections.Mapping"
        )
    if not update:
        raise ValueError("update cannot be empty")
    first = next(iter(update))
    if not first.startswith("$"):
        raise ValueError("update only works with $ operators")


def validate_replacement(replacement: Any) -> None:
    if not isinstance(replacement, Mapping):
        raise TypeError(
            "replacement must be an instance of dict, bson.son.SON, or any other type that "
            "inherits from collections.Mapping"
        )
    if replacement and next(iter(replacement)).startswith("$"):
        raise ValueError("replacement can not include $ operators")


# --------------------------------------------------------------------------- parsing


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class CompiledUpdate:
    """A parsed and validated update document."""

    def __init__(self, operations: list[tuple[str, str, Any]]) -> None:
        self.operations = operations

    def apply(self, doc: Document, is_insert: bool) -> Document:
        """Return a modified copy of ``doc``. Raises :class:`WriteFailure` on failure."""
        new: Document = copy_value(doc)
        for operator, path, value in self.operations:
            parts = path.split(".")
            if operator in ("$set", "$inc", "$setOnInsert") and parts[0].startswith("$"):
                raise WriteFailure(
                    DOLLAR_PREFIXED_FIELD_NAME,
                    f"The dollar ($) prefixed field '{parts[0]}' in '{path}' is not allowed in "
                    "the context of an update's replacement document. Consider using an "
                    "aggregation pipeline with $replaceWith.",
                )
            if operator == "$set" or (operator == "$setOnInsert" and is_insert):
                _set_path(new, parts, copy_value(value))
            elif operator == "$unset":
                _unset_path(new, parts)
            elif operator == "$inc":
                _inc_path(new, parts, value)
        if "_id" in doc and ("_id" not in new or not identical(new["_id"], doc["_id"])):
            raise WriteFailure(IMMUTABLE_FIELD, IMMUTABLE_ID_MESSAGE)
        return new


def compile_update(update: Mapping[str, Any]) -> CompiledUpdate:
    """Parse an update document, raising mongod's parse-stage errors."""
    operations: list[tuple[str, str, Any]] = []
    for operator, fields in update.items():
        if operator in _UNSUPPORTED_UPDATE_OPERATORS:
            raise UnsupportedFeature(f"update operator {operator}", "J05")
        if operator not in SUPPORTED_UPDATE_OPERATORS:
            raise WriteFailure(
                FAILED_TO_PARSE,
                f"Unknown modifier: {operator}. Expected a valid update modifier or "
                "pipeline-style update specified as an array",
            )
        if not isinstance(fields, Mapping):
            raise WriteFailure(
                FAILED_TO_PARSE,
                f"Modifiers operate on fields but we found type {bson_type_name(fields)} "
                f"instead. For example: {{$mod: {{<field>: ...}}}} not "
                f"{element_repr(operator, fields)}",
            )
        for path, value in fields.items():
            _check_path(path)
            if operator == "$inc" and not _is_number(value):
                raise WriteFailure(
                    TYPE_MISMATCH,
                    f"Cannot increment with non-numeric argument: {element_repr(path, value)}",
                )
            operations.append((operator, path, value))
    _check_conflicts([path for _, path, _ in operations])
    return CompiledUpdate(operations)


def _check_path(path: str) -> None:
    parts = path.split(".")
    if any(part == "" for part in parts):
        raise WriteFailure(
            EMPTY_FIELD_NAME,
            f"The update path '{path}' contains an empty field name, which is not allowed.",
        )
    for part in parts:
        if _POSITIONAL.fullmatch(part):
            raise UnsupportedFeature("positional update operators ($, $[], $[<id>])", "J05")


def _check_conflicts(paths: list[str]) -> None:
    seen: list[str] = []
    for path in paths:
        for other in seen:
            if path == other or other.startswith(path + "."):
                at = path
            elif path.startswith(other + "."):
                at = other
            else:
                continue
            raise WriteFailure(
                CONFLICTING_UPDATE_OPERATORS,
                f"Updating the path '{path}' would create a conflict at '{at}'",
            )
        seen.append(path)


# --------------------------------------------------------------------------- application


def _not_viable(field: str, name: str, value: Any) -> WriteFailure:
    return WriteFailure(
        PATH_NOT_VIABLE, f"Cannot create field '{field}' in element {element_repr(name, value)}"
    )


def _parent_for_write(doc: Document, parts: list[str]) -> Any:
    """Walk to the container of the last path component, creating documents on the way."""
    container: Any = doc
    for index, part in enumerate(parts[:-1]):
        following = parts[index + 1]
        if isinstance(container, dict):
            if part not in container:
                container[part] = {}
            child = container[part]
        else:
            position = int(part)
            if position >= len(container):
                container.extend([None] * (position + 1 - len(container)))
                container[position] = {}
            child = container[position]
        if isinstance(child, dict) or (isinstance(child, list) and following.isdigit()):
            container = child
            continue
        raise _not_viable(following, part, child)
    return container


def _set_path(doc: Document, parts: list[str], value: Any) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    if isinstance(container, dict):
        container[last] = value
        return
    position = int(last)
    if position >= len(container):
        container.extend([None] * (position + 1 - len(container)))
    container[position] = value


def _unset_path(doc: Document, parts: list[str]) -> None:
    container: Any = doc
    for part in parts[:-1]:
        if isinstance(container, dict) and part in container:
            container = container[part]
        elif isinstance(container, list) and part.isdigit() and int(part) < len(container):
            container = container[int(part)]
        else:
            return
    last = parts[-1]
    if isinstance(container, dict):
        container.pop(last, None)
    elif isinstance(container, list) and last.isdigit() and int(last) < len(container):
        container[int(last)] = None


def _inc_path(doc: Document, parts: list[str], amount: Any) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    present = False
    current: Any = None
    if isinstance(container, dict) and last in container:
        current, present = container[last], True
    elif isinstance(container, list) and int(last) < len(container):
        current, present = container[int(last)], True
    if not present:
        _set_path(doc, parts, amount)
        return
    if not _is_number(current):
        raise WriteFailure(
            TYPE_MISMATCH,
            "Cannot apply $inc to a value of non-numeric type. "
            f"{element_repr('_id', doc.get('_id'))} has the field '{last}' of non-numeric "
            f"type {bson_type_name(current)}",
        )
    result = current + amount
    if isinstance(result, int) and not _INT64_MIN <= result <= _INT64_MAX:
        raise WriteFailure(
            BAD_VALUE,
            f"Failed to apply $inc operations to current value ({typed_number_repr(current)}) "
            f"for document {element_repr('_id', doc.get('_id'))}",
        )
    _set_path(doc, parts, result)


# --------------------------------------------------------------------------- upserts


def upsert_seed(spec: Mapping[str, Any]) -> Document:
    """Build the base document for an upsert from the filter's equality conditions."""
    seed: Document = {}
    _collect_equalities(spec, seed)
    return seed


def _collect_equalities(spec: Mapping[str, Any], seed: Document) -> None:
    for key, condition in spec.items():
        if key == "$and" and isinstance(condition, list):
            for sub in condition:
                if isinstance(sub, Mapping):
                    _collect_equalities(sub, seed)
            continue
        if key.startswith("$"):
            continue
        if isinstance(condition, Mapping) and condition and next(iter(condition)).startswith("$"):
            if "$eq" in condition:
                _set_path(seed, key.split("."), copy_value(condition["$eq"]))
            continue
        if isinstance(condition, re.Pattern):
            continue
        _set_path(seed, key.split("."), copy_value(condition))
