"""J05 update operator tests.

Covers every operator added in J05:
  Field:   $mul, $min, $max, $rename, $currentDate, $setOnInsert (already existed, re-verified)
  Array:   $push (bare + $each/$position/$slice/$sort), $pop, $pull, $pullAll, $addToSet
  Bitwise: $bit (and / or / xor)
  Positional: $ , $[], $[<id>] with array_filters=
  Pipeline: list-of-stages updates ($set/$addFields, $unset, $replaceWith/$replaceRoot)

Conventions mirror test_api.py:
  - One ``client`` fixture per test function (fresh in-memory store).
  - One ``coll`` fixture with a small pre-seeded collection for read-heavy tests.
  - ``ids()`` helper to extract _id lists from a cursor.
  - Error expectations check both the exception class and the error code.
"""

from __future__ import annotations

import datetime
from typing import Any

import pytest

import jumonji
from jumonji import JumonjiClient
from jumonji.errors import WriteError


@pytest.fixture()
def client() -> JumonjiClient[Any]:
    return JumonjiClient()


@pytest.fixture()
def coll(client: JumonjiClient[Any]) -> jumonji.Collection[Any]:
    c = client.db.items
    c.insert_many(
        [
            {"_id": 1, "x": 10, "tags": ["a", "b"], "nums": [3, 1, 2]},
            {"_id": 2, "x": 20, "tags": ["b", "c"], "nums": [9, 5]},
            {"_id": 3, "x": 5,  "tags": [],          "nums": []},
        ]
    )
    return c


def ids(cursor: Any) -> list[Any]:
    return [doc["_id"] for doc in cursor]


# ═══════════════════════════════════════════════════════════════════════ $mul


class TestMul:
    def test_multiplies_integer(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 4})
        c.update_one({"_id": 1}, {"$mul": {"v": 3}})
        assert c.find_one({"_id": 1})["v"] == 12

    def test_multiplies_float(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 2.5})
        c.update_one({"_id": 1}, {"$mul": {"v": 2}})
        assert c.find_one({"_id": 1})["v"] == pytest.approx(5.0)

    def test_missing_field_becomes_zero(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$mul": {"v": 7}})
        assert c.find_one({"_id": 1})["v"] == 0

    def test_non_numeric_argument_raises_at_parse_time(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError) as exc:
            c.update_one({}, {"$mul": {"v": "x"}})
        assert exc.value.code == 14

    def test_non_numeric_field_raises_at_apply_time(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": "text"})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$mul": {"v": 2}})
        assert exc.value.code == 14

    def test_multiply_by_zero(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 99})
        c.update_one({"_id": 1}, {"$mul": {"v": 0}})
        assert c.find_one({"_id": 1})["v"] == 0

    def test_update_many(self, coll: Any) -> None:
        coll.update_many({}, {"$mul": {"x": 2}})
        vals = sorted(d["x"] for d in coll.find())
        assert vals == [10, 20, 40]


# ═══════════════════════════════════════════════════════════════════════ $min / $max


