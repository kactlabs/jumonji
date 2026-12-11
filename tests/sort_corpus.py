"""The J04 sort corpus: seeded documents and sorts, compared byte for byte with mongod.

Every query sorts (and often filters) a collection whose documents mix every supported
BSON type, including int, Int64, double and Decimal128 values that compare equal. Each
sort ends with an ``_id`` tiebreaker so the order is fully defined, because mongod does
not define the order of ties. A result is the ordered ``_id`` list plus a SHA-256 of the
BSON encoding of every returned document, so value types, field order and NaN or -0
payloads must match exactly.

Re-record mongod's answers after changing the generator::

    python tests/sort_corpus.py --record mongodb://localhost:27017
"""

from __future__ import annotations

import datetime
import hashlib
import json
import random
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

SEED = 4042026
DOC_COUNT = 160
QUERY_COUNT = 2500
DB_NAME = "jumonji_j04_corpus"
COLLECTION = "corpus"
FIXTURE = Path(__file__).parent / "fixtures" / "sort_corpus_mongod.json"

INTS = [0, 1, -1, 2, 5, 7, 2**31 - 1, -(2**31), 2**31, 2**53, 2**53 + 1, 2**62, -(2**62)]
INT64S = [0, 1, -1, 5, 7, 2**53 + 1, 2**63 - 1, -(2**63)]
DOUBLES = [0.0, -0.0, 1.0, 0.1, 1.1, 2.5, 5.0, -1.5, 7.0, 2.0**53, 1e300, -1e-300,
           float("nan"), float("inf"), float("-inf")]
DECIMALS = ["0", "-0", "1", "1.0", "1.00", "0.1", "1.1", "2.5", "5", "-1.5", "7",
            "9007199254740993", "1E+3", "NaN", "Infinity", "-Infinity", "-0.000",
            "1E-6143", "9.999999999999999999999999999999999E+6144", "0.1000000000000000055511151231257827"]
STRINGS = ["", "a", "B", "b", "ab", "abc", "ñ", "Z", "日本", "a\u0000b"]
DATES = [datetime.datetime(1970, 1, 1), datetime.datetime(1969, 12, 31, 23, 59, 59, 999000),
         datetime.datetime(2024, 2, 29, 12)]
OIDS = ["000000000000000000000000", "65a000000000000000000001", "ffffffffffffffffffffffff"]
BYTES = [b"", b"\x00", b"\x01", b"\x02", b"\x01\x00", b"\xff\xff"]
REGEXES = [("a", 0), ("a", re.IGNORECASE), ("a", re.IGNORECASE | re.MULTILINE), ("b", 0), ("", 0)]
# Timestamp(0, 0) is excluded: mongod replaces it with the current time on insert, so
# its stored value is not deterministic (Jumonji does the same; see test_api.py).
TIMESTAMPS = [(1, 1), (1, 2), (2, 0), (0, 5)]
SORT_PATHS = ["v", "w", "s", "a", "a.b", "a.0", "a.0.b", "p", "p.0", "p.1", "nested",
              "nested.x", "nested.y.z", "missing", "_id"]


def jumonji_api() -> Any:
    import jumonji

    return SimpleNamespace(
        ObjectId=jumonji.ObjectId, Int64=jumonji.Int64, Decimal128=jumonji.Decimal128,
        MinKey=jumonji.MinKey, MaxKey=jumonji.MaxKey, Timestamp=jumonji.Timestamp,
    )


def bson_api() -> Any:
    import bson

    return SimpleNamespace(
        ObjectId=bson.ObjectId, Int64=bson.Int64, Decimal128=bson.Decimal128,
        MinKey=bson.MinKey, MaxKey=bson.MaxKey, Timestamp=bson.Timestamp,
    )


