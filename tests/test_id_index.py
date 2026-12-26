"""Step 1: O(1) lookups for filters with a literal top-level ``_id``."""

import re

import pytest

from jumonji import Decimal128, DeleteOne, JumonjiClient, ObjectId, UpdateOne
from jumonji._compare import hashable
from jumonji._query import id_lookup_key
from jumonji._store import CollectionData
from jumonji._values import encode_document, encode_value
from jumonji.errors import DuplicateKeyError, OperationFailure


def _key(value: object) -> object:
    return id_lookup_key(encode_document({"_id": value}))


@pytest.fixture()
def coll() -> object:
    collection = JumonjiClient().db.items
    collection.insert_many(
        [
            {"_id": 1, "v": 1, "tags": ["a", "b"]},
            {"_id": 2.5, "v": 2},
            {"_id": "abc", "v": 3},
            {"_id": None, "v": 4},
            {"_id": {"k": 1}, "v": 5},
            {"_id": float("nan"), "v": 6},
            {"_id": ObjectId("64b000000000000000000001"), "v": 7},
        ]
    )
    return collection


class TestIdLookupKey:
    def test_plain_values_return_the_docs_key(self) -> None:
        for value in (1, 1.5, "abc", True, None, {"a": 1}, [1, 2]):
            assert _key(value) == hashable(encode_value(value))

    @pytest.mark.parametrize(
        "a,b",
        [
            (1, 1.0),
            (1, Decimal128("1")),
            (-0.0, 0),
            (2**53, float(2**53)),
            ({"a": 1}, {"a": 1.0}),
            (float("nan"), float("nan")),
        ],
    )
    def test_bson_equal_values_share_one_key(self, a: object, b: object) -> None:
        assert _key(a) is not None
        assert _key(a) == _key(b)

    @pytest.mark.parametrize(
        "a,b",
        [
            (True, 1),
            (2**53, 2**53 + 1),
            (2**53 + 1, float(2**53)),
            (Decimal128("0.1"), 0.1),
            (Decimal128("1"), Decimal128("1.0000000000000000001")),
            ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
            ({"a": 1}, {"a": "1"}),
            (1, "1"),
        ],
    )
    def test_bson_unequal_values_do_not_share_a_key(self, a: object, b: object) -> None:
        assert _key(a) != _key(b)

    def test_none_id_is_a_real_key_not_a_fallback(self) -> None:
        assert _key(None) == (2,)

    @pytest.mark.parametrize(
        "operator_filter",
        [
            {"$gt": 1},
            {"$in": [1, 2]},
            {"$eq": 1},
            {"$bogus": 1},
        ],
    )
    def test_operator_document_falls_back(self, operator_filter: dict[str, object]) -> None:
        assert id_lookup_key(encode_document({"_id": operator_filter})) is None

    def test_regex_falls_back(self) -> None:
        assert id_lookup_key(encode_document({"_id": re.compile("^a")})) is None

    @pytest.mark.parametrize(
        "spec",
        [{}, {"a": 1}, {"$and": [{"_id": 1}, {"a": 2}]}, {"_id.x": 1}],
    )
    def test_filters_without_literal_top_level_id_fall_back(
        self, spec: dict[str, object]
    ) -> None:
        assert id_lookup_key(encode_document(spec)) is None


