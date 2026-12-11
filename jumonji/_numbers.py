"""BSON numeric types (int32, int64, double, Decimal128) and mongod's promotion rules.

A plain Python ``int`` is int32 when it fits and int64 otherwise, as PyMongo encodes it.
``Int64`` is always int64. Arithmetic promotes to the widest operand kind in the order
int < long < double < decimal. int32 overflow becomes int64, a double is converted to
Decimal128 with 15 significant digits, and Decimal128 arithmetic uses the IEEE 754-2008
decimal128 context.
"""

from __future__ import annotations

import decimal
import math
from typing import Any

from jumonji.decimal128 import Decimal128, create_decimal128_context
from jumonji.int64 import Int64

INT32_MIN, INT32_MAX = -(2**31), 2**31 - 1
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1

_KIND_ORDER = {"int": 0, "long": 1, "double": 2, "decimal": 3}
_CONTEXT = create_decimal128_context()


class NumericOverflow(Exception):
    """An int64 result does not fit (callers decide between an error and a double)."""


def is_number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)) or isinstance(
        value, Decimal128
    )


def kind(value: Any) -> str:
    if isinstance(value, Decimal128):
        return "decimal"
    if isinstance(value, float):
        return "double"
    if isinstance(value, Int64):
        return "long"
    return "int" if INT32_MIN <= value <= INT32_MAX else "long"


def numeric_value(value: Any) -> int | float | decimal.Decimal:
    """A Python number that compares exactly with the other numeric kinds."""
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, int):
        return int(value)
    return float(value)


def is_nan(value: Any) -> bool:
    if isinstance(value, float):
        return math.isnan(value)
    if isinstance(value, Decimal128):
        return value.to_decimal().is_nan()
    return False


def is_finite(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, Decimal128):
        return value.to_decimal().is_finite()
    return True


def is_zero(value: Any) -> bool:
    number = numeric_value(value)
    if isinstance(number, decimal.Decimal):
        return number.is_zero()
    return number == 0


def to_decimal(value: Any) -> decimal.Decimal:
    """Convert to ``decimal.Decimal`` the way mongod converts to Decimal128."""
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, float):
        if math.isnan(value):
            return decimal.Decimal("NaN")
        if math.isinf(value):
            return decimal.Decimal("Infinity" if value > 0 else "-Infinity")
        # mongod rounds doubles to 15 significant digits when converting to decimal.
        return decimal.Decimal(f"{value:.14e}")
    return decimal.Decimal(int(value))


def widest(*values: Any) -> str:
    return max((kind(v) for v in values), key=_KIND_ORDER.__getitem__)


def make(result: Any, result_kind: str) -> Any:
    """Box a Python result as the given BSON numeric kind."""
    if result_kind == "decimal":
        return Decimal128(_CONTEXT.create_decimal(result))
    if result_kind == "double":
        return float(result)
    value = int(result)
    if result_kind == "int" and INT32_MIN <= value <= INT32_MAX:
        return value
    if INT64_MIN <= value <= INT64_MAX:
        return Int64(value)
    raise NumericOverflow(value)


def _binary(op: str, a: Any, b: Any) -> Any:
    result_kind = widest(a, b)
    if result_kind == "decimal":
        dx, dy = to_decimal(a), to_decimal(b)
        if op == "+":
            return make(_CONTEXT.add(dx, dy), "decimal")
        if op == "-":
            return make(_CONTEXT.subtract(dx, dy), "decimal")
        return make(_CONTEXT.multiply(dx, dy), "decimal")
    if result_kind == "double":
        fx, fy = float(numeric_value(a)), float(numeric_value(b))
        return fx + fy if op == "+" else fx - fy if op == "-" else fx * fy
    ix, iy = int(a), int(b)
    result = ix + iy if op == "+" else ix - iy if op == "-" else ix * iy
    return make(result, result_kind)


def add(a: Any, b: Any) -> Any:
    return _binary("+", a, b)


def subtract(a: Any, b: Any) -> Any:
    return _binary("-", a, b)


def multiply(a: Any, b: Any) -> Any:
    return _binary("*", a, b)


def divide(a: Any, b: Any) -> Any:
    """``$divide``: decimal if either side is decimal, otherwise double."""
    if "decimal" in (kind(a), kind(b)):
        return make(_CONTEXT.divide(to_decimal(a), to_decimal(b)), "decimal")
    return float(numeric_value(a)) / float(numeric_value(b))


def modulo(a: Any, b: Any) -> Any:
    """``$mod`` in expressions: the result takes the sign of the dividend."""
    result_kind = widest(a, b)
    if result_kind == "decimal":
        return make(_CONTEXT.remainder(to_decimal(a), to_decimal(b)), "decimal")
    if result_kind == "double":
        x, y = float(numeric_value(a)), float(numeric_value(b))
        if math.isinf(x) or math.isnan(x) or math.isnan(y):
            return math.nan
        return math.fmod(x, y)
    x, y = int(a), int(b)
    remainder = abs(x) % abs(y)
    return make(-remainder if x < 0 else remainder, result_kind)


def absolute(value: Any) -> Any:
    if isinstance(value, Decimal128):
        return make(abs(value.to_decimal()), "decimal")
    if isinstance(value, float):
        return abs(value)
    return make(abs(int(value)), kind(value))


def rounded(value: Any, mode: str) -> Any:
    """``$floor``, ``$ceil`` and ``$trunc`` (mode ``floor``, ``ceil`` or ``trunc``)."""
    if isinstance(value, Decimal128):
        number = value.to_decimal()
        if not number.is_finite():
            return value
        rounding = {
            "floor": decimal.ROUND_FLOOR,
            "ceil": decimal.ROUND_CEILING,
            "trunc": decimal.ROUND_DOWN,
        }[mode]
        return make(number.to_integral_value(rounding=rounding), "decimal")
    if isinstance(value, float):
        if not math.isfinite(value):
            return value
        if mode == "floor":
            return float(math.floor(value))
        if mode == "ceil":
            return float(math.ceil(value))
        return float(math.trunc(value))
    return value


def truncate_to_int(value: Any) -> int | None:
    """Truncate toward zero, or None for NaN and infinity."""
    if not is_finite(value):
        return None
    return int(numeric_value(value))


def as_exact_int64(value: Any) -> int | None:
    """The value as an int64 if it is integral and representable, else None."""
    if not is_finite(value):
        return None
    number = numeric_value(value)
    if isinstance(number, float) and not number.is_integer():
        return None
    if isinstance(number, decimal.Decimal) and number != number.to_integral_value():
        return None
    integer = int(number)
    if not INT64_MIN <= integer <= INT64_MAX:
        return None
    return integer
