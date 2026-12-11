"""Update-document application.

The J01 subset is ``$set``, ``$unset``, ``$inc`` and ``$setOnInsert``. Other MongoDB
update operators raise :class:`~jumonji.errors.UnsupportedFeature` until spec item J05.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, NoReturn

from jumonji._compare import values_equal
from jumonji._values import Document, copy_value
from jumonji.errors import UnsupportedFeature, WriteError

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


def _fail(message: str, code: int) -> NoReturn:
    raise WriteError(message, code, {"code": code, "errmsg": message, "index": 0})


def _check_operators(update: Mapping[str, Any]) -> list[tuple[str, str, Any]]:
    operations: list[tuple[str, str, Any]] = []
    for operator, fields in update.items():
        if operator in _UNSUPPORTED_UPDATE_OPERATORS:
            raise UnsupportedFeature(f"update operator {operator}", "J05")
        if operator not in SUPPORTED_UPDATE_OPERATORS:
            _fail(
                f"Unknown modifier: {operator}. Expected a valid update modifier or "
                "pipeline-style update specified as an array",
                9,
            )
        if not isinstance(fields, Mapping):
            _fail(
                f"Modifiers operate on fields but we found type {type(fields).__name__} "
                f"instead. For example: {{$mod: {{<field>: ...}}}} not {{{operator}: "
                f"{fields!r}}}",
                9,
            )
        for path, value in fields.items():
            _check_path(path)
            operations.append((operator, path, value))
    _check_conflicts([path for _, path, _ in operations])
    return operations


def _check_path(path: str) -> None:
    parts = path.split(".")
    if any(part == "" for part in parts):
        _fail(f"The update path '{path}' contains an empty field name, which is not allowed.", 56)
    for part in parts:
        if part == "$" or re.fullmatch(r"\$\[[^\]]*\]", part):
            raise UnsupportedFeature("positional update operators", "J05")
        if part.startswith("$"):
            _fail(
                f"The dollar ($) prefixed field '{part}' in '{path}' is not allowed in the "
                "context of an update's replacement document. Consider using an aggregation "
                "pipeline with $replaceWith.",
                52,
            )


def _check_conflicts(paths: list[str]) -> None:
    seen: list[str] = []
    for path in paths:
        for other in seen:
            if path == other or path.startswith(other + ".") or other.startswith(path + "."):
                _fail(f"Updating the path '{path}' would create a conflict at '{other}'", 40)
        seen.append(path)


def apply_update(doc: Document, update: Mapping[str, Any], is_insert: bool) -> Document:
    """Return a new document with ``update`` applied to a copy of ``doc``."""
    operations = _check_operators(update)
    new: Document = copy_value(doc)
    for operator, path, value in operations:
        parts = path.split(".")
        if operator == "$set" or (operator == "$setOnInsert" and is_insert):
            _set_path(new, parts, copy_value(value))
        elif operator == "$unset":
            _unset_path(new, parts)
        elif operator == "$inc":
            _inc_path(new, parts, value, path)
    if not is_insert and "_id" in doc:
        if "_id" not in new or not values_equal(new["_id"], doc["_id"]):
            _fail(
                "Performing an update on the path '_id' would modify the immutable field '_id'",
                66,
            )
    return new


def _container_for(doc: Document, parts: list[str], create: bool) -> Any:
    container: Any = doc
    for index, part in enumerate(parts[:-1]):
        if isinstance(container, dict):
            if part not in container:
                if not create:
                    return None
                container[part] = {}
            child = container[part]
        elif isinstance(container, list):
            if not part.isdigit():
                if not create:
                    return None
                _fail(
                    f"Cannot create field '{part}' in element {{{parts[index - 1]}: "
                    f"{container!r}}}",
                    28,
                )
            position = int(part)
            if position >= len(container):
                if not create:
                    return None
                container.extend([None] * (position + 1 - len(container)))
            if container[position] is None and create:
                container[position] = {}
            child = container[position]
        else:
            return None
        if not isinstance(child, (dict, list)):
            if not create:
                return None
            _fail(f"Cannot create field '{parts[index + 1]}' in element {{{part}: {child!r}}}", 28)
        container = child
    return container


def _set_path(doc: Document, parts: list[str], value: Any) -> None:
    container = _container_for(doc, parts, create=True)
    last = parts[-1]
    if isinstance(container, dict):
        container[last] = value
        return
    if not last.isdigit():
        _fail(f"Cannot create field '{last}' in element {{{parts[-2]}: {container!r}}}", 28)
    position = int(last)
    if position >= len(container):
        container.extend([None] * (position + 1 - len(container)))
    container[position] = value


def _unset_path(doc: Document, parts: list[str]) -> None:
    container = _container_for(doc, parts, create=False)
    last = parts[-1]
    if isinstance(container, dict):
        container.pop(last, None)
    elif isinstance(container, list) and last.isdigit() and int(last) < len(container):
        container[int(last)] = None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _inc_path(doc: Document, parts: list[str], amount: Any, path: str) -> None:
    if not _is_number(amount):
        _fail(f"Cannot increment with non-numeric argument: {{{path}: {amount!r}}}", 14)
    container = _container_for(doc, parts, create=True)
    last = parts[-1]
    current: Any = None
    present = False
    if isinstance(container, dict) and last in container:
        current, present = container[last], True
    elif isinstance(container, list) and last.isdigit() and int(last) < len(container):
        current, present = container[int(last)], True
    if not present:
        _set_path(doc, parts, amount)
        return
    if not _is_number(current):
        _fail(
            f"Cannot apply $inc to a value of non-numeric type. {{_id: {doc.get('_id')!r}}} "
            f"has the field '{last}' of non-numeric type {type(current).__name__}",
            14,
        )
    result = current + amount
    if isinstance(result, int) and not _INT64_MIN <= result <= _INT64_MAX:
        _fail(f"Failed to apply $inc operations to current value ({current!r}) for document "
              f"{{_id: {doc.get('_id')!r}}}: integer overflow", 2)
    _set_path(doc, parts, result)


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
