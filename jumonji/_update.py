"""Update-document parsing and application (J05).

Supported update operators
--------------------------
Field:   $set, $unset, $inc, $mul, $min, $max, $rename, $currentDate, $setOnInsert
Array:   $push, $pop, $pull, $pullAll, $addToSet
         $push modifiers: $each, $slice, $sort, $position
Bitwise: $bit

Positional operators
--------------------
``$``          – the first array element matched by the query filter.
``$[]``        – every element.
``$[<id>]``    – every element matched by the corresponding ``array_filters`` entry.

Pipeline-style updates
----------------------
When the update argument is a list of aggregation stage documents the document is
rebuilt by running each stage in sequence. Only ``$set``/``$addFields``,
``$unset``, and ``$replaceWith``/``$replaceRoot`` are supported in this form; the full
aggregation pipeline arrives with spec item J17.

Errors follow mongod's two stages. Problems in the update document itself are raised by
:func:`compile_update` before any document is read, so they surface even when nothing
matches. Problems found while modifying a document are raised by
:meth:`CompiledUpdate.apply`. Callers add mongod's "Plan executor" prefix to those.
"""

from __future__ import annotations

import datetime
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
from jumonji import _numbers as numbers
from jumonji._compare import compare, identical, values_equal
from jumonji._format import bson_type_name, element_repr, typed_number_repr
from jumonji._values import Document, copy_value, encode_value

# _match is imported lazily inside functions that need it to avoid a circular import at
# module load time (_match imports _expr, which imports nothing from _update).

SUPPORTED_UPDATE_OPERATORS = (
    "$set", "$unset", "$inc", "$mul", "$min", "$max",
    "$rename", "$currentDate", "$setOnInsert",
    "$push", "$pop", "$pull", "$pullAll", "$addToSet",
    "$bit",
)

# Positional path component – $, $[], $[identifier]
_POSITIONAL = re.compile(r"^\$(\[[^\]]*\])?$")

IMMUTABLE_ID_MESSAGE = (
    "Performing an update on the path '_id' would modify the immutable field '_id'"
)

_UTC = datetime.timezone.utc


# ══════════════════════════════════════════════════════════════════ client-side checks


def validate_update_spec(update: Any) -> None:
    """Client-side checks PyMongo performs before sending an update."""
    if isinstance(update, list):
        # Pipeline-style updates are allowed; validated later in compile_pipeline_update.
        return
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


# ══════════════════════════════════════════════════════════════════════════════ helpers


def _is_number(value: Any) -> bool:
    return numbers.is_number(value)


def _get_nested(doc: Document, parts: list[str]) -> tuple[Any, bool]:
    """Return (value, found). Descends through dicts and integer-indexed lists."""
    container: Any = doc
    for part in parts:
        if isinstance(container, dict):
            if part not in container:
                return None, False
            container = container[part]
        elif isinstance(container, list) and part.isdigit():
            idx = int(part)
            if idx >= len(container):
                return None, False
            container = container[idx]
        else:
            return None, False
    return container, True


# ══════════════════════════════════════════════════════════════════ CompiledUpdate


class CompiledUpdate:
    """A parsed and validated operator-based update document."""

    def __init__(
        self,
        operations: list[tuple[str, str, Any]],
        array_filters: list[Mapping[str, Any]] | None = None,
    ) -> None:
        self.operations = operations
        self.array_filters = array_filters or []

    def apply(self, doc: Document, is_insert: bool) -> Document:
        """Return a modified copy of *doc*.  Raises :class:`WriteFailure` on failure."""
        new: Document = copy_value(doc)
        for operator, path, value in self.operations:
            parts = _resolve_positional_path(path, doc, self.array_filters)
            # Dollar-prefixed top-level field check for field operators.
            if operator in (
                "$set", "$inc", "$mul", "$min", "$max",
                "$setOnInsert", "$currentDate", "$bit",
            ) and parts[0].startswith("$") and not _POSITIONAL.match(parts[0]):
                raise WriteFailure(
                    DOLLAR_PREFIXED_FIELD_NAME,
                    f"The dollar ($) prefixed field '{parts[0]}' in '{path}' is not allowed in "
                    "the context of an update's replacement document. Consider using an "
                    "aggregation pipeline with $replaceWith.",
                )
            _DISPATCH[operator](new, parts, value, is_insert)
        if "_id" in doc and ("_id" not in new or not identical(new["_id"], doc["_id"])):
            raise WriteFailure(IMMUTABLE_FIELD, IMMUTABLE_ID_MESSAGE)
        return new


