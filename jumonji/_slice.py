"""The ``$slice`` find() projection operator."""

from __future__ import annotations
import math

from collections.abc import Mapping, Sequence
from typing import Any

from jumonji._codes import command_failure

# (skip, limit). skip is None for the single-number form.
Slice = tuple[int | None, int]

def _number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise command_failure(2, "$slice only supports numbers")
    if isinstance(value, float) and not math.isfinite(value):
        raise command_failure(2, "$slice only supports numbers")
    return int(value)

def parse_slice(arg: Any) -> Slice:
    """Parse ``n`` or ``[skip, limit]``."""
    if not isinstance(arg, (list, tuple)):
        return None, _number(arg)
    if len(arg) != 2:
        raise command_failure(2, "$slice array form must be [skip, limit]")
    skip, limit = _number(arg[0]), _number(arg[1])
    if limit <= 0:
        raise command_failure(2, "$slice limit must be positive")
    return skip, limit


def _cut(array: list[Any], spec: Slice) -> list[Any]:
    skip, limit = spec
    if skip is None:
        return array[:limit] if limit >= 0 else array[limit:]
    start = skip if skip >= 0 else max(len(array) + skip, 0)
    return array[start : start + limit]


def apply_slice(doc: Mapping[str, Any], parts: Sequence[str], spec: Slice) -> dict[str, Any]:
    """Return a copy of ``doc`` with the array at ``parts`` sliced. ``doc`` is not changed."""
    out = dict(doc)
    head, rest = parts[0], parts[1:]
    if head not in out:
        return out
    value = out[head]
    if not rest:
        if isinstance(value, list):
            out[head] = _cut(value, spec)
    elif isinstance(value, Mapping):
        out[head] = apply_slice(value, rest, spec)
    elif isinstance(value, list):
        out[head] = [apply_slice(v, rest, spec) if isinstance(v, Mapping) else v for v in value]
    return out