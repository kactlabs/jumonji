"""Query matching: every MongoDB query operator except ``$text``, ``$where`` and geo (J03).

Path traversal follows the query engine's rules, which differ from aggregation:

* A dotted path descends into arrays of documents and collects every value it reaches.
* A path component that names a missing field yields "missing". Missing matches
  ``null`` and fails ``$exists: true``.
* A numeric component indexes into an array and also names a field inside array
  elements that are documents.
* When the value at the end of a path is an array, operators see the array itself and
  each of its elements.

Comparison operators only compare values of the same canonical BSON type ("type
bracketing"): ``{$gt: 5}`` never matches a string.
"""

from __future__ import annotations

import math
import random
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NoReturn

from jumonji._codes import BAD_VALUE, command_failure
from jumonji._compare import compare, type_rank, values_equal
from jumonji._expr import MISSING, Variables, compile_expression, to_bool
from jumonji._format import bson_type_name
from jumonji._schema import compile_json_schema
from jumonji.errors import UnsupportedFeature

Predicate = Callable[[Mapping[str, Any]], bool]

_OUT_OF_SCOPE = {
    "$where": "out of scope for v1",
    "$geoWithin": "out of scope for v1",
    "$geoIntersects": "out of scope for v1",
    "$near": "out of scope for v1",
    "$nearSphere": "out of scope for v1",
    "$within": "out of scope for v1",
    "$box": "out of scope for v1",
    "$center": "out of scope for v1",
    "$centerSphere": "out of scope for v1",
    "$geometry": "out of scope for v1",
    "$maxDistance": "out of scope for v1",
    "$minDistance": "out of scope for v1",
    "$polygon": "out of scope for v1",
    "$text": "J24",
}

_REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "x": re.VERBOSE, "s": re.DOTALL, "u": 0}

TYPE_CODES = {
    1: "double", 2: "string", 3: "object", 4: "array", 5: "binData", 6: "undefined",
    7: "objectId", 8: "bool", 9: "date", 10: "null", 11: "regex", 12: "dbPointer",
    13: "javascript", 14: "symbol", 15: "javascriptWithScope", 16: "int", 17: "timestamp",
    18: "long", 19: "decimal", -1: "minKey", 127: "maxKey",
}
TYPE_ALIASES = set(TYPE_CODES.values()) | {"number"}


def _fail(message: str, code: int = BAD_VALUE) -> NoReturn:
    raise command_failure(code, message)


# --------------------------------------------------------------------------- traversal


class _IndexedArray(list):  # type: ignore[type-arg]
    """An array reached by a positional path component at the end of a path.

    mongod compares such an array as a whole and does not match its elements:
    ``{"arr.1": 2}`` does not match ``{arr: [0, [2]]}``.
    """


def traverse(value: Any, parts: Sequence[str]) -> list[Any]:
    """Every value a query path reaches, with ``MISSING`` where a field is absent."""
    if not parts:
        return [value]
    head, rest = parts[0], parts[1:]
    if isinstance(value, Mapping):
        if head in value:
            return traverse(value[head], rest)
        return [MISSING]
    if isinstance(value, list):
        found: list[Any] = []
        if head.isdigit():
            position = int(head)
            if position < len(value):
                element = value[position]
                if not rest and type(element) is list:
                    found.append(_IndexedArray(element))
                else:
                    found.extend(traverse(element, rest))
        for element in value:
            if isinstance(element, Mapping):
                found.extend(traverse(element, parts))
        return found
    return [MISSING]


def _expand(items: list[Any]) -> list[Any]:
    """Present values plus the elements of leaf arrays (missing items are dropped)."""
    out: list[Any] = []
    for item in items:
        if item is MISSING:
            continue
        out.append(item)
        if _expandable(item):
            out.extend(item)
    return out


def _expandable(item: Any) -> bool:
    return isinstance(item, list) and not isinstance(item, _IndexedArray)


ValueTest = Callable[[list[Any]], bool]


def _field(parts: list[str], test: ValueTest) -> Predicate:
    return lambda doc: test(traverse(doc, parts))


# --------------------------------------------------------------------------- compiler


