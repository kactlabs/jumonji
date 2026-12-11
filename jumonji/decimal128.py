"""IEEE 754-2008 128-bit decimal, mirroring ``bson.decimal128.Decimal128``.

Values are kept in the BID (binary integer decimal) encoding that BSON uses, so
``Decimal128.bid`` matches ``bson.decimal128.Decimal128.bid`` byte for byte.
"""

from __future__ import annotations

import decimal
import struct
from typing import Any

_PACK_64 = struct.Struct("<Q").pack
_UNPACK_64 = struct.Struct("<Q").unpack

_EXPONENT_MASK = 3 << 61
_EXPONENT_BIAS = 6176
_EXPONENT_MAX = 6144
_EXPONENT_MIN = -6143
_MAX_DIGITS = 34

_INF = 0x7800000000000000
_NAN = 0x7C00000000000000
_SNAN = 0x7E00000000000000
_SIGN = 0x8000000000000000

_NINF = (_INF + _SIGN, 0)
_PINF = (_INF, 0)
_NNAN = (_NAN + _SIGN, 0)
_PNAN = (_NAN, 0)
_NSNAN = (_SNAN + _SIGN, 0)
_PSNAN = (_SNAN, 0)

_CTX_OPTIONS = {
    "prec": _MAX_DIGITS,
    "rounding": decimal.ROUND_HALF_EVEN,
    "Emin": _EXPONENT_MIN,
    "Emax": _EXPONENT_MAX,
    "capitals": 1,
    "flags": [],
    "traps": [decimal.InvalidOperation, decimal.Overflow, decimal.Inexact],
    "clamp": 1,
}

_DEC128_CTX = decimal.Context(**_CTX_OPTIONS.copy())  # type: ignore[arg-type]


def create_decimal128_context() -> decimal.Context:
    """A decimal context for arithmetic whose results always fit in Decimal128."""
    opts = _CTX_OPTIONS.copy()
    opts["traps"] = []
    return decimal.Context(**opts)  # type: ignore[arg-type]


def _decimal_to_128(value: Any) -> tuple[int, int]:
    """Encode a ``decimal.Decimal`` (or anything it accepts) as (high, low) BID words."""
    with decimal.localcontext(_DEC128_CTX) as ctx:
        value = ctx.create_decimal(value)

    if value.is_infinite():
        return _NINF if value.is_signed() else _PINF

    sign, digits, exponent = value.as_tuple()

    if value.is_nan():
        if digits:
            raise ValueError("NaN with debug payload is not supported")
        if value.is_snan():
            return _NSNAN if value.is_signed() else _PSNAN
        return _NNAN if value.is_signed() else _PNAN

    significand = int("".join(str(digit) for digit in digits))
    assert isinstance(exponent, int)
    high = significand >> 64
    low = significand & 0xFFFFFFFFFFFFFFFF
    biased_exponent = exponent + _EXPONENT_BIAS

    if high >> 49 == 1:
        high = high & 0x7FFFFFFFFFFF
        high |= _EXPONENT_MASK
        high |= (biased_exponent & 0x3FFF) << 47
    else:
        high |= biased_exponent << 49

    if sign:
        high |= _SIGN

    return high, low


class Decimal128:
    """BSON Decimal128. Build it from a str, a ``decimal.Decimal`` or (high, low) words."""

    __slots__ = ("__high", "__low")

    _type_marker = 19

    def __init__(self, value: str | decimal.Decimal | tuple[int, int] | list[int]) -> None:
        if isinstance(value, (str, decimal.Decimal)):
            self.__high, self.__low = _decimal_to_128(value)
        elif isinstance(value, (list, tuple)):
            if len(value) != 2:
                raise ValueError(
                    "Invalid size for creation of Decimal128 from list or tuple. Must have "
                    "exactly 2 elements."
                )
            self.__high, self.__low = value
        else:
            raise TypeError(f"Cannot convert {value!r} to Decimal128")

    def to_decimal(self) -> decimal.Decimal:
        """The value as a ``decimal.Decimal``."""
        high = self.__high
        low = self.__low
        sign = 1 if (high & _SIGN) else 0

        if (high & _SNAN) == _SNAN:
            return decimal.Decimal((sign, (), "N"))  # type: ignore[arg-type]
        if (high & _NAN) == _NAN:
            return decimal.Decimal((sign, (), "n"))  # type: ignore[arg-type]
        if (high & _INF) == _INF:
            return decimal.Decimal((sign, (), "F"))  # type: ignore[arg-type]

        if (high & _EXPONENT_MASK) == _EXPONENT_MASK:
            exponent = ((high & 0x1FFFE00000000000) >> 47) - _EXPONENT_BIAS
            return decimal.Decimal((sign, (0,), exponent))
        exponent = ((high & 0x7FFF800000000000) >> 49) - _EXPONENT_BIAS

        significand = ((high & 0x1FFFFFFFFFFFF) << 64) | low
        digits = tuple(int(digit) for digit in str(significand))
        with decimal.localcontext(_DEC128_CTX) as ctx:
            return ctx.create_decimal((sign, digits, exponent))

    @classmethod
    def from_bid(cls, value: bytes) -> Decimal128:
        """Create a Decimal128 from its 16-byte BID representation."""
        if not isinstance(value, bytes):
            raise TypeError(f"value must be an instance of bytes, not {type(value)}")
        if len(value) != 16:
            raise ValueError("value must be exactly 16 bytes")
        return cls((_UNPACK_64(value[8:])[0], _UNPACK_64(value[:8])[0]))

    @property
    def bid(self) -> bytes:
        """The 16-byte BID representation (little endian)."""
        return _PACK_64(self.__low) + _PACK_64(self.__high)

    def __str__(self) -> str:
        dec = self.to_decimal()
        if dec.is_nan():
            return "NaN"
        return str(dec)

    def __repr__(self) -> str:
        return f"Decimal128('{self!s}')"

    def __setstate__(self, value: tuple[int, int]) -> None:
        self.__high, self.__low = value

    def __getstate__(self) -> tuple[int, int]:
        return self.__high, self.__low

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, Decimal128):
            return self.bid == other.bid
        return NotImplemented

    def __ne__(self, other: Any) -> bool:
        return not self == other

    def __hash__(self) -> int:
        return hash(self.bid)