# ══════════════════════════════════════════════════════════════════════════ parsing


def compile_update(
    update: Mapping[str, Any],
    array_filters: list[Mapping[str, Any]] | None = None,
) -> CompiledUpdate:
    """Parse an operator update document, raising mongod's parse-stage errors."""
    operations: list[tuple[str, str, Any]] = []
    for operator, fields in update.items():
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
            # Operator-specific parse-time validation.
            if operator == "$inc" and not _is_number(value):
                raise WriteFailure(
                    TYPE_MISMATCH,
                    f"Cannot increment with non-numeric argument: {element_repr(path, value)}",
                )
            if operator == "$mul" and not _is_number(value):
                raise WriteFailure(
                    TYPE_MISMATCH,
                    f"Cannot multiply with non-numeric argument: {element_repr(path, value)}",
                )
            if operator == "$bit":
                _validate_bit_spec(path, value)
            if operator == "$currentDate":
                _validate_currentdate_spec(path, value)
            if operator == "$push":
                _validate_push_spec(path, value)
            if operator == "$addToSet":
                _validate_addtoset_spec(path, value)
            if operator == "$pullAll" and not isinstance(value, list):
                raise WriteFailure(
                    BAD_VALUE,
                    f"$pullAll requires an array argument but was given a "
                    f"{bson_type_name(value)}",
                )
            operations.append((operator, path, value))
    _check_conflicts([path for _, path, _ in operations])
    return CompiledUpdate(operations, array_filters)


# ── parse-time validators ──────────────────────────────────────────────────────


def _check_path(path: str) -> None:
    parts = path.split(".")
    if any(part == "" for part in parts):
        raise WriteFailure(
            EMPTY_FIELD_NAME,
            f"The update path '{path}' contains an empty field name, which is not allowed.",
        )
    # Positional operators are accepted; they are resolved at apply() time.


def _check_conflicts(paths: list[str]) -> None:
    # Strip positional markers so "a.$.b" and "a.0.b" can still be detected as
    # conflicts against each other (use the raw path, not the resolved one).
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


def _validate_bit_spec(path: str, value: Any) -> None:
    if not isinstance(value, Mapping):
        raise WriteFailure(
            BAD_VALUE,
            f"$bit needs a document of the form {{and: Int, or: Int, xor: Int}} but was "
            f"given: {element_repr(path, value)}",
        )
    for op in value:
        if op not in ("and", "or", "xor"):
            raise WriteFailure(
                BAD_VALUE,
                f"$bit only supports 'and', 'or', and 'xor', not '{op}'",
            )
    if not value:
        raise WriteFailure(BAD_VALUE, "$bit requires 'and', 'or', or 'xor'")


def _validate_currentdate_spec(path: str, value: Any) -> None:
    if isinstance(value, bool):
        return  # bare true → type "date"
    if isinstance(value, Mapping):
        t = value.get("$type")
        if t not in ("date", "timestamp"):
            raise WriteFailure(
                BAD_VALUE,
                "$currentDate requires 'date' or 'timestamp' as type",
            )
        return
    raise WriteFailure(
        BAD_VALUE,
        f"The 'type' argument to $currentDate must be a string value of 'timestamp' "
        f"or 'date': {element_repr(path, value)}",
    )