class _Compiler:
    def __init__(self, variables: Variables) -> None:
        self.variables = variables

    # ---- documents

    def document(self, spec: Mapping[str, Any]) -> Predicate:
        predicates: list[Predicate] = []
        for key, condition in spec.items():
            if not isinstance(key, str):
                _fail("field names must be strings")
            if key.startswith("$"):
                predicate = self.top_level(key, condition)
                if predicate is not None:
                    predicates.append(predicate)
            else:
                predicates.append(_field(key.split("."), self.condition(condition)))
        if not predicates:
            return lambda doc: True
        if len(predicates) == 1:
            return predicates[0]
        return lambda doc: all(p(doc) for p in predicates)

    def top_level(self, operator: str, argument: Any) -> Predicate | None:
        if operator in ("$and", "$or", "$nor"):
            if not isinstance(argument, list):
                _fail(f"{operator} must be an array")
            if not argument:
                _fail(f"{operator} argument must be a non-empty array")
            subs = []
            for entry in argument:
                if not isinstance(entry, Mapping):
                    _fail(f"{operator} argument's entries must be objects")
                subs.append(self.document(entry))
            if operator == "$and":
                return lambda doc: all(p(doc) for p in subs)
            if operator == "$or":
                return lambda doc: any(p(doc) for p in subs)
            return lambda doc: not any(p(doc) for p in subs)
        if operator == "$comment":
            return None
        if operator == "$expr":
            expression = compile_expression(argument)
            variables = self.variables
            return lambda doc: to_bool(expression(doc, variables))
        if operator == "$jsonSchema":
            return compile_json_schema(argument)
        if operator == "$sampleRate":
            if not isinstance(argument, (int, float)) or isinstance(argument, bool):
                _fail("argument to $sampleRate must be a numeric type")
            if not 0 <= argument <= 1:
                _fail("numeric argument to $sampleRate must be in [0, 1]")
            rate = float(argument)
            return lambda doc: random.random() < rate
        if operator == "$alwaysTrue":
            return lambda doc: True
        if operator == "$alwaysFalse":
            return lambda doc: False
        if operator in _OUT_OF_SCOPE:
            raise UnsupportedFeature(f"query operator {operator}", _OUT_OF_SCOPE[operator])
        _fail(
            f"unknown top level operator: {operator}. If you have a field name that starts "
            "with a '$' symbol, consider using $getField or $setField."
        )

    # ---- field conditions

    def condition(self, condition: Any) -> ValueTest:
        if _is_operator_document(condition):
            return self.operators(condition)
        if isinstance(condition, re.Pattern):
            return _regex_test(condition)
        return _eq_test(condition)

    def operators(self, operators: Mapping[str, Any]) -> ValueTest:
        tests: list[ValueTest] = []
        if "$options" in operators and "$regex" not in operators:
            _fail("$options needs a $regex")
        for operator, argument in operators.items():
            if not isinstance(operator, str) or not operator.startswith("$"):
                _fail(f"unknown operator: {operator}")
            test = self.operator(operator, argument, operators)
            if test is not None:
                tests.append(test)
        if len(tests) == 1:
            return tests[0]
        return lambda items: all(t(items) for t in tests)

    def operator(self, operator: str, argument: Any, siblings: Mapping[str, Any]) -> ValueTest | None:
        if operator == "$eq":
            return _eq_test(argument, regex_matches=False)
        if operator == "$ne":
            if isinstance(argument, re.Pattern):
                _fail("Can't have regex as arg to $ne.")
            return _negate(_eq_test(argument, regex_matches=False))
        if operator in _RANGE_TESTS:
            if isinstance(argument, re.Pattern):
                _fail(f"Can't have RegEx as arg to predicate over field '{operator}'.")
            return _range_test(operator, argument)
        if operator in ("$in", "$nin"):
            test = _in_test(argument, operator)
            return test if operator == "$in" else _negate(test)
        if operator == "$exists":
            wanted = to_bool(argument)
            return lambda items: any(item is not MISSING for item in items) == wanted
        if operator == "$type":
            return _type_test(argument)
        if operator == "$not":
            return _negate(self.not_argument(argument))
        if operator == "$regex":
            return _regex_test(*_build_regex(argument, siblings.get("$options")))
        if operator in ("$options", "$comment"):
            return None
        if operator == "$size":
            return _size_test(argument)
        if operator == "$all":
            return self.all_test(argument)
        if operator == "$elemMatch":
            return self.elem_match(argument)
        if operator == "$mod":
            return _mod_test(argument)
        if operator in _BIT_TESTS:
            return _bits_test(operator, argument)
        if operator in _OUT_OF_SCOPE:
            raise UnsupportedFeature(f"query operator {operator}", _OUT_OF_SCOPE[operator])
        _fail(f"unknown operator: {operator}")

    def not_argument(self, argument: Any) -> ValueTest:
        if isinstance(argument, re.Pattern):
            return _regex_test(argument)
        if isinstance(argument, Mapping):
            if not argument:
                _fail("$not cannot be empty")
            if not _is_operator_document(argument):
                _fail(f"unknown operator: {next(iter(argument))}")
            if "$regex" in argument and not isinstance(argument["$regex"], (str, re.Pattern)):
                _fail("$regex has to be a string")
            return self.operators(argument)
        _fail("$not needs a regex or a document")

    def elem_match(self, argument: Any) -> ValueTest:
        if not isinstance(argument, Mapping):
            _fail("$elemMatch needs an Object")
        if _is_value_elem_match(argument):
            inner = self.operators(argument)

            def match_values(items: list[Any]) -> bool:
                for item in items:
                    if isinstance(item, list):
                        for element in item:
                            # Each element is tested as a whole: a nested array is not
                            # expanded into its own elements.
                            if type(element) is list:
                                element = _IndexedArray(element)
                            if inner([element]):
                                return True
                return False

            return match_values
        predicate = self.document(argument)

        def match_documents(items: list[Any]) -> bool:
            for item in items:
                if isinstance(item, list):
                    for element in item:
                        if isinstance(element, Mapping) and predicate(element):
                            return True
                        # A BSON array is a document keyed "0", "1", ..., and mongod
                        # matches nested arrays against the document form that way.
                        if isinstance(element, list) and predicate(
                            {str(i): v for i, v in enumerate(element)}
                        ):
                            return True
            return False

        return match_documents

    def all_test(self, argument: Any) -> ValueTest:
        if not isinstance(argument, list):
            _fail("$all needs an array")
        if not argument:
            return lambda items: False
        elem_matches = [
            isinstance(v, Mapping) and len(v) >= 1 and next(iter(v)) == "$elemMatch"
            for v in argument
        ]
        if any(elem_matches):
            if not all(elem_matches):
                _fail("$all/$elemMatch has to be consistent")
            tests = [self.elem_match(v["$elemMatch"]) for v in argument]
        else:
            for value in argument:
                if _is_operator_document(value):
                    _fail("no $ expressions in $all")
            tests = [
                _regex_test(v) if isinstance(v, re.Pattern) else _eq_test(v) for v in argument
            ]
        return lambda items: all(t(items) for t in tests)


