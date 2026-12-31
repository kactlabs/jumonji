"""Paths, projection and sorting. Query matching lives in :mod:`jumonji._match`."""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from jumonji._codes import command_failure
from jumonji._compare import UNDEFINED, compare
from jumonji._format import mongo_repr
from jumonji._projection import apply_positional, elem_match_test, positional_test
from jumonji._slice import Slice, apply_slice, parse_slice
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


def compile_projection(
    spec: Mapping[str, Any] | Iterable[str] | None, query: Mapping[str, Any] | None = None
) -> Projector | None:
    """Compile a find() projection. Returns ``None`` when every field is returned."""
    if spec is None:
        return None
    if not isinstance(spec, Mapping):
        if isinstance(spec, (str, bytes)):
            raise TypeError("projection must be an instance of dict, a list, or None")
        spec = {field: 1 for field in spec}
    include_id = True
    id_specified = False
    fields: dict[str, bool] = {}
    slices: dict[str, Slice] = {}
    elem_matches: dict[str, Any] = {}
    positional: list[str] = []
    for field, flag in spec.items():
        if not isinstance(field, str):
            raise TypeError("projection keys must be strings")
        if isinstance(flag, Mapping) and list(flag) == ["$slice"]:
            slices[field] = parse_slice(flag["$slice"])
            continue
        if isinstance(flag, Mapping) and list(flag) == ["$elemMatch"]:
            elem_matches[field] = flag["$elemMatch"]
            continue
        if isinstance(flag, (Mapping, str)):
            raise UnsupportedFeature(f"projection operator or expression on field {field!r}", "J17")
        if field.endswith(".$") and flag:
            positional.append(field[:-2])
        elif field == "_id":
            include_id = bool(flag)
            id_specified = True
        else:
            fields[field] = bool(flag)
    if elem_matches or positional:
        return _match_projector(fields, slices, elem_matches, positional, include_id, query)
    if slices:
        return _slice_projector(fields, slices, include_id, id_specified)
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


def _slice_projector(
    fields: dict[str, bool], slices: dict[str, Slice], include_id: bool, id_specified: bool
) -> Projector:
    _projection_tree([*fields, *slices])  # reject path collisions
    inclusion = any(fields.values()) if fields else id_specified and include_id
    base_spec = {**fields, "_id": include_id}
    if inclusion:
        base_spec.update(dict.fromkeys(slices, True))
    base = compile_projection(base_spec)

    def project(doc: Mapping[str, Any]) -> dict[str, Any]:
        out = base(doc) if base else dict(doc)
        for path, spec in slices.items():
            out = apply_slice(out, path.split("."), spec)
        return out

    return project


def _match_projector(
    fields: dict[str, bool],
    slices: dict[str, Slice],
    elem_matches: dict[str, Any],
    positional: list[str],
    include_id: bool,
    query: Mapping[str, Any] | None,
) -> Projector:
    if len(positional) > 1 or (positional and elem_matches):
        raise command_failure(2, "Only one positional or $elemMatch style projection is allowed with '$'")
    if not all(fields.values()):
        raise command_failure(2, "Cannot mix exclusion with $elemMatch or positional projection")
    if any("." in name for name in elem_matches):
        raise command_failure(2, "Cannot use $elemMatch projection on a nested field")
    _projection_tree([*fields, *slices, *positional, *elem_matches])  # reject path collisions
    base = _inclusion_projector(_projection_tree([*fields, *slices, *positional]), include_id)
    element_tests = {name: elem_match_test(arg) for name, arg in elem_matches.items()}
    position_tests = {path: positional_test(path, query) for path in positional}

    def project(doc: Mapping[str, Any]) -> dict[str, Any]:
        out = base(doc)
        for path, spec in slices.items():
            out = apply_slice(out, path.split("."), spec)
        for path, test in position_tests.items():
            out = apply_positional(out, path.split("."), test)
        for name, test in element_tests.items():
            value = doc.get(name)
            if isinstance(value, list):
                found = [element for element in value if test(element)][:1]
                if found:
                    out[name] = found
        return out

    return project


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
# Sort keys follow mongod's index key generator (BtreeKeyGenerator), which mongod also
# uses to build sort keys (J04). All sort fields are walked together, one level at a time:
#
# * A field path is followed through documents until it ends or reaches an array. A
#   missing field, or a scalar where the path continues, gives null.
# * Only one array is expanded per level. If two fields reach different arrays, mongod
#   raises error 2 ("parallel arrays"). Fields that reach the same array are expanded
#   together, element by element, so compound keys are built per element.
# * A numeric path component that follows an array (``a.0``) reads that element once,
#   before the array is expanded. If an element of the array also has a field with that
#   numeric name, mongod raises error 16746 (ambiguous field name). If the element read
#   by position is itself an array, it becomes the key whole.
# * An array at the end of a path contributes each element. An empty array contributes
#   "undefined", which sorts below null.
#
# Every document yields a set of compound keys. Its sort key is the smallest one under the
# sort pattern's directions. mongod does not define the order of ties; Jumonji keeps
# insertion order.

_EXECUTOR = "Executor error during find command: {ns} :: caused by :: {message}"


