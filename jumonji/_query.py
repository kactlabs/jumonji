"""Paths, projection and sorting. Query matching lives in :mod:`jumonji._match`."""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from jumonji._codes import command_failure
from jumonji._compare import UNDEFINED, compare
from jumonji._format import mongo_repr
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
#
# Sort keys are generated the way mongod generates index keys for a path (J04):
#
# * A path that descends into an array of documents collects a key from every element.
#   An element that is not a document (a scalar or a nested array), or a document that
#   lacks the field, contributes null.
# * An array at the end of the path contributes each of its elements. Nested arrays are
#   compared whole. An empty array contributes "undefined", which sorts below null.
# * A numeric component indexes the array. The element there is used whole, and an empty
#   array there is "undefined". If documents in that array also have a field with that
#   numeric name, mongod raises error 16746 (ambiguous field name).
# * Ascending sorts use the smallest key of each document, descending sorts the largest.
# * Two sort fields that both reach arrays ("parallel arrays") raise error 2.
#
# mongod does not define the order of ties. Jumonji keeps ties in insertion order.

_EXECUTOR = "Executor error during find command: {ns} :: caused by :: {message}"


class _SortKeys:
    __slots__ = ("keys", "array")

    def __init__(self) -> None:
        self.keys: list[Any] = []
        self.array = False


def _sort_error(code: int, ns: str, message: str) -> Exception:
    return command_failure(code, _EXECUTOR.format(ns=ns, message=message))


def _collect(value: Any, parts: Sequence[str], out: _SortKeys, ns: str) -> None:
    if not parts:
        if isinstance(value, list):
            out.array = True
            if not value:
                out.keys.append(UNDEFINED)
            else:
                out.keys.extend(value)
        else:
            out.keys.append(value)
        return
    head, rest = parts[0], parts[1:]
    if isinstance(value, Mapping):
        if head in value:
            _collect(value[head], rest, out, ns)
        else:
            out.keys.append(None)
        return
    if isinstance(value, list):
        if head.isdigit():
            if any(isinstance(element, Mapping) and head in element for element in value):
                rendered = mongo_repr({str(i): v for i, v in enumerate(value)})
                raise _sort_error(
                    16746,
                    ns,
                    "Ambiguous field name found in array (do not use numeric field names in "
                    f"embedded elements in an array), field: '{head}' for array: {rendered}",
                )
            position = int(head)
            if position >= len(value):
                out.keys.append(None)
                return
            element = value[position]
            if not rest:
                out.keys.append(UNDEFINED if element == [] else element)
                return
            _collect(element, rest, out, ns)
            return
        out.array = True
        if not value:
            out.keys.append(None)
            return
        for element in value:
            if isinstance(element, Mapping):
                _collect(element, parts, out, ns)
            else:
                out.keys.append(None)
        return
    out.keys.append(None)


_CMP_KEY = functools.cmp_to_key(compare)


def _document_sort_key(
    doc: Mapping[str, Any], compiled: list[tuple[list[str], int]], ns: str
) -> list[Any]:
    keys: list[Any] = []
    arrays = 0
    for parts, direction in compiled:
        collected = _SortKeys()
        _collect(doc, parts, collected, ns)
        if collected.array:
            arrays += 1
            if arrays > 1:
                raise _sort_error(2, ns, "cannot sort with keys that are parallel arrays")
        values = collected.keys
        keys.append(min(values, key=_CMP_KEY) if direction == 1 else max(values, key=_CMP_KEY))
    return keys


def sort_documents(
    docs: list[dict[str, Any]], spec: SortSpec, ns: str = ""
) -> list[dict[str, Any]]:
    """Sort documents in MongoDB order. ``ns`` names the collection in error messages."""
    if len(spec) == 1 and spec[0][0] == "$natural":
        return list(docs) if spec[0][1] == 1 else list(reversed(docs))
    if any(field == "$natural" for field, _ in spec):
        raise command_failure(2, "$natural must be the only field in a sort specification")
    compiled = [(field.split("."), direction) for field, direction in spec]
    keyed = [(_document_sort_key(doc, compiled, ns), doc) for doc in docs]
    directions = [direction for _, direction in compiled]

    def cmp(a: tuple[list[Any], Any], b: tuple[list[Any], Any]) -> int:
        for key_a, key_b, direction in zip(a[0], b[0], directions):
            result = compare(key_a, key_b)
            if result:
                return result * direction
        return 0

    return [doc for _, doc in sorted(keyed, key=functools.cmp_to_key(cmp))]