def _is_operator_document(condition: Any) -> bool:
    if not isinstance(condition, Mapping) or not condition:
        return False
    first = next(iter(condition))
    return isinstance(first, str) and first.startswith("$")


def _is_value_elem_match(argument: Mapping[str, Any]) -> bool:
    """``$elemMatch`` on values when it holds operators other than the logical ones."""
    if not argument:
        return False
    first = next(iter(argument))
    return first.startswith("$") and first not in (
        "$and", "$or", "$nor", "$expr", "$where", "$jsonSchema", "$comment", "$text"
    )


def _negate(test: ValueTest) -> ValueTest:
    return lambda items: not test(items)


# --------------------------------------------------------------------------- equality & ranges


def _eq_test(value: Any, regex_matches: bool = True) -> ValueTest:
    if isinstance(value, re.Pattern) and regex_matches:
        return _regex_test(value)
    if value is None:
        return lambda items: any(item is MISSING for item in items) or any(
            c is None for c in _expand(items)
        )
    return lambda items: any(values_equal(c, value) for c in _expand(items))


def _is_nan(value: Any) -> bool:
    return isinstance(value, float) and math.isnan(value)


_RANGE_TESTS: dict[str, Callable[[int], bool]] = {
    "$gt": lambda r: r > 0,
    "$gte": lambda r: r >= 0,
    "$lt": lambda r: r < 0,
    "$lte": lambda r: r <= 0,
}