class Generator:
    def __init__(self, api: Any) -> None:
        self.rng = random.Random(SEED)
        self.api = api

    def number(self) -> Any:
        rng, api = self.rng, self.api
        kind = rng.randrange(4)
        if kind == 0:
            return rng.choice(INTS)
        if kind == 1:
            return api.Int64(rng.choice(INT64S))
        if kind == 2:
            return rng.choice(DOUBLES)
        return api.Decimal128(rng.choice(DECIMALS))

    def scalar(self) -> Any:
        rng, api = self.rng, self.api
        roll = rng.random()
        if roll < 0.45:
            return self.number()
        if roll < 0.52:
            return None
        if roll < 0.57:
            return rng.choice([True, False])
        if roll < 0.68:
            return rng.choice(STRINGS)
        if roll < 0.73:
            return rng.choice(DATES)
        if roll < 0.78:
            return api.ObjectId(rng.choice(OIDS))
        if roll < 0.84:
            return rng.choice(BYTES)
        if roll < 0.88:
            pattern, flags = rng.choice(REGEXES)
            return re.compile(pattern, flags)
        if roll < 0.93:
            return api.Timestamp(*rng.choice(TIMESTAMPS))
        return rng.choice([api.MinKey(), api.MaxKey()])

    def value(self, depth: int = 0) -> Any:
        roll = self.rng.random()
        if depth >= 2 or roll < 0.55:
            return self.scalar()
        if roll < 0.75:
            keys = self.rng.sample(["x", "y", "z", "b"], self.rng.randint(0, 3))
            return {k: self.value(depth + 1) for k in keys}
        return [self.value(depth + 1) for _ in range(self.rng.randint(0, 3))]

    def array_of_docs(self) -> Any:
        rng = self.rng
        roll = rng.random()
        if roll < 0.1:
            return []
        if roll < 0.2:
            return self.scalar()
        items: list[Any] = []
        for _ in range(rng.randint(1, 3)):
            pick = rng.random()
            if pick < 0.6:
                items.append({"b": self.value(1)} if rng.random() < 0.8 else {})
            elif pick < 0.75:
                items.append({"b": [self.scalar() for _ in range(rng.randint(0, 2))]})
            elif pick < 0.9:
                items.append(self.scalar())
            else:
                items.append([{"b": self.scalar()}])
        return items

    def document(self, index: int) -> dict[str, Any]:
        rng = self.rng
        doc: dict[str, Any] = {"_id": index}
        if rng.random() < 0.85:
            doc["v"] = self.value()
        if rng.random() < 0.85:
            doc["w"] = self.number() if rng.random() < 0.85 else self.scalar()
        if rng.random() < 0.7:
            doc["s"] = rng.choice(STRINGS) if rng.random() < 0.8 else self.scalar()
        if rng.random() < 0.7:
            doc["a"] = self.array_of_docs()
        if rng.random() < 0.7:
            doc["p"] = [self.value(1) for _ in range(rng.randint(0, 3))] if rng.random() < 0.85 else self.scalar()
        if rng.random() < 0.6:
            nested: dict[str, Any] = {}
            if rng.random() < 0.8:
                nested["x"] = self.value(1)
            if rng.random() < 0.5:
                nested["y"] = {"z": self.scalar()} if rng.random() < 0.7 else self.scalar()
            doc["nested"] = nested
        if index in (7, 91):
            # numeric field names inside an array make positional sorts ambiguous (16746)
            doc["p"] = [{"0": self.scalar()}, self.scalar()]
        return doc

    def filter(self) -> dict[str, Any]:
        rng = self.rng
        roll = rng.random()
        if roll < 0.45:
            return {}
        field = rng.choice(["w", "v", "nested.x", "a.b"])
        if roll < 0.75:
            return {field: {rng.choice(["$gt", "$gte", "$lt", "$lte"]): self.number()}}
        if roll < 0.85:
            return {field: self.number()}
        if roll < 0.92:
            return {field: {"$in": [self.number() for _ in range(rng.randint(1, 3))]}}
        return {field: {"$type": rng.choice(["int", "long", "double", "decimal", "number", "minKey", "timestamp"])}}

    def query(self) -> dict[str, Any]:
        rng = self.rng
        if rng.random() < 0.03:
            sort: list[tuple[str, int]] = [("$natural", rng.choice([1, -1]))]
        else:
            fields = rng.sample(SORT_PATHS, rng.choice([1, 1, 1, 2, 2, 3]))
            sort = [(f, rng.choice([1, -1])) for f in fields]
            if all(f != "_id" for f, _ in sort):
                sort.append(("_id", 1))
        query: dict[str, Any] = {"filter": self.filter(), "sort": sort}
        if rng.random() < 0.25:
            query["limit"] = rng.randint(1, 12)
        if rng.random() < 0.15:
            query["skip"] = rng.randint(1, 30)
        return query


def build(api: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    generator = Generator(api)
    docs = [generator.document(i) for i in range(DOC_COUNT)]
    queries = [generator.query() for _ in range(QUERY_COUNT)]
    return docs, queries


def fingerprint(docs: list[Any], queries: list[Any]) -> str:
    return hashlib.sha256((repr(docs) + repr(queries)).encode()).hexdigest()


def to_bson_types(value: Any) -> Any:
    """Convert Jumonji BSON values to ``bson`` package values (for byte comparison)."""
    import bson

    import jumonji

    if isinstance(value, dict):
        return {k: to_bson_types(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_bson_types(v) for v in value]
    if isinstance(value, jumonji.Int64):
        return bson.Int64(int(value))
    if isinstance(value, jumonji.Decimal128):
        return bson.Decimal128.from_bid(value.bid)
    if isinstance(value, jumonji.ObjectId):
        return bson.ObjectId(value.binary)
    if isinstance(value, jumonji.MinKey):
        return bson.MinKey()
    if isinstance(value, jumonji.MaxKey):
        return bson.MaxKey()
    if isinstance(value, jumonji.Timestamp):
        return bson.Timestamp(value.time, value.inc)
    return value


def run(collection: Any, query: dict[str, Any], convert: bool) -> list[Any]:
    """Run one query: ``["ok", ids, sha256 of BSON]`` or ``["error", code]``."""
    import bson

    try:
        cursor = collection.find(query["filter"]).sort(query["sort"])
        if "skip" in query:
            cursor = cursor.skip(query["skip"])
        if "limit" in query:
            cursor = cursor.limit(query["limit"])
        docs = list(cursor)
    except Exception as exc:  # noqa: BLE001 - errors are part of the observed result
        code = getattr(exc, "code", None)
        return ["error", code] if code is not None else ["exception", type(exc).__name__]
    digest = hashlib.sha256()
    for doc in docs:
        digest.update(bson.encode(to_bson_types(doc) if convert else doc))
    return ["ok", [doc["_id"] for doc in docs], digest.hexdigest()]


def record(uri: str) -> None:
    import pymongo

    docs, queries = build(bson_api())
    client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=3000)
    client.drop_database(DB_NAME)
    try:
        collection = client[DB_NAME][COLLECTION]
        collection.insert_many(docs)
        results = [run(collection, q, convert=False) for q in queries]
        version = client.server_info()["version"]
    finally:
        client.drop_database(DB_NAME)
        client.close()
    jdocs, jqueries = build(jumonji_api())
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps({
        "server_version": version,
        "seed": SEED,
        "fingerprint": fingerprint(jdocs, jqueries),
        "results": results,
    }, separators=(",", ":")))
    print(f"recorded {len(results)} results from mongod {version} to {FIXTURE}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--record":
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        record(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(2)
