"""J04 acceptance: sort order and comparisons match mongod byte for byte.

Each of the 2,500 corpus queries must return the same documents, in the same order,
with the same BSON bytes as mongod. The offline test compares against mongod's recorded
answers. Set ``JUMONJI_TEST_MONGODB_URI`` to also compare against a live server.
The BSON byte comparison needs the ``bson`` package (installed with ``pymongo``).
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
import sort_corpus

import jumonji

pytest.importorskip("bson")


def _jumonji_results() -> tuple[list[Any], str]:
    docs, queries = sort_corpus.build(sort_corpus.jumonji_api())
    collection = jumonji.JumonjiClient()[sort_corpus.DB_NAME][sort_corpus.COLLECTION]
    collection.insert_many(docs)
    results = [sort_corpus.run(collection, q, convert=True) for q in queries]
    return results, sort_corpus.fingerprint(docs, queries)


def _check(expected: list[Any], actual: list[Any]) -> None:
    _, queries = sort_corpus.build(sort_corpus.jumonji_api())
    mismatches = [i for i, (e, a) in enumerate(zip(expected, actual)) if e != a]
    report = "\n".join(
        f"  #{i}: {queries[i]!r}\n      mongod={expected[i]}\n      jumonji={actual[i]}"
        for i in mismatches[:20]
    )
    assert not mismatches, f"{len(mismatches)} of {len(expected)} sorts differ from mongod:\n{report}"


def test_sorts_match_recorded_mongod_byte_for_byte() -> None:
    fixture = json.loads(sort_corpus.FIXTURE.read_text())
    actual, fingerprint = _jumonji_results()
    assert fingerprint == fixture["fingerprint"], (
        "the generated corpus changed; re-record it with "
        "`python tests/sort_corpus.py --record mongodb://localhost:27017`"
    )
    _check(fixture["results"], actual)


def test_sorts_match_live_mongod_byte_for_byte() -> None:
    uri = os.environ.get("JUMONJI_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("set JUMONJI_TEST_MONGODB_URI to compare against a real mongod")
    pymongo = pytest.importorskip("pymongo")
    docs, queries = sort_corpus.build(sort_corpus.bson_api())
    client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=3000)
    client.drop_database(sort_corpus.DB_NAME)
    try:
        collection = client[sort_corpus.DB_NAME][sort_corpus.COLLECTION]
        collection.insert_many(docs)
        expected = [sort_corpus.run(collection, q, convert=False) for q in queries]
    finally:
        client.drop_database(sort_corpus.DB_NAME)
        client.close()
    actual, _ = _jumonji_results()
    _check(expected, actual)


def test_corpus_exercises_every_sorted_type() -> None:
    docs, queries = sort_corpus.build(sort_corpus.jumonji_api())
    names: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        else:
            names.add(type(value).__name__)

    walk(docs)
    for required in ["int", "Int64", "float", "Decimal128", "NoneType", "str", "bool", "bytes",
                     "datetime", "ObjectId", "Pattern", "Timestamp", "MinKey", "MaxKey"]:
        assert required in names, required
    outcomes = {"error" if r[0] == "error" else "ok" for r in json.loads(sort_corpus.FIXTURE.read_text())["results"]}
    assert outcomes == {"ok", "error"}
