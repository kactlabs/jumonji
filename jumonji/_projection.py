"""The ``$elemMatch`` and positional ``$`` find() projection operators."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from jumonji._codes import command_failure

ElementTest = Callable[[Any], bool]


def _element_test(query: Mapping[str, Any]) -> ElementTest:
    """Test one array element, held under the name ``v``, with the query matcher."""
    from jumonji._match import compile_filter

    predicate = compile_filter(query)
    return lambda element: predicate({"v": [element]})


def elem_match_test(argument: Any) -> ElementTest:
    return _element_test({"v": {"$elemMatch": argument}})


def _conditions(query: Mapping[str, Any], path: str) -> Iterator[dict[str, Any]]:
    for key, condition in query.items():
        if key == "$and":
            for entry in condition:
                yield from _conditions(entry, path)
        elif key == path or key.startswith(path + "."):
            yield {"v" + key[len(path) :]: condition}


def positional_test(path: str, query: Mapping[str, Any] | None) -> ElementTest:
    conditions = list(_conditions(query or {}, path))
    if not conditions:
        raise command_failure(2, f"positional projection requires '{path}' in the query")
    return _element_test({"$and": conditions})


def apply_positional(doc: Mapping[str, Any], parts: Sequence[str], test: ElementTest) -> dict[str, Any]:
    """Return a copy of ``doc`` keeping only the first matching element of the array."""
    out = dict(doc)
    head, rest = parts[0], parts[1:]
    value = out.get(head)
    if rest:
        if isinstance(value, Mapping):
            out[head] = apply_positional(value, rest, test)
    elif isinstance(value, list):
        out[head] = [element for element in value if test(element)][:1]
    return out