def _range_test(operator: str, value: Any) -> ValueTest:
    if value is None:
        if operator in ("$gte", "$lte"):
            return _eq_test(None)
        return lambda items: False
    test = _RANGE_TESTS[operator]
    rank = type_rank(value)
    inclusive = operator in ("$gte", "$lte")
    value_nan = _is_nan(value)

    def match(items: list[Any]) -> bool:
        for candidate in _expand(items):
            if type_rank(candidate) != rank:
                continue
            if value_nan or _is_nan(candidate):
                if inclusive and value_nan and _is_nan(candidate):
                    return True
                continue
            if test(compare(candidate, value)):
                return True
        return False

    return match


def _in_test(values: Any, operator: str) -> ValueTest:
    if not isinstance(values, list):
        _fail(f"{operator} needs an array")
    tests: list[ValueTest] = []
    for value in values:
        if _is_operator_document(value):
            _fail(f"cannot nest $ under {operator}")
        tests.append(_regex_test(value) if isinstance(value, re.Pattern) else _eq_test(value))
    return lambda items: any(t(items) for t in tests)


# --------------------------------------------------------------------------- element operators


def _type_test(argument: Any) -> ValueTest:
    raw = argument if isinstance(argument, list) else [argument]
    if isinstance(argument, list) and not argument:
        _fail("$type must match at least one type")
    names: set[str] = set()
    for entry in raw:
        if isinstance(entry, str):
            if entry not in TYPE_ALIASES:
                _fail(f"Unknown type name alias: {entry}")
            names.add(entry)
        elif isinstance(entry, (int, float)) and not isinstance(entry, bool):
            if isinstance(entry, float) and not entry.is_integer():
                _fail(f"Invalid numerical type code: {entry}")
            code = int(entry)
            if code not in TYPE_CODES:
                _fail(f"Invalid numerical type code: {code}")
            names.add(TYPE_CODES[code])
        else:
            _fail(f"type must be represented as a number or a string")

    def has_type(value: Any) -> bool:
        if value is MISSING:
            return False
        name = bson_type_name(value)
        if name in names:
            return True
        return "number" in names and name in ("int", "long", "double", "decimal")

    def match(items: list[Any]) -> bool:
        for item in items:
            if item is MISSING:
                continue
            if has_type(item):
                return True
            if _expandable(item) and any(has_type(e) for e in item):
                return True
        return False

    return match


def _size_test(size: Any) -> ValueTest:
    if isinstance(size, bool) or not isinstance(size, (int, float)):
        _fail("$size needs a number")
    if isinstance(size, float) and not size.is_integer():
        _fail("$size must be a whole number")
    if size < 0:
        _fail("$size may not be negative")
    wanted = int(size)
    return lambda items: any(isinstance(v, list) and len(v) == wanted for v in items)


# --------------------------------------------------------------------------- regex


def bson_regex_flags(pattern: re.Pattern[str]) -> str:
    """The BSON flag string PyMongo stores for a Python pattern (str patterns get ``u``)."""
    letters = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL, "u": re.UNICODE, "x": re.VERBOSE}
    return "".join(sorted(char for char, flag in letters.items() if pattern.flags & flag))


def _build_regex(pattern: Any, options: Any) -> tuple[re.Pattern[str], str]:
    """Compile ``$regex``/``$options``. Also returns the BSON flags the query carries."""
    flags = 0
    bson_flags = ""
    if isinstance(pattern, re.Pattern):
        own = pattern.flags & ~re.UNICODE
        if own and options:
            _fail("options set in both $regex and $options", 51074)
        flags = own
        bson_flags = bson_regex_flags(pattern)
        pattern = pattern.pattern
    elif not isinstance(pattern, str):
        _fail("$regex has to be a string")
    if options is not None:
        if not isinstance(options, str):
            _fail("$options has to be a string")
        for flag in options:
            if flag not in _REGEX_FLAGS:
                _fail(f" invalid flag in regex options: {flag}", 51108)
            flags |= _REGEX_FLAGS[flag]
        bson_flags = "".join(sorted(set(bson_flags) | set(options)))
    try:
        return re.compile(pattern, flags), bson_flags
    except re.error as exc:
        _fail(f"Regular expression is invalid: {exc}", 51091)


def _regex_test(pattern: re.Pattern[str], bson_flags: str | None = None) -> ValueTest:
    """Match strings by regex, and stored regex values that are identical BSON regexes."""
    flags = bson_regex_flags(pattern) if bson_flags is None else bson_flags

    def match(items: list[Any]) -> bool:
        for candidate in _expand(items):
            if isinstance(candidate, str) and pattern.search(candidate):
                return True
            if (
                isinstance(candidate, re.Pattern)
                and candidate.pattern == pattern.pattern
                and bson_regex_flags(candidate) == flags
            ):
                return True
        return False

    return match