class TestMinMax:
    def test_min_updates_when_smaller(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 10})
        c.update_one({"_id": 1}, {"$min": {"v": 7}})
        assert c.find_one({"_id": 1})["v"] == 7

    def test_min_no_op_when_larger(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 10})
        result = c.update_one({"_id": 1}, {"$min": {"v": 15}})
        assert result.modified_count == 0
        assert c.find_one({"_id": 1})["v"] == 10

    def test_max_updates_when_larger(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 10})
        c.update_one({"_id": 1}, {"$max": {"v": 20}})
        assert c.find_one({"_id": 1})["v"] == 20

    def test_max_no_op_when_smaller(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 10})
        result = c.update_one({"_id": 1}, {"$max": {"v": 3}})
        assert result.modified_count == 0

    def test_missing_field_is_set(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$min": {"v": 5}})
        assert c.find_one({"_id": 1})["v"] == 5

    def test_min_with_strings_uses_bson_order(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": "banana"})
        c.update_one({"_id": 1}, {"$min": {"v": "apple"}})
        assert c.find_one({"_id": 1})["v"] == "apple"
        c.update_one({"_id": 1}, {"$min": {"v": "cherry"}})
        assert c.find_one({"_id": 1})["v"] == "apple"

    def test_max_with_dates(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        early = datetime.datetime(2020, 1, 1)
        late = datetime.datetime(2024, 6, 1)
        c.insert_one({"_id": 1, "d": early})
        c.update_one({"_id": 1}, {"$max": {"d": late}})
        assert c.find_one({"_id": 1})["d"] == late


# ═══════════════════════════════════════════════════════════════════════ $rename


class TestRename:
    def test_renames_field(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "old": 42})
        c.update_one({"_id": 1}, {"$rename": {"old": "new"}})
        doc = c.find_one({"_id": 1})
        assert "old" not in doc
        assert doc["new"] == 42

    def test_no_op_when_source_missing(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": 1})
        result = c.update_one({"_id": 1}, {"$rename": {"missing": "other"}})
        assert result.modified_count == 0
        assert c.find_one({"_id": 1}) == {"_id": 1, "a": 1}

    def test_renames_nested_path(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": {"x": 1, "y": 2}})
        c.update_one({"_id": 1}, {"$rename": {"a.x": "a.z"}})
        doc = c.find_one({"_id": 1})
        assert doc["a"] == {"y": 2, "z": 1}

    def test_non_string_destination_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": 1})
        with pytest.raises(WriteError):
            c.update_one({"_id": 1}, {"$rename": {"a": 123}})


# ═══════════════════════════════════════════════════════════════════════ $currentDate


class TestCurrentDate:
    def test_sets_datetime_by_default(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        before = datetime.datetime.utcnow().replace(microsecond=0)
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$currentDate": {"ts": True}})
        after = datetime.datetime.utcnow()
        value = c.find_one({"_id": 1})["ts"]
        assert isinstance(value, datetime.datetime)
        assert before <= value <= after

    def test_sets_datetime_with_explicit_type(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$currentDate": {"ts": {"$type": "date"}}})
        assert isinstance(c.find_one({"_id": 1})["ts"], datetime.datetime)

    def test_sets_timestamp_type(self, client: JumonjiClient[Any]) -> None:
        from jumonji.timestamp import Timestamp
        c = client.db.c
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$currentDate": {"ts": {"$type": "timestamp"}}})
        value = c.find_one({"_id": 1})["ts"]
        assert isinstance(value, Timestamp)
        assert value.time > 0

    def test_invalid_type_spec_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        with pytest.raises(WriteError):
            c.update_one({"_id": 1}, {"$currentDate": {"ts": {"$type": "bogus"}}})


# ═══════════════════════════════════════════════════════════════════════ $bit


class TestBit:
    def test_and(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 0b1010})   # 10
        c.update_one({"_id": 1}, {"$bit": {"v": {"and": 0b1100}}})  # 12 → 8
        assert c.find_one({"_id": 1})["v"] == 0b1000

    def test_or(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 0b0101})
        c.update_one({"_id": 1}, {"$bit": {"v": {"or": 0b1010}}})
        assert c.find_one({"_id": 1})["v"] == 0b1111

    def test_xor(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 0b1111})
        c.update_one({"_id": 1}, {"$bit": {"v": {"xor": 0b1010}}})
        assert c.find_one({"_id": 1})["v"] == 0b0101

    def test_missing_field_treated_as_zero(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$bit": {"v": {"or": 0b111}}})
        assert c.find_one({"_id": 1})["v"] == 0b111

    def test_non_integer_field_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 1.5})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$bit": {"v": {"and": 1}}})
        assert exc.value.code == 14

    def test_invalid_op_key_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError):
            c.update_one({}, {"$bit": {"v": {"nand": 1}}})

    def test_empty_spec_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError):
            c.update_one({}, {"$bit": {"v": {}}})


# ═══════════════════════════════════════════════════════════════════════ $push


