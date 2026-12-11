"""BSON comparison order for stored values.

Implements MongoDB's cross-type ordering (null < numbers < strings < objects < arrays <
binary < ObjectId < booleans < dates < regex). Byte-for-byte parity, Decimal128 and the
remaining BSON types are completed in spec item J04.
"""

from __future__ import annotations

import datetime
import math
import re
from collections.abc import Hashable, Mapping
from typing import Any

from jumonji.objectid import ObjectId


class _EmptyArraySortKey:
    """Sort key for an empty array, which MongoDB orders before null and missing."""

    __slots__ = ()


EMPTY_ARRAY_SORT_KEY = _EmptyArraySortKey()

RANK_EMPTY_ARRAY = 1
RANK_NULL = 2
RANK_NUMBER = 3
RANK_STRING = 4
RANK_OBJECT = 5
RANK_ARRAY = 6
RANK_BINARY = 7
RANK_OBJECTID = 8
RANK_BOOL = 9
RANK_DATE = 10
RANK_REGEX = 12


def type_rank(value: Any) -> int:
    if value is None:
        return RANK_NULL
    if isinstance(value, bool):
        return RANK_BOOL
    if isinstance(value, (int, float)):
        return RANK_NUMBER
    if isinstance(value, str):
        return RANK_STRING
    if isinstance(value, Mapping):
        return RANK_OBJECT
    if isinstance(value, list):
        return RANK_ARRAY
    if isinstance(value, bytes):
        return RANK_BINARY
    if isinstance(value, ObjectId):
        return RANK_OBJECTID
    if isinstance(value, datetime.datetime):
        return RANK_DATE
    if isinstance(value, re.Pattern):
        return RANK_REGEX
    if isinstance(value, _EmptyArraySortKey):
        return RANK_EMPTY_ARRAY
    raise TypeError(f"value of type {type(value).__name__} has no BSON ordering")


def _sign(a: Any, b: Any) -> int:
    return int(a > b) - int(a < b)


def compare(a: Any, b: Any) -> int:
    """Return -1, 0 or 1 using MongoDB's BSON comparison order."""
    rank_a, rank_b = type_rank(a), type_rank(b)
    if rank_a != rank_b:
        return _sign(rank_a, rank_b)
    if rank_a in (RANK_NULL, RANK_EMPTY_ARRAY):
        return 0
    if rank_a == RANK_NUMBER:
        a_nan = isinstance(a, float) and math.isnan(a)
        b_nan = isinstance(b, float) and math.isnan(b)
        if a_nan or b_nan:
            return _sign(not a_nan, not b_nan)
        return _sign(a, b)
    if rank_a == RANK_OBJECT:
        items_b = list(b.items())
        for index, (key_a, value_a) in enumerate(a.items()):
            if index >= len(items_b):
                return 1
            key_b, value_b = items_b[index]
            result = _sign(type_rank(value_a), type_rank(value_b))
            if result:
                return result
            result = _sign(key_a, key_b)
            if result:
                return result
            result = compare(value_a, value_b)
            if result:
                return result
        return _sign(len(a), len(items_b))
    if rank_a == RANK_ARRAY:
        for value_a, value_b in zip(a, b):
            result = compare(value_a, value_b)
            if result:
                return result
        return _sign(len(a), len(b))
    if rank_a == RANK_BINARY:
        return _sign(len(a), len(b)) or _sign(a, b)
    if rank_a == RANK_OBJECTID:
        return _sign(a.binary, b.binary)
    if rank_a == RANK_REGEX:
        return _sign(a.pattern, b.pattern) or _sign(a.flags, b.flags)
    return _sign(a, b)


def values_equal(a: Any, b: Any) -> bool:
    return compare(a, b) == 0


def _number_kind(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int" if -(2**31) <= value <= 2**31 - 1 else "long"
    return "double"


def identical(a: Any, b: Any) -> bool:
    """Binary equality: same BSON types, field order and values (mongod's no-op test)."""
    rank_a, rank_b = type_rank(a), type_rank(b)
    if rank_a != rank_b:
        return False
    if rank_a == RANK_NUMBER:
        if _number_kind(a) != _number_kind(b):
            return False
        if isinstance(a, float):
            return math.copysign(1.0, a) == math.copysign(1.0, b) and (
                a == b or (math.isnan(a) and math.isnan(b))
            )
        return bool(a == b)
    if rank_a == RANK_OBJECT:
        if list(a) != list(b):
            return False
        return all(identical(a[k], b[k]) for k in a)
    if rank_a == RANK_ARRAY:
        return len(a) == len(b) and all(identical(x, y) for x, y in zip(a, b))
    return compare(a, b) == 0


def hashable(value: Any) -> Hashable:
    """A hashable key that is equal for values MongoDB treats as equal."""
    rank = type_rank(value)
    if rank == RANK_NUMBER:
        if isinstance(value, float) and math.isnan(value):
            return (rank, "nan")
        return (rank, value)
    if rank == RANK_OBJECT:
        return (rank, tuple((k, hashable(v)) for k, v in value.items()))
    if rank == RANK_ARRAY:
        return (rank, tuple(hashable(v) for v in value))
    if rank == RANK_OBJECTID:
        return (rank, value.binary)
    if rank == RANK_REGEX:
        return (rank, value.pattern, value.flags)
    if rank in (RANK_NULL, RANK_EMPTY_ARRAY):
        return (rank,)
    return (rank, value)
