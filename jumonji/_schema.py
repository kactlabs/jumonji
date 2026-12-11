"""``$jsonSchema`` query operator (J03).

MongoDB implements a subset of JSON Schema draft 4 plus the ``bsonType`` keyword.
Keywords outside that subset are rejected when the query is parsed, as mongod does.
Validation keywords only constrain values of the matching type: ``minimum`` ignores
strings, ``minLength`` ignores numbers, and so on.
"""

from __future__ import annotations

import decimal
import re
from collections.abc import Callable, Mapping
from typing import Any

from jumonji._codes import FAILED_TO_PARSE, command_failure
from jumonji._compare import values_equal
from jumonji._format import bson_type_name
from jumonji._numbers import is_finite, is_nan, is_number, numeric_value

Validator = Callable[[Any], bool]

BSON_TYPE_ALIASES = {
    "double", "string", "object", "array", "binData", "undefined", "objectId", "bool",
    "date", "null", "regex", "dbPointer", "javascript", "symbol", "javascriptWithScope",
    "int", "timestamp", "long", "decimal", "minKey", "maxKey", "number",
}
_JSON_TYPES = {"object", "array", "number", "boolean", "string", "null"}
_UNSUPPORTED = {"$ref", "$schema", "default", "definitions", "format", "id"}
_IGNORED = {"title", "description"}
_KNOWN = {
    "bsonType", "type", "required", "properties", "patternProperties",
    "additionalProperties", "minProperties", "maxProperties", "dependencies", "items",
    "additionalItems", "minItems", "maxItems", "uniqueItems", "minimum", "maximum",
    "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength",
    "pattern", "enum", "allOf", "anyOf", "oneOf", "not", "encrypt",
} | _IGNORED


def _bad(message: str) -> Exception:
    return command_failure(FAILED_TO_PARSE, message)


def _is_number(value: Any) -> bool:
    return is_number(value)


def _num(value: Any) -> Any:
    return numeric_value(value)


def _matches_bson_type(value: Any, alias: str) -> bool:
    if alias == "number":
        return _is_number(value)
    return bson_type_name(value) == alias


def _matches_json_type(value: Any, json_type: str) -> bool:
    if json_type == "number":
        return _is_number(value)
    if json_type == "boolean":
        return isinstance(value, bool)
    return bson_type_name(value) == json_type


def _type_list(keyword: str, raw: Any, allowed: set[str]) -> list[str]:
    names = raw if isinstance(raw, list) else [raw]
    if not names:
        raise _bad(f"${keyword} must specify at least one type")
    for name in names:
        if not isinstance(name, str):
            raise _bad(f"$jsonSchema keyword '{keyword}' must be either a string or an array of strings")
        if name not in allowed:
            if keyword == "bsonType":
                raise _bad(f"Unknown type name alias: {name}")
            raise _bad(f"Unknown JSON Schema type: {name}")
    if len(set(names)) != len(names):
        raise _bad(f"$jsonSchema keyword '{keyword}' array cannot contain duplicate values")
    return names


def _non_negative_int(keyword: str, raw: Any) -> int:
    if not _is_number(raw) or (isinstance(raw, float) and not raw.is_integer()):
        raise _bad(f"$jsonSchema keyword '{keyword}' must be a number")
    if raw < 0:
        raise _bad(f"$jsonSchema keyword '{keyword}' must be a non-negative integer")
    return int(raw)


def _sub_schema(keyword: str, raw: Any) -> Validator:
    if not isinstance(raw, Mapping):
        raise _bad(f"$jsonSchema keyword '{keyword}' must be an object")
    return compile_schema(raw)


def _schema_list(keyword: str, raw: Any) -> list[Validator]:
    if not isinstance(raw, list) or not raw:
        raise _bad(f"$jsonSchema keyword '{keyword}' must be a nonempty array")
    return [_sub_schema(keyword, item) for item in raw]


