"""find_one_and_update, find_one_and_replace and find_one_and_delete (findAndModify)."""

import threading
from typing import Any

import pytest

import jumonji
from jumonji import DESCENDING, JumonjiClient, ReturnDocument
from jumonji.errors import (
    DuplicateKeyError,
    OperationFailure,
    UnsupportedFeature,
    WriteError,
)


@pytest.fixture()
def coll() -> Any:
    c = JumonjiClient().db.items
    c.insert_many(
        [
            {"_id": 1, "kind": "fruit", "name": "apple", "qty": 5, "tags": ["red", "sweet"]},
            {"_id": 2, "kind": "fruit", "name": "banana", "qty": 9, "tags": ["yellow"]},
            {"_id": 3, "kind": "veg", "name": "carrot", "qty": 2, "tags": ["orange"]},
        ]
    )
    return c


def test_return_document_values_match_pymongo() -> None:
    assert ReturnDocument.BEFORE is False
    assert ReturnDocument.AFTER is True
    pymongo = pytest.importorskip("pymongo")
    assert ReturnDocument.BEFORE == pymongo.ReturnDocument.BEFORE
    assert ReturnDocument.AFTER == pymongo.ReturnDocument.AFTER


class TestFindOneAndUpdate:
    def test_returns_before_by_default(self, coll: Any) -> None:
        before = coll.find_one_and_update({"_id": 1}, {"$inc": {"qty": 1}})
        assert before["qty"] == 5
        assert coll.find_one({"_id": 1})["qty"] == 6

    def test_returns_after(self, coll: Any) -> None:
        after = coll.find_one_and_update(
            {"_id": 1}, {"$inc": {"qty": 1}}, return_document=ReturnDocument.AFTER
        )
        assert after["qty"] == 6

    def test_no_match_returns_none_and_changes_nothing(self, coll: Any) -> None:
        assert coll.find_one_and_update({"_id": 99}, {"$set": {"x": 1}}) is None
        assert coll.count_documents({"x": 1}) == 0

    def test_sort_picks_the_document(self, coll: Any) -> None:
        doc = coll.find_one_and_update(
            {"kind": "fruit"}, {"$set": {"picked": True}}, sort=[("qty", DESCENDING)]
        )
        assert doc["_id"] == 2
        assert coll.find_one({"picked": True})["_id"] == 2
        doc = coll.find_one_and_update(
            {}, {"$set": {"low": True}}, sort={"qty": 1}, return_document=True
        )
        assert doc["_id"] == 3 and doc["low"] is True

    def test_only_one_document_changes(self, coll: Any) -> None:
        coll.find_one_and_update({"kind": "fruit"}, {"$set": {"seen": 1}})
        assert coll.count_documents({"seen": 1}) == 1

    def test_projection(self, coll: Any) -> None:
        doc = coll.find_one_and_update(
            {"_id": 1}, {"$set": {"qty": 0}}, projection={"name": 1, "_id": 0},
            return_document=ReturnDocument.AFTER,
        )
        assert doc == {"name": "apple"}
        doc = coll.find_one_and_update({"_id": 1}, {"$set": {"qty": 1}}, projection=["qty"])
        assert doc == {"_id": 1, "qty": 0}

    def test_upsert_returns_none_before_and_document_after(self, coll: Any) -> None:
        assert coll.find_one_and_update({"_id": 10}, {"$set": {"a": 1}}, upsert=True) is None
        assert coll.find_one({"_id": 10}) == {"_id": 10, "a": 1}
        doc = coll.find_one_and_update(
            {"name": "kiwi"}, {"$set": {"qty": 3}, "$setOnInsert": {"new": True}},
            upsert=True, return_document=ReturnDocument.AFTER,
        )
        assert doc["name"] == "kiwi" and doc["qty"] == 3 and doc["new"] is True
        assert isinstance(doc["_id"], jumonji.ObjectId)

    def test_upsert_creates_missing_collection(self) -> None:
        c = JumonjiClient().db.fresh
        doc = c.find_one_and_update({"_id": 1}, {"$set": {"a": 1}}, upsert=True, return_document=True)
        assert doc == {"_id": 1, "a": 1}
        assert c.database.list_collection_names() == ["fresh"]

    def test_missing_collection_without_upsert(self) -> None:
        c = JumonjiClient().db.nothing
        assert c.find_one_and_update({}, {"$set": {"a": 1}}) is None
        assert c.database.list_collection_names() == []

    def test_array_filters_and_positional(self, coll: Any) -> None:
        doc = coll.find_one_and_update(
            {"_id": 1}, {"$set": {"tags.$[t]": "RED"}}, array_filters=[{"t": "red"}],
            return_document=True,
        )
        assert doc["tags"] == ["RED", "sweet"]
        doc = coll.find_one_and_update(
            {"_id": 1, "tags": "sweet"}, {"$set": {"tags.$": "SWEET"}}, return_document=True
        )
        assert doc["tags"] == ["RED", "SWEET"]

    def test_pipeline_update(self, coll: Any) -> None:
        doc = coll.find_one_and_update(
            {"_id": 3}, [{"$set": {"copy": "$name"}}, {"$unset": "tags"}], return_document=True
        )
        assert doc == {"_id": 3, "kind": "veg", "name": "carrot", "qty": 2, "copy": "carrot"}

    def test_let_variables(self, coll: Any) -> None:
        doc = coll.find_one_and_update(
            {"$expr": {"$eq": ["$name", "$$target"]}}, {"$set": {"hit": 1}},
            let={"target": "banana"}, return_document=True,
        )
        assert doc["_id"] == 2

    def test_client_side_validation(self, coll: Any) -> None:
        with pytest.raises(ValueError, match="cannot be empty"):
            coll.find_one_and_update({}, {})
        with pytest.raises(ValueError, match=r"only works with \$ operators"):
            coll.find_one_and_update({}, {"name": "x"})
        with pytest.raises(TypeError, match="filter"):
            coll.find_one_and_update("bad", {"$set": {"a": 1}})
        with pytest.raises(TypeError, match="return_document"):
            coll.find_one_and_update({}, {"$set": {"a": 1}}, return_document="after")
        with pytest.raises(TypeError, match="array_filters"):
            coll.find_one_and_update({}, {"$set": {"a": 1}}, array_filters={"t": 1})

    def test_errors_are_command_failures(self, coll: Any) -> None:
        with pytest.raises(OperationFailure) as unknown:
            coll.find_one_and_update({"_id": 1}, {"$bogus": {"a": 1}})
        assert unknown.value.code == 9
        assert not isinstance(unknown.value, WriteError)
        with pytest.raises(OperationFailure) as immutable:
            coll.find_one_and_update({"_id": 1}, {"$set": {"_id": 5}})
        assert immutable.value.code == 66
        assert immutable.value.details["codeName"] == "ImmutableField"
        assert "findAndModify" in immutable.value.details["errmsg"]
        with pytest.raises(OperationFailure) as bad_query:
            coll.find_one_and_update({"qty": {"$bogus": 1}}, {"$set": {"a": 1}})
        assert bad_query.value.code == 2
        # Errors in the update document surface even when nothing matches.
        with pytest.raises(OperationFailure) as conflict:
            coll.find_one_and_update({"_id": 99}, {"$set": {"a": 1, "a.b": 2}})
        assert conflict.value.code == 40

    def test_duplicate_key(self, coll: Any) -> None:
        coll.create_index("name", unique=True)
        with pytest.raises(DuplicateKeyError) as excinfo:
            coll.find_one_and_update({"_id": 1}, {"$set": {"name": "banana"}})
        assert excinfo.value.code == 11000
        assert excinfo.value.details["keyValue"] == {"name": "banana"}
        assert coll.find_one({"_id": 1})["name"] == "apple"

    def test_unsupported_options(self, coll: Any) -> None:
        with pytest.raises(UnsupportedFeature) as hint:
            coll.find_one_and_update({}, {"$set": {"a": 1}}, hint="_id_")
        assert hint.value.spec_id == "J12"
        with pytest.raises(UnsupportedFeature):
            coll.find_one_and_update({}, {"$set": {"a": 1}}, collation={"locale": "en"})
        with pytest.raises(UnsupportedFeature):
            coll.find_one_and_update({}, {"$set": {"a": 1}}, writeConcern={"w": 0})
        # Accepted, with no effect on an in-memory store.
        coll.find_one_and_update({}, {"$set": {"a": 1}}, maxTimeMS=100)

    def test_concurrent_counter_has_no_lost_updates(self) -> None:
        c = JumonjiClient().db.counters
        c.insert_one({"_id": "seq", "n": 0})
        seen: list[int] = []
        lock = threading.Lock()

        def worker() -> None:
            for _ in range(200):
                doc = c.find_one_and_update(
                    {"_id": "seq"}, {"$inc": {"n": 1}}, return_document=ReturnDocument.AFTER
                )
                with lock:
                    seen.append(doc["n"])

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(seen) == list(range(1, 1601))
        assert c.find_one({"_id": "seq"})["n"] == 1600