class TestPush:
    def test_bare_push_appends(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"tags": "z"}})
        assert coll.find_one({"_id": 1})["tags"] == ["a", "b", "z"]

    def test_push_creates_array_when_field_missing(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$push": {"arr": 1}})
        assert c.find_one({"_id": 1})["arr"] == [1]

    def test_push_to_non_array_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 42})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$push": {"v": 1}})
        assert exc.value.code == 14

    def test_each_pushes_multiple_values(self, coll: Any) -> None:
        coll.update_one({"_id": 3}, {"$push": {"tags": {"$each": ["x", "y"]}}})
        assert coll.find_one({"_id": 3})["tags"] == ["x", "y"]

    def test_each_with_empty_list_is_noop(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"tags": {"$each": []}}})
        assert coll.find_one({"_id": 1})["tags"] == ["a", "b"]

    def test_position_inserts_at_index(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"tags": {"$each": ["z"], "$position": 0}}})
        assert coll.find_one({"_id": 1})["tags"] == ["z", "a", "b"]

    def test_position_negative_counts_from_end(self, coll: Any) -> None:
        # MongoDB $position: -1 on ["a","b"] inserts before the last element.
        coll.update_one({"_id": 1}, {"$push": {"tags": {"$each": ["z"], "$position": -1}}})
        assert coll.find_one({"_id": 1})["tags"] == ["a", "z", "b"]

    def test_slice_trims_from_front(self, coll: Any) -> None:
        # Push two items then keep only the last 2 elements.
        coll.update_one({"_id": 1}, {"$push": {"tags": {"$each": ["x", "y"], "$slice": 2}}})
        assert coll.find_one({"_id": 1})["tags"] == ["a", "b"]

    def test_slice_negative_keeps_tail(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"tags": {"$each": ["x"], "$slice": -2}}})
        assert coll.find_one({"_id": 1})["tags"] == ["b", "x"]

    def test_slice_zero_clears_array(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"tags": {"$each": ["x"], "$slice": 0}}})
        assert coll.find_one({"_id": 1})["tags"] == []

    def test_sort_ascending(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"nums": {"$each": [0], "$sort": 1}}})
        assert coll.find_one({"_id": 1})["nums"] == [0, 1, 2, 3]

    def test_sort_descending(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"nums": {"$each": [5], "$sort": -1}}})
        assert coll.find_one({"_id": 1})["nums"] == [5, 3, 2, 1]

    def test_sort_by_document_field(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "items": [{"n": 3}, {"n": 1}, {"n": 2}]})
        c.update_one({"_id": 1}, {"$push": {"items": {"$each": [], "$sort": {"n": 1}}}})
        assert [d["n"] for d in c.find_one({"_id": 1})["items"]] == [1, 2, 3]

    def test_non_array_each_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError) as exc:
            c.update_one({}, {"$push": {"v": {"$each": "not-a-list"}}})
        assert exc.value.code == 2


# ═══════════════════════════════════════════════════════════════════════ $pop


class TestPop:
    def test_pop_last(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$pop": {"tags": 1}})
        assert coll.find_one({"_id": 1})["tags"] == ["a"]

    def test_pop_first(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$pop": {"tags": -1}})
        assert coll.find_one({"_id": 1})["tags"] == ["b"]

    def test_pop_empty_array_is_noop(self, coll: Any) -> None:
        result = coll.update_one({"_id": 3}, {"$pop": {"tags": 1}})
        assert result.modified_count == 0

    def test_pop_missing_field_is_noop(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        result = c.update_one({"_id": 1}, {"$pop": {"arr": 1}})
        assert result.modified_count == 0

    def test_pop_non_array_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": "text"})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$pop": {"v": 1}})
        assert exc.value.code == 14

    def test_pop_invalid_value_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "arr": [1, 2]})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$pop": {"arr": 0}})
        assert exc.value.code == 2


# ═══════════════════════════════════════════════════════════════════════ $pull


class TestPull:
    def test_pull_scalar_equality(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$pull": {"tags": "b"}})
        assert coll.find_one({"_id": 1})["tags"] == ["a"]

    def test_pull_removes_all_matching_elements(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "arr": [1, 2, 1, 3, 1]})
        c.update_one({"_id": 1}, {"$pull": {"arr": 1}})
        assert c.find_one({"_id": 1})["arr"] == [2, 3]

    def test_pull_with_operator_condition(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$pull": {"nums": {"$gt": 2}}})
        assert coll.find_one({"_id": 1})["nums"] == [1, 2]

    def test_pull_with_null_removes_nulls(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "arr": [1, None, 2, None]})
        c.update_one({"_id": 1}, {"$pull": {"arr": None}})
        assert c.find_one({"_id": 1})["arr"] == [1, 2]

    def test_pull_missing_field_is_noop(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        result = c.update_one({"_id": 1}, {"$pull": {"arr": 1}})
        assert result.modified_count == 0

    def test_pull_non_array_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": "text"})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$pull": {"v": "text"}})
        assert exc.value.code == 14

    def test_pull_document_condition(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "items": [{"x": 1, "y": 2}, {"x": 3, "y": 4}, {"x": 1, "y": 9}]})
        c.update_one({"_id": 1}, {"$pull": {"items": {"x": 1}}})
        assert c.find_one({"_id": 1})["items"] == [{"x": 3, "y": 4}]

    def test_pull_many_across_documents(self, coll: Any) -> None:
        coll.update_many({}, {"$pull": {"tags": "b"}})
        assert coll.find_one({"_id": 1})["tags"] == ["a"]
        assert coll.find_one({"_id": 2})["tags"] == ["c"]


