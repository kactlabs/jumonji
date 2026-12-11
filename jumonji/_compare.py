"""BSON comparison order (J04).

The canonical order is MinKey < undefined < null < numbers < strings < objects < arrays
< binary < ObjectId < booleans < dates < timestamps < regexes < MaxKey. Missing fields
compare as null. The empty-array sort key is "undefined", so ``[]`` sorts below null.

Numbers compare by exact value across int32, int64, double and Decimal128: ``1``,
``Int64(1)``, ``1.0`` and ``Decimal128("1.0")`` are equal, and ``Decimal128("0.1")`` is
less than the double ``0.1``. NaN equals NaN and sorts below every other number.
Objects compare field by field: value type first, then field name, then value. Binary
values compare by length, then bytes. Regexes compare by pattern, then by BSON flags.
"""

from __future__ import annotations

import datetime
import decimal
import math
import re
from collections.abc import Hashable, Mapping
from typing import Any

from jumonji._format import bson_regex_flags
from jumonji._numbers import is_nan, kind, numeric_value
from jumonji.decimal128 import Decimal128
from jumonji.max_key import MaxKey
from jumonji.min_key import MinKey
from jumonji.objectid import ObjectId
from jumonji.timestamp import Timestamp


class _Undefined:
    """BSON "undefined": the sort key of an empty array, ordered just above MinKey."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "undefined"


UNDEFINED = _Undefined()
# Kept for callers that name the empty-array sort key explicitly.
EMPTY_ARRAY_SORT_KEY = UNDEFINED

RANK_MINKEY = 0
RANK_UNDEFINED = 1
RANK_EMPTY_ARRAY = RANK_UNDEFINED
RANK_NULL = 2
RANK_NUMBER = 3
RANK_STRING = 4
RANK_OBJECT = 5
RANK_ARRAY = 6
RANK_BINARY = 7
RANK_OBJECTID = 8
RANK_BOOL = 9
RANK_DATE = 10
RANK_TIMESTAMP = 11
RANK_REGEX = 12
RANK_MAXKEY = 100


def type_rank(value: Any) -> int:
    if value is None:
        return RANK_NULL
    if isinstance(value, bool):
        return RANK_BOOL
    if isinstance(value, (int, float, Decimal128)):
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
    if isinstance(value, Timestamp):
        return RANK_TIMESTAMP
    if isinstance(value, re.Pattern):
        return RANK_REGEX
    if isinstance(value, MinKey):
        return RANK_MINKEY
    if isinstance(value, MaxKey):
        return RANK_MAXKEY
    if isinstance(value, _Undefined):
        return RANK_UNDEFINED
    raise TypeError(f"value of type {type(value).__name__} has no BSON ordering")


def _sign(a: Any, b: Any) -> int:
    return int(a > b) - int(a < b)


def _compare_numbers(a: Any, b: Any) -> int:
    a_nan, b_nan = is_nan(a), is_nan(b)
    if a_nan or b_nan:
        return _sign(not a_nan, not b_nan)
    x, y = numeric_value(a), numeric_value(b)
    if isinstance(x, decimal.Decimal) or isinstance(y, decimal.Decimal):
        # decimal.Decimal compares exactly with int and float, including infinities.
        return _sign(x, y)
    return _sign(x, y)


def compare(a: Any, b: Any) -> int:
    """Return -1, 0 or 1 using MongoDB's BSON comparison order."""
    rank_a, rank_b = type_rank(a), type_rank(b)
    if rank_a != rank_b:
        return _sign(rank_a, rank_b)
    if rank_a in (RANK_NULL, RANK_UNDEFINED, RANK_MINKEY, RANK_MAXKEY):
        return 0
    if rank_a == RANK_NUMBER:
        return _compare_numbers(a, b)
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
    if rank_a == RANK_TIMESTAMP:
        return _sign((a.time, a.inc), (b.time, b.inc))
    if rank_a == RANK_REGEX:
        return _sign(a.pattern, b.pattern) or _sign(bson_regex_flags(a), bson_regex_flags(b))
    return _sign(a, b)


def values_equal(a: Any, b: Any) -> bool:
    return compare(a, b) == 0


def identical(a: Any, b: Any) -> bool:
    """Binary equality: same BSON types, field order and values (mongod's no-op test)."""
    rank_a, rank_b = type_rank(a), type_rank(b)
    if rank_a != rank_b:
        return False
    if rank_a == RANK_NUMBER:
        if kind(a) != kind(b):
            return False
        if isinstance(a, Decimal128):
            return bool(a.bid == b.bid)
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
        if is_nan(value):
            return (rank, "nan")
        # Python hashes equal int, float and Decimal values identically.
        return (rank, numeric_value(value))
    if rank == RANK_OBJECT:
        return (rank, tuple((k, hashable(v)) for k, v in value.items()))
    if rank == RANK_ARRAY:
        return (rank, tuple(hashable(v) for v in value))
    if rank == RANK_OBJECTID:
        return (rank, value.binary)
    if rank == RANK_TIMESTAMP:
        return (rank, value.time, value.inc)
    if rank == RANK_REGEX:
        return (rank, value.pattern, bson_regex_flags(value))
    if rank in (RANK_NULL, RANK_UNDEFINED, RANK_MINKEY, RANK_MAXKEY):
        return (rank,)
    return (rank, value)
