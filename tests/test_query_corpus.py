"""J03 acceptance: at least 99.5% of the generated query corpus matches mongod.

Every mismatch must be listed in ``tests/query_known_gaps.py`` with a reason, and every
listed gap must still be a mismatch, so the gap list never drifts from the code.

The offline test compares against mongod's recorded answers. Set
``JUMONJI_TEST_MONGODB_URI`` to also compare against a live server.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
import query_corpus
from query_known_gaps import KNOWN_GAPS

import jumonji

MAX_MISMATCH_RATE = 0.005


def _jumonji_results() -> tuple[list[Any], str]:
    docs, queries = query_corpus.build(jumonji.ObjectId)
    collection = jumonji.JumonjiClient()[query_corpus.DB_NAME][query_corpus.COLLECTION]
    collection.insert_many(docs)
    return [query_corpus.run(collection, q) for q in queries], query_corpus.fingerprint(docs, queries)


def _mismatches(expected: list[Any], actual: list[Any]) -> dict[int, tuple[Any, Any]]:
    return {i: (e, a) for i, (e, a) in enumerate(zip(expected, actual)) if e != a}


def _check(expected: list[Any], actual: list[Any]) -> None:
    mismatches = _mismatches(expected, actual)
    _, queries = query_corpus.build(jumonji.ObjectId)
    unlogged = {i: (queries[i], *mismatches[i]) for i in sorted(set(mismatches) - set(KNOWN_GAPS))}
    stale = sorted(set(KNOWN_GAPS) - set(mismatches))
    rate = len(mismatches) / len(expected)
    report = "\n".join(f"  #{i}: {q!r}\n      mongod={e} jumonji={a}" for i, (q, e, a) in list(unlogged.items())[:40])
    assert not unlogged, f"{len(unlogged)} mismatches are not logged as known gaps:\n{report}"
    assert not stale, f"known gaps that now match mongod (remove them): {stale}"
    assert rate <= MAX_MISMATCH_RATE, f"mismatch rate {rate:.2%} exceeds {MAX_MISMATCH_RATE:.1%}"


def test_corpus_matches_recorded_mongod() -> None:
    fixture = json.loads(query_corpus.FIXTURE.read_text())
    actual, fingerprint = _jumonji_results()
    assert fingerprint == fixture["fingerprint"], (
        "the generated corpus changed; re-record it with "
        "`python tests/query_corpus.py --record mongodb://localhost:27017`"
    )
    _check(fixture["results"], actual)


def test_corpus_matches_live_mongod() -> None:
    uri = os.environ.get("JUMONJI_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("set JUMONJI_TEST_MONGODB_URI to compare against a real mongod")
    pymongo = pytest.importorskip("pymongo")
    import bson

    docs, queries = query_corpus.build(bson.ObjectId)
    client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=3000)
    client.drop_database(query_corpus.DB_NAME)
    try:
        collection = client[query_corpus.DB_NAME][query_corpus.COLLECTION]
        collection.insert_many(docs)
        expected = [query_corpus.run(collection, q) for q in queries]
    finally:
        client.drop_database(query_corpus.DB_NAME)
        client.close()
    actual, _ = _jumonji_results()
    _check(expected, actual)


def test_corpus_covers_every_j03_operator() -> None:
    _, queries = query_corpus.build(jumonji.ObjectId)
    seen: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, sub in value.items():
                if isinstance(key, str) and key.startswith("$"):
                    seen.add(key)
                walk(sub)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(queries)
    required = {
        "$eq", "$ne", "$gt", "$gte", "$lt", "$lte", "$in", "$nin", "$and", "$or", "$nor",
        "$not", "$exists", "$type", "$expr", "$jsonSchema", "$mod", "$regex", "$options",
        "$all", "$elemMatch", "$size", "$bitsAllSet", "$bitsAllClear", "$bitsAnySet",
        "$bitsAnyClear", "$comment",
    }
    assert required <= seen, f"corpus never uses: {sorted(required - seen)}"