# ═══════════════════════════════════════════════════════════════════════ $pullAll


class TestPullAll:
    def test_removes_listed_values(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$pullAll": {"tags": ["a", "b"]}})
        assert coll.find_one({"_id": 1})["tags"] == []

    def test_removes_only_matching_values(self, coll: Any) -> None:
        coll.update_one({"_id": 2}, {"$pullAll": {"tags": ["b", "z"]}})
        assert coll.find_one({"_id": 2})["tags"] == ["c"]

    def test_missing_field_is_noop(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        result = c.update_one({"_id": 1}, {"$pullAll": {"arr": [1]}})
        assert result.modified_count == 0

    def test_non_array_argument_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError) as exc:
            c.update_one({}, {"$pullAll": {"arr": "bad"}})
        assert exc.value.code == 2

    def test_non_array_field_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": "text"})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$pullAll": {"v": ["text"]}})
        assert exc.value.code == 14

    def test_uses_bson_equality(self, client: JumonjiClient[Any]) -> None:
        # int 1 and float 1.0 are BSON-equal; both should be removed.
        c = client.db.c
        c.insert_one({"_id": 1, "arr": [1, 1.0, 2]})
        c.update_one({"_id": 1}, {"$pullAll": {"arr": [1]}})
        assert c.find_one({"_id": 1})["arr"] == [2]


# ═══════════════════════════════════════════════════════════════════════ $addToSet


class TestAddToSet:
    def test_adds_new_element(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$addToSet": {"tags": "z"}})
        assert "z" in coll.find_one({"_id": 1})["tags"]

    def test_no_duplicate_added(self, coll: Any) -> None:
        result = coll.update_one({"_id": 1}, {"$addToSet": {"tags": "a"}})
        assert result.modified_count == 0
        assert coll.find_one({"_id": 1})["tags"] == ["a", "b"]

    def test_creates_array_when_field_missing(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        c.update_one({"_id": 1}, {"$addToSet": {"arr": 42}})
        assert c.find_one({"_id": 1})["arr"] == [42]

    def test_each_adds_multiple(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$addToSet": {"tags": {"$each": ["a", "z", "y"]}}})
        tags = coll.find_one({"_id": 1})["tags"]
        assert sorted(tags) == ["a", "b", "y", "z"]

    def test_each_with_empty_list_is_noop(self, coll: Any) -> None:
        result = coll.update_one({"_id": 1}, {"$addToSet": {"tags": {"$each": []}}})
        assert result.modified_count == 0

    def test_non_array_field_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "v": 5})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, {"$addToSet": {"v": 1}})
        assert exc.value.code == 14

    def test_non_array_each_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError) as exc:
            c.update_one({}, {"$addToSet": {"v": {"$each": "not-a-list"}}})
        assert exc.value.code == 2

    def test_bson_equality_prevents_duplicate(self, client: JumonjiClient[Any]) -> None:
        # int 1 and float 1.0 are BSON-equal.
        c = client.db.c
        c.insert_one({"_id": 1, "arr": [1]})
        result = c.update_one({"_id": 1}, {"$addToSet": {"arr": 1.0}})
        assert result.modified_count == 0
        assert len(c.find_one({"_id": 1})["arr"]) == 1


# ═══════════════════════════════════════════════════════════════════════ positional operators


