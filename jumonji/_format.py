"""Render stored values the way mongod prints them inside error messages."""

from __future__ import annotations

import datetime
import math
import re
from collections.abc import Mapping
from typing import Any

from jumonji.objectid import ObjectId

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_EPOCH = datetime.datetime(1970, 1, 1)


def is_int32(value: int) -> bool:
    return _INT32_MIN <= value <= _INT32_MAX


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
    if isinstance(value, re.Pattern):
        return "regex"
    raise TypeError(f"value of type {type(value).__name__} is not a stored BSON value")


def _format_double(value: float) -> str:
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    if value.is_integer() and abs(value) < 1e15:
        return f"{value:.1f}"
    return repr(value)


def _regex_flags(pattern: re.Pattern[str]) -> str:
    flags = ""
    for char, flag in (("i", re.IGNORECASE), ("m", re.MULTILINE), ("s", re.DOTALL), ("x", re.VERBOSE)):
        if pattern.flags & flag:
            flags += char
    return flags


def mongo_repr(value: Any) -> str:
    """Format a value like mongod's ``BSONElement::toString`` (shell-style)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _format_double(value)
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
    if isinstance(value, re.Pattern):
        return f"/{value.pattern}/{_regex_flags(value)}"
    return repr(value)


def element_repr(name: str, value: Any) -> str:
    """Format one field the way mongod quotes an element: ``{name: value}``."""
    return f"{{{name}: {mongo_repr(value)}}}"


def typed_number_repr(value: Any) -> str:
    """Format a number with its BSON type tag, e.g. ``(NumberLong)9223372036854775807``."""
    if isinstance(value, int) and not isinstance(value, bool):
        tag = "NumberInt" if is_int32(value) else "NumberLong"
        return f"({tag}){value}"
    if isinstance(value, float):
        return f"(NumberDouble){_format_double(value)}"
    return mongo_repr(value)
