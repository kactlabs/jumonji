"""Update-document parsing and application (J05), following mongod's semantics.

Supported update operators
--------------------------
Field:   $set, $unset, $inc, $mul, $min, $max, $rename, $currentDate, $setOnInsert
Array:   $push, $pop, $pull, $pullAll, $addToSet
         $push modifiers: $each, $slice, $sort, $position
Bitwise: $bit

Positional operators
--------------------
``$``          - the first array element matched by the query filter.
``$[]``        - every element.
``$[<id>]``    - every element matched by the corresponding ``array_filters`` entry.

Pipeline-style updates
----------------------
When the update argument is a list of aggregation stage documents the document is
rebuilt by running each stage in sequence. Only ``$set``/``$addFields``,
``$unset``, and ``$replaceWith``/``$replaceRoot`` are supported in this form; the full
aggregation pipeline arrives with spec item J17.

Errors follow mongod's two stages. Problems in the update document or the array filters
are raised by :func:`compile_update` before any document is read, so they surface even
when nothing matches. Problems found while modifying a document are raised by
:meth:`CompiledUpdate.apply`. Callers add mongod's "Plan executor" prefix to those.

Operations are applied in sorted path order, as mongod's update tree does, so fields that
an update creates appear in sorted field-name order.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NoReturn

from jumonji import _numbers as numbers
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
from jumonji._compare import compare, identical, values_equal
from jumonji._expr import MISSING
from jumonji._format import bson_type_name, element_repr, mongo_repr, typed_number_repr
from jumonji._match import (
    _Compiler,
    _IndexedArray,
    _is_operator_document,
    compile_filter,
)
from jumonji._clock import next_timestamp
from jumonji.int64 import Int64
from jumonji._values import Document, copy_value, encode_value
from jumonji.errors import OperationFailure

UPDATE_OPERATORS = (
    "$set", "$unset", "$inc", "$mul", "$min", "$max", "$rename", "$currentDate",
    "$setOnInsert", "$bit", "$push", "$addToSet", "$pop", "$pull", "$pullAll",
)
_CREATES_FIELDS = {"$set", "$inc", "$mul", "$min", "$max", "$setOnInsert", "$currentDate",
                   "$bit", "$push", "$addToSet"}
_IDENTIFIER_TOKEN = re.compile(r"\$\[([^\]]*)\]")
_IDENTIFIER_NAME = re.compile(r"[a-z][a-zA-Z0-9]*")

IMMUTABLE_ID_MESSAGE = (
    "Performing an update on the path '_id' would modify the immutable field '_id'"
)


def _fail(code: int, message: str) -> NoReturn:
    raise WriteFailure(code, message)


# --------------------------------------------------------------------------- client-side checks


def validate_update_spec(update: Any) -> None:
    """Client-side checks PyMongo performs before sending an update."""
    if isinstance(update, list):
        # Pipeline-style update; its stages are validated by compile_pipeline_update.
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


# --------------------------------------------------------------------------- parsing


def _is_number(value: Any) -> bool:
    return numbers.is_number(value)


def _token(part: str) -> tuple[str, str | None] | None:
    """Classify a path component: ("first"), ("all"), ("filter", id), or None."""
    if part == "$":
        return ("first", None)
    if part == "$[]":
        return ("all", None)
    match = _IDENTIFIER_TOKEN.fullmatch(part)
    if match:
        return ("filter", match.group(1))
    return None


@dataclass
class _Push:
    each: list[Any]
    position: int | None = None
    slice: int | None = None
    sort: Any = None


@dataclass
class _Operation:
    operator: str
    path: str
    parts: list[str]
    argument: Any
    destination: list[str] | None = None  # $rename target

    def sort_key(self) -> tuple[str, ...]:
        return tuple(self.destination if self.destination is not None else self.parts)


class CompiledUpdate:
    """A parsed and validated update document."""

    def __init__(
        self,
        operations: list[_Operation],
        array_filters: dict[str, Callable[[Any], bool]],
    ) -> None:
        self.operations = sorted(operations, key=_Operation.sort_key)
        self.array_filters = array_filters
        self.uses_positional = any("$" in op.parts for op in operations)

    def apply(self, doc: Document, is_insert: bool, positional: int | None = None) -> Document:
        """Return a modified copy of ``doc``. Raises :class:`WriteFailure` on failure."""
        new: Document = copy_value(doc)
        original_id = doc.get("_id", MISSING)
        for op in self.operations:
            if op.operator == "$rename":
                _apply_rename(new, op)
                _check_id(new, original_id)
                continue
            targets = self._expand(new, op.parts, positional)
            if op.operator == "$setOnInsert" and not is_insert:
                continue
            for parts in targets:
                if op.operator in _CREATES_FIELDS and parts[0].startswith("$"):
                    _fail(
                        DOLLAR_PREFIXED_FIELD_NAME,
                        f"The dollar ($) prefixed field '{parts[0]}' in '{op.path}' is not "
                        "allowed in the context of an update's replacement document. Consider "
                        "using an aggregation pipeline with $replaceWith.",
                    )
                _APPLY[op.operator](new, parts, op.argument)
            _check_id(new, original_id)
        return new

    def _expand(self, doc: Document, parts: list[str], positional: int | None) -> list[list[str]]:
        """Resolve positional components to concrete paths for this document."""
        results: list[list[str]] = [[]]
        for part in parts:
            token = _token(part)
            if token is None:
                results = [r + [part] for r in results]
                continue
            kind, identifier = token
            if kind == "first":
                if positional is None:
                    _fail(BAD_VALUE, "The positional operator did not find the match needed from the query.")
                results = [r + [str(positional)] for r in results]
                continue
            expanded: list[list[str]] = []
            for prefix in results:
                value = _get(doc, prefix)
                if value is MISSING:
                    _fail(
                        BAD_VALUE,
                        f"The path '{'.'.join(prefix)}' must exist in the document in order "
                        "to apply array updates.",
                    )
                if not isinstance(value, list):
                    _fail(
                        BAD_VALUE,
                        f"Cannot apply array updates to non-array element {prefix[-1]}: "
                        f"{mongo_repr(value)}",
                    )
                for index, element in enumerate(value):
                    if kind == "all" or self.array_filters[identifier or ""](element):
                        expanded.append(prefix + [str(index)])
            results = expanded
        return results


def _check_id(doc: Document, original_id: Any) -> None:
    """mongod checks the immutable _id after each operation, in path order."""
    if original_id is MISSING:
        return
    if "_id" not in doc or not identical(doc["_id"], original_id):
        _fail(IMMUTABLE_FIELD, IMMUTABLE_ID_MESSAGE)


def compile_update(
    update: Mapping[str, Any], array_filters: list[Mapping[str, Any]] | None = None
) -> CompiledUpdate:
    """Parse an update document and its array filters, raising mongod's parse errors."""
    filters, filter_names = _compile_array_filters(array_filters)
    operations: list[_Operation] = []
    used: set[str] = set()
    for operator, fields in update.items():
        if operator not in UPDATE_OPERATORS:
            _fail(
                FAILED_TO_PARSE,
                f"Unknown modifier: {operator}. Expected a valid update modifier or "
                "pipeline-style update specified as an array",
            )
        if not isinstance(fields, Mapping):
            _fail(
                FAILED_TO_PARSE,
                f"Modifiers operate on fields but we found type {bson_type_name(fields)} "
                f"instead. For example: {{$mod: {{<field>: ...}}}} not "
                f"{element_repr(operator, fields)}",
            )
        for path, argument in fields.items():
            operation = _parse_operation(operator, path, path.split("."), argument)
            parts = _check_path(path, filters, used)
            operation.parts = parts
            _check_conflict(operation, operations)
            operations.append(operation)
    for name in filter_names:
        if name not in used:
            _fail(
                FAILED_TO_PARSE,
                f"The array filter for identifier '{name}' was not used in the update "
                f"{mongo_repr(dict(update))}",
            )
    return CompiledUpdate(operations, filters)