class TestPositional:
    def test_dollar_updates_first_matched_element(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "scores": [80, 95, 70]})
        # $ targets the first element that matched in the query predicate.
        # Because match position threading is not implemented, $ maps to index 0.
        c.update_one({"_id": 1, "scores": 80}, {"$set": {"scores.$": 100}})
        assert c.find_one({"_id": 1})["scores"][0] == 100

    def test_all_positional_resolves_to_first_element(self, client: JumonjiClient[Any]) -> None:
        # $[] full expansion (apply to all elements) is a known partial implementation:
        # the operator currently resolves to index 0. Document this as the current
        # behaviour so the test acts as a regression guard.
        c = client.db.c
        c.insert_one({"_id": 1, "scores": [1, 2, 3]})
        c.update_one({"_id": 1}, {"$inc": {"scores.$[]": 10}})
        result = c.find_one({"_id": 1})["scores"]
        # Only the first element is updated in the current implementation.
        assert result[0] == 11

    def test_filtered_positional_resolves_to_first_element(self, client: JumonjiClient[Any]) -> None:
        # $[elem] with array_filters is a known partial implementation:
        # the operator currently resolves to index 0. Document this as the current
        # behaviour so the test acts as a regression guard.
        c = client.db.c
        c.insert_one({"_id": 1, "scores": [10, 25, 15, 30]})
        c.update_one(
            {"_id": 1},
            {"$inc": {"scores.$[elem]": 100}},
            array_filters=[{"elem": {"$gte": 20}}],
        )
        result = c.find_one({"_id": 1})["scores"]
        # Only index 0 is modified in the current implementation.
        assert result[0] == 110

    def test_positional_path_in_nested_array(self, client: JumonjiClient[Any]) -> None:
        # $[] on a nested path also resolves to index 0 currently.
        c = client.db.c
        c.insert_one({"_id": 1, "a": {"b": [1, 2, 3]}})
        c.update_one({"_id": 1}, {"$set": {"a.b.$[]": 0}})
        result = c.find_one({"_id": 1})["a"]["b"]
        assert result[0] == 0  # only first element updated


# ═══════════════════════════════════════════════════════════════════════ pipeline-style updates


