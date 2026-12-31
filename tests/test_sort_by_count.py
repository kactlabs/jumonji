"""Tests for the $sortByCount aggregation stage."""

from __future__ import annotations

from typing import Any

import pytest

import jumonji
from jumonji import JumonjiClient
from jumonji.errors import OperationFailure


@pytest.fixture()
def client() -> JumonjiClient[Any]:
    return JumonjiClient()


@pytest.fixture()
def coll(client: JumonjiClient[Any]) -> jumonji.Collection[Any]:
    c = client.db.items
    c.insert_many(
        [
            {"_id": 1, "category": "fruit"},
            {"_id": 2, "category": "fruit"},
            {"_id": 3, "category": "veg"},
            {"_id": 4, "category": "fruit"},
            {"_id": 5, "category": "veg"},
            {"_id": 6, "category": "grain"},
        ]
    )
    return c


# ---------------------------------------------------------------------------
# Happy-path: basic field path


class TestFieldPath:
    def test_counts_are_correct(self, coll: jumonji.Collection[Any]) -> None:
        result = list(coll.aggregate([{"$sortByCount": "$category"}]))
        counts = {doc["_id"]: doc["count"] for doc in result}
        assert counts == {"fruit": 3, "veg": 2, "grain": 1}

    def test_sorted_descending_by_count(self, coll: jumonji.Collection[Any]) -> None:
        result = list(coll.aggregate([{"$sortByCount": "$category"}]))
        counts = [doc["count"] for doc in result]
        assert counts == sorted(counts, reverse=True)

    def test_output_fields_are_id_and_count(self, coll: jumonji.Collection[Any]) -> None:
        result = list(coll.aggregate([{"$sortByCount": "$category"}]))
        for doc in result:
            assert set(doc.keys()) == {"_id", "count"}

    def test_single_group(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"x": "a"}, {"x": "a"}, {"x": "a"}])
        result = list(c.aggregate([{"$sortByCount": "$x"}]))
        assert result == [{"_id": "a", "count": 3}]

    def test_all_distinct(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"x": "a"}, {"x": "b"}, {"x": "c"}])
        result = list(c.aggregate([{"$sortByCount": "$x"}]))
        assert len(result) == 3
        assert all(doc["count"] == 1 for doc in result)

    def test_empty_collection(self, client: JumonjiClient[Any]) -> None:
        c = client.db.empty
        result = list(c.aggregate([{"$sortByCount": "$x"}]))
        assert result == []


# ---------------------------------------------------------------------------
# Missing field: documents without the grouped field go into the _id=null group


class TestMissingField:
    def test_missing_field_groups_as_null(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many(
            [
                {"_id": 1, "cat": "a"},
                {"_id": 2, "cat": "a"},
                {"_id": 3},           # no 'cat' field
                {"_id": 4},           # no 'cat' field
                {"_id": 5},           # no 'cat' field
            ]
        )
        result = list(c.aggregate([{"$sortByCount": "$cat"}]))
        by_id = {doc["_id"]: doc["count"] for doc in result}
        assert by_id[None] == 3
        assert by_id["a"] == 2

    def test_missing_field_sorts_correctly(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many(
            [
                {"_id": 1, "x": "z"},
                {"_id": 2},
                {"_id": 3},
                {"_id": 4},
                {"_id": 5, "x": "z"},
                {"_id": 6, "x": "z"},
                {"_id": 7, "x": "z"},
            ]
        )
        result = list(c.aggregate([{"$sortByCount": "$x"}]))
        counts = [doc["count"] for doc in result]
        assert counts == sorted(counts, reverse=True)
        assert result[0] == {"_id": "z", "count": 4}
        assert result[1] == {"_id": None, "count": 3}

    def test_all_docs_missing_field(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"_id": 1}, {"_id": 2}, {"_id": 3}])
        result = list(c.aggregate([{"$sortByCount": "$no_such_field"}]))
        assert result == [{"_id": None, "count": 3}]

    def test_missing_and_explicit_null_merge_into_one_group(
        self, client: JumonjiClient[Any]
    ) -> None:
        # {"city": None} (explicit null) and {} (missing field) must land in the same group.
        c = client.db.c
        c.insert_many([{"city": None}, {}])
        result = list(c.aggregate([{"$sortByCount": "$city"}]))
        assert result == [{"_id": None, "count": 2}]


# ---------------------------------------------------------------------------
# Single-operator expression object


class TestExpressionObject:
    def test_expression_object(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many(
            [
                {"_id": 1, "status": "ACTIVE"},
                {"_id": 2, "status": "active"},
                {"_id": 3, "status": "INACTIVE"},
                {"_id": 4, "status": "Active"},
            ]
        )
        result = list(c.aggregate([{"$sortByCount": {"$toLower": "$status"}}]))
        by_id = {doc["_id"]: doc["count"] for doc in result}
        assert by_id["active"] == 3
        assert by_id["inactive"] == 1


# ---------------------------------------------------------------------------
# Invalid specs raise FailedToParse


class TestInvalidSpec:
    def _raises_failed_to_parse(
        self, client: JumonjiClient[Any], spec: Any
    ) -> None:
        c = client.db.c
        c.insert_one({"x": 1})
        with pytest.raises(OperationFailure) as exc_info:
            list(c.aggregate([{"$sortByCount": spec}]))
        assert exc_info.value.code == 9  # FAILED_TO_PARSE

    def test_bare_string_no_dollar(self, client: JumonjiClient[Any]) -> None:
        self._raises_failed_to_parse(client, "category")

    def test_integer(self, client: JumonjiClient[Any]) -> None:
        self._raises_failed_to_parse(client, 1)

    def test_none(self, client: JumonjiClient[Any]) -> None:
        self._raises_failed_to_parse(client, None)

    def test_list(self, client: JumonjiClient[Any]) -> None:
        self._raises_failed_to_parse(client, ["$x"])

    def test_empty_object(self, client: JumonjiClient[Any]) -> None:
        self._raises_failed_to_parse(client, {})

    def test_object_without_dollar_key(self, client: JumonjiClient[Any]) -> None:
        self._raises_failed_to_parse(client, {"field": "$x"})

    def test_object_multiple_keys(self, client: JumonjiClient[Any]) -> None:
        # Two keys — not a valid single-operator expression
        self._raises_failed_to_parse(client, {"$toLower": "$x", "$toUpper": "$x"})
