"""Paths, projection and sorting. Query matching lives in :mod:`jumonji._match`."""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from jumonji._codes import command_failure
from jumonji._compare import EMPTY_ARRAY_SORT_KEY, compare
from jumonji.errors import UnsupportedFeature

SortSpec = list[tuple[str, int]]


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
            raise UnsupportedFeature(f"projection operator or expression on field {field!r}", "J17")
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
                raise command_failure(31254, f"Cannot do exclusion on field {field} in inclusion projection")
            raise command_failure(31253, f"Cannot do inclusion on field {field} in exclusion projection")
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
                raise command_failure(31250, f"Path collision at {path}")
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
