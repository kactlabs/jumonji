"""J01 behaviour tests for the client, database, collection and cursor API surface."""

import datetime
import re
from collections import OrderedDict
from typing import Any

import pytest

import jumonji
from jumonji import ASCENDING, DESCENDING, JumonjiClient, ObjectId
from jumonji.errors import (
    BulkWriteError,
    CollectionInvalid,
    ConfigurationError,
    DuplicateKeyError,
    InvalidDocument,
    InvalidId,
    InvalidName,
    InvalidOperation,
    OperationFailure,
    UnsupportedFeature,
    WriteError,
)


@pytest.fixture()
def client() -> JumonjiClient[Any]:
    return JumonjiClient()


@pytest.fixture()
def coll(client: JumonjiClient[Any]) -> jumonji.Collection[Any]:
    collection = client.testdb.items
    collection.insert_many(
        [
            {"_id": 1, "name": "apple", "qty": 5, "tags": ["red", "fruit"], "meta": {"a": 1}},
            {"_id": 2, "name": "banana", "qty": 12, "tags": ["yellow", "fruit"]},
            {"_id": 3, "name": "carrot", "qty": 7.5, "tags": ["orange", "veg"], "meta": {"a": 2}},
            {"_id": 4, "name": "date", "qty": None},
            {"_id": 5, "name": "Eggplant", "tags": []},
        ]
    )
    return collection


def ids(cursor: Any) -> list[Any]:
    return [doc["_id"] for doc in cursor]


# ---------------------------------------------------------------- client & database


