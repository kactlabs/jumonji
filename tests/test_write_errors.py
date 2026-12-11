"""J02 acceptance: write results and error codes match mongod on every supported write path.

Each scenario runs a write against a collection. ``EXPECTED`` holds the error class and
code recorded from mongod 9.0.2. Those checks always run.

Set ``JUMONJI_TEST_MONGODB_URI`` (for example ``mongodb://localhost:27017``) to also run
every scenario against that server and compare the full outcome: error class, code,
``details``, message, result document and the documents left in the collection. The
differential run uses a scratch database named ``jumonji_j02_diff`` and drops it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

import jumonji

DB_NAME = "jumonji_j02_diff"
# A scenario receives the collection and an API namespace (``jumonji`` or the PyMongo
# equivalents) so the same code builds ObjectIds and bulk requests for either side.
Scenario = Callable[[Any, Any], Any]


def seed(c: Any, *docs: dict[str, Any]) -> None:
    c.insert_many([dict(d) for d in docs])


def unique(c: Any, key: Any = "u") -> None:
    c.create_index(key, unique=True)


def target(c: Any) -> Any:
    return c.database[c.name + "_t"]


SCENARIOS: dict[str, Scenario] = {
    # ---- inserts
    "insert_ok": lambda c, m: c.insert_one({"_id": 1, "a": 1}),
    "insert_dup_id": lambda c, m: (c.insert_one({"_id": 1}), c.insert_one({"_id": 1})),
    "insert_dup_null_id": lambda c, m: (c.insert_one({"_id": None}), c.insert_one({"_id": None})),
    "insert_dup_unique": lambda c, m: (unique(c), c.insert_one({"u": "x"}), c.insert_one({"u": "x"})),
    "insert_dup_compound": lambda c, m: (
        unique(c, [("a", 1), ("b", -1)]),
        c.insert_one({"a": 1, "b": "s"}),
        c.insert_one({"a": 1, "b": "s"}),
    ),
    "insert_dup_missing_field": lambda c, m: (unique(c), c.insert_one({}), c.insert_one({})),
    "insert_dup_nested": lambda c, m: (
        unique(c, "a.b"),
        c.insert_one({"a": {"b": 1.5}}),
        c.insert_one({"a": {"b": 1.5}}),
    ),
    "insert_dup_objectid": lambda c, m: (
        c.insert_one({"_id": m.ObjectId("65a000000000000000000001")}),
        c.insert_one({"_id": m.ObjectId("65a000000000000000000001")}),
    ),
    "insert_id_array": lambda c, m: c.insert_one({"_id": [1]}),
    "insert_id_regex": lambda c, m: c.insert_one({"_id": re.compile("x")}),
    "insert_dollar_and_dot_keys": lambda c, m: c.insert_one({"_id": 1, "$a": 1, "b.c": 2}),
    "insert_many_ordered": lambda c, m: c.insert_many([{"_id": 1}, {"_id": 1}, {"_id": 2}]),
    "insert_many_unordered": lambda c, m: c.insert_many(
        [{"_id": 1}, {"_id": 1}, {"_id": 2}, {"_id": 2}], ordered=False
    ),
    "insert_many_mixed_errors": lambda c, m: (
        seed(c, {"_id": 1}),
        c.insert_many([{"_id": 2}, {"_id": [3]}, {"_id": 1}], ordered=False),
    ),
    # ---- update parse errors (raised even when nothing matches)
    "update_unknown_modifier": lambda c, m: c.update_one({}, {"$bogus": {"a": 1}}),
    "update_modifier_not_object": lambda c, m: c.update_one({}, {"$set": 1}),
    "update_inc_non_numeric_arg": lambda c, m: c.update_one({}, {"$inc": {"a.b": "x"}}),
    "update_inc_null_arg": lambda c, m: c.update_one({}, {"$inc": {"a": None}}),
    "update_conflict_prefix": lambda c, m: c.update_one({}, {"$set": {"a": 1, "a.b": 2}}),
    "update_conflict_across_ops": lambda c, m: c.update_one({}, {"$set": {"a.b": 1}, "$unset": {"a": ""}}),
    "update_conflict_set_on_insert": lambda c, m: c.update_one(
        {}, {"$set": {"a": 1}, "$setOnInsert": {"a": 2}}, upsert=True
    ),
    "update_empty_path": lambda c, m: c.update_one({}, {"$set": {"a..b": 1}}),
    "update_bad_filter": lambda c, m: c.update_one({"a": {"$bogus": 1}}, {"$set": {"a": 1}}),
    "update_bad_filter_and_modifier": lambda c, m: c.update_one({"a": {"$bogus": 1}}, {"$bogus": {"a": 1}}),
    "update_empty_or": lambda c, m: c.update_one({"$or": []}, {"$set": {"a": 1}}),
    # ---- update execution errors
    "update_set_id": lambda c, m: (seed(c, {"_id": 1}), c.update_one({"_id": 1}, {"$set": {"_id": 2}})),
    "update_unset_id": lambda c, m: (seed(c, {"_id": 1}), c.update_one({"_id": 1}, {"$unset": {"_id": ""}})),
    "update_inc_string": lambda c, m: (seed(c, {"_id": 1, "a": "s"}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_null": lambda c, m: (seed(c, {"_id": 1, "a": None}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_bool": lambda c, m: (seed(c, {"_id": 1, "a": True}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_object": lambda c, m: (seed(c, {"_id": 1, "a": {"x": 1}}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_array": lambda c, m: (seed(c, {"_id": 1, "a": [1]}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_objectid": lambda c, m: (
        seed(c, {"_id": 1, "a": m.ObjectId("65a000000000000000000001")}),
        c.update_one({}, {"$inc": {"a": 1}}),
    ),
    "update_inc_bytes": lambda c, m: (seed(c, {"_id": 1, "a": b"x"}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_string_id": lambda c, m: (seed(c, {"_id": "k", "a": "s"}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_document_id": lambda c, m: (
        seed(c, {"_id": {"x": 1, "y": "z"}, "a": "s"}),
        c.update_one({}, {"$inc": {"a": 1}}),
    ),
    "update_inc_nested": lambda c, m: (seed(c, {"_id": 1, "a": {"b": "s"}}), c.update_one({}, {"$inc": {"a.b": 1}})),
    "update_inc_overflow_long": lambda c, m: (seed(c, {"_id": 1, "a": 2**63 - 1}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_inc_overflow_int": lambda c, m: (seed(c, {"_id": 1, "a": 5}), c.update_one({}, {"$inc": {"a": 2**63 - 1}})),
    "update_inc_int32_promotes": lambda c, m: (seed(c, {"_id": 1, "a": 2**31 - 1}), c.update_one({}, {"$inc": {"a": 1}})),
    "update_create_in_scalar": lambda c, m: (seed(c, {"_id": 1, "a": 1}), c.update_one({}, {"$set": {"a.b": 2}})),
    "update_create_in_null": lambda c, m: (seed(c, {"_id": 1, "a": None}), c.update_one({}, {"$set": {"a.b": 2}})),
    "update_create_in_array": lambda c, m: (seed(c, {"_id": 1, "a": [1, 2]}), c.update_one({}, {"$set": {"a.b": 2}})),
    "update_create_in_array_null": lambda c, m: (seed(c, {"_id": 1, "a": [None]}), c.update_one({}, {"$set": {"a.0.b": 1}})),
    "update_create_in_nested": lambda c, m: (
        seed(c, {"_id": 1, "a": {"b": {"c": [1, {"d": "x"}], "e": 1.5}}}),
        c.update_one({}, {"$set": {"a.b.c.x": 1}}),
    ),
    "update_top_level_dollar_field": lambda c, m: (seed(c, {"_id": 1}), c.update_one({}, {"$set": {"$foo": 1}})),
    "update_dup_key": lambda c, m: (
        unique(c),
        seed(c, {"_id": 1, "u": 1}, {"_id": 2, "u": 2}),
        c.update_one({"_id": 2}, {"$set": {"u": 1}}),
    ),
    "update_many_dup_midway": lambda c, m: (
        unique(c),
        seed(c, {"_id": 1, "u": 1}, {"_id": 2, "u": 2}, {"_id": 3, "u": 3}),
        c.update_many({}, {"$set": {"u": 9}}),
    ),
    # ---- update results
    "update_ok": lambda c, m: (seed(c, {"_id": 1}), c.update_one({"_id": 1}, {"$set": {"u": 1}}))[1],
    "update_noop": lambda c, m: (seed(c, {"_id": 1, "u": 1}), c.update_one({"_id": 1}, {"$set": {"u": 1}}))[1],
    "update_same_id_noop": lambda c, m: (seed(c, {"_id": 1}), c.update_one({"_id": 1}, {"$set": {"_id": 1}}))[1],
    "update_int_to_double": lambda c, m: (seed(c, {"_id": 1, "a": 1}), c.update_one({}, {"$set": {"a": 1.0}}))[1],
    "update_empty_modifier": lambda c, m: (seed(c, {"_id": 1}), c.update_one({}, {"$set": {}}))[1],
    "update_nested_dollar_field": lambda c, m: (seed(c, {"_id": 1}), c.update_one({}, {"$set": {"a.$foo.b": 1}}))[1],
    "update_array_padding": lambda c, m: (seed(c, {"_id": 1, "a": [1]}), c.update_one({}, {"$set": {"a.3.b": 1}}))[1],
    "update_many_partial_modify": lambda c, m: (
        seed(c, {"_id": 1, "a": 1}, {"_id": 2, "a": 2}),
        c.update_many({}, {"$set": {"a": 1}}),
    )[1],
    "update_no_match": lambda c, m: c.update_many({"_id": 1}, {"$set": {"u": 1}}),
    "update_unset_id_no_match": lambda c, m: c.update_one({}, {"$unset": {"_id": 1}}),
    # ---- upserts
    "upsert_with_id": lambda c, m: c.update_one({"_id": 5}, {"$set": {"u": 1}}, upsert=True),
    "upsert_generated_id": lambda c, m: c.update_one({"k": 5}, {"$set": {"u": 1}}, upsert=True),
    "upsert_seed_from_filter": lambda c, m: c.update_one(
        {"a.b": 1, "c": {"$gt": 1}, "$and": [{"d": 2}]}, {"$set": {"e": 1}}, upsert=True
    ),
    "upsert_overrides_seed": lambda c, m: c.update_one({"a": 1}, {"$set": {"a": 2}}, upsert=True),
    "upsert_seed_not_viable": lambda c, m: c.update_one({"a": 1}, {"$set": {"a.b": 2}}, upsert=True),
    "upsert_set_id_from_update": lambda c, m: c.update_one({"x": 1}, {"$set": {"_id": 2}}, upsert=True),
    "upsert_changes_filter_id": lambda c, m: c.update_one({"_id": 1}, {"$set": {"_id": 2}}, upsert=True),
    "upsert_array_id": lambda c, m: c.update_one({"_id": [1]}, {"$set": {"a": 1}}, upsert=True),
    "upsert_dup_key": lambda c, m: (
        unique(c),
        seed(c, {"_id": 1, "u": 1}),
        c.update_one({"_id": 2}, {"$set": {"u": 1}}, upsert=True),
    ),
    # ---- replacements
    "replace_ok": lambda c, m: (seed(c, {"_id": 1, "a": 1}), c.replace_one({"_id": 1}, {"b": 2}))[1],
    "replace_identical_counts_modified": lambda c, m: (
        seed(c, {"_id": 1, "a": 1}),
        c.replace_one({"_id": 1}, {"a": 1}),
    )[1],
    "replace_reordered": lambda c, m: (seed(c, {"_id": 1, "a": 1, "b": 2}), c.replace_one({"_id": 1}, {"b": 2, "a": 1}))[1],
    "replace_no_match": lambda c, m: c.replace_one({"_id": 1}, {"a": 1}),
    "replace_change_id": lambda c, m: (seed(c, {"_id": 1}), c.replace_one({"_id": 1}, {"_id": 2, "a": 1})),
    "replace_dup_key": lambda c, m: (
        unique(c),
        seed(c, {"_id": 1, "u": 1}, {"_id": 2, "u": 2}),
        c.replace_one({"_id": 2}, {"u": 1}),
    ),
    "replace_nested_dollar_field": lambda c, m: (seed(c, {"_id": 1}), c.replace_one({"_id": 1}, {"a": {"$x": 1}}))[1],
    "replace_upsert": lambda c, m: c.replace_one({"_id": 7}, {"a": 1}, upsert=True),
    # ---- deletes
    "delete_many_ok": lambda c, m: (seed(c, {"_id": 1}, {"_id": 2}), c.delete_many({}))[1],
    "delete_one_ok": lambda c, m: (seed(c, {"_id": 1}, {"_id": 2}), c.delete_one({}))[1],
    "delete_bad_filter": lambda c, m: c.delete_one({"a": {"$bogus": 1}}),
    "delete_bad_regex_option": lambda c, m: c.delete_one({"a": {"$regex": "x", "$options": "q"}}),
    # ---- bulk writes
    "bulk_ok": lambda c, m: (
        seed(c, {"_id": 1, "a": 1}, {"_id": 2, "a": 2}),
        c.bulk_write(
            [
                m.InsertOne({"_id": 3}),
                m.UpdateOne({"_id": 1}, {"$set": {"a": 10}}),
                m.UpdateMany({}, {"$set": {"z": 1}}),
                m.ReplaceOne({"_id": 2}, {"a": 20}),
                m.UpdateOne({"_id": 9}, {"$set": {"a": 9}}, upsert=True),
                m.ReplaceOne({"_id": 8}, {"a": 8}, upsert=True),
                m.DeleteOne({"_id": 3}),
                m.DeleteMany({"a": {"$gt": 100}}),
            ]
        ),
    )[1],
    "bulk_ordered_stops": lambda c, m: (
        seed(c, {"_id": 1}),
        c.bulk_write(
            [
                m.InsertOne({"_id": 2}),
                m.UpdateOne({"_id": 5}, {"$set": {"a": 1}}, upsert=True),
                m.InsertOne({"_id": 1}),
                m.DeleteOne({"_id": 2}),
            ]
        ),
    ),
    "bulk_unordered_groups_by_type": lambda c, m: (
        seed(c, {"_id": 1}),
        c.bulk_write(
            [
                m.InsertOne({"_id": 1}),
                m.UpdateOne({"_id": 1}, {"$inc": {"a": "x"}}),
                m.InsertOne({"_id": 3}),
                m.DeleteOne({"_id": 3}),
            ],
            ordered=False,
        ),
    ),
    "bulk_upsert_dup": lambda c, m: (
        unique(c),
        seed(c, {"_id": 1, "u": 1}),
        c.bulk_write([m.UpdateOne({"_id": 2}, {"$set": {"u": 1}}, upsert=True)]),
    ),
    "bulk_insert_id_array": lambda c, m: c.bulk_write([m.InsertOne({"_id": 1}), m.InsertOne({"_id": [1]})]),
    "bulk_delete_bad_filter": lambda c, m: c.bulk_write([m.DeleteOne({"a": {"$bogus": 1}})]),
    "bulk_update_bad_modifier": lambda c, m: c.bulk_write(
        [m.InsertOne({"_id": 1}), m.UpdateOne({}, {"$bogus": {"a": 1}}), m.InsertOne({"_id": 2})]
    ),
    "bulk_update_execution_error": lambda c, m: (
        seed(c, {"_id": 1, "a": "s"}),
        c.bulk_write([m.UpdateOne({}, {"$inc": {"a": 1}}, upsert=True)]),
    ),
    # ---- index and collection commands
    "index_build_duplicates": lambda c, m: (seed(c, {"_id": 1, "u": 1}, {"_id": 2, "u": 1}), unique(c)),
    "index_name_conflict": lambda c, m: (c.create_index("a"), c.create_index("b", name="a_1")),
    "index_same_name_other_options": lambda c, m: (c.create_index("a"), c.create_index("a", unique=True)),
    "index_same_key_other_name": lambda c, m: (c.create_index("a"), c.create_index("a", name="other")),
    "index_recreate_same": lambda c, m: (c.create_index("a"), c.create_index("a")),
    "drop_index_missing": lambda c, m: (c.create_index("a"), c.drop_index("zzz")),
    "drop_index_missing_collection": lambda c, m: c.drop_index("zzz"),
    "drop_index_id": lambda c, m: (c.create_index("a"), c.drop_index("_id_")),
    "rename_target_exists": lambda c, m: (seed(c, {}), target(c).insert_one({}), c.rename(target(c).name)),
    "rename_missing_source": lambda c, m: c.rename(target(c).name),
    "rename_to_itself": lambda c, m: (seed(c, {}), c.rename(c.name)),
    "create_existing_collection": lambda c, m: (seed(c, {}), c.database.create_collection(c.name)),
}

# Error class and code mongod 9.0.2 returned for each failing scenario.
EXPECTED: dict[str, tuple[str, int | None]] = {
    "insert_dup_id": ("DuplicateKeyError", 11000),
    "insert_dup_null_id": ("DuplicateKeyError", 11000),
    "insert_dup_unique": ("DuplicateKeyError", 11000),
    "insert_dup_compound": ("DuplicateKeyError", 11000),
    "insert_dup_missing_field": ("DuplicateKeyError", 11000),
    "insert_dup_nested": ("DuplicateKeyError", 11000),
    "insert_dup_objectid": ("DuplicateKeyError", 11000),
    "insert_id_array": ("WriteError", 53),
    "insert_id_regex": ("WriteError", 53),
    "insert_many_ordered": ("BulkWriteError", 65),
    "insert_many_unordered": ("BulkWriteError", 65),
    "insert_many_mixed_errors": ("BulkWriteError", 65),
    "update_unknown_modifier": ("WriteError", 9),
    "update_modifier_not_object": ("WriteError", 9),
    "update_inc_non_numeric_arg": ("WriteError", 14),
    "update_inc_null_arg": ("WriteError", 14),
    "update_conflict_prefix": ("WriteError", 40),
    "update_conflict_across_ops": ("WriteError", 40),
    "update_conflict_set_on_insert": ("WriteError", 40),
    "update_empty_path": ("WriteError", 56),
    "update_bad_filter": ("WriteError", 2),
    "update_bad_filter_and_modifier": ("WriteError", 9),
    "update_empty_or": ("WriteError", 2),
    "update_set_id": ("WriteError", 66),
    "update_unset_id": ("WriteError", 66),
    "update_inc_string": ("WriteError", 14),
    "update_inc_null": ("WriteError", 14),
    "update_inc_bool": ("WriteError", 14),
    "update_inc_object": ("WriteError", 14),
    "update_inc_array": ("WriteError", 14),
    "update_inc_objectid": ("WriteError", 14),
    "update_inc_bytes": ("WriteError", 14),
    "update_inc_string_id": ("WriteError", 14),
    "update_inc_document_id": ("WriteError", 14),
    "update_inc_nested": ("WriteError", 14),
    "update_inc_overflow_long": ("WriteError", 2),
    "update_inc_overflow_int": ("WriteError", 2),
    "update_create_in_scalar": ("WriteError", 28),
    "update_create_in_null": ("WriteError", 28),
    "update_create_in_array": ("WriteError", 28),
    "update_create_in_array_null": ("WriteError", 28),
    "update_create_in_nested": ("WriteError", 28),
    "update_top_level_dollar_field": ("WriteError", 52),
    "update_dup_key": ("DuplicateKeyError", 11000),
    "update_many_dup_midway": ("DuplicateKeyError", 11000),
    "upsert_seed_not_viable": ("WriteError", 28),
    "upsert_changes_filter_id": ("WriteError", 66),
    "upsert_array_id": ("WriteError", 53),
    "upsert_dup_key": ("DuplicateKeyError", 11000),
    "replace_change_id": ("WriteError", 66),
    "replace_dup_key": ("DuplicateKeyError", 11000),
    "delete_bad_filter": ("WriteError", 2),
    "delete_bad_regex_option": ("WriteError", 51108),
    "bulk_ordered_stops": ("BulkWriteError", 65),
    "bulk_unordered_groups_by_type": ("BulkWriteError", 65),
    "bulk_upsert_dup": ("BulkWriteError", 65),
    "bulk_insert_id_array": ("BulkWriteError", 65),
    "bulk_delete_bad_filter": ("BulkWriteError", 65),
    "bulk_update_bad_modifier": ("BulkWriteError", 65),
    "bulk_update_execution_error": ("BulkWriteError", 65),
    "index_build_duplicates": ("DuplicateKeyError", 11000),
    "index_name_conflict": ("OperationFailure", 86),
    "index_same_name_other_options": ("OperationFailure", 86),
    "index_same_key_other_name": ("OperationFailure", 85),
    "drop_index_id": ("OperationFailure", 72),
    "rename_target_exists": ("OperationFailure", 48),
    "rename_missing_source": ("OperationFailure", 26),
    "rename_to_itself": ("OperationFailure", 20),
    "create_existing_collection": ("CollectionInvalid", None),
}

_OBJECT_ID = re.compile(r"ObjectId\('[0-9a-f]{24}'\)")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _normalise(value: Any) -> str:
    text = _OBJECT_ID.sub("ObjectId(*)", repr(value))
    return _UUID.sub("<uuid>", text)


def _summarise_result(result: Any) -> Any:
    if hasattr(result, "bulk_api_result"):
        return ("bulk", result.bulk_api_result, result.upserted_ids)
    if hasattr(result, "raw_result"):
        return ("raw", result.raw_result)
    if hasattr(result, "inserted_ids"):
        return ("inserted_ids", result.inserted_ids)
    if hasattr(result, "inserted_id"):
        return ("inserted_id", result.inserted_id)
    if isinstance(result, tuple):
        return tuple(_summarise_result(r) for r in result)
    return result


def run_scenario(db: Any, module: Any, name: str) -> dict[str, Any]:
    """Run one scenario and capture everything a caller can observe."""
    coll = db[name]
    coll.drop()
    target(coll).drop()
    outcome: dict[str, Any] = {}
    try:
        outcome["result"] = _summarise_result(SCENARIOS[name](coll, module))
    except Exception as exc:  # noqa: BLE001 - every exception is part of the observed outcome
        outcome["error"] = type(exc).__name__
        outcome["code"] = getattr(exc, "code", None)
        outcome["details"] = getattr(exc, "details", None)
        outcome["message"] = str(exc)
    outcome["documents"] = list(coll.find())
    # Full index metadata (collation and other options) is spec item J11. J02 only needs
    # the indexes a write path created or refused to create.
    outcome["indexes"] = {
        index_name: (info["key"], bool(info.get("unique")))
        for index_name, info in coll.index_information().items()
    }
    return {k: _normalise(v) for k, v in outcome.items()}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_error_class_and_code(name: str) -> None:
    db = jumonji.JumonjiClient()[DB_NAME]
    coll = db[name]
    try:
        SCENARIOS[name](coll, jumonji)
    except Exception as exc:  # noqa: BLE001
        assert name in EXPECTED, f"unexpected {type(exc).__name__}: {exc}"
        assert (type(exc).__name__, getattr(exc, "code", None)) == EXPECTED[name]
    else:
        assert name not in EXPECTED, f"expected {EXPECTED[name]} but the write succeeded"


@pytest.fixture(scope="module")
def mongod_db() -> Any:
    uri = os.environ.get("JUMONJI_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("set JUMONJI_TEST_MONGODB_URI to compare against a real mongod")
    pymongo = pytest.importorskip("pymongo")
    client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=3000)
    client.drop_database(DB_NAME)
    yield client[DB_NAME]
    client.drop_database(DB_NAME)
    client.close()


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_matches_mongod(name: str, mongod_db: Any) -> None:
    import bson
    import pymongo

    pymongo_api = SimpleNamespace(
        ObjectId=bson.ObjectId,
        InsertOne=pymongo.InsertOne,
        UpdateOne=pymongo.UpdateOne,
        UpdateMany=pymongo.UpdateMany,
        ReplaceOne=pymongo.ReplaceOne,
        DeleteOne=pymongo.DeleteOne,
        DeleteMany=pymongo.DeleteMany,
    )
    expected = run_scenario(mongod_db, pymongo_api, name)
    actual = run_scenario(jumonji.JumonjiClient()[DB_NAME], jumonji, name)
    assert actual == expected
