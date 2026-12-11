"""Filter matching, projection and sorting.

This is the J01 subset: equality, comparison, logical, element, array-size and regex
operators. Operators that MongoDB defines but Jumonji does not implement yet raise
:class:`~jumonji.errors.UnsupportedFeature` (full query parity is spec item J03).
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NoReturn

from jumonji._compare import (
    EMPTY_ARRAY_SORT_KEY,
    compare,
    type_rank,
    values_equal,
)
from jumonji.errors import OperationFailure, UnsupportedFeature

Predicate = Callable[[Mapping[str, Any]], bool]
SortSpec = list[tuple[str, int]]

_UNSUPPORTED_QUERY_OPERATORS = {
    "$elemMatch": "J03",
    "$expr": "J03",
    "$jsonSchema": "J03",
    "$mod": "J03",
    "$type": "J03",
    "$bitsAllSet": "J03",
    "$bitsAllClear": "J03",
    "$bitsAnySet": "J03",
    "$bitsAnyClear": "J03",
    "$text": "J24",
    "$where": "out of scope for v1",
    "$geoWithin": "out of scope for v1",
    "$geoIntersects": "out of scope for v1",
    "$near": "out of scope for v1",
    "$nearSphere": "out of scope for v1",
}

_REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "x": re.VERBOSE, "s": re.DOTALL}


# --------------------------------------------------------------------------- paths


def resolve(value: Any, parts: Sequence[str]) -> list[Any]:
    """Return every value reachable at ``parts``, descending into arrays of documents."""
    if not parts:
        return [value]
    head, rest = parts[0], parts[1:]
    if isinstance(value, Mapping):
        if head in value:
            return resolve(value[head], rest)
        return []
    if isinstance(value, list):
        found: list[Any] = []
        if head.isdigit() and int(head) < len(value):
            found.extend(resolve(value[int(head)], rest))
        for element in value:
            if isinstance(element, Mapping):
                found.extend(resolve(element, parts))
        return found
    return []


def _candidates(resolved: list[Any]) -> list[Any]:
    out: list[Any] = []
    for value in resolved:
        out.append(value)
        if isinstance(value, list):
            out.extend(value)
    return out


# --------------------------------------------------------------------------- filters


def compile_filter(spec: Mapping[str, Any]) -> Predicate:
    """Compile a MongoDB query document into a predicate over stored documents."""
    predicates: list[Predicate] = []
    for key, condition in spec.items():
        if key.startswith("$"):
            predicates.extend(_compile_top_level(key, condition))
        else:
            predicates.append(_compile_field(key, condition))
    if not predicates:
        return lambda doc: True
    if len(predicates) == 1:
        return predicates[0]
    return lambda doc: all(p(doc) for p in predicates)


def _compile_top_level(operator: str, argument: Any) -> list[Predicate]:
    if operator in ("$and", "$or", "$nor"):
        if not isinstance(argument, list) or not argument:
            raise OperationFailure(f"{operator} argument must be a non-empty array", 2)
        if not all(isinstance(entry, Mapping) for entry in argument):
            raise OperationFailure(f"{operator} argument's entries must be objects", 2)
        subs = [compile_filter(entry) for entry in argument]
        if operator == "$and":
            return [lambda doc: all(p(doc) for p in subs)]
        if operator == "$or":
            return [lambda doc: any(p(doc) for p in subs)]
        return [lambda doc: not any(p(doc) for p in subs)]
    if operator == "$comment":
        return []
    _raise_unknown(operator, top_level=True)


def _raise_unknown(operator: str, top_level: bool = False) -> NoReturn:
    if operator in _UNSUPPORTED_QUERY_OPERATORS:
        raise UnsupportedFeature(f"query operator {operator}", _UNSUPPORTED_QUERY_OPERATORS[operator])
    if top_level:
        raise OperationFailure(f"unknown top level operator: {operator}", 2)
    raise OperationFailure(f"unknown operator: {operator}", 2)


def _is_operator_document(condition: Any) -> bool:
    if not isinstance(condition, Mapping) or not condition:
        return False
    first = next(iter(condition))
    return isinstance(first, str) and first.startswith("$")


def _compile_field(path: str, condition: Any) -> Predicate:
    parts = path.split(".")
    if _is_operator_document(condition):
        return _compile_operators(parts, condition)
    if isinstance(condition, re.Pattern):
        return _regex_predicate(parts, condition)
    return _eq_predicate(parts, condition)


def _compile_operators(parts: list[str], operators: Mapping[str, Any]) -> Predicate:
    predicates: list[Predicate] = []
    if "$options" in operators and "$regex" not in operators:
        raise OperationFailure("$options needs a $regex", 2)
    for operator, argument in operators.items():
        if operator == "$eq":
            predicates.append(_eq_predicate(parts, argument))
        elif operator == "$ne":
            predicates.append(_negate(_eq_predicate(parts, argument)))
        elif operator in ("$gt", "$gte", "$lt", "$lte"):
            predicates.append(_range_predicate(parts, operator, argument))
        elif operator in ("$in", "$nin"):
            if not isinstance(argument, list):
                raise OperationFailure(f"{operator} needs an array", 2)
            in_pred = _in_predicate(parts, argument)
            if operator == "$in":
                predicates.append(in_pred)
            else:
                predicates.append(_negate(in_pred))
        elif operator == "$exists":
            predicates.append(_exists_predicate(parts, bool(argument)))
        elif operator == "$not":
            predicates.append(_not_predicate(parts, argument))
        elif operator == "$regex":
            predicates.append(
                _regex_predicate(parts, _build_regex(argument, operators.get("$options")))
            )
        elif operator == "$options":
            continue
        elif operator == "$size":
            predicates.append(_size_predicate(parts, argument))
        elif operator == "$all":
            predicates.append(_all_predicate(parts, argument))
        else:
            _raise_unknown(operator)
    return lambda doc: all(p(doc) for p in predicates)


def _negate(predicate: Predicate) -> Predicate:
    return lambda doc: not predicate(doc)


def _exists_predicate(parts: list[str], wanted: bool) -> Predicate:
    return lambda doc: bool(resolve(doc, parts)) == wanted


def _eq_predicate(parts: list[str], value: Any) -> Predicate:
    if isinstance(value, re.Pattern):
        return _regex_predicate(parts, value)
    if value is None:

        def match_null(doc: Mapping[str, Any]) -> bool:
            resolved = resolve(doc, parts)
            return not resolved or any(c is None for c in _candidates(resolved))

        return match_null

    def match(doc: Mapping[str, Any]) -> bool:
        return any(values_equal(c, value) for c in _candidates(resolve(doc, parts)))

    return match


_RANGE_TESTS: dict[str, Callable[[int], bool]] = {
    "$gt": lambda r: r > 0,
    "$gte": lambda r: r >= 0,
    "$lt": lambda r: r < 0,
    "$lte": lambda r: r <= 0,
}


def _range_predicate(parts: list[str], operator: str, value: Any) -> Predicate:
    if value is None:
        if operator in ("$gte", "$lte"):
            return _eq_predicate(parts, None)
        return lambda doc: False
    test = _RANGE_TESTS[operator]
    rank = type_rank(value)

    def match(doc: Mapping[str, Any]) -> bool:
        for candidate in _candidates(resolve(doc, parts)):
            if type_rank(candidate) == rank and test(compare(candidate, value)):
                return True
        return False

    return match


def _in_predicate(parts: list[str], values: list[Any]) -> Predicate:
    subs = [_eq_predicate(parts, v) for v in values]
    return lambda doc: any(p(doc) for p in subs)


def _not_predicate(parts: list[str], argument: Any) -> Predicate:
    if isinstance(argument, re.Pattern):
        inner = _regex_predicate(parts, argument)
    elif isinstance(argument, Mapping):
        if not argument:
            raise OperationFailure("$not cannot be empty", 2)
        if not _is_operator_document(argument):
            raise OperationFailure(f"unknown operator: {next(iter(argument))}", 2)
        inner = _compile_operators(parts, argument)
    else:
        raise OperationFailure("$not needs a regex or a document", 2)
    return lambda doc: not inner(doc)


def _build_regex(pattern: Any, options: Any) -> re.Pattern[str]:
    flags = 0
    if isinstance(pattern, re.Pattern):
        flags = pattern.flags & ~re.UNICODE
        pattern = pattern.pattern
    elif not isinstance(pattern, str):
        raise OperationFailure("$regex has to be a string", 2)
    if options is not None:
        if not isinstance(options, str):
            raise OperationFailure("$options has to be a string", 2)
        for flag in options:
            if flag not in _REGEX_FLAGS:
                raise OperationFailure(f"invalid flag in regex options: {flag}", 51108)
            flags |= _REGEX_FLAGS[flag]
    return re.compile(pattern, flags)


def _regex_predicate(parts: list[str], pattern: re.Pattern[str]) -> Predicate:
    def match(doc: Mapping[str, Any]) -> bool:
        for candidate in _candidates(resolve(doc, parts)):
            if isinstance(candidate, str) and pattern.search(candidate):
                return True
            if isinstance(candidate, re.Pattern) and values_equal(candidate, pattern):
                return True
        return False

    return match


def _size_predicate(parts: list[str], size: Any) -> Predicate:
    if isinstance(size, bool) or not isinstance(size, (int, float)):
        raise OperationFailure("$size needs a number", 2)
    if isinstance(size, float) and not size.is_integer():
        raise OperationFailure("$size must be a whole number", 2)
    if size < 0:
        raise OperationFailure("$size may not be negative", 2)
    wanted = int(size)
    return lambda doc: any(
        isinstance(v, list) and len(v) == wanted for v in resolve(doc, parts)
    )


def _all_predicate(parts: list[str], values: Any) -> Predicate:
    if not isinstance(values, list):
        raise OperationFailure("$all needs an array", 2)
    for value in values:
        if _is_operator_document(value):
            raise UnsupportedFeature("$all with $elemMatch", "J03")
    if not values:
        return lambda doc: False
    subs = [_eq_predicate(parts, v) for v in values]
    return lambda doc: all(p(doc) for p in subs)


# --------------------------------------------------------------------------- projection

Projector = Callable[[Mapping[str, Any]], dict[str, Any]]


def compile_projection(spec: Mapping[str, Any] | Iterable[str] | None) -> Projector | None:
    """Compile a find() projection. Returns ``None`` when every field is returned."""
    if spec is None:
        return None
    if not isinstance(spec, Mapping):
        if isinstance(spec, (str, bytes)):
            raise TypeError("projection must be an instance of dict, a list, or None")
        spec = {field: 1 for field in spec}
    include_id = True
    fields: dict[str, bool] = {}
    for field, flag in spec.items():
        if not isinstance(field, str):
            raise TypeError("projection keys must be strings")
        if isinstance(flag, (Mapping, str)):
            raise UnsupportedFeature(f"projection expression on field {field!r}", "J03")
        if field == "_id":
            include_id = bool(flag)
        else:
            fields[field] = bool(flag)
    if not fields:
        if include_id:
            return None
        return _exclusion_projector({"_id": True})
    inclusion = any(fields.values())
    for field, flag in fields.items():
        if flag != inclusion:
            if inclusion:
                raise OperationFailure(
                    f"Cannot do exclusion on field {field} in inclusion projection", 31254
                )
            raise OperationFailure(
                f"Cannot do inclusion on field {field} in exclusion projection", 31253
            )
    tree = _projection_tree(list(fields))
    if inclusion:
        return _inclusion_projector(tree, include_id)
    if not include_id:
        tree["_id"] = True
    return _exclusion_projector(tree)


def _projection_tree(paths: list[str]) -> dict[str, Any]:
    tree: dict[str, Any] = {}
    for path in paths:
        node = tree
        parts = path.split(".")
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            existing = node.get(part)
            if existing is True or (last and existing is not None):
                raise OperationFailure(f"Path collision at {path}", 31250)
            if last:
                node[part] = True
            else:
                node = node.setdefault(part, {})
    return tree


def _include(node: Mapping[str, Any], value: Any) -> Any:
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, sub_value in value.items():
            if key not in node:
                continue
            sub_node = node[key]
            if sub_node is True:
                out[key] = sub_value
            elif isinstance(sub_value, (Mapping, list)):
                out[key] = _include(sub_node, sub_value)
        return out
    if isinstance(value, list):
        return [_include(node, v) for v in value if isinstance(v, (Mapping, list))]
    return value


def _inclusion_projector(tree: dict[str, Any], include_id: bool) -> Projector:
    def project(doc: Mapping[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if include_id and "_id" in doc:
            out["_id"] = doc["_id"]
        projected = _include(tree, doc)
        for key, value in projected.items():
            if key != "_id":
                out[key] = value
        return out

    return project


def _exclude(node: Mapping[str, Any], value: Any) -> Any:
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, sub_value in value.items():
            sub_node = node.get(key)
            if sub_node is True:
                continue
            if sub_node is not None and isinstance(sub_value, (Mapping, list)):
                out[key] = _exclude(sub_node, sub_value)
            else:
                out[key] = sub_value
        return out
    if isinstance(value, list):
        return [_exclude(node, v) if isinstance(v, (Mapping, list)) else v for v in value]
    return value


def _exclusion_projector(tree: dict[str, Any]) -> Projector:
    def project(doc: Mapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = _exclude(tree, doc)
        return result

    return project


# --------------------------------------------------------------------------- sorting


def _sort_value(doc: Mapping[str, Any], parts: list[str], direction: int) -> Any:
    resolved = resolve(doc, parts)
    if not resolved:
        return None
    values: list[Any] = []
    for value in resolved:
        if isinstance(value, list):
            values.extend(value)
        else:
            values.append(value)
    if not values:
        return EMPTY_ARRAY_SORT_KEY
    key = functools.cmp_to_key(compare)
    return min(values, key=key) if direction == 1 else max(values, key=key)


def sort_documents(docs: list[dict[str, Any]], spec: SortSpec) -> list[dict[str, Any]]:
    compiled = [(field.split("."), direction) for field, direction in spec]

    def cmp(a: Mapping[str, Any], b: Mapping[str, Any]) -> int:
        for parts, direction in compiled:
            result = compare(_sort_value(a, parts, direction), _sort_value(b, parts, direction))
            if result:
                return result * direction
        return 0

    return sorted(docs, key=functools.cmp_to_key(cmp))