class TestClient:
    def test_hosts_that_open_memory(self) -> None:
        for args in [(), ("localhost", 27017), ("mongodb://localhost:27017/",), ("memory://",)]:
            JumonjiClient(*args)

    def test_file_path_is_rejected_until_disk_engines(self) -> None:
        with pytest.raises(ConfigurationError, match="J09/J10"):
            JumonjiClient("/tmp/data.jumonji")

    def test_unknown_option(self) -> None:
        with pytest.raises(ConfigurationError, match="Unknown option"):
            JumonjiClient(bogus=1)

    def test_network_options_are_accepted(self) -> None:
        JumonjiClient(serverSelectionTimeoutMS=100, appname="x")

    def test_later_options_raise_unsupported(self) -> None:
        with pytest.raises(UnsupportedFeature) as excinfo:
            JumonjiClient(w=0)
        assert excinfo.value.spec_id == "J13"

    def test_clients_are_isolated(self) -> None:
        a, b = JumonjiClient(), JumonjiClient()
        a.db.c.insert_one({"x": 1})
        assert b.db.c.count_documents({}) == 0

    def test_list_and_drop_databases(self, client: JumonjiClient[Any]) -> None:
        assert client.list_database_names() == []
        client.one.c.insert_one({})
        client["two"].c.insert_one({})
        assert client.list_database_names() == ["one", "two"]
        client.drop_database("one")
        client.drop_database(client.two)
        assert client.list_database_names() == []

    def test_default_database(self) -> None:
        assert JumonjiClient("mongodb://localhost/app").get_default_database().name == "app"
        assert JumonjiClient().get_default_database("fallback").name == "fallback"
        with pytest.raises(ConfigurationError):
            JumonjiClient().get_database()

    def test_closed_client(self, client: JumonjiClient[Any]) -> None:
        client.close()
        with pytest.raises(InvalidOperation):
            client.db.c.insert_one({})

    def test_context_manager(self) -> None:
        with JumonjiClient() as client:
            client.db.c.insert_one({})
        with pytest.raises(InvalidOperation):
            client.db.c.find_one()

    def test_private_attribute(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(AttributeError):
            client._private  # noqa: B018

    def test_document_class(self) -> None:
        client: JumonjiClient[Any] = JumonjiClient(document_class=OrderedDict)
        client.db.c.insert_one({"a": {"b": 1}})
        doc = client.db.c.find_one()
        assert isinstance(doc, OrderedDict) and isinstance(doc["a"], OrderedDict)

    def test_tz_aware(self) -> None:
        client: JumonjiClient[Any] = JumonjiClient(tz_aware=True)
        client.db.c.insert_one({"d": datetime.datetime(2020, 1, 1, 12, 0, 0, 123456)})
        stored = client.db.c.find_one()["d"]
        assert stored == datetime.datetime(2020, 1, 1, 12, 0, 0, 123000, tzinfo=datetime.timezone.utc)


class TestDatabase:
    def test_invalid_names(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(InvalidName):
            client["bad.name"]
        with pytest.raises(InvalidName):
            client.db["bad$name"]
        with pytest.raises(InvalidName):
            client.db[""]

    def test_create_collection(self, client: JumonjiClient[Any]) -> None:
        db = client.db
        coll = db.create_collection("things")
        assert db.list_collection_names() == ["things"]
        assert coll.count_documents({}) == 0
        with pytest.raises(CollectionInvalid):
            db.create_collection("things")
        db.create_collection("things", check_exists=False)

    def test_create_collection_validator_is_later(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(UnsupportedFeature) as excinfo:
            client.db.create_collection("v", validator={"$jsonSchema": {}})
        assert excinfo.value.spec_id == "J23"

    def test_list_collections_filter(self, client: JumonjiClient[Any]) -> None:
        client.db.a.insert_one({})
        client.db.b.insert_one({})
        assert client.db.list_collection_names(filter={"name": "b"}) == ["b"]
        infos = list(client.db.list_collections())
        assert {i["name"] for i in infos} == {"a", "b"}
        assert infos[0]["type"] == "collection"

    def test_drop_collection(self, client: JumonjiClient[Any]) -> None:
        client.db.a.insert_one({})
        result = client.db.drop_collection("a")
        assert result == {"ns": "db.a", "nIndexesWas": 1, "ok": 1.0}
        assert client.db.drop_collection("missing") == {"ok": 1.0}
        assert client.db.list_collection_names() == []

    def test_bool_raises(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(NotImplementedError):
            bool(client.db)
        with pytest.raises(NotImplementedError):
            bool(client.db.c)

    def test_equality(self, client: JumonjiClient[Any]) -> None:
        assert client.db == client["db"]
        assert client.db.c == client.db["c"]
        assert client.db.c != JumonjiClient().db.c

    def test_subcollection(self, client: JumonjiClient[Any]) -> None:
        assert client.db.posts.comments.name == "posts.comments"

    def test_misspelled_method_is_not_silent(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(TypeError, match="not callable"):
            client.db.c.insert({"a": 1})


# ---------------------------------------------------------------- inserts


class TestInsert:
    def test_insert_one_adds_id_to_caller_document(self, client: JumonjiClient[Any]) -> None:
        doc: dict[str, Any] = {"a": 1}
        result = client.db.c.insert_one(doc)
        assert isinstance(doc["_id"], ObjectId)
        assert result.inserted_id == doc["_id"]
        assert result.acknowledged is True

    def test_id_is_first_and_documents_are_copies(self, client: JumonjiClient[Any]) -> None:
        doc: dict[str, Any] = {"a": [1], "_id": 9}
        client.db.c.insert_one(doc)
        doc["a"].append(2)
        found = client.db.c.find_one()
        assert list(found) == ["_id", "a"]
        assert found["a"] == [1]
        found["a"].append(3)
        assert client.db.c.find_one()["a"] == [1]

    def test_duplicate_id(self, client: JumonjiClient[Any]) -> None:
        client.db.c.insert_one({"_id": 1})
        with pytest.raises(DuplicateKeyError) as excinfo:
            client.db.c.insert_one({"_id": 1})
        assert excinfo.value.code == 11000
        assert excinfo.value.details["keyValue"] == {"_id": 1}

    def test_int_and_float_ids_collide(self, client: JumonjiClient[Any]) -> None:
        client.db.c.insert_one({"_id": 1})
        with pytest.raises(DuplicateKeyError):
            client.db.c.insert_one({"_id": 1.0})

    def test_insert_many_ordered_stops(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(BulkWriteError) as excinfo:
            client.db.c.insert_many([{"_id": 1}, {"_id": 1}, {"_id": 2}])
        assert excinfo.value.code == 65
        assert excinfo.value.details["nInserted"] == 1
        assert excinfo.value.details["writeErrors"][0]["index"] == 1
        assert client.db.c.count_documents({}) == 1

    def test_insert_many_unordered_continues(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(BulkWriteError) as excinfo:
            client.db.c.insert_many([{"_id": 1}, {"_id": 1}, {"_id": 2}], ordered=False)
        assert excinfo.value.details["nInserted"] == 2

    def test_insert_many_rejects_empty_and_mapping(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(TypeError):
            client.db.c.insert_many([])
        with pytest.raises(TypeError):
            client.db.c.insert_many({"a": 1})

    def test_invalid_documents(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(TypeError):
            client.db.c.insert_one([("a", 1)])
        with pytest.raises(InvalidDocument):
            client.db.c.insert_one({"a": {1, 2}})
        with pytest.raises(InvalidDocument):
            client.db.c.insert_one({1: "a"})
        with pytest.raises(OverflowError):
            client.db.c.insert_one({"a": 2**64})
        with pytest.raises(WriteError) as excinfo:
            client.db.c.insert_one({"_id": [1]})
        assert excinfo.value.code == 53

    def test_tuples_become_lists_and_datetimes_normalise(self, client: JumonjiClient[Any]) -> None:
        tz = datetime.timezone(datetime.timedelta(hours=2))
        client.db.c.insert_one({"t": (1, 2), "d": datetime.datetime(2020, 1, 1, 12, tzinfo=tz)})
        doc = client.db.c.find_one()
        assert doc["t"] == [1, 2]
        assert doc["d"] == datetime.datetime(2020, 1, 1, 10)


# ---------------------------------------------------------------- queries


class TestFind:
    def test_equality_and_array_membership(self, coll: Any) -> None:
        assert ids(coll.find({"name": "apple"})) == [1]
        assert ids(coll.find({"tags": "fruit"})) == [1, 2]
        assert ids(coll.find({"tags": ["red", "fruit"]})) == [1]
        assert ids(coll.find({"meta.a": 2})) == [3]
        assert ids(coll.find({"tags.0": "yellow"})) == [2]

    def test_number_types_compare_across_int_and_float(self, coll: Any) -> None:
        assert ids(coll.find({"qty": 5.0})) == [1]
        assert ids(coll.find({"qty": {"$gt": 6}})) == [2, 3]

    def test_bool_is_not_a_number(self, client: JumonjiClient[Any]) -> None:
        client.db.c.insert_many([{"_id": 1, "v": True}, {"_id": 2, "v": 1}])
        assert ids(client.db.c.find({"v": 1})) == [2]
        assert ids(client.db.c.find({"v": True})) == [1]

    def test_null_matches_missing(self, coll: Any) -> None:
        assert ids(coll.find({"qty": None})) == [4, 5]
        assert ids(coll.find({"qty": {"$exists": False}})) == [5]
        assert ids(coll.find({"qty": {"$ne": None}})) == [1, 2, 3]

    def test_comparison_type_bracketing(self, coll: Any) -> None:
        assert ids(coll.find({"name": {"$gt": 5}})) == []
        assert ids(coll.find({"qty": {"$lte": 7.5}})) == [1, 3]

    def test_in_nin(self, coll: Any) -> None:
        assert ids(coll.find({"name": {"$in": ["apple", "date"]}})) == [1, 4]
        assert ids(coll.find({"qty": {"$nin": [5, None]}})) == [2, 3]
        assert ids(coll.find({"name": {"$in": [re.compile("^b")]}})) == [2]

    def test_logical(self, coll: Any) -> None:
        assert ids(coll.find({"$or": [{"_id": 1}, {"name": "date"}]})) == [1, 4]
        assert ids(coll.find({"$and": [{"tags": "fruit"}, {"qty": {"$gt": 10}}]})) == [2]
        assert ids(coll.find({"$nor": [{"tags": "fruit"}, {"qty": None}]})) == [3]
        assert ids(coll.find({"qty": {"$not": {"$gt": 6}}})) == [1, 4, 5]

    def test_regex(self, coll: Any) -> None:
        assert ids(coll.find({"name": {"$regex": "^e", "$options": "i"}})) == [5]
        assert ids(coll.find({"name": re.compile("ana")})) == [2]
        assert ids(coll.find({"name": {"$not": re.compile("^[a-d]")}})) == [5]

    def test_size_and_all(self, coll: Any) -> None:
        assert ids(coll.find({"tags": {"$size": 0}})) == [5]
        assert ids(coll.find({"tags": {"$all": ["fruit", "red"]}})) == [1]

    def test_query_errors_raise_on_iteration(self, coll: Any) -> None:
        cursor = coll.find({"a": {"$bogus": 1}})  # like PyMongo, find() itself is lazy
        with pytest.raises(OperationFailure) as excinfo:
            list(cursor)
        assert excinfo.value.code == 2
        assert excinfo.value.details["codeName"] == "BadValue"
        with pytest.raises(OperationFailure):
            list(coll.find({"$or": []}))
        with pytest.raises(OperationFailure):
            coll.find_one({"a": {"$in": 1}})
        with pytest.raises(UnsupportedFeature) as unsupported:
            coll.find_one({"$text": {"$search": "x"}})
        assert unsupported.value.spec_id == "J24"
        with pytest.raises(UnsupportedFeature) as where:
            coll.find_one({"$where": "true"})
        assert where.value.spec_id == "out of scope for v1"

    def test_let_variables_in_expr(self, coll: Any) -> None:
        found = coll.find({"$expr": {"$gt": ["$qty", "$$limit"]}}, let={"limit": 6})
        assert ids(found) == [2, 3]
        # $expr compares with the full BSON order: null and missing sort below numbers.
        result = coll.update_many(
            {"$expr": {"$lt": ["$qty", "$$cap"]}}, {"$set": {"low": True}}, let={"cap": 6}
        )
        assert result.modified_count == 3
        assert coll.delete_many({"$expr": {"$eq": ["$name", "$$n"]}}, let={"n": "date"}).deleted_count == 1

    def test_find_one_by_id_shorthand(self, coll: Any) -> None:
        assert coll.find_one(2)["name"] == "banana"
        assert coll.find_one({"_id": 99}) is None

    def test_filter_type_check(self, coll: Any) -> None:
        with pytest.raises(TypeError):
            coll.find("apple")


class TestJ03Operators:
    """Readable examples of the J03 semantics; tests/test_query_corpus.py covers parity."""

    @pytest.fixture()
    def c(self, client: JumonjiClient[Any]) -> Any:
        c = client.db.ops
        c.insert_many(
            [
                {"_id": 1, "v": 5, "arr": [1, [2, 3]], "docs": [{"a": 1, "b": 2}, {"a": 3}]},
                {"_id": 2, "v": "5", "arr": [], "docs": [{"a": 1}, {"b": 2}]},
                {"_id": 3, "v": 2**40, "bits": 0b1010, "bin": b"\x05"},
                {"_id": 4, "v": None, "s": "Hello", "r": re.compile("^x")},
            ]
        )
        return c

    def test_type_aliases_codes_and_number(self, c: Any) -> None:
        assert ids(c.find({"v": {"$type": "number"}})) == [1, 3]
        assert ids(c.find({"v": {"$type": 18}})) == [3]  # long
        assert ids(c.find({"v": {"$type": ["string", "null"]}})) == [2, 4]
        assert ids(c.find({"arr": {"$type": "array"}})) == [1, 2]

    def test_elem_match_value_and_document_forms(self, c: Any) -> None:
        assert ids(c.find({"docs": {"$elemMatch": {"a": 1, "b": 2}}})) == [1]
        assert ids(c.find({"arr": {"$elemMatch": {"$gte": 1}}})) == [1]

    def test_positional_path_does_not_expand_nested_arrays(self, c: Any) -> None:
        assert ids(c.find({"arr.1": 2})) == []
        assert ids(c.find({"arr.1": [2, 3]})) == [1]

    def test_missing_in_array_of_documents_matches_null(self, c: Any) -> None:
        # 1 and 2 have an element without "b"; 3 and 4 have no "docs" at all.
        assert ids(c.find({"docs.b": None})) == [1, 2, 3, 4]
        c.insert_one({"_id": 5, "docs": [{"b": 5}]})
        assert 5 not in ids(c.find({"docs.b": None}))

    def test_bitwise_and_mod(self, c: Any) -> None:
        assert ids(c.find({"bits": {"$bitsAllSet": [1, 3]}})) == [3]
        assert ids(c.find({"bin": {"$bitsAnySet": 4}})) == [3]
        assert ids(c.find({"v": {"$mod": [2, 1]}})) == [1]

    def test_expr_and_json_schema(self, c: Any) -> None:
        assert ids(c.find({"$expr": {"$eq": [{"$size": {"$ifNull": ["$docs", []]}}, 2]}})) == [1, 2]
        schema = {"required": ["s"], "properties": {"s": {"bsonType": "string", "pattern": "^H"}}}
        assert ids(c.find({"$jsonSchema": schema})) == [4]
        with pytest.raises(OperationFailure) as excinfo:
            c.find_one({"$jsonSchema": {"format": "date"}})
        assert excinfo.value.code == 9

    def test_regex_operator_vs_stored_regex(self, c: Any) -> None:
        assert ids(c.find({"s": {"$regex": "^h", "$options": "i"}})) == [4]
        assert ids(c.find({"r": re.compile("^x")})) == [4]  # same BSON regex (flags "u")
        assert ids(c.find({"r": {"$regex": "^x"}})) == []  # flags "" differ from "u"


class TestProjection:
    def test_inclusion(self, coll: Any) -> None:
        assert coll.find_one({"_id": 1}, {"name": 1}) == {"_id": 1, "name": "apple"}
        assert coll.find_one({"_id": 1}, {"name": 1, "_id": 0}) == {"name": "apple"}
        assert coll.find_one({"_id": 1}, ["qty"]) == {"_id": 1, "qty": 5}
        assert coll.find_one({"_id": 1}, {"meta.a": 1}) == {"_id": 1, "meta": {"a": 1}}

    def test_exclusion(self, coll: Any) -> None:
        doc = coll.find_one({"_id": 2}, {"tags": 0, "qty": 0})
        assert doc == {"_id": 2, "name": "banana"}
        assert coll.find_one({"_id": 4}, {"_id": 0}) == {"name": "date", "qty": None}

    def test_mixed_is_rejected(self, coll: Any) -> None:
        with pytest.raises(OperationFailure) as excinfo:
            coll.find({}, {"name": 1, "qty": 0})
        assert excinfo.value.code == 31254


class TestCursor:
    def test_sort_skip_limit(self, coll: Any) -> None:
        assert ids(coll.find().sort("qty", DESCENDING)) == [2, 3, 1, 4, 5]
        assert ids(coll.find().sort([("qty", ASCENDING)])) == [4, 5, 1, 3, 2]
        assert ids(coll.find().sort({"name": 1}).skip(1).limit(2)) == [1, 2]
        assert ids(coll.find(sort=[("_id", -1)], limit=2)) == [5, 4]

    def test_sort_strings_are_binary_order(self, coll: Any) -> None:
        names = [d["name"] for d in coll.find({}, {"name": 1}).sort("name")]
        assert names == ["Eggplant", "apple", "banana", "carrot", "date"]

    def test_sort_arrays_use_min_and_max_elements(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"_id": 1, "v": [5, 1]}, {"_id": 2, "v": [3]}, {"_id": 3, "v": []}])
        assert ids(c.find().sort("v", 1)) == [3, 1, 2]
        assert ids(c.find().sort("v", -1)) == [1, 2, 3]

    def test_cannot_modify_after_iteration(self, coll: Any) -> None:
        cursor = coll.find()
        next(cursor)
        with pytest.raises(InvalidOperation):
            cursor.limit(1)

    def test_rewind_clone_to_list(self, coll: Any) -> None:
        cursor = coll.find().sort("_id")
        assert len(cursor.to_list()) == 5
        assert cursor.alive is False
        assert len(cursor.rewind().to_list(2)) == 2
        assert ids(cursor.clone()) == [1, 2, 3, 4, 5]

    def test_indexing_and_slicing(self, coll: Any) -> None:
        assert coll.find().sort("_id")[2]["_id"] == 3
        assert ids(coll.find().sort("_id")[1:3]) == [2, 3]
        with pytest.raises(IndexError):
            coll.find()[50]
        assert ids(coll.find()[2:2]) == []

    def test_distinct(self, coll: Any) -> None:
        assert coll.distinct("tags") == ["fruit", "orange", "red", "veg", "yellow"]
        assert coll.distinct("qty", {"qty": {"$gt": 6}}) == [7.5, 12]
        assert coll.find({"tags": "fruit"}).distinct("name") == ["apple", "banana"]

    def test_unsupported_cursor_options(self, coll: Any) -> None:
        with pytest.raises(UnsupportedFeature):
            coll.find().hint("x")
        with pytest.raises(UnsupportedFeature):
            coll.find().explain()
        with pytest.raises(UnsupportedFeature):
            coll.find({}, session=object())

    def test_counts(self, coll: Any) -> None:
        assert coll.count_documents({"tags": "fruit"}) == 2
        assert coll.count_documents({}, skip=1, limit=2) == 2
        assert coll.estimated_document_count() == 5
        assert coll.database.missing.estimated_document_count() == 0


# ---------------------------------------------------------------- updates & deletes


class TestUpdate:
    def test_update_one_set_inc_unset(self, coll: Any) -> None:
        result = coll.update_one({"_id": 1}, {"$set": {"meta.b": 2}, "$inc": {"qty": 1}})
        assert (result.matched_count, result.modified_count, result.upserted_id) == (1, 1, None)
        coll.update_one({"_id": 1}, {"$unset": {"tags": ""}})
        assert coll.find_one({"_id": 1}) == {"_id": 1, "name": "apple", "qty": 6, "meta": {"a": 1, "b": 2}}

    def test_update_many_and_no_op(self, coll: Any) -> None:
        result = coll.update_many({"tags": "fruit"}, {"$set": {"fruit": True}})
        assert (result.matched_count, result.modified_count) == (2, 2)
        again = coll.update_many({"tags": "fruit"}, {"$set": {"fruit": True}})
        assert (again.matched_count, again.modified_count) == (2, 0)

    def test_set_true_over_one_counts_as_modified(self, client: JumonjiClient[Any]) -> None:
        client.db.c.insert_one({"_id": 1, "v": 1})
        assert client.db.c.update_one({"_id": 1}, {"$set": {"v": True}}).modified_count == 1

    def test_upsert(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        result = c.update_one({"sku": "a1", "qty": {"$gt": 1}}, {"$set": {"n": 1},
                              "$setOnInsert": {"created": True}}, upsert=True)
        assert result.matched_count == 0 and isinstance(result.upserted_id, ObjectId)
        doc = c.find_one({"_id": result.upserted_id}, {"_id": 0})
        assert doc == {"sku": "a1", "n": 1, "created": True}
        second = c.update_one({"sku": "a1"}, {"$set": {"n": 2}, "$setOnInsert": {"x": 1}}, upsert=True)
        assert second.upserted_id is None and second.matched_count == 1
        assert "x" not in c.find_one({"sku": "a1"})

    def test_replace_one(self, coll: Any) -> None:
        result = coll.replace_one({"_id": 2}, {"name": "blueberry"})
        assert result.modified_count == 1
        assert coll.find_one({"_id": 2}) == {"_id": 2, "name": "blueberry"}
        with pytest.raises(ValueError):
            coll.replace_one({"_id": 2}, {"$set": {"a": 1}})
        with pytest.raises(WriteError) as excinfo:
            coll.replace_one({"_id": 2}, {"_id": 3, "name": "x"})
        assert excinfo.value.code == 66
        upserted = coll.replace_one({"_id": 10}, {"name": "fig"}, upsert=True)
        assert upserted.upserted_id == 10

    def test_update_validation(self, coll: Any) -> None:
        with pytest.raises(ValueError, match="cannot be empty"):
            coll.update_one({}, {})
        with pytest.raises(ValueError, match=r"only works with \$ operators"):
            coll.update_one({}, {"name": "x"})
        with pytest.raises(WriteError) as unknown:
            coll.update_one({"_id": 1}, {"$bogus": {"a": 1}})
        assert unknown.value.code == 9
        with pytest.raises(WriteError) as immutable:
            coll.update_one({"_id": 1}, {"$set": {"_id": 99}})
        assert immutable.value.code == 66
        with pytest.raises(WriteError) as mismatch:
            coll.update_one({"_id": 1}, {"$inc": {"name": 1}})
        assert mismatch.value.code == 14
        with pytest.raises(WriteError) as conflict:
            coll.update_one({"_id": 1}, {"$set": {"meta": 1, "meta.a": 2}})
        assert conflict.value.code == 40

    def test_array_operators_and_positional(self, coll: Any) -> None:
        coll.update_one({"_id": 1}, {"$push": {"tags": {"$each": ["a", "b"], "$position": 0}}})
        assert coll.find_one({"_id": 1})["tags"] == ["a", "b", "red", "fruit"]
        coll.update_one({"_id": 1, "tags": "red"}, {"$set": {"tags.$": "RED"}})
        # Like mongod, $[t] requires the array to exist in every matched document.
        coll.update_many(
            {"tags": {"$exists": True}}, {"$set": {"tags.$[t]": "FRUIT"}}, array_filters=[{"t": "fruit"}]
        )
        assert coll.find_one({"_id": 1})["tags"] == ["a", "b", "RED", "FRUIT"]
        assert coll.find_one({"_id": 2})["tags"] == ["yellow", "FRUIT"]
        coll.update_one({"_id": 1}, {"$pull": {"tags": {"$in": ["a", "b"]}}, "$addToSet": {"x": 1}})
        assert coll.find_one({"_id": 1})["tags"] == ["RED", "FRUIT"]

    def test_unsupported_update_features(self, coll: Any) -> None:
        # J05 operators ($push, $pull, etc.), pipeline-style updates, and array_filters
        # are all implemented now.  The only remaining update-related stub is sort= in
        # update_one, which arrives with J06.
        with pytest.raises(UnsupportedFeature) as sort_exc:
            coll.update_one({"_id": 1}, {"$set": {"a": 1}}, sort={"a": 1})
        assert sort_exc.value.spec_id == "J06"


class TestBulkWrite:
    def test_result_counts(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"_id": 1, "a": 1}, {"_id": 2, "a": 2}])
        result = c.bulk_write(
            [
                jumonji.InsertOne({"_id": 3}),
                jumonji.UpdateMany({}, {"$set": {"z": 1}}),
                jumonji.ReplaceOne({"_id": 9}, {"a": 9}, upsert=True),
                jumonji.DeleteOne({"_id": 3}),
            ]
        )
        assert isinstance(result, jumonji.BulkWriteResult)
        assert (result.inserted_count, result.matched_count, result.modified_count) == (1, 3, 3)
        assert (result.deleted_count, result.upserted_count, result.upserted_ids) == (1, 1, {2: 9})

    def test_client_side_validation_runs_before_any_write(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        with pytest.raises(ValueError, match=r"only works with \$ operators"):
            c.bulk_write([jumonji.InsertOne({"_id": 1}), jumonji.UpdateOne({}, {"a": 1})])
        assert c.count_documents({}) == 0
        with pytest.raises(TypeError, match="requests must be a list"):
            c.bulk_write((jumonji.InsertOne({}),))  # type: ignore[arg-type]
        with pytest.raises(InvalidOperation, match="No operations to execute"):
            c.bulk_write([])
        with pytest.raises(TypeError, match="is not a valid request"):
            c.bulk_write([{"insertOne": {}}])  # type: ignore[list-item]
        with pytest.raises(TypeError):
            jumonji.DeleteOne(5)  # type: ignore[arg-type]

    def test_insert_one_request_adds_id(self, client: JumonjiClient[Any]) -> None:
        doc: dict[str, Any] = {"a": 1}
        client.db.c.bulk_write([jumonji.InsertOne(doc)])
        assert isinstance(doc["_id"], ObjectId)

    def test_unsupported_request_options(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(UnsupportedFeature) as excinfo:
            client.db.c.bulk_write([jumonji.UpdateOne({}, {"$set": {"a": 1}}, hint="_id_")])
        assert excinfo.value.spec_id == "J12"

    def test_operation_repr_and_equality(self) -> None:
        assert repr(jumonji.DeleteOne({"a": 1})) == "DeleteOne({'a': 1}, None, None)"
        assert jumonji.UpdateOne({"a": 1}, {"$set": {"b": 1}}) == jumonji.UpdateOne(
            {"a": 1}, {"$set": {"b": 1}}
        )


class TestDelete:
    def test_delete_one_and_many(self, coll: Any) -> None:
        assert coll.delete_one({"tags": "fruit"}).deleted_count == 1
        assert coll.delete_many({"tags": "fruit"}).deleted_count == 1
        assert coll.delete_many({}).deleted_count == 3
        assert coll.count_documents({}) == 0

    def test_delete_frees_unique_key(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.create_index("email", unique=True)
        c.insert_one({"email": "a@x"})
        c.delete_one({"email": "a@x"})
        c.insert_one({"email": "a@x"})


# ---------------------------------------------------------------- indexes & management


class TestIndexes:
    def test_create_and_describe(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        assert c.create_index([("a", ASCENDING), ("b", DESCENDING)]) == "a_1_b_-1"
        assert c.create_index("email", unique=True, name="by_email") == "by_email"
        info = c.index_information()
        assert info["_id_"] == {"v": 2, "key": [("_id", 1)]}
        assert info["a_1_b_-1"] == {"v": 2, "key": [("a", 1), ("b", -1)]}
        assert info["by_email"]["unique"] is True
        names = [i["name"] for i in c.list_indexes()]
        assert names == ["_id_", "a_1_b_-1", "by_email"]

    def test_idempotent_and_conflicts(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.create_index("a")
        assert c.create_index("a") == "a_1"
        with pytest.raises(OperationFailure) as excinfo:
            c.create_index("b", name="a_1")
        assert excinfo.value.code == 86

    def test_unique_build_on_existing_duplicates(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.insert_many([{"a": 1}, {"a": 1}])
        with pytest.raises(DuplicateKeyError):
            c.create_index("a", unique=True)
        assert "a_1" not in c.index_information()

    def test_unique_on_update(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.create_index("a", unique=True)
        c.insert_many([{"_id": 1, "a": 1}, {"_id": 2, "a": 2}])
        with pytest.raises(DuplicateKeyError):
            c.update_one({"_id": 2}, {"$set": {"a": 1}})
        assert c.find_one({"_id": 2})["a"] == 2

    def test_unique_treats_missing_as_null(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.create_index("a", unique=True)
        c.insert_one({"b": 1})
        with pytest.raises(DuplicateKeyError):
            c.insert_one({"b": 2})

    def test_drop_index(self, client: JumonjiClient[Any]) -> None:
        c = client.db.c
        c.create_index("a")
        c.create_index("b")
        c.drop_index("a_1")
        c.drop_index([("b", 1)])
        assert list(c.index_information()) == ["_id_"]
        c.drop_index("zzz")  # mongod 9.0: dropping a missing index is a no-op
        with pytest.raises(OperationFailure) as id_index:
            c.drop_index("_id_")
        assert id_index.value.code == 72
        c.create_index("x")
        c.drop_indexes()
        assert list(c.index_information()) == ["_id_"]

    def test_later_index_options(self, client: JumonjiClient[Any]) -> None:
        with pytest.raises(UnsupportedFeature) as excinfo:
            client.db.c.create_index("a", expireAfterSeconds=10)
        assert excinfo.value.spec_id == "J11"


class TestCollectionManagement:
    def test_drop(self, coll: Any) -> None:
        coll.drop()
        assert coll.database.list_collection_names() == []
        assert coll.count_documents({}) == 0

    def test_rename(self, coll: Any) -> None:
        coll.rename("renamed")
        db = coll.database
        assert db.list_collection_names() == ["renamed"]
        assert db.renamed.count_documents({}) == 5
        db.other.insert_one({})
        with pytest.raises(OperationFailure) as exists:
            db.renamed.rename("other")
        assert exists.value.code == 48
        db.renamed.rename("other", dropTarget=True)
        assert db.other.count_documents({}) == 5


# ---------------------------------------------------------------- ObjectId


class TestObjectId:
    def test_roundtrip_and_validation(self) -> None:
        oid = ObjectId()
        assert ObjectId(str(oid)) == oid
        assert ObjectId(oid.binary) == oid
        assert ObjectId.is_valid(str(oid))
        assert not ObjectId.is_valid("nope")
        with pytest.raises(InvalidId):
            ObjectId("zz" * 12)
        with pytest.raises(TypeError):
            ObjectId(12)  # type: ignore[arg-type]

    def test_ordering_and_time(self) -> None:
        first, second = ObjectId(), ObjectId()
        assert first < second
        assert first.generation_time.tzinfo is datetime.timezone.utc
        when = datetime.datetime(2020, 5, 1, tzinfo=datetime.timezone.utc)
        assert ObjectId.from_datetime(when).generation_time == when

    def test_matches_bson_when_installed(self) -> None:
        bson = pytest.importorskip("bson")
        oid = ObjectId()
        assert str(bson.ObjectId(oid.binary)) == str(oid)
