"""BSON type names, regex flags, and values rendered the way mongod prints them."""

from __future__ import annotations

import datetime
import math
import re
from collections.abc import Mapping
from typing import Any

from jumonji.decimal128 import Decimal128
from jumonji.int64 import Int64
from jumonji.max_key import MaxKey
from jumonji.min_key import MinKey
from jumonji.objectid import ObjectId
from jumonji.timestamp import Timestamp

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_EPOCH = datetime.datetime(1970, 1, 1)
_REGEX_FLAG_LETTERS = (
    ("i", re.IGNORECASE),
    ("m", re.MULTILINE),
    ("s", re.DOTALL),
    ("u", re.UNICODE),
    ("x", re.VERBOSE),
)


def is_int32(value: int) -> bool:
    return _INT32_MIN <= value <= _INT32_MAX and not isinstance(value, Int64)


def bson_regex_flags(pattern: re.Pattern[str]) -> str:
    """The BSON flag string PyMongo stores for a Python pattern (str patterns get ``u``)."""
    return "".join(char for char, flag in _REGEX_FLAG_LETTERS if pattern.flags & flag)


def bson_type_name(value: Any) -> str:
    """The ``$type`` alias mongod reports for a stored value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int" if is_int32(value) else "long"
    if isinstance(value, float):
        return "double"
    if isinstance(value, Decimal128):
        return "decimal"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, bytes):
        return "binData"
    if isinstance(value, ObjectId):
        return "objectId"
    if isinstance(value, datetime.datetime):
        return "date"
    if isinstance(value, Timestamp):
        return "timestamp"
    if isinstance(value, re.Pattern):
        return "regex"
    if isinstance(value, MinKey):
        return "minKey"
    if isinstance(value, MaxKey):
        return "maxKey"
    raise TypeError(f"value of type {type(value).__name__} is not a stored BSON value")


def _format_double(value: float) -> str:
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    if value.is_integer() and abs(value) < 1e15:
        return f"{value:.1f}"
    return repr(value)


def mongo_repr(value: Any) -> str:
    """Format a value like mongod's ``BSONElement::toString`` (shell-style)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(int(value))
    if isinstance(value, float):
        return _format_double(value)
    if isinstance(value, Decimal128):
        return f'NumberDecimal("{value}")'
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        inner = ", ".join(f"{k}: {mongo_repr(v)}" for k, v in value.items())
        return f"{{ {inner} }}"
    if isinstance(value, list):
        if not value:
            return "[]"
        return f"[ {', '.join(mongo_repr(v) for v in value)} ]"
    if isinstance(value, bytes):
        return f"BinData(0, {value.hex().upper()})"
    if isinstance(value, ObjectId):
        return f"ObjectId('{value}')"
    if isinstance(value, datetime.datetime):
        millis = int((value - _EPOCH).total_seconds() * 1000)
        return f"new Date({millis})"
    if isinstance(value, Timestamp):
        return f"Timestamp({value.time}, {value.inc})"
    if isinstance(value, re.Pattern):
        return f"/{value.pattern}/{bson_regex_flags(value).replace('u', '')}"
    if isinstance(value, MinKey):
        return "MinKey"
    if isinstance(value, MaxKey):
        return "MaxKey"
    return repr(value)


def element_repr(name: str, value: Any) -> str:
    """Format one field the way mongod quotes an element: ``{name: value}``."""
    return f"{{{name}: {mongo_repr(value)}}}"


def typed_number_repr(value: Any) -> str:
    """Format a number with its BSON type tag, e.g. ``(NumberLong)9223372036854775807``."""
    if isinstance(value, int) and not isinstance(value, bool):
        tag = "NumberInt" if is_int32(value) else "NumberLong"
        return f"({tag}){int(value)}"
    if isinstance(value, float):
        return f"(NumberDouble){_format_double(value)}"
    if isinstance(value, Decimal128):
        return f"(NumberDecimal){value}"
    return mongo_repr(value)