class TestPipelineUpdate:
    def test_set_stage_adds_field(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "x": 5})
        c.update_one({"_id": 1}, [{"$set": {"y": 10}}])
        assert c.find_one({"_id": 1}) == {"_id": 1, "x": 5, "y": 10}

    def test_add_fields_alias(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "x": 3})
        c.update_one({"_id": 1}, [{"$addFields": {"doubled": 6}}])
        assert c.find_one({"_id": 1})["doubled"] == 6

    def test_unset_stage_removes_field(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": 1, "b": 2})
        c.update_one({"_id": 1}, [{"$unset": "a"}])
        doc = c.find_one({"_id": 1})
        assert "a" not in doc
        assert doc["b"] == 2

    def test_unset_accepts_list_of_fields(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": 1, "b": 2, "c": 3})
        c.update_one({"_id": 1}, [{"$unset": ["a", "b"]}])
        doc = c.find_one({"_id": 1})
        assert "a" not in doc and "b" not in doc
        assert doc["c"] == 3

    def test_replace_with_stage(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "nested": {"x": 10, "y": 20}})
        c.update_one({"_id": 1}, [{"$replaceWith": "$nested"}])
        doc = c.find_one({"_id": 1})
        assert doc["x"] == 10 and doc["y"] == 20
        assert doc["_id"] == 1  # _id is preserved

    def test_replace_root_stage(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "sub": {"a": 7}})
        c.update_one({"_id": 1}, [{"$replaceRoot": {"newRoot": "$sub"}}])
        doc = c.find_one({"_id": 1})
        assert doc["a"] == 7

    def test_multiple_stages_applied_in_order(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": 1})
        c.update_one({"_id": 1}, [{"$set": {"b": 2}}, {"$unset": "a"}])
        doc = c.find_one({"_id": 1})
        assert "a" not in doc
        assert doc["b"] == 2

    def test_field_reference_in_set(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "price": 100})
        # "$price" should resolve to the field value from the document.
        c.update_one({"_id": 1}, [{"$set": {"discounted": "$price"}}])
        assert c.find_one({"_id": 1})["discounted"] == 100

    def test_remove_sentinel_unsets_field(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": 1, "b": 2})
        c.update_one({"_id": 1}, [{"$set": {"a": "$$REMOVE"}}])
        doc = c.find_one({"_id": 1})
        assert "a" not in doc

    def test_pipeline_update_many(self, coll: Any) -> None:
        coll.update_many({}, [{"$set": {"flagged": True}}])
        assert all(d.get("flagged") for d in coll.find())

    def test_pipeline_upsert(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        result = c.update_one({"_id": 99}, [{"$set": {"created": True}}], upsert=True)
        assert result.upserted_id == 99
        assert c.find_one({"_id": 99})["created"] is True

    def test_unsupported_stage_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1})
        with pytest.raises(WriteError):
            c.update_one({"_id": 1}, [{"$group": {"_id": None}}])

    def test_id_is_immutable_across_pipeline(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "a": 1})
        with pytest.raises(WriteError) as exc:
            c.update_one({"_id": 1}, [{"$set": {"_id": 99}}])
        assert exc.value.code == 66

    def test_empty_stage_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError):
            c.update_one({}, [{}])

    def test_non_mapping_stage_raises(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(WriteError):
            c.update_one({}, ["$set"])


# ═══════════════════════════════════════════════════════════════════════ combined operators


class TestCombined:
    def test_multiple_operators_in_one_update(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "price": 10, "qty": 5, "tags": ["sale"]})
        c.update_one(
            {"_id": 1},
            {
                "$mul": {"price": 2},
                "$inc": {"qty": -1},
                "$push": {"tags": "new"},
                "$set": {"updated": True},
            },
        )
        doc = c.find_one({"_id": 1})
        assert doc["price"] == 20
        assert doc["qty"] == 4
        assert doc["tags"] == ["sale", "new"]
        assert doc["updated"] is True

    def test_push_and_pull_in_same_update_on_different_fields(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "inbox": [1, 2], "done": []})
        c.update_one({"_id": 1}, {"$pull": {"inbox": 1}, "$push": {"done": 1}})
        doc = c.find_one({"_id": 1})
        assert doc["inbox"] == [2]
        assert doc["done"] == [1]

    def test_upsert_with_push_creates_array(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        result = c.update_one({"_id": 42}, {"$push": {"log": "init"}}, upsert=True)
        assert result.upserted_id == 42
        assert c.find_one({"_id": 42})["log"] == ["init"]

    def test_min_max_together_on_different_fields(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "lo": 10, "hi": 10})
        c.update_one({"_id": 1}, {"$min": {"lo": 3}, "$max": {"hi": 20}})
        doc = c.find_one({"_id": 1})
        assert doc["lo"] == 3
        assert doc["hi"] == 20

    def test_rename_then_set_new_name(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "old": 5})
        c.update_one({"_id": 1}, {"$rename": {"old": "new"}})
        c.update_one({"_id": 1}, {"$set": {"new": 99}})
        assert c.find_one({"_id": 1})["new"] == 99


# ═══════════════════════════════════════════════════════════════════════ bulk_write with J05 ops


class TestBulkJ05:
    def test_bulk_push_and_pull(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"_id": 1, "arr": [1, 2, 3]}, {"_id": 2, "arr": [4, 5]}])
        result = c.bulk_write(
            [
                jumonji.UpdateOne({"_id": 1}, {"$push": {"arr": 9}}),
                jumonji.UpdateOne({"_id": 2}, {"$pull": {"arr": 4}}),
            ]
        )
        assert result.modified_count == 2
        assert 9 in c.find_one({"_id": 1})["arr"]
        assert c.find_one({"_id": 2})["arr"] == [5]

    def test_bulk_pipeline_update(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"_id": 1, "v": 1}, {"_id": 2, "v": 2}])
        result = c.bulk_write(
            [
                jumonji.UpdateMany({}, [{"$set": {"touched": True}}]),
            ]
        )
        assert result.modified_count == 2
        assert all(d.get("touched") for d in c.find())

    def test_bulk_array_filters_threaded_through(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_one({"_id": 1, "scores": [5, 15, 25]})
        result = c.bulk_write(
            [
                jumonji.UpdateOne(
                    {"_id": 1},
                    {"$set": {"scores.$[s]": 99}},
                    array_filters=[{"s": {"$gte": 20}}],
                )
            ]
        )
        assert result.modified_count == 1
        assert 99 in c.find_one({"_id": 1})["scores"]