def _compile_array_filters(
    array_filters: list[Mapping[str, Any]] | None,
) -> tuple[dict[str, Callable[[Any], bool]], list[str]]:
    filters: dict[str, Callable[[Any], bool]] = {}
    names: list[str] = []
    for spec in array_filters or []:
        identifier: str | None = None
        for key in spec:
            top = key.split(".", 1)[0]
            if top.startswith("$"):
                continue
            if identifier is None:
                identifier = top
            elif identifier != top:
                _fail(
                    FAILED_TO_PARSE,
                    "Error parsing array filter :: caused by :: Expected a single top-level "
                    f"field name, found '{identifier}' and '{top}'",
                )
        if identifier is None:
            _fail(
                FAILED_TO_PARSE,
                "Cannot use an expression without a top-level field name in arrayFilters",
            )
        if not _IDENTIFIER_NAME.fullmatch(identifier):
            _fail(
                BAD_VALUE,
                "Error parsing array filter :: caused by :: The top-level field name must "
                f"be an alphanumeric string beginning with a lowercase letter, found "
                f"'{identifier}'",
            )
        if identifier in filters:
            _fail(
                FAILED_TO_PARSE,
                f"Found multiple array filters with the same top-level field name {identifier}",
            )
        try:
            predicate = compile_filter(spec)
        except OperationFailure as exc:
            details = exc.details or {}
            _fail(exc.code or BAD_VALUE, f"Error parsing array filter :: caused by :: {details.get('errmsg', exc)}")
        filters[identifier] = _element_filter(identifier, predicate)
        names.append(identifier)
    return filters, names


