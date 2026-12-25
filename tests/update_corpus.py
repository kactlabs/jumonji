"""The J05 update corpus: seeded update cases compared with mongod.

Each case inserts a few documents, runs one update (``update_one``, ``update_many`` or an
upsert) and records what a caller can observe: the result counts, or the error code and
message, plus the BSON bytes of every document left in the collection. ``$currentDate``
values and generated upsert ``_id``s are normalised because they are not deterministic.

Re-record mongod's answers after changing the generator::

    python tests/update_corpus.py --record mongodb://localhost:27017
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

SEED = 5052026
CASE_COUNT = 3000
DB_NAME = "jumonji_j05_corpus"
COLLECTION = "corpus"
FIXTURE = Path(__file__).parent / "fixtures" / "update_corpus_mongod.json"

INTS = [0, 1, -1, 2, 3, 5, 10, 2**31 - 1, -(2**31), 2**40]
DOUBLES = [0.0, 1.5, -2.5, 2.0, 0.1, float("nan"), float("inf")]
DECIMALS = ["0", "1", "2.5", "-1", "0.1"]
STRINGS = ["", "a", "b", "abc", "x", "ñ", "B"]
DATES = [datetime.datetime(2020, 1, 1), datetime.datetime(1999, 5, 6, 7, 8, 9)]
OIDS = ["65a000000000000000000001", "65a000000000000000000002"]
NOW_CUTOFF = datetime.datetime(2025, 6, 1)

FIELD_PATHS = ["a", "n", "s", "arr", "docs", "nested", "nested.x", "nested.y.z", "new", "new.sub",
               "arr.0", "arr.4", "docs.0.b", "docs.1.c", "tags", "nested.y", "_id", "n.x", "s.0"]
POSITIONAL_PATHS = ["arr.$", "docs.$.b", "docs.$.c", "tags.$", "arr.$[]", "docs.$[].b", "tags.$[]",
                    "arr.$[e]", "docs.$[d].b", "docs.$[d].c", "tags.$[t]", "docs.$[d].c.$[]",
                    "docs.$[].c.$[e]", "a.$[]", "missing.$[]", "nested.x.$[e]"]
ARRAY_PATHS = ["arr", "tags", "docs", "a", "new", "nested.x", "docs.0.c", "arr.$", "docs.$[].c",
               "tags.$[]", "docs.$[d].c", "s", "missing"]


def jumonji_api() -> Any:
    import jumonji

    return SimpleNamespace(ObjectId=jumonji.ObjectId, Int64=jumonji.Int64, Decimal128=jumonji.Decimal128)


def bson_api() -> Any:
    import bson

    return SimpleNamespace(ObjectId=bson.ObjectId, Int64=bson.Int64, Decimal128=bson.Decimal128)


class Generator:
    def __init__(self, api: Any) -> None:
        self.rng = random.Random(SEED)
        self.api = api

    # ---- values

    def number(self) -> Any:
        rng, api = self.rng, self.api
        kind = rng.randrange(4)
        if kind == 0:
            return rng.choice(INTS)
        if kind == 1:
            return api.Int64(rng.choice(INTS))
        if kind == 2:
            return rng.choice(DOUBLES)
        return api.Decimal128(rng.choice(DECIMALS))

    def scalar(self) -> Any:
        rng = self.rng
        roll = rng.random()
        if roll < 0.45:
            return self.number()
        if roll < 0.7:
            return rng.choice(STRINGS)
        if roll < 0.78:
            return None
        if roll < 0.84:
            return rng.choice([True, False])
        if roll < 0.9:
            return rng.choice(DATES)
        if roll < 0.95:
            return self.api.ObjectId(rng.choice(OIDS))
        return re.compile(rng.choice(["^a", "b"]))

    def value(self, depth: int = 0) -> Any:
        roll = self.rng.random()
        if depth >= 2 or roll < 0.6:
            return self.scalar()
        if roll < 0.8:
            return {k: self.value(depth + 1) for k in self.rng.sample(["x", "b", "c", "z"], self.rng.randint(0, 2))}
        return [self.value(depth + 1) for _ in range(self.rng.randint(0, 3))]

    def subdoc(self) -> dict[str, Any]:
        rng = self.rng
        doc: dict[str, Any] = {}
        if rng.random() < 0.8:
            doc["b"] = self.scalar() if rng.random() < 0.8 else [self.scalar() for _ in range(rng.randint(0, 2))]
        if rng.random() < 0.5:
            doc["c"] = [self.scalar() for _ in range(rng.randint(0, 3))] if rng.random() < 0.7 else self.scalar()
        return doc

    def document(self, _id: int) -> dict[str, Any]:
        rng = self.rng
        doc: dict[str, Any] = {"_id": _id}
        if rng.random() < 0.7:
            doc["a"] = self.value()
        if rng.random() < 0.8:
            doc["n"] = self.number() if rng.random() < 0.85 else self.scalar()
        if rng.random() < 0.6:
            doc["s"] = rng.choice(STRINGS)
        if rng.random() < 0.75:
            doc["arr"] = [self.scalar() for _ in range(rng.randint(0, 4))]
        if rng.random() < 0.7:
            doc["docs"] = [self.subdoc() if rng.random() < 0.85 else self.scalar() for _ in range(rng.randint(0, 3))]
        if rng.random() < 0.5:
            doc["tags"] = rng.sample(STRINGS, rng.randint(0, 3))
        if rng.random() < 0.5:
            nested: dict[str, Any] = {"x": self.value(1)}
            if rng.random() < 0.5:
                nested["y"] = {"z": self.scalar()}
            doc["nested"] = nested
        return doc

    # ---- update arguments

    def operator_argument(self, operator: str, path: str) -> Any:
        rng = self.rng
        if operator in ("$set", "$setOnInsert", "$min", "$max"):
            return self.value()
        if operator == "$unset":
            return ""
        if operator in ("$inc", "$mul"):
            return self.number() if rng.random() < 0.92 else "x"
        if operator == "$currentDate":
            return rng.choice([True, {"$type": "date"}, {"$type": "timestamp"}, {"$type": "bad"}, 5])
        if operator == "$bit":
            op = rng.choice(["and", "or", "xor", "xor", "not"]) if rng.random() < 0.95 else "and"
            operand = rng.choice([1, 3, 6, 255, -1, self.api.Int64(5), 1.5])
            return {op: operand}
        if operator == "$pop":
            return rng.choice([1, -1, 1, -1, 2, "x"])
        if operator == "$pullAll":
            return [self.scalar() for _ in range(rng.randint(0, 3))] if rng.random() < 0.9 else 5
        if operator == "$push":
            roll = rng.random()
            if roll < 0.4:
                return self.value()
            modifiers: dict[str, Any] = {"$each": [self.scalar() for _ in range(rng.randint(0, 3))]}
            if rng.random() < 0.4:
                modifiers["$position"] = rng.choice([0, 1, -1, 10, -10])
            if rng.random() < 0.4:
                modifiers["$slice"] = rng.choice([0, 1, 2, -1, -2, 10])
            if rng.random() < 0.35:
                modifiers["$sort"] = rng.choice([1, -1, {"b": 1}, {"b": -1, "c": 1}])
            if rng.random() < 0.04:
                modifiers["$bogus"] = 1
            if rng.random() < 0.03:
                modifiers["$each"] = 5
            return modifiers
        if operator == "$addToSet":
            if rng.random() < 0.5:
                return self.value()
            return {"$each": [self.scalar() for _ in range(rng.randint(0, 3))]} if rng.random() < 0.95 else {"$each": 3}
        if operator == "$pull":
            roll = rng.random()
            if roll < 0.35:
                return self.scalar()
            if roll < 0.6:
                return {rng.choice(["$gt", "$lt", "$in", "$ne", "$gte"]): (
                    [self.scalar() for _ in range(2)] if rng.random() < 0.3 else self.number())}
            if roll < 0.75:
                return re.compile(rng.choice(["^a", "b"]))
            return {"b": self.scalar()} if rng.random() < 0.7 else {"b": {"$exists": True}}
        if operator == "$rename":
            return rng.choice(["renamed", "nested.r", "a", "n", "arr.0", "docs.x", path, "x.y", 5])
        raise AssertionError(operator)

    def update(self) -> tuple[dict[str, Any], set[str]]:
        rng = self.rng
        update: dict[str, Any] = {}
        identifiers: set[str] = set()
        for _ in range(rng.choice([1, 1, 1, 2, 2, 3])):
            operator = rng.choice([
                "$set", "$set", "$unset", "$inc", "$mul", "$min", "$max", "$rename",
                "$currentDate", "$setOnInsert", "$bit", "$push", "$push", "$addToSet",
                "$addToSet", "$pop", "$pull", "$pull", "$pullAll",
            ])
            fields: dict[str, Any] = update.setdefault(operator, {})
            for _ in range(rng.choice([1, 1, 2])):
                if operator in ("$push", "$addToSet", "$pop", "$pull", "$pullAll"):
                    path = rng.choice(ARRAY_PATHS)
                elif operator == "$rename":
                    path = rng.choice(["a", "n", "s", "nested.x", "missing", "arr", "docs.b", "nested.y.z"])
                elif rng.random() < 0.3:
                    path = rng.choice(POSITIONAL_PATHS)
                else:
                    path = rng.choice(FIELD_PATHS)
                fields[path] = self.operator_argument(operator, path)
                identifiers.update(re.findall(r"\$\[([a-z]+)\]", path))
        if rng.random() < 0.02:
            update[rng.choice(["$bogus", "$set"])] = 5
        return update, identifiers

    def array_filters(self, identifiers: set[str]) -> list[dict[str, Any]] | None:
        rng = self.rng
        if not identifiers and rng.random() < 0.95:
            return None
        filters: list[dict[str, Any]] = []
        for identifier in sorted(identifiers):
            if rng.random() < 0.04:
                continue  # missing filter -> error
            roll = rng.random()
            if identifier == "d":
                filters.append(rng.choice([{"d.b": self.scalar()}, {"d.b": {"$exists": True}},
                                           {"d.b": {"$gt": self.number()}}, {"d.c": {"$size": 1}}]))
            elif roll < 0.5:
                filters.append({identifier: self.scalar()})
            else:
                filters.append({identifier: {rng.choice(["$gt", "$lte", "$ne", "$in"]): (
                    [self.scalar(), self.scalar()] if rng.random() < 0.3 else self.number())}})
        if rng.random() < 0.05:
            filters.append(rng.choice([{"unused": 1}, {"X": 1}, {"e": 1, "f": 2}]))
        return filters

    def filter(self) -> dict[str, Any]:
        rng = self.rng
        roll = rng.random()
        if roll < 0.3:
            return {}
        if roll < 0.45:
            return {"_id": rng.randrange(5)}
        if roll < 0.6:
            return {"arr": self.scalar()}
        if roll < 0.7:
            return {"arr": {rng.choice(["$gt", "$lt", "$gte"]): self.number()}}
        if roll < 0.8:
            return {"docs.b": self.scalar()}
        if roll < 0.87:
            return {"docs": {"$elemMatch": {"b": {"$exists": True}}}}
        if roll < 0.93:
            return {"tags": rng.choice(STRINGS)}
        return {"arr": self.scalar(), "tags": rng.choice(STRINGS)}

    def case(self) -> dict[str, Any]:
        rng = self.rng
        docs = [self.document(i) for i in range(rng.randint(1, 4))]
        update, identifiers = self.update()
        case: dict[str, Any] = {
            "docs": docs,
            "filter": self.filter(),
            "update": update,
            "mode": rng.choice(["one", "one", "many", "many", "upsert"]),
        }
        filters = self.array_filters(identifiers)
        if filters is not None:
            case["array_filters"] = filters
        if case["mode"] == "upsert" and rng.random() < 0.5:
            case["filter"] = rng.choice([{"_id": 99}, {"n": 7}, {"_id": 99, "arr": 1}, {"tags": "zz"}])
        return case


def build(api: Any) -> list[dict[str, Any]]:
    generator = Generator(api)
    return [generator.case() for _ in range(CASE_COUNT)]


def fingerprint(cases: list[Any]) -> str:
    return hashlib.sha256(repr(cases).encode()).hexdigest()


def _normalise(value: Any) -> Any:
    """Replace values that depend on the clock with markers."""
    if isinstance(value, dict):
        return {k: _normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalise(v) for v in value]
    if isinstance(value, datetime.datetime) and value.replace(tzinfo=None) >= NOW_CUTOFF:
        return "<now:date>"
    name = type(value).__name__
    if name == "Timestamp" and getattr(value, "time", 0) > 1_600_000_000:
        return "<now:timestamp>"
    if name == "ObjectId" and str(value) not in OIDS:
        return "<generated:objectid>"
    return value


def run(collection: Any, case: dict[str, Any], convert: Any) -> list[Any]:
    """Run one case. Returns [outcome, sha256 of the documents' BSON, document ids]."""
    import bson

    # Clearing is much faster than dropping on mongod and observes the same outcomes.
    collection.delete_many({})
    collection.insert_many([dict(d) for d in case["docs"]])
    kwargs: dict[str, Any] = {}
    if "array_filters" in case:
        kwargs["array_filters"] = case["array_filters"]
    try:
        if case["mode"] == "many":
            result = collection.update_many(case["filter"], case["update"], **kwargs)
        else:
            result = collection.update_one(case["filter"], case["update"], upsert=case["mode"] == "upsert", **kwargs)
        outcome: list[Any] = ["ok", result.matched_count, result.modified_count,
                              repr(_normalise(result.upserted_id))]
    except Exception as exc:  # noqa: BLE001 - errors are part of the observed outcome
        code = getattr(exc, "code", None)
        details = getattr(exc, "details", None) or {}
        outcome = ["error", code, str(details.get("errmsg", type(exc).__name__))] if code is not None else ["exception", type(exc).__name__, str(exc)]
    digest = hashlib.sha256()
    ids = []
    for doc in collection.find().sort("_id", 1):
        digest.update(bson.encode(_normalise(convert(doc))))
        ids.append(repr(_normalise(doc["_id"])))
    return [outcome, digest.hexdigest(), ids]


def record(uri: str) -> None:
    import pymongo

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from sort_corpus import to_bson_types  # noqa: F401  (validates the helper import path)

    cases = build(bson_api())
    client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=3000)
    client.drop_database(DB_NAME)
    try:
        collection = client[DB_NAME][COLLECTION]
        results = [run(collection, case, lambda d: d) for case in cases]
        version = client.server_info()["version"]
    finally:
        client.drop_database(DB_NAME)
        client.close()
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps({
        "server_version": version,
        "seed": SEED,
        "fingerprint": fingerprint(build(jumonji_api())),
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