class TestReadFastPath:
    def test_mixed_bson_id_types_match_the_scan_result(self, coll: object) -> None:
        from typing import Any

        c: Any = coll
        assert c.find_one({"_id": 1})["v"] == 1
        assert c.find_one({"_id": 1.0})["v"] == 1
        assert c.find_one({"_id": Decimal128("1")})["v"] == 1
        assert c.find_one({"_id": 2.5})["v"] == 2
        assert c.find_one({"_id": "abc"})["v"] == 3
        assert c.find_one({"_id": None})["v"] == 4
        assert c.find_one({"_id": {"k": 1}})["v"] == 5
        assert c.find_one({"_id": {"k": 1.0}})["v"] == 5
        assert c.find_one({"_id": float("nan")})["v"] == 6
        assert c.find_one({"_id": ObjectId("64b000000000000000000001")})["v"] == 7
        assert c.find_one({"_id": 999}) is None

    def test_shorthand_id_argument_and_result_isolation(self, coll: object) -> None:
        from typing import Any

        c: Any = coll
        first = c.find_one(1)
        assert first["v"] == 1
        first["tags"].append("mutated")
        first["v"] = 99
        assert c.find_one({"_id": 1}) == {"_id": 1, "v": 1, "tags": ["a", "b"]}

    def test_count_cursor_index_and_projection(self, coll: object) -> None:
        from typing import Any

        c: Any = coll
        assert c.count_documents({"_id": 1}) == 1
        assert c.count_documents({"_id": 999}) == 0
        assert c.count_documents({"_id": 1, "v": 999}) == 0
        assert c.find({"_id": 1})[0] == {"_id": 1, "v": 1, "tags": ["a", "b"]}
        assert c.find_one({"_id": 1}, {"v": 1}) == {"_id": 1, "v": 1}
        assert c.find({"_id": 1}).to_list(length=5) == [
            {"_id": 1, "v": 1, "tags": ["a", "b"]}
        ]

    def test_extra_clauses_still_filter(self, coll: object) -> None:
        from typing import Any

        c: Any = coll
        assert c.find_one({"_id": 1, "v": 1})["v"] == 1
        assert c.find_one({"_id": 1, "v": 999}) is None
        assert list(c.find({"_id": 1, "v": 999})) == []
        assert list(c.find({"_id": 2.5, "v": {"$gte": 2}})) == [{"_id": 2.5, "v": 2}]

    def test_bad_id_operator_still_raises_the_same_error(self, coll: object) -> None:
        from typing import Any

        c: Any = coll
        with pytest.raises(OperationFailure) as info:
            c.find_one({"_id": {"$bogus": 1}})
        assert info.value.code == 2
        assert "unknown operator: $bogus" in str(info.value)

    def test_id_lookups_never_call_iter_docs(
        self, coll: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from typing import Any

        c: Any = coll
        c.delete_many({})
        c.insert_many([{"_id": i, "v": i} for i in range(5000)])

        def boom(self: CollectionData) -> Any:
            raise AssertionError("full scan used")

        monkeypatch.setattr(CollectionData, "iter_docs", boom)

        assert c.find_one({"_id": 4999}) == {"_id": 4999, "v": 4999}
        assert c.find_one({"_id": -1}) is None
        assert c.find_one({"_id": 4999, "v": -1}) is None
        assert list(c.find({"_id": 4999})) == [{"_id": 4999, "v": 4999}]
        assert list(c.find({"_id": -1})) == []
        assert c.count_documents({"_id": 4999}) == 1
        assert c.count_documents({"_id": -1}) == 0
        assert c.find({"_id": 4999})[0] == {"_id": 4999, "v": 4999}

        # Control: the patch is live and a non-_id query still scans.
        with pytest.raises(AssertionError, match="full scan used"):
            c.find_one({"v": 4999})


def test_docs_and_snapshots_stay_in_sync_after_mutations() -> None:
    c = JumonjiClient().db.items
    c.insert_many([{"_id": i, "v": i, "nested": {"a": [i]}} for i in range(5)])
    c.update_one({"_id": 1}, {"$set": {"v": 100, "nested.a": [7, 8]}})
    c.replace_one({"_id": 2}, {"v": 200, "nested": {"a": []}})
    c.delete_one({"_id": 3})
    c.insert_one({"_id": 5, "v": 5})
    data = c._data()
    assert data is not None
    assert set(data.docs) == set(data._snapshots.keys())
    for key, doc in data.docs.items():
        assert data._snapshots.view(key) == doc


def _no_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: CollectionData) -> object:
        raise AssertionError("full scan used")

    monkeypatch.setattr(CollectionData, "iter_docs", boom)