def _element_filter(identifier: str, predicate: Callable[[Mapping[str, Any]], bool]) -> Callable[[Any], bool]:
    return lambda element: predicate({identifier: element})


def _check_path(path: str, filters: Mapping[str, Any], used: set[str]) -> list[str]:
    parts = path.split(".")
    if any(part == "" for part in parts):
        _fail(
            EMPTY_FIELD_NAME,
            f"The update path '{path}' contains an empty field name, which is not allowed.",
        )
    if parts.count("$") > 1:
        _fail(BAD_VALUE, f"Too many positional (i.e. '$') elements found in path '{path}'")
    for part in parts:
        token = _token(part)
        if token is not None and token[0] == "filter":
            identifier = token[1] or ""
            if identifier not in filters:
                _fail(BAD_VALUE, f"No array filter found for identifier '{identifier}' in path '{path}'")
            used.add(identifier)
    return parts


def _op_paths(op: _Operation) -> list[tuple[str, list[str]]]:
    paths = [(op.path, op.parts)]
    if op.destination is not None:
        paths.append((".".join(op.destination), op.destination))
    return paths


def _check_conflict(op: _Operation, earlier: list[_Operation]) -> None:
    for path, parts in _op_paths(op):
        for other in earlier:
            for _, other_parts in _op_paths(other):
                conflict_at = _conflict(parts, other_parts)
                if conflict_at is not None:
                    _fail(
                        CONFLICTING_UPDATE_OPERATORS,
                        f"Updating the path '{path}' would create a conflict at '{conflict_at}'",
                    )
    if op.destination is not None:
        conflict_at = _conflict(op.destination, op.parts)
        if conflict_at is not None:
            _fail(
                CONFLICTING_UPDATE_OPERATORS,
                f"Updating the path '{'.'.join(op.destination)}' would create a conflict at '{conflict_at}'",
            )


def _is_array_update(part: str) -> bool:
    token = _token(part)
    return token is not None and token[0] in ("all", "filter")


def _conflict(a: list[str], b: list[str]) -> str | None:
    """mongod's update-tree conflict rule.

    Two paths conflict when one is a prefix of the other, or when at the first component
    where they differ exactly one of them is an array update (``$[]`` or ``$[id]``); a
    field name or ``$`` next to an array update conflicts. ``$`` next to a field name, or
    two different array updates, do not.
    """
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    if common == min(len(a), len(b)):
        return ".".join(a if len(a) <= len(b) else b)
    x, y = a[common], b[common]
    if _is_array_update(x) != _is_array_update(y):
        return ".".join(a[:common])
    return None


# --------------------------------------------------------------------------- argument parsing


def _parse_operation(operator: str, path: str, parts: list[str], argument: Any) -> _Operation:
    if operator in ("$inc", "$mul") and not _is_number(argument):
        verb = "increment" if operator == "$inc" else "multiply"
        _fail(TYPE_MISMATCH, f"Cannot {verb} with non-numeric argument: {element_repr(path, argument)}")
    if operator == "$currentDate":
        argument = _parse_current_date(argument)
    elif operator == "$bit":
        argument = _parse_bit(path, argument)
    elif operator == "$pop":
        if not _is_number(argument):
            _fail(FAILED_TO_PARSE, f"Expected a number in: {path}: {mongo_repr(argument)}")
        if numbers.numeric_value(argument) not in (1, -1):
            _fail(FAILED_TO_PARSE, f"$pop expects 1 or -1, found: {mongo_repr(argument)}")
        argument = int(numbers.numeric_value(argument))
    elif operator == "$pullAll":
        if not isinstance(argument, list):
            _fail(BAD_VALUE, f"$pullAll requires an array argument but was given a {bson_type_name(argument)}")
    elif operator == "$push":
        argument = _parse_push(argument)
    elif operator == "$addToSet":
        argument = _parse_add_to_set(argument)
    elif operator == "$pull":
        argument = _parse_pull(argument)
    elif operator == "$rename":
        return _parse_rename(path, parts, argument)
    return _Operation(operator, path, parts, argument)