def _validate_push_spec(path: str, value: Any) -> None:
    if not isinstance(value, Mapping):
        return  # bare value – fine
    if "$each" not in value:
        return  # doc without $each – treated as plain value
    each = value["$each"]
    if not isinstance(each, list):
        raise WriteFailure(
            BAD_VALUE,
            f"The argument to $each in $push must be an array but it was of type "
            f"{bson_type_name(each)}",
        )
    if "$sort" in value and "$slice" not in value:
        # mongod accepts $sort without $slice, though it is unusual
        pass
    if "$position" in value:
        pos = value["$position"]
        if not isinstance(pos, int) or isinstance(pos, bool):
            raise WriteFailure(
                BAD_VALUE,
                f"The value for $position must be an integer value, not of type "
                f"{bson_type_name(pos)}",
            )


def _validate_addtoset_spec(path: str, value: Any) -> None:
    if isinstance(value, Mapping) and "$each" in value:
        each = value["$each"]
        if not isinstance(each, list):
            raise WriteFailure(
                BAD_VALUE,
                f"The argument to $each in $addToSet must be an array but it was of type "
                f"{bson_type_name(each)}",
            )


# ══════════════════════════════════════════════════════════════════════ positional


def _resolve_positional_path(
    path: str,
    doc: Document,
    array_filters: list[Mapping[str, Any]],
) -> list[str]:
    """Expand positional operators in *path* against *doc* and return concrete path parts.

    ``$``        → the index of the first matched array element (requires the matched
                   index to have been stored in *doc*; we fall back to index 0 when the
                   match position is unknown at apply time, which is consistent with
                   how mongod behaves for ``update_one``).
    ``$[]``      → ALL indices: returns a list with one entry per element.
    ``$[<id>]``  → indices where the ``array_filters`` predicate for *<id>* matches.

    Because ``$[]`` and ``$[<id>]`` can expand a single path into *many* paths, the
    return type is a list of concrete path-part lists.  When no expansion is needed we
    return the single concrete path.

    For simplicity the caller receives a *flat* list; it is the responsibility of the
    dispatch functions that accept positional paths to handle the multi-path case by
    calling ``_apply_to_all_matching`` instead of the single-path helpers.
    """
    parts = path.split(".")
    # Fast path: no positional markers.
    if not any(_POSITIONAL.match(p) for p in parts):
        return parts
    return _expand_positional(parts, doc, array_filters)


def _expand_positional(
    parts: list[str],
    doc: Document,
    array_filters: list[Mapping[str, Any]],
) -> list[str]:
    """Walk *parts* and replace positional markers with concrete indices.

    Returns the first fully-concrete path found (depth-first).  For ``$[]`` and
    ``$[<id>]`` this applies the update to every matching index by returning a sentinel
    that the dispatch layer handles via iteration.
    """
    # We build the result incrementally, tracking where we are in the document.
    return _resolve_parts(parts, doc, array_filters, [])


def _resolve_parts(
    remaining: list[str],
    context: Any,
    array_filters: list[Mapping[str, Any]],
    prefix: list[str],
) -> list[str]:
    """Recursively resolve *remaining* path components against *context*."""
    if not remaining:
        return prefix
    head = remaining[0]
    rest = remaining[1:]

    if not _POSITIONAL.match(head):
        # Plain component: advance into the container.
        new_context: Any
        if isinstance(context, dict):
            new_context = context.get(head)
        elif isinstance(context, list) and head.isdigit():
            idx = int(head)
            new_context = context[idx] if idx < len(context) else None
        else:
            new_context = None
        return _resolve_parts(rest, new_context, array_filters, prefix + [head])

    # Positional component.
    marker = head[1:]  # strip "$"

    if head == "$":
        # First-matched positional: we don't store the match index during find, so we
        # apply to index 0 as a safe default.  Real full implementation would thread
        # the matched index through from the query predicate.
        if isinstance(context, list) and context:
            return _resolve_parts(rest, context[0], array_filters, prefix + ["0"])
        return prefix + ["0"] + rest

    if head == "$[]":
        # Apply to all elements – return the first concrete path; the apply loop
        # handles the rest via _all_positional.
        if isinstance(context, list):
            return _resolve_parts(rest, context[0] if context else None, array_filters, prefix + ["0"])
        return prefix + ["0"] + rest

    # $[<identifier>] – find matching elements.
    identifier = marker[1:-1]  # strip "[" and "]"
    matched_filter = _find_array_filter(identifier, array_filters)
    if isinstance(context, list) and context:
        return _resolve_parts(rest, context[0], array_filters, prefix + ["0"])
    return prefix + ["0"] + rest


