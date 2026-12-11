"""The J03 query corpus: seeded documents and queries, compared against mongod.

The corpus is generated from a fixed seed, so it is identical on every run. mongod's
answers are recorded in ``tests/fixtures/query_corpus_mongod.json``. Re-record them after
changing the generator::

    python tests/query_corpus.py --record mongodb://localhost:27017

Recording uses a scratch database named ``jumonji_j03_corpus`` and drops it afterwards.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import random
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

SEED = 20261210
DOC_COUNT = 150
QUERY_COUNT = 4000
DB_NAME = "jumonji_j03_corpus"
COLLECTION = "corpus"
FIXTURE = Path(__file__).parent / "fixtures" / "query_corpus_mongod.json"

OBJECT_IDS = ["65a000000000000000000001", "65a000000000000000000002", "65b0000000000000000000ff"]
DATES = [
    datetime.datetime(2020, 1, 1),
    datetime.datetime(2021, 6, 15, 12, 30),
    datetime.datetime(1999, 12, 31, 23, 59, 59, 999000),
]
STRINGS = ["", "a", "abc", "ABC", "b", "hello world", "Zeta", "ñandú", "日本", "10", "1", "apple", "Apple pie"]
INTEGERS = [0, 1, -1, 2, 3, 5, 7, 10, 42, 100, -100, 2**31 - 1, 2**31, 2**40, -(2**40), 255, 6, 12]
DOUBLES = [0.0, -0.0, 1.0, 1.5, -2.5, 3.14, 1e10, 5.0, 7.5, 2.0, float("nan"), float("inf"), float("-inf")]
BYTES = [b"", b"\x00", b"\x01\x02", b"\xff", b"\x0f\xf0"]
REGEX_PATTERNS = ["^a", "b", "c$", "^A", "o", "^$", "[0-9]", "l+", "^h.*d$", "ñ", "^\\d+$", "e"]
FIELDS = ["a", "b", "c", "n", "s", "arr", "obj", "tags", "nested", "m"]
SUBKEYS = ["x", "y", "z", "a", "b"]
PATHS = [
    "a", "b", "c", "n", "s", "arr", "arr.0", "arr.1", "arr.x", "arr.y", "obj", "obj.x",
    "obj.y", "obj.y.z", "obj.x.0", "nested", "nested.a", "nested.b", "nested.0", "nested.0.a",
    "nested.a.x", "tags", "tags.0", "m", "missing", "a.b", "a.x", "b.0", "c.y.z", "_id",
]
TYPE_ALIASES = ["double", "string", "object", "array", "binData", "objectId", "bool", "date",
                "null", "regex", "int", "long", "number", "decimal", "timestamp", "minKey"]
TYPE_CODES = [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 16, 18, 19, -1, 127]


class Generator:
    """Builds documents and queries. ``object_id`` makes ObjectIds for either API."""

    def __init__(self, object_id: Callable[[str], Any]) -> None:
        self.rng = random.Random(SEED)
        self.object_id = object_id

    # ---- values

    def scalar(self) -> Any:
        rng = self.rng
        kind = rng.random()
        if kind < 0.08:
            return None
        if kind < 0.14:
            return rng.choice([True, False])
        if kind < 0.40:
            return rng.choice(INTEGERS)
        if kind < 0.55:
            return rng.choice(DOUBLES)
        if kind < 0.78:
            return rng.choice(STRINGS)
        if kind < 0.84:
            return rng.choice(DATES)
        if kind < 0.89:
            return self.object_id(rng.choice(OBJECT_IDS))
        if kind < 0.95:
            return rng.choice(BYTES)
        return re.compile(rng.choice(REGEX_PATTERNS), rng.choice([0, re.IGNORECASE]))

    def value(self, depth: int = 0) -> Any:
        roll = self.rng.random()
        if depth >= 2 or roll < 0.6:
            return self.scalar()
        if roll < 0.78:
            return self.subdocument(depth + 1)
        return [self.value(depth + 1) for _ in range(self.rng.randint(0, 4))]

    def subdocument(self, depth: int) -> dict[str, Any]:
        keys = self.rng.sample(SUBKEYS, self.rng.randint(0, 3))
        return {k: self.value(depth) for k in keys}

    def document(self, index: int) -> dict[str, Any]:
        rng = self.rng
        doc: dict[str, Any] = {"_id": index}
        for field in FIELDS:
            if rng.random() > 0.72:
                continue
            if field == "n":
                doc[field] = rng.choice(INTEGERS + DOUBLES) if rng.random() < 0.8 else self.value()
            elif field == "s":
                doc[field] = rng.choice(STRINGS) if rng.random() < 0.8 else self.value()
            elif field == "tags":
                doc[field] = rng.sample(STRINGS, rng.randint(0, 4))
            elif field == "arr":
                doc[field] = [self.value(1) for _ in range(rng.randint(0, 5))]
            elif field == "obj":
                doc[field] = self.subdocument(1)
            elif field == "nested":
                doc[field] = [self.subdocument(1) for _ in range(rng.randint(0, 3))]
            else:
                doc[field] = self.value()
        return doc

    # ---- query pieces

    def path(self) -> str:
        return self.rng.choice(PATHS)

    def number(self) -> Any:
        return self.rng.choice(INTEGERS + DOUBLES)

    def comparable(self) -> Any:
        roll = self.rng.random()
        if roll < 0.75:
            return self.scalar()
        if roll < 0.87:
            return self.subdocument(1)
        return [self.scalar() for _ in range(self.rng.randint(0, 2))]

    def regex(self) -> re.Pattern[str]:
        return re.compile(self.rng.choice(REGEX_PATTERNS), self.rng.choice([0, 0, re.IGNORECASE]))

    def operator_condition(self, depth: int) -> dict[str, Any]:
        rng = self.rng
        kind = rng.randrange(19)
        if kind == 0:
            return {rng.choice(["$eq", "$ne"]): self.comparable()}
        if kind in (1, 2):
            return {rng.choice(["$gt", "$gte", "$lt", "$lte"]): self.comparable()}
        if kind == 3:
            low, high = sorted([rng.choice(INTEGERS), rng.choice(INTEGERS)])
            return {rng.choice(["$gt", "$gte"]): low, rng.choice(["$lt", "$lte"]): high}
        if kind == 4:
            values = [self.regex() if rng.random() < 0.15 else self.comparable() for _ in range(rng.randint(0, 4))]
            return {rng.choice(["$in", "$nin"]): values}
        if kind == 5:
            return {"$exists": rng.choice([True, False, 0, 1])}
        if kind == 6:
            roll = rng.random()
            if roll < 0.45:
                return {"$type": rng.choice(TYPE_ALIASES)}
            if roll < 0.8:
                return {"$type": rng.choice(TYPE_CODES)}
            return {"$type": rng.sample(TYPE_ALIASES, rng.randint(1, 3))}
        if kind == 7:
            divisor = rng.choice([2, 3, 5, 7, -3, 2.5, 4.0])
            return {"$mod": [divisor, rng.choice([0, 1, -1, 2])]}
        if kind == 8:
            condition: dict[str, Any] = {"$regex": rng.choice(REGEX_PATTERNS)}
            if rng.random() < 0.5:
                condition["$options"] = rng.choice(["i", "m", "s", "x", "im", ""])
            return condition
        if kind == 9:
            inner = self.regex() if rng.random() < 0.3 else self.operator_condition(depth + 1)
            return {"$not": inner}
        if kind == 10:
            return {"$size": rng.choice([0, 1, 2, 3, 4])}
        if kind == 11:
            return {"$all": [self.scalar() for _ in range(rng.randint(0, 3))]}
        if kind == 12:
            return {"$all": [{"$elemMatch": self.elem_match_body(depth)} for _ in range(rng.randint(1, 2))]}
        if kind in (13, 14):
            return {"$elemMatch": self.elem_match_body(depth)}
        if kind == 15:
            operator = rng.choice(["$bitsAllSet", "$bitsAllClear", "$bitsAnySet", "$bitsAnyClear"])
            roll = rng.random()
            if roll < 0.4:
                mask: Any = rng.choice([0, 1, 2, 3, 5, 15, 255, 1024, 2**33])
            elif roll < 0.8:
                mask = rng.sample([0, 1, 2, 3, 4, 7, 8, 31, 63, 64], rng.randint(0, 3))
            else:
                mask = rng.choice(BYTES[1:])
            return {operator: mask}
        if kind == 16:
            return {"$ne": self.scalar(), "$exists": True}
        if kind == 17:
            return {"$in": [None, self.scalar()]}
        return self.invalid_condition()

    def invalid_condition(self) -> dict[str, Any]:
        return self.rng.choice([
            {"$bogus": 1},
            {"$in": 5},
            {"$size": -1},
            {"$size": 1.5},
            {"$size": "a"},
            {"$mod": [0, 1]},
            {"$mod": [1]},
            {"$mod": [1, 2, 3]},
            {"$type": "bogus"},
            {"$type": 100},
            {"$regex": 5},
            {"$regex": "a", "$options": "q"},
            {"$options": "i"},
            {"$not": 5},
            {"$not": {}},
            {"$all": 5},
            {"$elemMatch": 5},
            {"$bitsAllSet": -1},
            {"$bitsAnySet": "x"},
            {"$bitsAllClear": [-1]},
            {"$exists": True, "$bogus": 2},
            {"$in": [{"$gt": 1}]},
        ])

    def elem_match_body(self, depth: int) -> dict[str, Any]:
        if self.rng.random() < 0.5:
            return self.operator_condition(depth + 1)
        return self.query(depth + 1, max_fields=2, element=True)

    def field_condition(self, depth: int) -> Any:
        rng = self.rng
        roll = rng.random()
        if roll < 0.25:
            return self.comparable()
        if roll < 0.32:
            return self.regex()
        return self.operator_condition(depth)

    # ---- $expr

    def expr_operand(self) -> Any:
        rng = self.rng
        roll = rng.random()
        if roll < 0.55:
            return "$" + rng.choice(["n", "a", "b", "s", "obj.x", "arr", "m", "missing", "c"])
        if roll < 0.9:
            return self.scalar()
        return {"$literal": rng.choice(["$n", "$x"])}

    def expression(self, depth: int = 0) -> Any:
        rng = self.rng
        kind = rng.randrange(14 if depth < 2 else 3)
        if kind == 0:
            return {rng.choice(["$eq", "$ne", "$gt", "$gte", "$lt", "$lte"]): [self.expr_operand(), self.expr_operand()]}
        if kind == 1:
            return {"$cmp": [self.expr_operand(), self.expr_operand()]}
        if kind == 2:
            return self.expr_operand()
        if kind == 3:
            return {rng.choice(["$and", "$or"]): [self.expression(depth + 1) for _ in range(rng.randint(1, 3))]}
        if kind == 4:
            return {"$not": [self.expression(depth + 1)]}
        if kind == 5:
            guard = {"$in": [{"$type": "$n"}, ["int", "long", "double"]]}
            op = rng.choice(["$add", "$subtract", "$multiply", "$abs", "$floor", "$ceil", "$trunc"])
            if op in ("$abs", "$floor", "$ceil", "$trunc"):
                body: Any = {op: "$n"}
            elif op == "$subtract":
                body = {op: ["$n", rng.choice(INTEGERS)]}
            else:
                body = {op: ["$n", rng.choice([1, 2, 0.5, -3])]}
            return {rng.choice(["$gt", "$lt", "$eq"]): [{"$cond": [guard, body, None]}, rng.choice(INTEGERS)]}
        if kind == 6:
            divisor = rng.choice([2, 3, 0.5, 4])
            guard = {"$in": [{"$type": "$n"}, ["int", "long", "double"]]}
            op = rng.choice(["$divide", "$mod"])
            return {"$eq": [{"$cond": {"if": guard, "then": {op: ["$n", divisor]}, "else": "skip"}}, rng.choice([0, 1, 0.5, 2.5, "skip"])]}
        if kind == 7:
            guard = {"$isArray": "$" + rng.choice(["arr", "tags", "nested", "a"])}
            target = guard["$isArray"]
            return {rng.choice(["$gt", "$eq", "$lte"]): [{"$cond": [guard, {"$size": target}, -1]}, rng.randint(-1, 4)]}
        if kind == 8:
            return {"$eq": [{"$ifNull": ["$" + rng.choice(["a", "b", "missing", "m"]), "dflt"]}, rng.choice(["dflt", None, 1, "a"])]}
        if kind == 9:
            return {"$in": [self.expr_operand(), [self.scalar() for _ in range(rng.randint(0, 3))]]}
        if kind == 10:
            return {"$eq": [{"$type": self.expr_operand()}, rng.choice(["missing", "null", "string", "int", "double", "array", "object", "long", "bool"])]}
        if kind == 11:
            guard = {"$eq": [{"$type": "$s"}, "string"]}
            op = rng.choice(["$toUpper", "$toLower", "$strLenCP", "$concat"])
            body = {op: ["$s", "!"]} if op == "$concat" else {op: "$s"}
            return {rng.choice(["$eq", "$gt"]): [{"$cond": [guard, body, None]}, rng.choice(["ABC", "abc", 3, 0, "a!", "B"])]}
        if kind == 12:
            guard = {"$isArray": "$arr"}
            return {"$eq": [{"$cond": [guard, {"$arrayElemAt": ["$arr", rng.choice([0, 1, -1, 5])]}, "none"]}, self.scalar()]}
        return {rng.choice(["$gt", "$lt"]): [{rng.choice(["$max", "$min", "$sum", "$avg"]): ["$n", "$a", rng.choice(INTEGERS)]}, rng.choice(INTEGERS)]}

    # ---- $jsonSchema

    def schema(self, depth: int = 0) -> dict[str, Any]:
        rng = self.rng
        schema: dict[str, Any] = {}
        if rng.random() < 0.5:
            if rng.random() < 0.6:
                choice = rng.choice(["int", "long", "double", "number", "string", "object", "array", "bool", "null", "date", "objectId", "binData", "regex"])
                schema["bsonType"] = choice if rng.random() < 0.8 else [choice, "null"]
            else:
                schema["type"] = rng.choice(["object", "array", "number", "boolean", "string", "null"])
        if rng.random() < 0.3:
            schema["minimum"] = rng.choice(INTEGERS)
            if rng.random() < 0.3:
                schema["exclusiveMinimum"] = True
        if rng.random() < 0.2:
            schema["maximum"] = rng.choice(INTEGERS)
        if rng.random() < 0.15:
            schema["multipleOf"] = rng.choice([2, 3, 0.5])
        if rng.random() < 0.2:
            schema["minLength"] = rng.randint(0, 4)
        if rng.random() < 0.15:
            schema["maxLength"] = rng.randint(0, 6)
        if rng.random() < 0.15:
            schema["pattern"] = rng.choice(REGEX_PATTERNS)
        if rng.random() < 0.15:
            schema["enum"] = [self.scalar() for _ in range(rng.randint(1, 3))]
        if rng.random() < 0.2:
            schema["minItems"] = rng.randint(0, 3)
        if rng.random() < 0.1:
            schema["maxItems"] = rng.randint(0, 3)
        if rng.random() < 0.1:
            schema["uniqueItems"] = True
        if depth < 2 and rng.random() < 0.15:
            schema["items"] = self.schema(depth + 1)
        if depth < 2 and rng.random() < 0.35:
            props = rng.sample(FIELDS if depth == 0 else SUBKEYS, rng.randint(1, 3))
            schema["properties"] = {p: self.schema(depth + 1) for p in props}
            if rng.random() < 0.3:
                schema["required"] = rng.sample(props, 1)
            if rng.random() < 0.15:
                schema["additionalProperties"] = rng.choice([True, False, {"bsonType": "string"}])
        if depth < 2 and rng.random() < 0.08:
            schema[rng.choice(["anyOf", "allOf", "oneOf"])] = [self.schema(depth + 1) for _ in range(2)]
        if depth < 2 and rng.random() < 0.05:
            schema["not"] = self.schema(depth + 1)
        if depth < 2 and rng.random() < 0.05:
            schema["minProperties"] = rng.randint(0, 4)
        if depth == 0 and rng.random() < 0.03:
            schema[rng.choice(["format", "$ref", "default", "bogusKeyword"])] = "x"
        return schema

    # ---- queries

    def query(self, depth: int = 0, max_fields: int = 3, element: bool = False) -> dict[str, Any]:
        rng = self.rng
        query: dict[str, Any] = {}
        for _ in range(rng.randint(1, max_fields)):
            roll = rng.random()
            if depth < 2 and roll < 0.10:
                query[rng.choice(["$and", "$or", "$nor"])] = [self.query(depth + 1, 2, element) for _ in range(rng.randint(1, 3))]
            elif not element and depth == 0 and roll < 0.18:
                query["$expr"] = self.expression()
            elif not element and depth == 0 and roll < 0.24:
                query["$jsonSchema"] = self.schema()
            elif roll < 0.25:
                query["$comment"] = "corpus"
            else:
                path = rng.choice(SUBKEYS) if element else self.path()
                query[path] = self.field_condition(depth)
        return query


def build(object_id: Callable[[str], Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    generator = Generator(object_id)
    docs = [generator.document(i) for i in range(DOC_COUNT)]
    queries = [generator.query() for _ in range(QUERY_COUNT)]
    return docs, queries


def fingerprint(docs: list[Any], queries: list[Any]) -> str:
    text = repr(docs) + repr(queries)
    return hashlib.sha256(text.encode()).hexdigest()


def run(collection: Any, query: dict[str, Any]) -> list[Any]:
    """Run one query. Returns ``["ok", sorted ids]`` or ``["error", code]``."""
    try:
        ids = sorted(doc["_id"] for doc in collection.find(query, {"_id": 1}))
    except Exception as exc:  # noqa: BLE001 - errors are part of the observed result
        code = getattr(exc, "code", None)
        if code is None:
            return ["exception", type(exc).__name__]
        return ["error", code]
    return ["ok", ids]


def record(uri: str) -> None:
    import bson
    import pymongo

    docs, queries = build(bson.ObjectId)
    client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=3000)
    client.drop_database(DB_NAME)
    try:
        collection = client[DB_NAME][COLLECTION]
        collection.insert_many(docs)
        results = [run(collection, q) for q in queries]
        version = client.server_info()["version"]
    finally:
        client.drop_database(DB_NAME)
        client.close()
    import jumonji

    jdocs, jqueries = build(jumonji.ObjectId)
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(
        json.dumps(
            {
                "server_version": version,
                "seed": SEED,
                "fingerprint": fingerprint(jdocs, jqueries),
                "results": results,
            },
            separators=(",", ":"),
        )
    )
    print(f"recorded {len(results)} results from mongod {version} to {FIXTURE}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--record":
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        record(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(2)
