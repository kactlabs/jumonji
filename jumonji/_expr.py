"""Aggregation expression evaluation, used by ``$expr`` (J03).

This is the core expression set ``$expr`` queries need: field paths, variables,
literals, comparison, boolean, arithmetic, conditional, array, string and type
operators. The remaining aggregation expression operators are spec item J18 and raise
:class:`~jumonji.errors.UnsupportedFeature`.

Expressions follow aggregation semantics, which differ from query semantics: field
paths map over arrays instead of matching elements, a missing field is distinct from
null, and comparisons use the full BSON order with no type bracketing.
"""

from __future__ import annotations

import datetime
import math
from collections.abc import Callable, Mapping
from typing import Any

from jumonji._codes import command_failure
from jumonji._compare import compare
from jumonji import _numbers as numbers
from jumonji._format import bson_type_name
from jumonji._numbers import is_number, is_zero
from jumonji.int64 import Int64
from jumonji.errors import UnsupportedFeature


class _Missing:
    """The value of a field path that does not exist (aggregation's "missing")."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "MISSING"


MISSING: Any = _Missing()

Variables = dict[str, Any]
Compiled = Callable[[Mapping[str, Any], Variables], Any]

_EPOCH = datetime.datetime(1970, 1, 1)


# --------------------------------------------------------------------------- helpers


def _fail(code: int, message: str) -> Exception:
    return command_failure(code, message)


def type_name(value: Any) -> str:
    if value is MISSING:
        return "missing"
    return bson_type_name(value)


def is_nullish(value: Any) -> bool:
    return value is None or value is MISSING


def to_bool(value: Any) -> bool:
    """Aggregation truthiness: false, null, missing and numeric zero are false."""
    if value is MISSING or value is None or value is False:
        return False
    if is_number(value):
        return not is_zero(value)
    return True


def expr_compare(a: Any, b: Any) -> int:
    """Full BSON order. Missing sorts before null."""
    if a is MISSING or b is MISSING:
        return (a is not MISSING) - (b is not MISSING)
    return compare(a, b)


def get_path(value: Any, parts: list[str]) -> Any:
    """Aggregation field-path lookup: arrays are mapped, not matched."""
    if not parts:
        return value
    if isinstance(value, Mapping):
        if parts[0] in value:
            return get_path(value[parts[0]], parts[1:])
        return MISSING
    if isinstance(value, list):
        out = []
        for element in value:
            if isinstance(element, (Mapping, list)):
                found = get_path(element, parts)
                if found is not MISSING:
                    out.append(found)
        return out
    return MISSING


# --------------------------------------------------------------------------- compiler


def compile_expression(spec: Any) -> Compiled:
    """Compile an aggregation expression into a function of (document, variables)."""
    if isinstance(spec, str) and spec.startswith("$"):
        return _compile_path(spec)
    if isinstance(spec, list):
        items = [compile_expression(item) for item in spec]

        def build_list(doc: Mapping[str, Any], variables: Variables) -> Any:
            return [_missing_to_null(item(doc, variables)) for item in items]

        return build_list
    if isinstance(spec, Mapping):
        keys = list(spec)
        dollar = [k for k in keys if k.startswith("$")]
        if dollar:
            if len(keys) != 1:
                raise _fail(
                    15983,
                    "an expression specification must contain exactly one field, the name of "
                    f"the expression. Found {len(keys)} fields in {dict(spec)}",
                )
            return _compile_operator(keys[0], spec[keys[0]])
        fields = {k: compile_expression(v) for k, v in spec.items()}

        def build_object(doc: Mapping[str, Any], variables: Variables) -> Any:
            out = {}
            for key, fn in fields.items():
                value = fn(doc, variables)
                if value is not MISSING:
                    out[key] = value
            return out

        return build_object
    return lambda doc, variables: spec


def _missing_to_null(value: Any) -> Any:
    return None if value is MISSING else value


def _compile_path(spec: str) -> Compiled:
    if spec.startswith("$$"):
        name, _, rest = spec[2:].partition(".")
        parts = rest.split(".") if rest else []
        if name in ("ROOT", "CURRENT"):
            return lambda doc, variables: get_path(doc, parts)
        if name == "REMOVE":
            return lambda doc, variables: MISSING
        if name == "NOW":
            return lambda doc, variables: get_path(variables["NOW"], parts)

        def variable(doc: Mapping[str, Any], variables: Variables) -> Any:
            if name not in variables:
                raise _fail(17276, f"Use of undefined variable: {name}")
            return get_path(variables[name], parts)

        return variable
    if spec == "$":
        raise _fail(16872, "'$' by itself is not a valid FieldPath")
    parts = spec[1:].split(".")
    if any(part == "" for part in parts):
        raise _fail(15998, "FieldPath field names may not be empty strings.")
    return lambda doc, variables: get_path(doc, parts)


def _args(operator: str, argument: Any, count: int | None = None) -> list[Compiled]:
    raw = argument if isinstance(argument, list) else [argument]
    if count is not None and len(raw) != count:
        raise _fail(
            16020,
            f"Expression {operator} takes exactly {count} arguments. {len(raw)} were passed in.",
        )
    return [compile_expression(item) for item in raw]


def _compile_operator(operator: str, argument: Any) -> Compiled:
    if operator == "$literal":
        return lambda doc, variables: argument
    builder = _OPERATORS.get(operator)
    if builder is None:
        if operator in _KNOWN_LATER:
            raise UnsupportedFeature(f"expression operator {operator}", "J18")
        raise _fail(168, f"Unrecognized expression '{operator}'")
    return builder(operator, argument)


# --------------------------------------------------------------------------- comparison & logic


def _comparison(test: Callable[[int], bool]) -> Callable[[str, Any], Compiled]:
    def build(operator: str, argument: Any) -> Compiled:
        left, right = _args(operator, argument, 2)
        return lambda doc, v: test(expr_compare(left(doc, v), right(doc, v)))

    return build


def _cmp(operator: str, argument: Any) -> Compiled:
    left, right = _args(operator, argument, 2)
    return lambda doc, v: expr_compare(left(doc, v), right(doc, v))


def _and(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)
    return lambda doc, v: all(to_bool(item(doc, v)) for item in items)


def _or(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)
    return lambda doc, v: any(to_bool(item(doc, v)) for item in items)


def _not(operator: str, argument: Any) -> Compiled:
    (item,) = _args(operator, argument, 1)
    return lambda doc, v: not to_bool(item(doc, v))


# --------------------------------------------------------------------------- arithmetic


def _sum_values(values: list[Any]) -> Any:
    """Add numbers with mongod's promotion; int64 overflow becomes a double."""
    total: Any = 0
    for value in values:
        try:
            total = numbers.add(total, value)
        except numbers.NumericOverflow:
            total = float(numbers.numeric_value(total)) + float(numbers.numeric_value(value))
    return total


