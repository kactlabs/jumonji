"""Which array index the positional ``$`` update operator refers to (J05).

mongod records this "elemMatchKey" while it matches the query. To reproduce its choice,
the query is normalised the way mongod's canonicaliser does it:

* nested ``$and`` clauses are flattened into one list of leaf conditions;
* an ``$or`` whose clauses are all equalities on one path becomes ``$in``, and an
  ``$or`` with a single clause becomes that clause;
* the leaves are sorted by match type (EQ < LTE < LT < GT < GTE < REGEX < MOD < EXISTS <
  IN < bitwise < TYPE), then by path.

Every leaf is evaluated, and the last leaf that matched through an array element sets
the index. A leaf that matches the array as a whole (array equality, ``$size``) sets
none, so ``$`` then fails with "did not find the match needed from the query".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from jumonji._expr import MISSING, Variables
from jumonji._match import _Compiler, _IndexedArray, _is_operator_document, _is_value_elem_match

_ORDER = {
    "$elemMatch_object": 2, "$elemMatch_value": 3, "$size": 4, "$eq": 5, "$lte": 6,
    "$lt": 7, "$gt": 8, "$gte": 9, "$regex": 10, "$mod": 11, "$exists": 12, "$in": 13,
    "$bitsAllSet": 14, "$bitsAllClear": 15, "$bitsAnySet": 16, "$bitsAnyClear": 17,
    "$not": 18, "$type": 20,
}
_NO_KEY = {"$ne", "$nin", "$not", "$size"}


class _Leaf:
    __slots__ = ("kind", "path", "operator", "argument", "siblings")

    def __init__(self, kind: str, path: str, operator: str, argument: Any, siblings: Mapping[str, Any]) -> None:
        self.kind = kind
        self.path = path
        self.operator = operator
        self.argument = argument
        self.siblings = siblings


def _leaves(spec: Mapping[str, Any]) -> list[_Leaf]:
    out: list[_Leaf] = []
    for key, condition in spec.items():
        if key == "$and" and isinstance(condition, list):
            for sub in condition:
                if isinstance(sub, Mapping):
                    out.extend(_leaves(sub))
        elif key == "$or" and isinstance(condition, list):
            if len(condition) == 1 and isinstance(condition[0], Mapping):
                out.extend(_leaves(condition[0]))
            else:
                rewritten = _or_to_in(condition)
                if rewritten is not None:
                    out.append(_Leaf("$in", rewritten[0], "$in", rewritten[1], {}))
        elif key.startswith("$"):
            continue
        elif _is_operator_document(condition):
            for operator, argument in condition.items():
                if operator in ("$options", "$comment"):
                    continue
                if operator == "$elemMatch":
                    kind = "$elemMatch_value" if isinstance(argument, Mapping) and _is_value_elem_match(argument) else "$elemMatch_object"
                elif operator == "$all":
                    for value in argument if isinstance(argument, list) else []:
                        if isinstance(value, Mapping) and "$elemMatch" in value:
                            out.append(_Leaf("$elemMatch_object", key, "$elemMatch", value["$elemMatch"], {}))
                        else:
                            out.append(_Leaf("$regex" if isinstance(value, re.Pattern) else "$eq", key, "$eq", value, {}))
                    continue
                else:
                    kind = operator
                out.append(_Leaf(kind, key, operator, argument, condition))
        elif isinstance(condition, re.Pattern):
            out.append(_Leaf("$regex", key, "$regex_value", condition, {}))
        else:
            out.append(_Leaf("$eq", key, "$implicit", condition, {}))
    return out


def _or_to_in(clauses: list[Any]) -> tuple[str, list[Any]] | None:
    path: str | None = None
    values: list[Any] = []
    for clause in clauses:
        if not isinstance(clause, Mapping) or len(clause) != 1:
            return None
        (key, condition), = clause.items()
        if key.startswith("$") or _is_operator_document(condition):
            if not (isinstance(condition, Mapping) and list(condition) == ["$eq"]):
                return None
            condition = condition["$eq"]
        if path is None:
            path = key
        elif path != key:
            return None
        values.append(condition)
    if path is None:
        return None
    return path, values


def _first_array(doc: Mapping[str, Any], parts: list[str]) -> tuple[list[Any], list[str]] | None:
    value: Any = doc
    for index, part in enumerate(parts):
        if isinstance(value, list):
            return value, parts[index:]
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    if isinstance(value, list):
        return value, []
    return None


def positional_index(spec: Mapping[str, Any], doc: Mapping[str, Any], variables: Variables) -> int | None:
    """The array index mongod binds to ``$`` for ``doc``, or None if there is none."""
    compiler = _Compiler(dict(variables))
    leaves = sorted(_leaves(spec), key=lambda leaf: (_ORDER.get(leaf.kind, 30), leaf.path))
    result: int | None = None
    for leaf in leaves:
        if leaf.operator in _NO_KEY or leaf.kind == "$size":
            continue
        found = _first_array(doc, leaf.path.split("."))
        if found is None:
            continue
        array, rest = found
        if rest and rest[0].isdigit():
            continue
        for index, element in enumerate(array):
            if _leaf_matches(compiler, leaf, element, rest):
                result = index
                break
    return result


def _leaf_matches(compiler: _Compiler, leaf: _Leaf, element: Any, rest: list[str]) -> bool:
    if rest:
        if not isinstance(element, Mapping):
            return False
        sub_path = ".".join(rest)
        if leaf.operator == "$implicit":
            spec: dict[str, Any] = {sub_path: leaf.argument}
        elif leaf.operator == "$regex_value":
            spec = {sub_path: leaf.argument}
        elif leaf.operator == "$regex":
            spec = {sub_path: {"$regex": leaf.argument, **({"$options": leaf.siblings["$options"]} if "$options" in leaf.siblings else {})}}
        else:
            spec = {sub_path: {leaf.operator: leaf.argument}}
        return compiler.document(spec)(element)
    items = [_IndexedArray(element) if type(element) is list else element]
    if leaf.operator == "$implicit":
        return compiler.condition(leaf.argument)(items)
    if leaf.operator == "$regex_value":
        return compiler.condition(leaf.argument)(items)
    if leaf.operator == "$elemMatch":
        if leaf.kind == "$elemMatch_value":
            return compiler.operators(leaf.argument)(items)
        body = compiler.document(leaf.argument)
        if isinstance(element, Mapping):
            return body(element)
        return False
    siblings = leaf.siblings if leaf.operator == "$regex" else {}
    test = compiler.operator(leaf.operator, leaf.argument, siblings)
    return bool(test is not None and test(items)) and items[0] is not MISSING
