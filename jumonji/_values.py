"""Conversion of Python values to and from Jumonji's stored representation.

Stored values follow what a BSON round trip through PyMongo produces: tuples become
lists, aware datetimes become naive UTC with millisecond precision, and any type that
BSON cannot represent is rejected. The full BSON codec arrives with spec item J08.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Mapping, MutableMapping
from typing import Any

from jumonji.decimal128 import Decimal128
from jumonji.errors import InvalidDocument
from jumonji.int64 import Int64
from jumonji.max_key import MaxKey
from jumonji.min_key import MinKey
from jumonji.objectid import ObjectId
from jumonji.timestamp import Timestamp

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_UTC = datetime.timezone.utc

Document = dict[str, Any]


def encode_datetime(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is not None and value.utcoffset() is not None:
        value = value.astimezone(_UTC).replace(tzinfo=None)
    else:
        value = value.replace(tzinfo=None)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


_IMMUTABLE_TYPES = (bool, str, float, ObjectId, re.Pattern, Decimal128, MinKey, MaxKey, Timestamp)


def encode_value(value: Any) -> Any:
    """Return a private, validated copy of ``value`` in stored form."""
    if value is None or isinstance(value, _IMMUTABLE_TYPES):
        return value
    if isinstance(value, int):
        if not _INT64_MIN <= value <= _INT64_MAX:
            raise OverflowError("MongoDB can only handle up to 8-byte ints")
        # Int64 keeps its type so small 64-bit values stay BSON int64.
        return value if isinstance(value, Int64) else int(value)
    if isinstance(value, datetime.datetime):
        return encode_datetime(value)
    if isinstance(value, bytes):
        return bytes(value)
    if isinstance(value, Mapping):
        return encode_document(value)
    if isinstance(value, (list, tuple)):
        return [encode_value(item) for item in value]
    raise InvalidDocument(f"cannot encode object: {value!r}, of type: {type(value)}")


def encode_document(document: Mapping[str, Any]) -> Document:
    out: Document = {}
    for key, value in document.items():
        if not isinstance(key, str):
            raise InvalidDocument(f"documents must have only string keys, key was {key!r}")
        out[key] = encode_value(value)
    return out


def decode_value(
    value: Any, document_class: type[MutableMapping[str, Any]], tz_aware: bool
) -> Any:
    """Return a caller-owned copy of a stored value."""
    if isinstance(value, dict):
        return decode_document(value, document_class, tz_aware)
    if isinstance(value, list):
        return [decode_value(item, document_class, tz_aware) for item in value]
    if tz_aware and isinstance(value, datetime.datetime):
        return value.replace(tzinfo=_UTC)
    return value


def decode_document(
    document: Mapping[str, Any], document_class: type[MutableMapping[str, Any]], tz_aware: bool
) -> MutableMapping[str, Any]:
    items = [(k, decode_value(v, document_class, tz_aware)) for k, v in document.items()]
    if document_class is dict:
        return dict(items)
    out = document_class()
    for key, value in items:
        out[key] = value
    return out


def copy_value(value: Any) -> Any:
    """Deep-copy the mutable containers of a stored value."""
    if isinstance(value, dict):
        return {k: copy_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [copy_value(v) for v in value]
    if isinstance(value, bytes):
        return bytes(value)
    return value

    return value