def _sort_error(code: int, ns: str, message: str) -> Exception:
    return command_failure(code, _EXECUTOR.format(ns=ns, message=message))


def _as_object(array: list[Any]) -> dict[str, Any]:
    return {str(i): v for i, v in enumerate(array)}


def _extract(obj: Mapping[str, Any], path: str) -> tuple[bool, Any, str]:
    """dps::extractElementAtPathOrArrayAlongPath: stop at arrays, return the rest of the path."""
    head, sep, rest = path.partition(".")
    if head not in obj:
        return False, None, ""
    sub = obj[head]
    if isinstance(sub, list) or not sep:
        return True, sub, rest
    if isinstance(sub, Mapping):
        return _extract(sub, rest)
    return False, None, ""


class _Positional:
    __slots__ = ("indexed", "array", "remaining", "found", "value")

    def __init__(self, indexed: Any, array: list[Any], remaining: str, found: bool, value: Any) -> None:
        self.indexed = indexed
        self.array = array
        self.remaining = remaining
        self.found = found
        self.value = value


_DONE = ""


def _generate_keys(
    obj: Mapping[str, Any],
    names: list[str | None],
    fixed: list[Any],
    positional: list[_Positional | None],
    out: list[tuple[Any, ...]],
    ns: str,
) -> None:
    names = list(names)
    fixed = list(fixed)
    array: list[Any] | None = None
    array_fields: list[int] = []
    may_expand = True
    for i, name in enumerate(names):
        if name == _DONE:
            continue
        assert name is not None
        first = name.split(".", 1)[0]
        info = positional[i]
        has_field = first in obj
        if info is not None and has_field:
            raise _sort_error(
                16746,
                ns,
                "Ambiguous field name found in array (do not use numeric field names in "
                f"embedded elements in an array), field: '{first}' for array: "
                f"{mongo_repr(_as_object(info.array))}",
            )
        nested_array = False
        if has_field:
            found, value, remaining = _extract(obj, name)
        elif info is not None:
            found, value, remaining = info.found, info.value, info.remaining
            nested_array = isinstance(info.indexed, list)
        else:
            found, value, remaining = False, None, ""
        if not found:
            fixed[i] = None
            names[i] = _DONE
        elif isinstance(value, list):
            array_fields.append(i)
            names[i] = remaining
            if array is None:
                array = value
            elif value is not array:
                raise _sort_error(2, ns, "cannot sort with keys that are parallel arrays")
            if nested_array:
                may_expand = False
        else:
            fixed[i] = value
            names[i] = _DONE

    if array is None:
        out.append(tuple(fixed))
        return
    no_positional: list[_Positional | None] = [None] * len(names)
    if not array:
        for i in array_fields:
            if names[i] == _DONE:
                fixed[i] = UNDEFINED
        _generate_keys({}, names, fixed, no_positional, out, ns)
        return
    array_obj = _as_object(array)
    sub_positional: list[_Positional | None] = [None] * len(names)
    for i, name in enumerate(names):
        if name == _DONE:
            continue
        assert name is not None
        part = name.split(".", 1)[0]
        if part in array_obj:
            found, value, remaining = _extract(array_obj, name)
            sub_positional[i] = _Positional(array_obj[part], array, remaining, found, value)
    for element in array:
        element_fixed = list(fixed)
        for i in array_fields:
            if names[i] == _DONE:
                element_fixed[i] = element if may_expand else array
        child = element if isinstance(element, Mapping) else {}
        _generate_keys(child, names, element_fixed, sub_positional, out, ns)


def _document_sort_key(doc: Mapping[str, Any], spec: SortSpec, ns: str) -> tuple[Any, ...]:
    keys: list[tuple[Any, ...]] = []
    count = len(spec)
    _generate_keys(doc, [field for field, _ in spec], [None] * count, [None] * count, keys, ns)
    directions = [direction for _, direction in spec]

    def cmp(a: tuple[Any, ...], b: tuple[Any, ...]) -> int:
        for x, y, direction in zip(a, b, directions):
            result = compare(x, y)
            if result:
                return result * direction
        return 0

    return min(keys, key=functools.cmp_to_key(cmp))


def sort_documents(
    docs: list[dict[str, Any]], spec: SortSpec, ns: str = ""
) -> list[dict[str, Any]]:
    """Sort documents in MongoDB order. ``ns`` names the collection in error messages."""
    if len(spec) == 1 and spec[0][0] == "$natural":
        return list(docs) if spec[0][1] == 1 else list(reversed(docs))
    if any(field == "$natural" for field, _ in spec):
        raise command_failure(2, "$natural must be the only field in a sort specification")
    keyed = [(_document_sort_key(doc, spec, ns), doc) for doc in docs]
    directions = [direction for _, direction in spec]

    def cmp(a: tuple[tuple[Any, ...], Any], b: tuple[tuple[Any, ...], Any]) -> int:
        for key_a, key_b, direction in zip(a[0], b[0], directions):
            result = compare(key_a, key_b)
            if result:
                return result * direction
        return 0

    return [doc for _, doc in sorted(keyed, key=functools.cmp_to_key(cmp))]