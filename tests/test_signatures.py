"""J01: method names and parameter lists match PyMongo 4.x for the supported subset."""

import inspect

import pytest

import jumonji

pymongo = pytest.importorskip("pymongo")

from pymongo.synchronous.collection import Collection as PyCollection  # noqa: E402
from pymongo.synchronous.cursor import Cursor as PyCursor  # noqa: E402
from pymongo.synchronous.database import Database as PyDatabase  # noqa: E402
from pymongo.synchronous.mongo_client import MongoClient as PyMongoClient  # noqa: E402

SUPPORTED = [
    (
        jumonji.JumonjiClient,
        PyMongoClient,
        ["__init__", "get_database", "get_default_database", "list_database_names",
         "drop_database", "close"],
    ),
    (
        jumonji.Database,
        PyDatabase,
        ["__init__", "get_collection", "create_collection", "list_collection_names",
         "list_collections", "drop_collection"],
    ),
    (
        jumonji.Collection,
        PyCollection,
        ["insert_one", "insert_many", "find", "find_one", "count_documents",
         "estimated_document_count", "update_one", "update_many", "replace_one",
         "delete_one", "delete_many", "distinct", "create_index", "drop_index",
         "drop_indexes", "index_information", "list_indexes", "drop", "rename", "options",
         "bulk_write", "find_one_and_delete", "find_one_and_replace",
         "find_one_and_update"],
    ),
    (jumonji.InsertOne, pymongo.InsertOne, ["__init__"]),
    (jumonji.UpdateOne, pymongo.UpdateOne, ["__init__"]),
    (jumonji.UpdateMany, pymongo.UpdateMany, ["__init__"]),
    (jumonji.ReplaceOne, pymongo.ReplaceOne, ["__init__"]),
    (jumonji.DeleteOne, pymongo.DeleteOne, ["__init__"]),
    (jumonji.DeleteMany, pymongo.DeleteMany, ["__init__"]),
    (jumonji.BulkWriteResult, pymongo.results.BulkWriteResult, ["__init__"]),
    (jumonji.UpdateResult, pymongo.results.UpdateResult, ["__init__"]),
    (jumonji.DeleteResult, pymongo.results.DeleteResult, ["__init__"]),
    (jumonji.InsertOneResult, pymongo.results.InsertOneResult, ["__init__"]),
    (jumonji.InsertManyResult, pymongo.results.InsertManyResult, ["__init__"]),
    (
        jumonji.Cursor,
        PyCursor,
        ["__init__", "sort", "skip", "limit", "batch_size", "next", "to_list", "clone",
         "close", "rewind", "distinct", "max_time_ms", "comment", "allow_disk_use",
         "hint", "explain", "collation", "where", "min", "max", "__getitem__"],
    ),
]


def _params(func: object) -> list[tuple[str, object, inspect._ParameterKind]]:
    signature = inspect.signature(func)  # type: ignore[arg-type]
    return [(p.name, p.default, p.kind) for p in signature.parameters.values()]


@pytest.mark.parametrize(
    "ours, theirs, name",
    [(ours, theirs, name) for ours, theirs, names in SUPPORTED for name in names],
    ids=lambda v: v if isinstance(v, str) else getattr(v, "__name__", str(v)),
)
def test_signature_matches_pymongo(ours: type, theirs: type, name: str) -> None:
    assert _params(getattr(ours, name)) == _params(getattr(theirs, name))


def test_mongo_client_alias() -> None:
    assert jumonji.MongoClient is jumonji.JumonjiClient


RESULT_PROPERTIES = {
    "BulkWriteResult": ["acknowledged", "bulk_api_result", "inserted_count", "matched_count",
                        "modified_count", "deleted_count", "upserted_count", "upserted_ids"],
    "UpdateResult": ["acknowledged", "raw_result", "matched_count", "modified_count",
                     "upserted_id", "did_upsert"],
    "DeleteResult": ["acknowledged", "raw_result", "deleted_count"],
    "InsertOneResult": ["acknowledged", "inserted_id"],
    "InsertManyResult": ["acknowledged", "inserted_ids"],
}


@pytest.mark.parametrize("name", sorted(RESULT_PROPERTIES))
def test_result_properties_match_pymongo(name: str) -> None:
    ours, theirs = getattr(jumonji, name), getattr(pymongo.results, name)
    for prop in RESULT_PROPERTIES[name]:
        assert isinstance(getattr(theirs, prop), property), prop
        assert isinstance(getattr(ours, prop), property), prop


def test_error_hierarchy_matches_pymongo() -> None:
    from jumonji import errors

    for name in ["OperationFailure", "WriteError", "DuplicateKeyError", "BulkWriteError",
                 "ConfigurationError", "InvalidOperation", "InvalidName", "CollectionInvalid"]:
        ours = getattr(errors, name)
        theirs = getattr(pymongo.errors, name)
        our_bases = [b.__name__ for b in ours.__mro__ if b.__module__ == "jumonji.errors"]
        their_bases = [b.__name__ for b in theirs.__mro__ if b.__module__ == "pymongo.errors"]
        assert [n.replace("JumonjiError", "PyMongoError") for n in our_bases] == their_bases