class TestWriteFastPath:
    def test_update_and_replace_skip_the_scan(self, monkeypatch: pytest.MonkeyPatch) -> None:
        c = JumonjiClient().db.items
        c.insert_many([{"_id": 1, "v": 1}, {"_id": 2, "v": 2}])
        _no_scan(monkeypatch)

        res = c.update_one({"_id": 1}, {"$set": {"v": 10}})
        assert (res.matched_count, res.modified_count) == (1, 1)
        assert c.find_one({"_id": 1}) == {"_id": 1, "v": 10}

        res = c.update_one({"_id": 1, "v": 999}, {"$set": {"v": 11}})
        assert (res.matched_count, res.modified_count) == (0, 0)
        assert c.find_one({"_id": 1}) == {"_id": 1, "v": 10}

        res = c.update_many({"_id": 1}, {"$set": {"v": 12}})
        assert (res.matched_count, res.modified_count) == (1, 1)

        res = c.replace_one({"_id": 2}, {"v": 20})
        assert (res.matched_count, res.modified_count) == (1, 1)
        assert c.find_one({"_id": 2}) == {"_id": 2, "v": 20}

        res = c.update_one({"_id": 2, "v": 999}, {"$set": {"x": 1}})
        assert (res.matched_count, res.modified_count) == (0, 0)
        assert c.find_one({"_id": 2}) == {"_id": 2, "v": 20}

        with pytest.raises(AssertionError, match="full scan used"):
            c.update_one({"v": 20}, {"$set": {"x": 1}})

    def test_delete_and_bulk_skip_the_scan(self, monkeypatch: pytest.MonkeyPatch) -> None:
        c = JumonjiClient().db.items
        c.insert_many([{"_id": 1, "v": 1}, {"_id": 2, "v": 2}, {"_id": 3, "v": 3}])
        _no_scan(monkeypatch)

        assert c.delete_one({"_id": 999}).deleted_count == 0
        assert c.delete_one({"_id": 1, "v": 999}).deleted_count == 0
        assert c.delete_one({"_id": 1}).deleted_count == 1
        assert c.delete_one({"_id": 1}).deleted_count == 0
        assert c.delete_many({"_id": 2}).deleted_count == 1

        result = c.bulk_write(
            [UpdateOne({"_id": 3}, {"$set": {"v": 30}}), DeleteOne({"_id": 3})]
        )
        assert result.matched_count == 1
        assert result.modified_count == 1
        assert result.deleted_count == 1

        with pytest.raises(AssertionError, match="full scan used"):
            c.delete_one({"v": 3})

    def test_find_and_modify_skips_the_scan(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from jumonji import ReturnDocument

        c = JumonjiClient().db.items
        c.insert_many([{"_id": 1, "v": 1}, {"_id": 2, "v": 2}])
        _no_scan(monkeypatch)

        assert c.find_one_and_update({"_id": 1}, {"$set": {"v": 10}})["v"] == 1
        assert c.find_one_and_update({"_id": 1, "v": 999}, {"$set": {"v": 11}}) is None
        assert c.find_one({"_id": 1})["v"] == 10

        assert c.find_one_and_replace({"_id": 1}, {"v": 20})["v"] == 10
        assert c.find_one({"_id": 1}) == {"_id": 1, "v": 20}

        after = c.find_one_and_update(
            {"_id": 1}, {"$set": {"v": 21}}, sort=[("v", 1)], return_document=ReturnDocument.AFTER
        )
        assert after == {"_id": 1, "v": 21}

        assert c.find_one_and_delete({"_id": 999}) is None
        assert c.find_one_and_delete({"_id": 2, "v": 999}) is None
        assert c.find_one_and_delete({"_id": 2})["v"] == 2
        assert c.find_one({"_id": 2}) is None

        with pytest.raises(AssertionError, match="full scan used"):
            c.find_one_and_update({"v": 21}, {"$set": {"v": 22}})

    def test_upserts_seed_the_id_and_keep_duplicate_key_errors(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        c = JumonjiClient().db.items
        c.insert_one({"_id": 1, "v": 1})
        _no_scan(monkeypatch)

        res = c.update_one({"_id": 100}, {"$set": {"v": 1}}, upsert=True)
        assert (res.matched_count, res.modified_count, res.upserted_id) == (0, 0, 100)
        assert c.find_one({"_id": 100}) == {"_id": 100, "v": 1}

        c.replace_one({"_id": 101}, {"v": 2}, upsert=True)
        assert c.find_one({"_id": 101}) == {"_id": 101, "v": 2}

        c.find_one_and_update(
            {"_id": 102}, {"$set": {"v": 3}}, upsert=True, return_document=True
        )
        assert c.find_one({"_id": 102}) == {"_id": 102, "v": 3}

        with pytest.raises(DuplicateKeyError) as info:
            c.update_one({"_id": 1, "v": 999}, {"$set": {"x": 1}}, upsert=True)
        assert info.value.code == 11000
        assert c.find_one({"_id": 1}) == {"_id": 1, "v": 1}

        with pytest.raises(DuplicateKeyError) as info:
            c.find_one_and_update(
                {"_id": 1, "v": 999}, {"$set": {"x": 1}}, upsert=True
            )
        assert info.value.code == 11000
        assert c.find_one({"_id": 1}) == {"_id": 1, "v": 1}


def test_array_id_is_rejected_on_insert_and_upsert() -> None:
    from jumonji.errors import WriteError

    c = JumonjiClient().db.items
    c.insert_one({"_id": 1, "v": 1})

    with pytest.raises(WriteError) as info:
        c.insert_one({"_id": [1, 2]})
    assert info.value.code == 53

    with pytest.raises(WriteError) as info:
        c.update_one({"_id": [3, 4]}, {"$set": {"v": 1}}, upsert=True)
    assert info.value.code == 53

    with pytest.raises(OperationFailure) as info:
        c.find_one_and_update({"_id": [5, 6]}, {"$set": {"v": 1}}, upsert=True)
    assert info.value.code == 53

    with pytest.raises(WriteError) as info:
        c.update_one({"_id": 1}, {"$set": {"_id": [7, 8]}})
    assert info.value.code == 66

    with pytest.raises(WriteError) as info:
        c.replace_one({"_id": 1}, {"_id": [9, 10], "v": 2})
    assert info.value.code == 66

    assert c.find_one({"_id": 1}) == {"_id": 1, "v": 1}
    assert c.count_documents({}) == 1