# --------------------------------------------------------------------------- $mod


def _mod_test(argument: Any) -> ValueTest:
    if not isinstance(argument, list):
        _fail("malformed mod, needs to be an array")
    if len(argument) < 2:
        _fail("malformed mod, not enough elements")
    if len(argument) > 2:
        _fail("malformed mod, too many elements")
    divisor, remainder = argument
    if not _is_number(divisor):
        _fail("malformed mod, divisor not a number")
    if not _is_number(remainder):
        _fail("malformed mod, remainder not a number")
    if _non_finite(divisor) or _non_finite(remainder):
        _fail("malformed mod, divisor value is invalid :: caused by :: Unable to coerce NaN/Inf to integral type")
    divisor, remainder = int(divisor), int(remainder)
    if divisor == 0:
        _fail("divisor cannot be 0")

    def match(items: list[Any]) -> bool:
        for candidate in _expand(items):
            if not _is_number(candidate) or _non_finite(candidate):
                continue
            value = int(candidate)
            result = abs(value) % abs(divisor)
            if value < 0:
                result = -result
            if result == remainder:
                return True
        return False

    return match


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _non_finite(value: Any) -> bool:
    return isinstance(value, float) and (math.isnan(value) or math.isinf(value))


# --------------------------------------------------------------------------- bitwise


def _bitmask(operator: str, argument: Any) -> int:
    if isinstance(argument, bool):
        _fail(f"{operator} takes an Array, a number, or a BinData but received: {argument!r}")
    if isinstance(argument, (int, float)):
        if isinstance(argument, float) and not argument.is_integer():
            _fail(f"{operator} cannot represent value as a 64-bit integer: {argument}", 9)
        mask = int(argument)
        if mask < 0:
            _fail(f"{operator} cannot take a negative number: {mask}", 9)
        if mask >= 2**63:
            _fail(f"{operator} cannot represent value as a 64-bit integer: {argument}", 9)
        return mask
    if isinstance(argument, bytes):
        return int.from_bytes(argument, "little")
    if isinstance(argument, list):
        mask = 0
        for position in argument:
            if isinstance(position, bool) or not isinstance(position, (int, float)):
                _fail(f"bit positions must be an integer but got: {position!r}")
            if isinstance(position, float) and not position.is_integer():
                _fail(f"bit positions must be an integer but got: {position!r}")
            if position < 0:
                _fail(f"bit positions must be >= 0 but got: {position!r}")
            mask |= 1 << int(position)
        return mask
    _fail(f"{operator} takes an Array, a number, or a BinData but received: {argument!r}")


def _value_bits(value: Any) -> int | None:
    """The bits a field value exposes to bitwise operators, or None if it has none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if -(2**63) <= value < 2**63 else None
    if isinstance(value, float):
        if not value.is_integer() or not -(2.0**63) <= value < 2.0**63:
            return None
        return int(value)
    if isinstance(value, bytes):
        return int.from_bytes(value, "little")
    return None


_BIT_TESTS: dict[str, Callable[[int, int], bool]] = {
    "$bitsAllSet": lambda v, m: v & m == m,
    "$bitsAllClear": lambda v, m: v & m == 0,
    "$bitsAnySet": lambda v, m: v & m != 0,
    "$bitsAnyClear": lambda v, m: v & m != m,
}


def _bits_test(operator: str, argument: Any) -> ValueTest:
    mask = _bitmask(operator, argument)
    test = _BIT_TESTS[operator]

    def match(items: list[Any]) -> bool:
        for candidate in _expand(items):
            bits = _value_bits(candidate)
            if bits is None:
                continue
            # Python ints are sign-extended two's complement, so a negative value has
            # every bit above 63 set, as in mongod.
            if test(bits, mask):
                return True
        return False

    return match


# --------------------------------------------------------------------------- entry point


def compile_filter(spec: Mapping[str, Any], variables: Variables | None = None) -> Predicate:
    """Compile a MongoDB query document into a predicate over stored documents."""
    return _Compiler(dict(variables or {})).document(spec)