def _parse_current_date(argument: Any) -> str:
    if isinstance(argument, bool):
        return "date"
    if isinstance(argument, Mapping):
        for key, value in argument.items():
            if key != "$type":
                _fail(
                    BAD_VALUE,
                    "The only valid field of the option is '$type': {$currentDate: {field : "
                    "{$type: 'date/timestamp'}}}",
                )
            if value not in ("date", "timestamp"):
                _fail(
                    BAD_VALUE,
                    "The '$type' string field is required to be 'date' or 'timestamp': "
                    "{$currentDate: {field : {$type: 'date'}}}",
                )
            return str(value)
        _fail(
            BAD_VALUE,
            "The '$type' string field is required to be 'date' or 'timestamp': "
            "{$currentDate: {field : {$type: 'date'}}}",
        )
    _fail(
        BAD_VALUE,
        f"{bson_type_name(argument)} is not valid type for $currentDate. Please use a boolean "
        "('true') or a $type expression ({$type: 'timestamp/date'}).",
    )


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_bit(path: str, argument: Any) -> list[tuple[str, int]]:
    if not isinstance(argument, Mapping):
        _fail(
            BAD_VALUE,
            f"The $bit modifier is not compatible with a {bson_type_name(argument)}. You must "
            f"pass in an embedded document: {{$bit: {{field: {{and/or/xor: #}}}}",
        )
    if not argument:
        _fail(
            BAD_VALUE,
            "You must pass in at least one bitwise operation. The format is: {$bit: {field: "
            "{and/or/xor: #}}",
        )
    out: list[tuple[str, int]] = []
    for name, value in argument.items():
        if name not in ("and", "or", "xor"):
            _fail(
                BAD_VALUE,
                f"The $bit modifier only supports 'and', 'or', and 'xor', not '{name}' which "
                f"is an unknown operator: {{{name}: {mongo_repr(value)}}}",
            )
        if not _is_integer(value):
            _fail(
                BAD_VALUE,
                "The $bit modifier field must be an Integer(32/64 bit); a "
                f"'{bson_type_name(value)}' is not supported here: {{{name}: {mongo_repr(value)}}}",
            )
        out.append((name, value))
    return out


def _integer_option(name: str, value: Any, message: str) -> int:
    if not _is_number(value) or numbers.as_exact_int64(value) is None:
        _fail(BAD_VALUE, message.format(type=bson_type_name(value)))
    exact = numbers.as_exact_int64(value)
    assert exact is not None
    return exact


def _parse_push(argument: Any) -> _Push:
    if not (isinstance(argument, Mapping) and "$each" in argument):
        return _Push(each=[argument])
    each = argument["$each"]
    if not isinstance(each, list):
        _fail(
            BAD_VALUE,
            f"The argument to $each in $push must be an array but it was of type: "
            f"{bson_type_name(each)}",
        )
    push = _Push(each=list(each))
    for key, value in argument.items():
        if key == "$each":
            continue
        if key == "$slice":
            push.slice = _integer_option(
                key, value, "The value for $slice must be an integer value but was given type: {type}"
            )
        elif key == "$position":
            push.position = _integer_option(
                key, value, "The value for $position must be an integer value, not of type: {type}"
            )
        elif key == "$sort":
            push.sort = _parse_push_sort(value)
        else:
            _fail(BAD_VALUE, f"Unrecognized clause in $push: {key}")
    return push