def compile_schema(schema: Mapping[str, Any]) -> Validator:
    """Compile one schema object into a predicate over a single value."""
    for keyword in schema:
        if keyword in _UNSUPPORTED:
            raise _bad(f"$jsonSchema keyword '{keyword}' is not currently supported")
        if keyword not in _KNOWN:
            raise _bad(f"Unknown $jsonSchema keyword: {keyword}")
    if "type" in schema and "bsonType" in schema:
        raise _bad("Cannot specify both $jsonSchema keywords 'type' and 'bsonType'")

    checks: list[Validator] = []

    if "bsonType" in schema:
        aliases = _type_list("bsonType", schema["bsonType"], BSON_TYPE_ALIASES)
        checks.append(lambda v: any(_matches_bson_type(v, a) for a in aliases))
    if "type" in schema:
        if schema["type"] == "integer" or (
            isinstance(schema["type"], list) and "integer" in schema["type"]
        ):
            raise _bad("$jsonSchema type 'integer' is not currently supported.")
        json_types = _type_list("type", schema["type"], _JSON_TYPES)
        checks.append(lambda v: any(_matches_json_type(v, t) for t in json_types))

    _add_object_checks(schema, checks)
    _add_array_checks(schema, checks)
    _add_number_checks(schema, checks)
    _add_string_checks(schema, checks)

    if "enum" in schema:
        options = schema["enum"]
        if not isinstance(options, list) or not options:
            raise _bad("$jsonSchema keyword 'enum' cannot be an empty array")
        for i, a in enumerate(options):
            if any(values_equal(a, b) for b in options[i + 1 :]):
                raise _bad("$jsonSchema keyword 'enum' array cannot contain duplicate values")
        checks.append(lambda v: any(values_equal(v, option) for option in options))
    if "allOf" in schema:
        all_of = _schema_list("allOf", schema["allOf"])
        checks.append(lambda v: all(s(v) for s in all_of))
    if "anyOf" in schema:
        any_of = _schema_list("anyOf", schema["anyOf"])
        checks.append(lambda v: any(s(v) for s in any_of))
    if "oneOf" in schema:
        one_of = _schema_list("oneOf", schema["oneOf"])
        checks.append(lambda v: sum(1 for s in one_of if s(v)) == 1)
    if "not" in schema:
        negated = _sub_schema("not", schema["not"])
        checks.append(lambda v: not negated(v))

    return lambda value: all(check(value) for check in checks)


def _add_object_checks(schema: Mapping[str, Any], checks: list[Validator]) -> None:
    properties: dict[str, Validator] = {}
    if "properties" in schema:
        raw = schema["properties"]
        if not isinstance(raw, Mapping):
            raise _bad("$jsonSchema keyword 'properties' must be an object")
        properties = {name: _sub_schema("properties", sub) for name, sub in raw.items()}
    patterns: list[tuple[re.Pattern[str], Validator]] = []
    if "patternProperties" in schema:
        raw = schema["patternProperties"]
        if not isinstance(raw, Mapping):
            raise _bad("$jsonSchema keyword 'patternProperties' must be an object")
        patterns = [(re.compile(p), _sub_schema("patternProperties", s)) for p, s in raw.items()]
    additional: Validator | bool | None = None
    if "additionalProperties" in schema:
        raw = schema["additionalProperties"]
        if isinstance(raw, bool):
            additional = raw
        else:
            additional = _sub_schema("additionalProperties", raw)
    required: list[str] = []
    if "required" in schema:
        raw = schema["required"]
        if not isinstance(raw, list) or not raw:
            raise _bad("$jsonSchema keyword 'required' cannot be an empty array")
        if not all(isinstance(name, str) for name in raw):
            raise _bad("$jsonSchema keyword 'required' must be an array of strings")
        if len(set(raw)) != len(raw):
            raise _bad("$jsonSchema keyword 'required' array cannot contain duplicate values")
        required = list(raw)
    min_props = _non_negative_int("minProperties", schema["minProperties"]) if "minProperties" in schema else None
    max_props = _non_negative_int("maxProperties", schema["maxProperties"]) if "maxProperties" in schema else None
    dependencies: dict[str, Validator] = {}
    if "dependencies" in schema:
        raw = schema["dependencies"]
        if not isinstance(raw, Mapping):
            raise _bad("$jsonSchema keyword 'dependencies' must be an object")
        for name, dep in raw.items():
            if isinstance(dep, list):
                dependencies[name] = _requires_fields(list(dep))
            else:
                dependencies[name] = _sub_schema("dependencies", dep)

    if not (properties or patterns or additional is not None or required or dependencies
            or min_props is not None or max_props is not None):
        return

    def check_object(value: Any) -> bool:
        if not isinstance(value, Mapping):
            return True
        for name in required:
            if name not in value:
                return False
        if min_props is not None and len(value) < min_props:
            return False
        if max_props is not None and len(value) > max_props:
            return False
        for name, field_value in value.items():
            matched = False
            if name in properties:
                matched = True
                if not properties[name](field_value):
                    return False
            for pattern, validator in patterns:
                if pattern.search(name):
                    matched = True
                    if not validator(field_value):
                        return False
            if not matched and additional is not None:
                if additional is False:
                    return False
                if callable(additional) and not additional(field_value):
                    return False
        for name, dependency in dependencies.items():
            if name in value and not dependency(value):
                return False
        return True

    checks.append(check_object)


def _requires_fields(needed: list[str]) -> Validator:
    return lambda doc: all(name in doc for name in needed)


