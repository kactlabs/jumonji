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
         "drop_indexes", "index_information", "list_indexes", "drop", "rename", "options"],
    ),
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