def _parse_push_sort(value: Any) -> Any:
    if _is_number(value):
        if numbers.numeric_value(value) not in (1, -1):
            _fail(
                BAD_VALUE,
                "The $sort element value must be either 1 or -1",
            )
        return int(numbers.numeric_value(value))
    if not isinstance(value, Mapping):
        _fail(
            BAD_VALUE,
            "The $sort is invalid: use 1/-1 to sort the whole element, or {field:1/-1} to "
            "sort embedded fields",
        )
    if not value:
        _fail(BAD_VALUE, "The $sort pattern is empty when it should be a set of fields.")
    spec: list[tuple[str, int]] = []
    for field, direction in value.items():
        if not field or field.startswith("$") or ".." in field or field.endswith("."):
            _fail(BAD_VALUE, "The $sort field is a dotted field but has an empty part: " + field)
        if not _is_number(direction) or numbers.numeric_value(direction) not in (1, -1):
            _fail(BAD_VALUE, "The $sort element value must be either 1 or -1")
        spec.append((field, int(numbers.numeric_value(direction))))
    return spec


def _parse_add_to_set(argument: Any) -> list[Any]:
    if isinstance(argument, Mapping) and argument and next(iter(argument)) == "$each":
        each = argument["$each"]
        if not isinstance(each, list):
            _fail(
                TYPE_MISMATCH,
                f"The argument to $each in $addToSet must be an array but it was of type "
                f"{bson_type_name(each)}",
            )
        if len(argument) > 1:
            _fail(
                BAD_VALUE,
                f"Found unexpected fields after $each in $addToSet: {mongo_repr(dict(argument))}",
            )
        return list(each)
    return [argument]


def _parse_pull(argument: Any) -> Callable[[Any], bool]:
    compiler = _Compiler({})
    if isinstance(argument, Mapping) and not _is_operator_document(argument):
        try:
            predicate = compiler.document(argument)
        except OperationFailure as exc:
            _fail(exc.code or BAD_VALUE, str((exc.details or {}).get("errmsg", exc)))
        return lambda element: isinstance(element, Mapping) and predicate(element)
    try:
        test = compiler.condition(argument)
    except OperationFailure as exc:
        _fail(exc.code or BAD_VALUE, str((exc.details or {}).get("errmsg", exc)))
    return lambda element: test([_IndexedArray(element) if type(element) is list else element])


def _parse_rename(path: str, parts: list[str], argument: Any) -> _Operation:
    if not isinstance(argument, str):
        _fail(BAD_VALUE, f"The 'to' field for $rename must be a string: {path}: {mongo_repr(argument)}")
    if any(_token(p) is not None for p in parts):
        _fail(BAD_VALUE, f"The source field for $rename may not be dynamic: {path}")
    destination = argument.split(".")
    if any(p == "" for p in destination):
        _fail(EMPTY_FIELD_NAME, f"The update path '{argument}' contains an empty field name, which is not allowed.")
    if any(_token(p) is not None for p in destination):
        _fail(BAD_VALUE, f"The destination field for $rename may not be dynamic: {argument}")
    if path == argument:
        _fail(BAD_VALUE, f"The source and target field for $rename must differ: {path}: {mongo_repr(argument)}")
    if argument.startswith(path + ".") or path.startswith(argument + "."):
        _fail(
            BAD_VALUE,
            f"The source and target field for $rename must not be on the same path: "
            f"{path}: {mongo_repr(argument)}",
        )
    return _Operation("$rename", path, parts, argument, destination)


# --------------------------------------------------------------------------- navigation


def _get(doc: Any, parts: list[str]) -> Any:
    value = doc
    for part in parts:
        if isinstance(value, Mapping):
            if part not in value:
                return MISSING
            value = value[part]
        elif isinstance(value, list) and part.isdigit():
            index = int(part)
            if index >= len(value):
                return MISSING
            value = value[index]
        else:
            return MISSING
    return value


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


def _current(doc: Document, parts: list[str]) -> Any:
    """The value at ``parts`` (creating no documents), or MISSING."""
    return _get(doc, parts)


def _id_repr(doc: Document) -> str:
    if "_id" not in doc:
        return "{no id}"  # an upsert document before its _id is assigned
    return element_repr("_id", doc["_id"])


# --------------------------------------------------------------------------- field operators


def _apply_set(doc: Document, parts: list[str], value: Any) -> None:
    _set_path(doc, parts, copy_value(value))


def _apply_unset(doc: Document, parts: list[str], value: Any) -> None:
    _unset_path(doc, parts)


