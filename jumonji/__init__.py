"""Jumonji: an embedded, serverless, MongoDB-compatible document database for Python."""

from jumonji import errors
from jumonji.client import JumonjiClient, MongoClient
from jumonji.collection import Collection, ReturnDocument
from jumonji.cursor import ASCENDING, DESCENDING, CommandCursor, Cursor
from jumonji.database import Database
from jumonji.decimal128 import Decimal128
from jumonji.int64 import Int64
from jumonji.max_key import MaxKey
from jumonji.min_key import MinKey
from jumonji.objectid import ObjectId
from jumonji.timestamp import Timestamp
from jumonji.operations import (
    DeleteMany,
    DeleteOne,
    InsertOne,
    ReplaceOne,
    UpdateMany,
    UpdateOne,
)
from jumonji.results import (
    BulkWriteResult,
    DeleteResult,
    InsertManyResult,
    InsertOneResult,
    UpdateResult,
)

__version__ = "0.0.5"

__all__ = [
    "ASCENDING",
    "DESCENDING",
    "BulkWriteResult",
    "Collection",
    "CommandCursor",
    "Cursor",
    "Database",
    "Decimal128",
    "DeleteMany",
    "DeleteOne",
    "DeleteResult",
    "InsertManyResult",
    "InsertOne",
    "InsertOneResult",
    "Int64",
    "JumonjiClient",
    "MaxKey",
    "MinKey",
    "MongoClient",
    "ObjectId",
    "ReplaceOne",
    "ReturnDocument",
    "Timestamp",
    "UpdateMany",
    "UpdateOne",
    "UpdateResult",
    "errors",
    "__version__",
]