def _add_array_checks(schema: Mapping[str, Any], checks: list[Validator]) -> None:
    items_all: Validator | None = None
    items_each: list[Validator] | None = None
    if "items" in schema:
        raw = schema["items"]
        if isinstance(raw, list):
            items_each = [_sub_schema("items", s) for s in raw]
        else:
            items_all = _sub_schema("items", raw)
    additional: Validator | bool | None = None
    if "additionalItems" in schema:
        raw = schema["additionalItems"]
        additional = raw if isinstance(raw, bool) else _sub_schema("additionalItems", raw)
    min_items = _non_negative_int("minItems", schema["minItems"]) if "minItems" in schema else None
    max_items = _non_negative_int("maxItems", schema["maxItems"]) if "maxItems" in schema else None
    unique = schema.get("uniqueItems", False)
    if "uniqueItems" in schema and not isinstance(unique, bool):
        raise _bad("$jsonSchema keyword 'uniqueItems' must be a boolean")

    if items_all is None and items_each is None and min_items is None and max_items is None and not unique:
        return

    def check_array(value: Any) -> bool:
        if not isinstance(value, list):
            return True
        if min_items is not None and len(value) < min_items:
            return False
        if max_items is not None and len(value) > max_items:
            return False
        if items_all is not None and not all(items_all(v) for v in value):
            return False
        if items_each is not None:
            for position, element in enumerate(value):
                if position < len(items_each):
                    if not items_each[position](element):
                        return False
                elif additional is False:
                    return False
                elif callable(additional) and not additional(element):
                    return False
        if unique:
            for i, a in enumerate(value):
                for b in value[i + 1 :]:
                    if values_equal(a, b):
                        return False
        return True

    checks.append(check_array)


def _number(keyword: str, raw: Any) -> float | int:
    if not _is_number(raw):
        raise _bad(f"$jsonSchema keyword '{keyword}' must be a number")
    return raw  # type: ignore[no-any-return]


def _add_number_checks(schema: Mapping[str, Any], checks: list[Validator]) -> None:
    for keyword in ("exclusiveMinimum", "exclusiveMaximum"):
        if keyword in schema:
            if not isinstance(schema[keyword], bool):
                raise _bad(f"$jsonSchema keyword '{keyword}' must be a boolean")
            bound = "minimum" if keyword == "exclusiveMinimum" else "maximum"
            if bound not in schema:
                raise _bad(f"$jsonSchema keyword '{bound}' must be a present if {keyword} is present")
    if "minimum" in schema:
        low = _number("minimum", schema["minimum"])
        exclusive = bool(schema.get("exclusiveMinimum", False))
        checks.append(
            lambda v: not _is_number(v) or (not is_nan(v) and (_num(v) > _num(low) if exclusive else _num(v) >= _num(low)))
        )
    if "maximum" in schema:
        high = _number("maximum", schema["maximum"])
        exclusive_max = bool(schema.get("exclusiveMaximum", False))
        checks.append(
            lambda v: not _is_number(v) or (not is_nan(v) and (_num(v) < _num(high) if exclusive_max else _num(v) <= _num(high)))
        )
    if "multipleOf" in schema:
        factor = _number("multipleOf", schema["multipleOf"])
        if _num(factor) <= 0:
            raise _bad("$jsonSchema keyword 'multipleOf' must have a positive value")
        checks.append(lambda v: not _is_number(v) or _is_multiple(v, factor))


def _is_multiple(value: Any, factor: Any) -> bool:
    if not is_finite(value):
        return False
    x, y = _num(value), _num(factor)
    if isinstance(x, int) and isinstance(y, int):
        return x % y == 0
    if isinstance(x, decimal.Decimal) or isinstance(y, decimal.Decimal):
        quotient = decimal.Decimal(x) / decimal.Decimal(y)
        return quotient == quotient.to_integral_value()
    return float(x / y).is_integer()


def _add_string_checks(schema: Mapping[str, Any], checks: list[Validator]) -> None:
    if "minLength" in schema:
        min_len = _non_negative_int("minLength", schema["minLength"])
        checks.append(lambda v: not isinstance(v, str) or len(v) >= min_len)
    if "maxLength" in schema:
        max_len = _non_negative_int("maxLength", schema["maxLength"])
        checks.append(lambda v: not isinstance(v, str) or len(v) <= max_len)
    if "pattern" in schema:
        raw = schema["pattern"]
        if not isinstance(raw, str):
            raise _bad("$jsonSchema keyword 'pattern' must be a string")
        pattern = re.compile(raw)
        checks.append(lambda v: not isinstance(v, str) or bool(pattern.search(v)))


def compile_json_schema(schema: Any) -> Callable[[Mapping[str, Any]], bool]:
    """Compile a top-level ``$jsonSchema`` argument into a document predicate."""
    if not isinstance(schema, Mapping):
        raise _bad("$jsonSchema must be an object")
    validator = compile_schema(schema)
    return lambda doc: validator(doc)