def _arithmetic(name: str, combine: Callable[[Any, Any], Any]) -> Callable[[Document, list[str], Any], None]:
    def apply(doc: Document, parts: list[str], amount: Any) -> None:
        _parent_for_write(doc, parts)
        current = _current(doc, parts)
        if current is MISSING:
            if name == "$mul":
                # mongod multiplies a zero of the multiplier's type, so the sign and NaN
                # carry through: 0 * -2.5 is -0.0 and 0 * NaN is NaN.
                _set_path(doc, parts, numbers.multiply(numbers.make(0, numbers.kind(amount)), amount))
            else:
                _set_path(doc, parts, amount)
            return
        if not _is_number(current):
            _fail(
                TYPE_MISMATCH,
                f"Cannot apply {name} to a value of non-numeric type. {_id_repr(doc)} has the "
                f"field '{parts[-1]}' of non-numeric type {bson_type_name(current)}",
            )
        try:
            result = combine(current, amount)
        except numbers.NumericOverflow:
            _fail(
                BAD_VALUE,
                f"Failed to apply {name} operations to current value "
                f"({typed_number_repr(current)}) for document {_id_repr(doc)}",
            )
        _set_path(doc, parts, result)

    return apply


def _extreme(want: Callable[[int], bool]) -> Callable[[Document, list[str], Any], None]:
    def apply(doc: Document, parts: list[str], value: Any) -> None:
        _parent_for_write(doc, parts)
        current = _current(doc, parts)
        if current is MISSING or want(compare(value, current)):
            _set_path(doc, parts, copy_value(value))

    return apply