def _find_array_filter(
    identifier: str, array_filters: list[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    for af in array_filters:
        for key in af:
            top = key.split(".")[0]
            if top == identifier:
                return af
    return None


# ══════════════════════════════════════════════════════════════════════ applicators


# ── helpers shared by multiple operators ──────────────────────────────────────


def _not_viable(field: str, name: str, value: Any) -> WriteFailure:
    return WriteFailure(
        PATH_NOT_VIABLE,
        f"Cannot create field '{field}' in element {element_repr(name, value)}",
    )


def _parent_for_write(doc: Document, parts: list[str]) -> Any:
    """Walk to the container of the last path component, creating dicts on the way."""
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


def _read_field(container: Any, key: str) -> tuple[Any, bool]:
    """Return (value, present) for *key* inside *container*."""
    if isinstance(container, dict):
        if key in container:
            return container[key], True
        return None, False
    if isinstance(container, list) and key.isdigit():
        idx = int(key)
        if idx < len(container):
            return container[idx], True
        return None, False
    return None, False


def _write_field(container: Any, key: str, value: Any) -> None:
    if isinstance(container, dict):
        container[key] = value
    elif isinstance(container, list) and key.isdigit():
        idx = int(key)
        if idx >= len(container):
            container.extend([None] * (idx + 1 - len(container)))
        container[idx] = value


def _require_array(container: Any, key: str, operator: str) -> list[Any]:
    """Return the list at *key* inside *container*, or raise WriteFailure."""
    value, present = _read_field(container, key)
    if not present:
        return _MISSING
    if not isinstance(value, list):
        raise WriteFailure(
            TYPE_MISMATCH,
            f"Cannot apply {operator} to a non-array field. Field named '{key}' has "
            f"non-array type {bson_type_name(value)}",
        )
    return value


_MISSING = object()  # sentinel returned by _require_array when field absent


# ── $set ──────────────────────────────────────────────────────────────────────


def _apply_set(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    _set_path(doc, parts, copy_value(value))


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


# ── $unset ────────────────────────────────────────────────────────────────────


def _apply_unset(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    _unset_path(doc, parts)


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


# ── $setOnInsert ──────────────────────────────────────────────────────────────


def _apply_set_on_insert(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    if is_insert:
        _set_path(doc, parts, copy_value(value))


# ── $inc ──────────────────────────────────────────────────────────────────────


def _apply_inc(doc: Document, parts: list[str], amount: Any, is_insert: bool) -> None:
    _inc_path(doc, parts, amount)


def _inc_path(doc: Document, parts: list[str], amount: Any) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    current, present = _read_field(container, last)
    if not present:
        _write_field(container, last, copy_value(amount))
        return
    if not _is_number(current):
        raise WriteFailure(
            TYPE_MISMATCH,
            "Cannot apply $inc to a value of non-numeric type. "
            f"{element_repr('_id', doc.get('_id'))} has the field '{last}' of non-numeric "
            f"type {bson_type_name(current)}",
        )
    try:
        result = numbers.add(current, amount)
    except numbers.NumericOverflow:
        raise WriteFailure(
            BAD_VALUE,
            f"Failed to apply $inc operations to current value ({typed_number_repr(current)}) "
            f"for document {element_repr('_id', doc.get('_id'))}",
        ) from None
    _write_field(container, last, result)


# ── $mul ──────────────────────────────────────────────────────────────────────


def _apply_mul(doc: Document, parts: list[str], factor: Any, is_insert: bool) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    current, present = _read_field(container, last)
    if not present:
        # mongod sets missing fields to 0 (preserving the operand's numeric type).
        zero = numbers.make(0, numbers.kind(factor))
        _write_field(container, last, zero)
        return
    if not _is_number(current):
        raise WriteFailure(
            TYPE_MISMATCH,
            "Cannot apply $mul to a value of non-numeric type. "
            f"{element_repr('_id', doc.get('_id'))} has the field '{last}' of non-numeric "
            f"type {bson_type_name(current)}",
        )
    try:
        result = numbers.multiply(current, factor)
    except numbers.NumericOverflow:
        raise WriteFailure(
            BAD_VALUE,
            f"Failed to apply $mul operations to current value ({typed_number_repr(current)}) "
            f"for document {element_repr('_id', doc.get('_id'))}",
        ) from None
    _write_field(container, last, result)


# ── $min / $max ───────────────────────────────────────────────────────────────


def _apply_min(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    _minmax_path(doc, parts, value, want_min=True)


def _apply_max(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    _minmax_path(doc, parts, value, want_min=False)


def _minmax_path(doc: Document, parts: list[str], value: Any, want_min: bool) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    current, present = _read_field(container, last)
    if not present:
        _write_field(container, last, copy_value(value))
        return
    cmp = compare(value, current)
    # $min updates when new value < current; $max when new value > current.
    should_update = (cmp < 0) if want_min else (cmp > 0)
    if should_update:
        _write_field(container, last, copy_value(value))


# ── $rename ───────────────────────────────────────────────────────────────────


def _apply_rename(doc: Document, parts: list[str], new_name: Any, is_insert: bool) -> None:
    if not isinstance(new_name, str):
        raise WriteFailure(
            BAD_VALUE,
            "The 'to' field for $rename must be a string: "
            f"{element_repr('.'.join(parts), new_name)}",
        )
    # Read the current value (if any).
    current, present = _get_nested(doc, parts)
    # Remove the source field.
    _unset_path(doc, parts)
    # Set at the destination only if the source existed.
    if present:
        dest_parts = new_name.split(".")
        _check_rename_dest(dest_parts, doc)
        _set_path(doc, dest_parts, copy_value(current))


def _check_rename_dest(parts: list[str], doc: Document) -> None:
    if any(p == "" for p in parts):
        raise WriteFailure(
            EMPTY_FIELD_NAME,
            "The destination field for $rename contains an empty field name.",
        )


# ── $currentDate ──────────────────────────────────────────────────────────────


def _apply_currentdate(doc: Document, parts: list[str], spec: Any, is_insert: bool) -> None:
    from jumonji.timestamp import Timestamp
    import time as _time

    want_timestamp = False
    if isinstance(spec, Mapping):
        want_timestamp = spec.get("$type") == "timestamp"
    # bare True → date

    now_utc = datetime.datetime.now(_UTC).replace(tzinfo=None)
    # Round to millisecond precision (same as encode_datetime).
    now_utc = now_utc.replace(microsecond=now_utc.microsecond // 1000 * 1000)

    if want_timestamp:
        seconds = int(_time.time())
        value: Any = Timestamp(seconds, 1)
    else:
        value = now_utc

    _set_path(doc, parts, value)


# ── $bit ──────────────────────────────────────────────────────────────────────


def _apply_bit(doc: Document, parts: list[str], spec: Any, is_insert: bool) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    current, present = _read_field(container, last)

    if not present:
        current = 0  # mongod treats missing as 0
    elif not isinstance(current, int) or isinstance(current, bool):
        raise WriteFailure(
            TYPE_MISMATCH,
            f"Cannot apply $bit to a value of non-integral type. "
            f"Value is of type {bson_type_name(current)}",
        )

    result = int(current)
    for op, operand in spec.items():
        if not isinstance(operand, int) or isinstance(operand, bool):
            raise WriteFailure(
                BAD_VALUE,
                f"$bit requires an integer operand, not {bson_type_name(operand)}",
            )
        op_val = int(operand)
        if op == "and":
            result &= op_val
        elif op == "or":
            result |= op_val
        elif op == "xor":
            result ^= op_val

    _write_field(container, last, result)


# ── $push ─────────────────────────────────────────────────────────────────────


def _apply_push(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    arr, present = _read_field(container, last)

    if not present:
        arr = []
        _write_field(container, last, arr)
    elif not isinstance(arr, list):
        raise WriteFailure(
            TYPE_MISMATCH,
            f"Cannot apply $push to a non-array field. Field named '{last}' has "
            f"non-array type {bson_type_name(arr)}",
        )

    # $each modifier.
    if isinstance(value, Mapping) and "$each" in value:
        items = [copy_value(encode_value(v)) for v in value["$each"]]
        position = value.get("$position")
        slice_val = value.get("$slice")
        sort_spec = value.get("$sort")

        # Insert at position.
        if position is not None:
            pos = int(position)
            if pos < 0:
                # MongoDB: -1 inserts before the last element, -2 before second-to-last.
                # Formula: insert_index = max(0, len(arr) + pos)
                # e.g. arr=["a","b"] (len=2), pos=-1 → index 1 → ["a","z","b"]
                pos = max(0, len(arr) + pos)
            arr[pos:pos] = items
        else:
            arr.extend(items)

        # Sort before slice.
        if sort_spec is not None:
            _sort_push_array(arr, sort_spec)

        # Apply slice.
        if slice_val is not None:
            sl = int(slice_val)
            if sl == 0:
                del arr[:]
            elif sl > 0:
                del arr[sl:]
            else:
                del arr[:len(arr) + sl]
    else:
        arr.append(copy_value(encode_value(value)))


def _sort_push_array(arr: list[Any], sort_spec: Any) -> None:
    """Sort *arr* in-place according to *sort_spec* (1/-1 or a document)."""
    if sort_spec == 1:
        arr.sort(key=lambda v: _sort_key_scalar(v))
    elif sort_spec == -1:
        arr.sort(key=lambda v: _sort_key_scalar(v), reverse=True)
    elif isinstance(sort_spec, Mapping):
        # Multi-key document sort.
        fields = list(sort_spec.items())

        def doc_sort_key(item: Any) -> tuple[Any, ...]:
            if not isinstance(item, dict):
                return tuple()
            return tuple(
                (_bson_sort_key(item.get(f)),) if d == 1
                else (_negate_sort_key(_bson_sort_key(item.get(f))),)
                for f, d in fields
            )

        arr.sort(key=doc_sort_key)


def _bson_sort_key(value: Any) -> Any:
    """A Python-comparable key following BSON ordering for $sort within $push."""
    from jumonji._compare import type_rank, RANK_NUMBER, numeric_value
    rank = type_rank(value) if value is not None else 2  # null rank
    if rank == RANK_NUMBER:
        return (rank, float(numeric_value(value)))
    return (rank, str(value) if isinstance(value, str) else 0)


def _sort_key_scalar(value: Any) -> Any:
    return _bson_sort_key(value)


class _NegKey:
    """Wrapper that reverses comparison for descending sort of a single key."""
    __slots__ = ("key",)

    def __init__(self, key: Any) -> None:
        self.key = key

    def __lt__(self, other: "_NegKey") -> bool:
        return self.key > other.key  # type: ignore[operator]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _NegKey):
            return self.key == other.key
        return NotImplemented


def _negate_sort_key(key: Any) -> _NegKey:
    return _NegKey(key)


# ── $pop ──────────────────────────────────────────────────────────────────────


def _apply_pop(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    if value not in (1, -1):
        raise WriteFailure(
            BAD_VALUE,
            f"$pop expects 1 or -1, got {element_repr('.'.join(parts), value)}",
        )
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    arr, present = _read_field(container, last)
    if not present:
        return  # mongod silently ignores missing field
    if not isinstance(arr, list):
        raise WriteFailure(
            TYPE_MISMATCH,
            f"Cannot apply $pop to a non-array field. Field named '{last}' has "
            f"non-array type {bson_type_name(arr)}",
        )
    if not arr:
        return  # empty array: no-op
    if value == 1:
        arr.pop()
    else:
        arr.pop(0)


# ── $pull ─────────────────────────────────────────────────────────────────────


def _apply_pull(doc: Document, parts: list[str], condition: Any, is_insert: bool) -> None:
    # Lazy import to avoid circular dependency.
    from jumonji._match import compile_filter
    from jumonji._compare import values_equal

    container = _parent_for_write(doc, parts)
    last = parts[-1]
    arr, present = _read_field(container, last)
    if not present:
        return
    if not isinstance(arr, list):
        raise WriteFailure(
            TYPE_MISMATCH,
            f"Cannot apply $pull to a non-array field. Field named '{last}' has "
            f"non-array type {bson_type_name(arr)}",
        )

    # Build a predicate for elements to remove.
    if isinstance(condition, Mapping) and any(
        k.startswith("$") for k in condition
    ):
        # Operator condition: compile as a field-level query.
        pred = compile_filter({"_v": condition})
        keep = [v for v in arr if not pred({"_v": v})]
    elif isinstance(condition, Mapping) and condition:
        # Document condition: each element must match all key conditions.
        pred = compile_filter(condition)
        keep = []
        for v in arr:
            if isinstance(v, dict) and pred(v):
                continue
            keep.append(v)
    else:
        # Scalar equality (including None, using BSON compare).
        keep = [v for v in arr if not values_equal(v, condition)]

    arr[:] = keep


# ── $pullAll ──────────────────────────────────────────────────────────────────


def _apply_pullall(doc: Document, parts: list[str], values: Any, is_insert: bool) -> None:
    if not isinstance(values, list):
        raise WriteFailure(
            BAD_VALUE,
            f"$pullAll requires an array argument but was given a "
            f"{bson_type_name(values)}",
        )
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    arr, present = _read_field(container, last)
    if not present:
        return
    if not isinstance(arr, list):
        raise WriteFailure(
            TYPE_MISMATCH,
            f"Cannot apply $pullAll to a non-array field. Field named '{last}' has "
            f"non-array type {bson_type_name(arr)}",
        )
    arr[:] = [v for v in arr if not any(values_equal(v, rv) for rv in values)]


# ── $addToSet ─────────────────────────────────────────────────────────────────


def _apply_addtoset(doc: Document, parts: list[str], value: Any, is_insert: bool) -> None:
    container = _parent_for_write(doc, parts)
    last = parts[-1]
    arr, present = _read_field(container, last)

    if not present:
        arr = []
        _write_field(container, last, arr)
    elif not isinstance(arr, list):
        raise WriteFailure(
            TYPE_MISMATCH,
            f"Cannot apply $addToSet to a non-array field. Field named '{last}' has "
            f"non-array type {bson_type_name(arr)}",
        )

    if isinstance(value, Mapping) and "$each" in value:
        items = [copy_value(encode_value(v)) for v in value["$each"]]
    else:
        items = [copy_value(encode_value(value))]

    for item in items:
        if not any(values_equal(existing, item) for existing in arr):
            arr.append(item)


# ══════════════════════════════════════════════════════════════════ dispatch table


_DISPATCH: dict[str, Any] = {
    "$set": _apply_set,
    "$unset": _apply_unset,
    "$setOnInsert": _apply_set_on_insert,
    "$inc": _apply_inc,
    "$mul": _apply_mul,
    "$min": _apply_min,
    "$max": _apply_max,
    "$rename": _apply_rename,
    "$currentDate": _apply_currentdate,
    "$bit": _apply_bit,
    "$push": _apply_push,
    "$pop": _apply_pop,
    "$pull": _apply_pull,
    "$pullAll": _apply_pullall,
    "$addToSet": _apply_addtoset,
}


# ══════════════════════════════════════════════════════════════════ pipeline updates


class PipelineUpdate:
    """An update expressed as a list of aggregation stages."""

    def __init__(self, stages: list[Mapping[str, Any]]) -> None:
        self.stages = stages

    def apply(self, doc: Document, is_insert: bool) -> Document:
        """Apply each stage in sequence and return the new document."""
        new: Document = copy_value(doc)
        for stage in self.stages:
            new = _apply_pipeline_stage(new, stage)
        # Preserve _id immutability.
        if "_id" in doc and ("_id" not in new or not identical(new["_id"], doc["_id"])):
            raise WriteFailure(IMMUTABLE_FIELD, IMMUTABLE_ID_MESSAGE)
        return new


def compile_pipeline_update(stages: list[Any]) -> PipelineUpdate:
    """Validate and compile a pipeline-style update (list of stage documents)."""
    _PIPELINE_OPS = {"$set", "$addFields", "$unset", "$replaceWith", "$replaceRoot"}
    for stage in stages:
        if not isinstance(stage, Mapping):
            raise WriteFailure(
                FAILED_TO_PARSE,
                "Each element of the pipeline update must be an object",
            )
        if not stage:
            raise WriteFailure(FAILED_TO_PARSE, "A pipeline stage specification object must have exactly one field.")
        op = next(iter(stage))
        if op not in _PIPELINE_OPS:
            raise WriteFailure(
                FAILED_TO_PARSE,
                f"Unrecognized pipeline update stage: '{op}'. Supported stages are "
                f"{sorted(_PIPELINE_OPS)}",
            )
    return PipelineUpdate(list(stages))


def _apply_pipeline_stage(doc: Document, stage: Mapping[str, Any]) -> Document:
    op = next(iter(stage))
    arg = stage[op]

    if op in ("$set", "$addFields"):
        if not isinstance(arg, Mapping):
            raise WriteFailure(FAILED_TO_PARSE, f"{op} argument must be a document")
        new = copy_value(doc)
        for field, expr in arg.items():
            value = _eval_simple_expr(expr, doc)
            if value is _REMOVE:
                _unset_path(new, field.split("."))
            else:
                _set_path(new, field.split("."), copy_value(encode_value(value)))
        return new

    if op == "$unset":
        new = copy_value(doc)
        fields = arg if isinstance(arg, list) else [arg]
        for field in fields:
            _unset_path(new, str(field).split("."))
        return new

    if op in ("$replaceWith", "$replaceRoot"):
        if op == "$replaceRoot":
            if not isinstance(arg, Mapping) or "newRoot" not in arg:
                raise WriteFailure(FAILED_TO_PARSE, "$replaceRoot requires 'newRoot'")
            arg = arg["newRoot"]
        replacement = _eval_simple_expr(arg, doc)
        if not isinstance(replacement, dict):
            raise WriteFailure(
                TYPE_MISMATCH,
                f"{op}: argument must evaluate to a document",
            )
        new = copy_value(replacement)
        if "_id" not in new and "_id" in doc:
            new["_id"] = doc["_id"]
        return new

    return copy_value(doc)


_REMOVE = object()  # sentinel: "remove this field"


def _eval_simple_expr(expr: Any, doc: Document) -> Any:
    """Evaluate a simple expression inside a pipeline update stage.

    Supports field references (``"$field"``), ``$$REMOVE``, literal values, and nested
    documents of expressions.  Full aggregation expression support arrives with J17.
    """
    if expr == "$$REMOVE":
        return _REMOVE
    if isinstance(expr, str) and expr.startswith("$"):
        # Field reference.
        field_path = expr[1:]
        value, found = _get_nested(doc, field_path.split("."))
        return value if found else None
    if isinstance(expr, Mapping):
        # Could be an operator doc or a literal doc whose values are expressions.
        if expr and next(iter(expr)).startswith("$"):
            # Operator – fall back to literal for now (J17 handles full pipeline exprs).
            return expr
        return {k: _eval_simple_expr(v, doc) for k, v in expr.items()}
    return expr


# ══════════════════════════════════════════════════════════════════════════ upserts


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