class TestFindOneAndReplace:
    def test_replace_before_and_after(self, coll: Any) -> None:
        before = coll.find_one_and_replace({"_id": 2}, {"name": "blueberry"})
        assert before["name"] == "banana"
        assert coll.find_one({"_id": 2}) == {"_id": 2, "name": "blueberry"}
        after = coll.find_one_and_replace(
            {"_id": 2}, {"name": "cherry"}, return_document=ReturnDocument.AFTER
        )
        assert after == {"_id": 2, "name": "cherry"}

    def test_sort_and_projection(self, coll: Any) -> None:
        doc = coll.find_one_and_replace(
            {"kind": "fruit"}, {"name": "x"}, sort=[("qty", 1)], projection={"qty": 1}
        )
        assert doc == {"_id": 1, "qty": 5}
        assert coll.find_one({"_id": 1}) == {"_id": 1, "name": "x"}

    def test_upsert(self, coll: Any) -> None:
        doc = coll.find_one_and_replace(
            {"_id": 7}, {"name": "plum"}, upsert=True, return_document=True
        )
        assert doc == {"_id": 7, "name": "plum"}

    def test_validation_and_errors(self, coll: Any) -> None:
        with pytest.raises(ValueError, match=r"can not include \$ operators"):
            coll.find_one_and_replace({}, {"$set": {"a": 1}})
        with pytest.raises(OperationFailure) as immutable:
            coll.find_one_and_replace({"_id": 1}, {"_id": 2, "a": 1})
        assert immutable.value.code == 66
        assert coll.find_one({"_id": 1})["name"] == "apple"


class TestFindOneAndDelete:
    def test_delete_returns_document(self, coll: Any) -> None:
        doc = coll.find_one_and_delete({"_id": 3})
        assert doc["name"] == "carrot"
        assert coll.find_one({"_id": 3}) is None
        assert coll.count_documents({}) == 2

    def test_no_match(self, coll: Any) -> None:
        assert coll.find_one_and_delete({"_id": 99}) is None
        assert coll.count_documents({}) == 3

    def test_sort_and_projection(self, coll: Any) -> None:
        doc = coll.find_one_and_delete(
            {"kind": "fruit"}, sort=[("qty", DESCENDING)], projection={"name": 1, "_id": 0}
        )
        assert doc == {"name": "banana"}
        assert coll.find_one({"_id": 2}) is None

    def test_unique_index_entry_is_released(self, coll: Any) -> None:
        coll.create_index("name", unique=True)
        coll.find_one_and_delete({"name": "apple"})
        coll.insert_one({"_id": 4, "name": "apple"})
        assert coll.find_one({"name": "apple"})["_id"] == 4