def _add(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)

    def add(doc: Mapping[str, Any], v: Variables) -> Any:
        values: list[Any] = []
        date: datetime.datetime | None = None
        for item in items:
            value = item(doc, v)
            if is_nullish(value):
                return None
            if isinstance(value, datetime.datetime):
                if date is not None:
                    raise _fail(16612, "only one date allowed in an $add expression")
                date = value
            elif is_number(value):
                values.append(value)
            else:
                raise _fail(
                    14, f"$add only supports numeric or date types, not {type_name(value)}"
                )
        total = _sum_values(values)
        if date is not None:
            millis = numbers.numeric_value(total)
            return date + datetime.timedelta(milliseconds=round(float(millis)))
        return total

    return add


def _article(name: str) -> str:
    return "an" if name[0] in "aeiou" else "a"


def _subtract(operator: str, argument: Any) -> Compiled:
    left, right = _args(operator, argument, 2)

    def subtract(doc: Mapping[str, Any], v: Variables) -> Any:
        a, b = left(doc, v), right(doc, v)
        if is_nullish(a) or is_nullish(b):
            return None
        if is_number(a) and is_number(b):
            try:
                return numbers.subtract(a, b)
            except numbers.NumericOverflow:
                return float(numbers.numeric_value(a)) - float(numbers.numeric_value(b))
        if isinstance(a, datetime.datetime) and isinstance(b, datetime.datetime):
            return Int64((a - b) // datetime.timedelta(milliseconds=1))
        if isinstance(a, datetime.datetime) and is_number(b):
            return a - datetime.timedelta(milliseconds=round(float(numbers.numeric_value(b))))
        raise _fail(
            16556,
            f"cant $subtract {_article(type_name(b))} {type_name(b)} from "
            f"{_article(type_name(a))} {type_name(a)}",
        )

    return subtract


def _multiply(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)

    def multiply(doc: Mapping[str, Any], v: Variables) -> Any:
        product: Any = 1
        for item in items:
            value = item(doc, v)
            if is_nullish(value):
                return None
            if not is_number(value):
                raise _fail(16555, f"$multiply only supports numeric types, not {type_name(value)}")
            try:
                product = numbers.multiply(product, value)
            except numbers.NumericOverflow:
                product = float(numbers.numeric_value(product)) * float(numbers.numeric_value(value))
        return product

    return multiply


def _divide(operator: str, argument: Any) -> Compiled:
    left, right = _args(operator, argument, 2)

    def divide(doc: Mapping[str, Any], v: Variables) -> Any:
        a, b = left(doc, v), right(doc, v)
        if is_nullish(a) or is_nullish(b):
            return None
        if not (is_number(a) and is_number(b)):
            raise _fail(
                16609,
                f"$divide only supports numeric types, not {type_name(a)} and {type_name(b)}",
            )
        if numbers.is_zero(b):
            raise _fail(2, "can't $divide by zero")
        return numbers.divide(a, b)

    return divide


def _mod(operator: str, argument: Any) -> Compiled:
    left, right = _args(operator, argument, 2)

    def mod(doc: Mapping[str, Any], v: Variables) -> Any:
        a, b = left(doc, v), right(doc, v)
        if is_nullish(a) or is_nullish(b):
            return None
        if not (is_number(a) and is_number(b)):
            raise _fail(
                16611, f"$mod only supports numeric types, not {type_name(a)} and {type_name(b)}"
            )
        if numbers.is_zero(b):
            raise _fail(16610, "can't $mod by zero")
        return numbers.modulo(a, b)

    return mod


def _unary_number(name: str, fn: Callable[[Any], Any], code: int) -> Callable[[str, Any], Compiled]:
    def build(operator: str, argument: Any) -> Compiled:
        (item,) = _args(operator, argument, 1)

        def apply(doc: Mapping[str, Any], v: Variables) -> Any:
            value = item(doc, v)
            if is_nullish(value):
                return None
            if not is_number(value):
                raise _fail(code, f"{name} only supports numeric types, not {type_name(value)}")
            return fn(value)

        return apply

    return build


def _abs(value: Any) -> Any:
    try:
        return numbers.absolute(value)
    except numbers.NumericOverflow:
        # abs(INT64_MIN) does not fit in int64; mongod returns a double.
        return float(-int(value)) if isinstance(value, int) else value


# --------------------------------------------------------------------------- conditional


def _cond(operator: str, argument: Any) -> Compiled:
    if isinstance(argument, Mapping):
        missing = [k for k in ("if", "then", "else") if k not in argument]
        if missing:
            raise _fail(17080, f"Missing '{missing[0]}' parameter to $cond")
        test, then, other = (compile_expression(argument[k]) for k in ("if", "then", "else"))
    else:
        test, then, other = _args(operator, argument, 3)
    return lambda doc, v: then(doc, v) if to_bool(test(doc, v)) else other(doc, v)


def _if_null(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)
    if len(items) < 2:
        raise _fail(1257300, "$ifNull needs at least two arguments, had: 1")

    def if_null(doc: Mapping[str, Any], v: Variables) -> Any:
        for item in items[:-1]:
            value = item(doc, v)
            if not is_nullish(value):
                return value
        return items[-1](doc, v)

    return if_null


# --------------------------------------------------------------------------- arrays


def _in(operator: str, argument: Any) -> Compiled:
    needle, haystack = _args(operator, argument, 2)

    def contains(doc: Mapping[str, Any], v: Variables) -> Any:
        value, array = needle(doc, v), haystack(doc, v)
        if not isinstance(array, list):
            raise _fail(
                40081, f"$in requires an array as a second argument, found: {type_name(array)}"
            )
        return any(expr_compare(value, element) == 0 for element in array)

    return contains


def _size(operator: str, argument: Any) -> Compiled:
    (item,) = _args(operator, argument, 1)

    def size(doc: Mapping[str, Any], v: Variables) -> Any:
        value = item(doc, v)
        if not isinstance(value, list):
            raise _fail(
                17124,
                f"The argument to $size must be an array. Type of argument was: {type_name(value)}",
            )
        return len(value)

    return size


def _is_array(operator: str, argument: Any) -> Compiled:
    (item,) = _args(operator, argument, 1)
    return lambda doc, v: isinstance(item(doc, v), list)


def _array_elem_at(operator: str, argument: Any) -> Compiled:
    array_fn, index_fn = _args(operator, argument, 2)

    def elem_at(doc: Mapping[str, Any], v: Variables) -> Any:
        array, index = array_fn(doc, v), index_fn(doc, v)
        if is_nullish(array) or is_nullish(index):
            return None
        if not isinstance(array, list):
            raise _fail(
                28689,
                f"$arrayElemAt's first argument must be an array, but is {type_name(array)}",
            )
        if not is_number(index) or (isinstance(index, float) and not index.is_integer()):
            raise _fail(
                28690, f"$arrayElemAt's second argument must be a numeric value, but is {type_name(index)}"
            )
        position = int(index)
        if -len(array) <= position < len(array):
            return array[position]
        return MISSING

    return elem_at


def _flatten_operands(items: list[Compiled], doc: Mapping[str, Any], v: Variables) -> list[Any]:
    if len(items) == 1:
        value = items[0](doc, v)
        return value if isinstance(value, list) else [value]
    return [item(doc, v) for item in items]


def _extreme(pick_max: bool) -> Callable[[str, Any], Compiled]:
    def build(operator: str, argument: Any) -> Compiled:
        items = _args(operator, argument)

        def extreme(doc: Mapping[str, Any], v: Variables) -> Any:
            values = [x for x in _flatten_operands(items, doc, v) if not is_nullish(x)]
            if not values:
                return None
            best = values[0]
            for value in values[1:]:
                result = expr_compare(value, best)
                if (result > 0) if pick_max else (result < 0):
                    best = value
            return best

        return extreme

    return build


def _sum(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)

    def total(doc: Mapping[str, Any], v: Variables) -> Any:
        return _sum_values([x for x in _flatten_operands(items, doc, v) if is_number(x)])

    return total


def _avg(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)

    def average(doc: Mapping[str, Any], v: Variables) -> Any:
        values = [x for x in _flatten_operands(items, doc, v) if is_number(x)]
        if not values:
            return None
        if any(numbers.kind(x) == "decimal" for x in values):
            return numbers.divide(_sum_values(values), numbers.make(len(values), "decimal"))
        return float(numbers.numeric_value(_sum_values(values))) / len(values)

    return average


# --------------------------------------------------------------------------- strings & types


def _concat(operator: str, argument: Any) -> Compiled:
    items = _args(operator, argument)

    def concat(doc: Mapping[str, Any], v: Variables) -> Any:
        parts = []
        for item in items:
            value = item(doc, v)
            if is_nullish(value):
                return None
            if not isinstance(value, str):
                raise _fail(
                    16702, f"$concat only supports strings, not {type_name(value)}"
                )
            parts.append(value)
        return "".join(parts)

    return concat


def _case(upper: bool) -> Callable[[str, Any], Compiled]:
    def build(operator: str, argument: Any) -> Compiled:
        (item,) = _args(operator, argument, 1)

        def convert(doc: Mapping[str, Any], v: Variables) -> Any:
            value = item(doc, v)
            if is_nullish(value):
                return ""
            if not isinstance(value, str):
                raise UnsupportedFeature(f"{operator} on a {type_name(value)} value", "J18")
            # mongod only changes the case of ASCII letters.
            table = str.maketrans(
                "abcdefghijklmnopqrstuvwxyz" if upper else "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if upper else "abcdefghijklmnopqrstuvwxyz",
            )
            return value.translate(table)

        return convert

    return build


def _str_len_cp(operator: str, argument: Any) -> Compiled:
    (item,) = _args(operator, argument, 1)

    def length(doc: Mapping[str, Any], v: Variables) -> Any:
        value = item(doc, v)
        if not isinstance(value, str):
            raise _fail(34471, f"$strLenCP requires a string argument, found: {type_name(value)}")
        return len(value)

    return length


def _type(operator: str, argument: Any) -> Compiled:
    (item,) = _args(operator, argument, 1)
    return lambda doc, v: type_name(item(doc, v))


_OPERATORS: dict[str, Callable[[str, Any], Compiled]] = {
    "$eq": _comparison(lambda r: r == 0),
    "$ne": _comparison(lambda r: r != 0),
    "$gt": _comparison(lambda r: r > 0),
    "$gte": _comparison(lambda r: r >= 0),
    "$lt": _comparison(lambda r: r < 0),
    "$lte": _comparison(lambda r: r <= 0),
    "$cmp": _cmp,
    "$and": _and,
    "$or": _or,
    "$not": _not,
    "$add": _add,
    "$subtract": _subtract,
    "$multiply": _multiply,
    "$divide": _divide,
    "$mod": _mod,
    "$abs": _unary_number("$abs", _abs, 28765),
    "$ceil": _unary_number("$ceil", lambda x: numbers.rounded(x, "ceil"), 28765),
    "$floor": _unary_number("$floor", lambda x: numbers.rounded(x, "floor"), 28765),
    "$trunc": _unary_number("$trunc", lambda x: numbers.rounded(x, "trunc"), 28765),
    "$cond": _cond,
    "$ifNull": _if_null,
    "$in": _in,
    "$size": _size,
    "$isArray": _is_array,
    "$arrayElemAt": _array_elem_at,
    "$max": _extreme(pick_max=True),
    "$min": _extreme(pick_max=False),
    "$sum": _sum,
    "$avg": _avg,
    "$concat": _concat,
    "$toLower": _case(upper=False),
    "$toUpper": _case(upper=True),
    "$strLenCP": _str_len_cp,
    "$type": _type,
}

# Aggregation expression operators that exist in MongoDB but arrive with spec item J18.
_KNOWN_LATER = {
    "$acos", "$acosh", "$allElementsTrue", "$anyElementTrue", "$arrayToObject", "$asin",
    "$asinh", "$atan", "$atan2", "$atanh", "$binarySize", "$bitAnd", "$bitNot", "$bitOr",
    "$bitXor", "$bsonSize", "$concatArrays", "$convert", "$cos", "$cosh", "$dateAdd",
    "$dateDiff", "$dateFromParts", "$dateFromString", "$dateSubtract", "$dateToParts",
    "$dateToString", "$dateTrunc", "$dayOfMonth", "$dayOfWeek", "$dayOfYear",
    "$degreesToRadians", "$exp", "$filter", "$first", "$firstN", "$function",
    "$getField", "$hour", "$indexOfArray", "$indexOfBytes", "$indexOfCP", "$isNumber",
    "$isoDayOfWeek", "$isoWeek", "$isoWeekYear", "$last", "$lastN", "$let", "$ln", "$log",
    "$log10", "$ltrim", "$map", "$maxN", "$median", "$mergeObjects", "$meta",
    "$millisecond", "$minN", "$minute", "$month", "$objectToArray", "$percentile", "$pow",
    "$radiansToDegrees", "$rand", "$range", "$reduce", "$regexFind", "$regexFindAll",
    "$regexMatch", "$replaceAll", "$replaceOne", "$reverseArray", "$round", "$rtrim",
    "$sampleRate", "$second", "$setDifference", "$setEquals", "$setField",
    "$setIntersection", "$setIsSubset", "$setUnion", "$sin", "$sinh", "$slice",
    "$sortArray", "$split", "$sqrt", "$stdDevPop", "$stdDevSamp", "$strLenBytes",
    "$strcasecmp", "$substr", "$substrBytes", "$substrCP", "$switch", "$tan", "$tanh",
    "$toBool", "$toDate", "$toDecimal", "$toDouble", "$toHashedIndexKey", "$toInt",
    "$toLong", "$toObjectId", "$toString", "$top", "$topN", "$trim", "$tsIncrement",
    "$tsSecond", "$unsetField", "$week", "$year", "$zip", "$bottom", "$bottomN",
    "$accumulator", "$count", "$push", "$addToSet",
}