def _apply_current_date(doc: Document, parts: list[str], kind: str) -> None:
    if kind == "timestamp":
        _set_path(doc, parts, next_timestamp())
        return
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    _set_path(doc, parts, now.replace(microsecond=now.microsecond // 1000 * 1000))


def _apply_bit(doc: Document, parts: list[str], operations: list[tuple[str, int]]) -> None:
    _parent_for_write(doc, parts)
    current = _current(doc, parts)
    if current is MISSING:
        current = 0
    elif not _is_integer(current):
        _fail(
            BAD_VALUE,
            f"Cannot apply $bit to a value of non-integral type.{_id_repr(doc)[1:-1]} has the "
            f"field {parts[-1]} of non-integer type {bson_type_name(current)}",
        )
    result_kind = numbers.kind(current)
    value = int(current)
    for name, operand in operations:
        if numbers.kind(operand) == "long":
            result_kind = "long"
        if name == "and":
            value &= int(operand)
        elif name == "or":
            value |= int(operand)
        else:
            value ^= int(operand)
    if result_kind == "long":
        # Interpret the result as a signed 64-bit integer.
        value = (value + 2**63) % 2**64 - 2**63
        _set_path(doc, parts, Int64(value))
    else:
        value = (value + 2**31) % 2**32 - 2**31
        _set_path(doc, parts, value)


def _apply_rename(doc: Document, op: _Operation) -> None:
    source = _rename_source(doc, op.parts, op.path)
    if source is MISSING:
        return
    assert op.destination is not None
    _rename_destination_check(doc, op.destination)
    _unset_path(doc, op.parts)
    _set_path(doc, op.destination, source)


def _rename_source(doc: Document, parts: list[str], path: str) -> Any:
    value: Any = doc
    for index, part in enumerate(parts):
        if isinstance(value, list):
            previous = parts[index - 1]
            _fail(
                PATH_NOT_VIABLE,
                f"cannot use the part ({previous} of {path}) to traverse the element "
                f"({element_repr(previous, value)})",
            )
        if not isinstance(value, Mapping) or part not in value:
            return MISSING
        value = value[part]
    return value


def _rename_destination_check(doc: Document, parts: list[str]) -> None:
    value: Any = doc
    for index, part in enumerate(parts[:-1]):
        if not isinstance(value, Mapping) or part not in value:
            return
        value = value[part]
        if isinstance(value, list):
            _fail(
                BAD_VALUE,
                f"The destination field cannot be an array element, '{'.'.join(parts)}' in "
                f"doc with {_id_repr(doc)[1:-1]} has an array field called '{part}'",
            )


# --------------------------------------------------------------------------- array operators


def _traverse_existing(doc: Document, parts: list[str]) -> Any:
    """Walk an existing path for operators that never create fields ($pull, $pop, ...).

    A missing field ends the walk (MISSING). A scalar, or an array reached with a
    non-numeric component, raises mongod's PathNotViable error.
    """
    value: Any = doc
    for index, part in enumerate(parts):
        if isinstance(value, Mapping):
            if part not in value:
                return MISSING
            value = value[part]
            continue
        if isinstance(value, list) and part.isdigit():
            position = int(part)
            if position >= len(value):
                return MISSING
            value = value[position]
            continue
        previous = parts[index - 1] if index else ""
        _fail(
            PATH_NOT_VIABLE,
            f"Cannot use the part ({part}) of ({'.'.join(parts)}) to traverse the element "
            f"({element_repr(previous, value)})",
        )
    return value


def _array_for_write(doc: Document, parts: list[str], create: bool = True) -> list[Any] | None:
    """The array at ``parts``; None when missing. Raises if the value is not an array."""
    current = _current(doc, parts) if create else _traverse_existing(doc, parts)
    if current is MISSING:
        return None
    if not isinstance(current, list):
        return _NotArray(current)  # type: ignore[return-value]
    return current


class _NotArray:
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value


def _apply_push(doc: Document, parts: list[str], push: _Push) -> None:
    _parent_for_write(doc, parts)
    current = _array_for_write(doc, parts)
    if isinstance(current, _NotArray):
        _fail(
            BAD_VALUE,
            f"The field '{'.'.join(parts)}' must be an array but is of type "
            f"{bson_type_name(current.value)} in document {_id_repr(doc)}",
        )
    array = list(current or [])
    values = [copy_value(v) for v in push.each]
    if push.position is None:
        array.extend(values)
    else:
        position = push.position
        if position < 0:
            position = max(0, len(array) + position)
        position = min(position, len(array))
        array[position:position] = values
    if push.sort is not None:
        array = _sort_array(array, push.sort)
    if push.slice is not None:
        if push.slice >= 0:
            array = array[: push.slice]
        else:
            array = array[push.slice :]
    _set_path(doc, parts, array)


def _sort_array(array: list[Any], spec: Any) -> list[Any]:
    import functools

    if isinstance(spec, int):
        return sorted(array, key=functools.cmp_to_key(lambda a, b: compare(a, b) * spec))
    from jumonji._query import sort_documents

    wrapped = [(element if isinstance(element, dict) else {}) for element in array]
    order = sort_documents([{"__i": i, "__v": w} for i, w in enumerate(wrapped)],
                           [(f"__v.{field}", direction) for field, direction in spec])
    return [array[item["__i"]] for item in order]


def _apply_add_to_set(doc: Document, parts: list[str], values: list[Any]) -> None:
    _parent_for_write(doc, parts)
    current = _array_for_write(doc, parts)
    if isinstance(current, _NotArray):
        _fail(
            BAD_VALUE,
            f"Cannot apply $addToSet to non-array field. Field named '{parts[-1]}' has "
            f"non-array type {bson_type_name(current.value)}",
        )
    array = list(current or [])
    for value in values:
        if not any(values_equal(value, existing) for existing in array):
            array.append(copy_value(value))
    if current is None or len(array) != len(current):
        _set_path(doc, parts, array)


def _apply_pop(doc: Document, parts: list[str], direction: int) -> None:
    current = _array_for_write(doc, parts, create=False)
    if current is None:
        return
    if isinstance(current, _NotArray):
        _fail(
            TYPE_MISMATCH,
            f"Path '{'.'.join(parts)}' contains an element of non-array type "
            f"'{bson_type_name(current.value)}'",
        )
    if not current:
        return
    _set_path(doc, parts, current[1:] if direction == -1 else current[:-1])


def _apply_pull(doc: Document, parts: list[str], matches: Callable[[Any], bool]) -> None:
    current = _array_for_write(doc, parts, create=False)
    if current is None:
        return
    if isinstance(current, _NotArray):
        _fail(BAD_VALUE, "Cannot apply $pull to a non-array value")
    kept = [element for element in current if not matches(element)]
    if len(kept) != len(current):
        _set_path(doc, parts, kept)


def _apply_pull_all(doc: Document, parts: list[str], values: list[Any]) -> None:
    current = _array_for_write(doc, parts, create=False)
    if current is None:
        return
    if isinstance(current, _NotArray):
        _fail(BAD_VALUE, "Cannot apply $pull to a non-array value")
    kept = [e for e in current if not any(values_equal(e, v) for v in values)]
    if len(kept) != len(current):
        _set_path(doc, parts, kept)


_APPLY: dict[str, Callable[[Document, list[str], Any], None]] = {
    "$set": _apply_set,
    "$setOnInsert": _apply_set,
    "$unset": _apply_unset,
    "$inc": _arithmetic("$inc", numbers.add),
    "$mul": _arithmetic("$mul", numbers.multiply),
    "$min": _extreme(lambda r: r < 0),
    "$max": _extreme(lambda r: r > 0),
    "$currentDate": _apply_current_date,
    "$bit": _apply_bit,
    "$push": _apply_push,
    "$addToSet": _apply_add_to_set,
    "$pop": _apply_pop,
    "$pull": _apply_pull,
    "$pullAll": _apply_pull_all,
}


# --------------------------------------------------------------------------- pipeline updates

_PIPELINE_STAGES = ("$set", "$addFields", "$unset", "$replaceWith", "$replaceRoot")
_REMOVE = object()  # sentinel: "$$REMOVE" removes the field


class PipelineUpdate:
    """An update expressed as a list of aggregation stages.

    Exposes the same interface as :class:`CompiledUpdate` so the write path can treat
    both uniformly. Pipeline updates never use the positional ``$`` operator.
    """

    uses_positional = False

    def __init__(self, stages: list[Mapping[str, Any]]) -> None:
        self.stages = stages

    def apply(self, doc: Document, is_insert: bool, positional: int | None = None) -> Document:
        """Apply each stage in sequence and return the new document."""
        new: Document = copy_value(doc)
        for stage in self.stages:
            new = _apply_pipeline_stage(new, stage)
        _check_id(new, doc.get("_id", MISSING))
        return new


def compile_pipeline_update(stages: list[Any]) -> PipelineUpdate:
    """Validate a pipeline-style update (a list of stage documents)."""
    for stage in stages:
        if not isinstance(stage, Mapping):
            _fail(FAILED_TO_PARSE, "Each element of the pipeline update must be an object")
        if len(stage) != 1:
            _fail(FAILED_TO_PARSE, "A pipeline stage specification object must have exactly one field.")
        name = next(iter(stage))
        if name not in _PIPELINE_STAGES:
            _fail(
                FAILED_TO_PARSE,
                f"Unrecognized pipeline update stage: '{name}'. Supported stages are "
                f"{sorted(_PIPELINE_STAGES)}",
            )
    return PipelineUpdate(list(stages))


def _apply_pipeline_stage(doc: Document, stage: Mapping[str, Any]) -> Document:
    name = next(iter(stage))
    argument = stage[name]

    if name in ("$set", "$addFields"):
        if not isinstance(argument, Mapping):
            _fail(FAILED_TO_PARSE, f"{name} argument must be a document")
        new = copy_value(doc)
        for field, expr in argument.items():
            value = _eval_simple_expr(expr, doc)
            if value is _REMOVE:
                _unset_path(new, field.split("."))
            else:
                _set_path(new, field.split("."), copy_value(encode_value(value)))
        return new

    if name == "$unset":
        new = copy_value(doc)
        fields = argument if isinstance(argument, list) else [argument]
        for field in fields:
            _unset_path(new, str(field).split("."))
        return new

    # $replaceWith / $replaceRoot
    if name == "$replaceRoot":
        if not isinstance(argument, Mapping) or "newRoot" not in argument:
            _fail(FAILED_TO_PARSE, "$replaceRoot requires 'newRoot'")
        argument = argument["newRoot"]
    replacement = _eval_simple_expr(argument, doc)
    if not isinstance(replacement, dict):
        _fail(TYPE_MISMATCH, f"{name}: argument must evaluate to a document")
    new = copy_value(replacement)
    if "_id" not in new and "_id" in doc:
        new["_id"] = doc["_id"]
    return new


def _eval_simple_expr(expr: Any, doc: Document) -> Any:
    """Evaluate a simple expression inside a pipeline update stage.

    Supports field references (``"$field"``), ``$$REMOVE``, literal values, and nested
    documents of expressions. Full aggregation expression support arrives with J17.
    """
    if expr == "$$REMOVE":
        return _REMOVE
    if isinstance(expr, str) and expr.startswith("$"):
        value = _get(doc, expr[1:].split("."))
        return None if value is MISSING else value
    if isinstance(expr, Mapping):
        if expr and next(iter(expr)).startswith("$"):
            # Operator expression: treated as a literal until J17 adds the evaluator.
            return expr
        return {key: _eval_simple_expr(value, doc) for key, value in expr.items()}
    return expr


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

