"""Jumonji: an embedded, serverless, MongoDB-compatible document database for Python."""

from jumonji import errors
from jumonji.client import JumonjiClient, MongoClient
from jumonji.collection import Collection
from jumonji.cursor import ASCENDING, DESCENDING, CommandCursor, Cursor
from jumonji.database import Database
from jumonji.objectid import ObjectId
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

__version__ = "0.0.4"

__all__ = [
    "ASCENDING",
    "DESCENDING",
    "BulkWriteResult",
    "Collection",
    "CommandCursor",
    "Cursor",
    "Database",
    "DeleteMany",
    "DeleteOne",
    "DeleteResult",
    "InsertManyResult",
    "InsertOne",
    "InsertOneResult",
    "JumonjiClient",
    "MongoClient",
    "ObjectId",
    "ReplaceOne",
    "UpdateMany",
    "UpdateOne",
    "UpdateResult",
    "errors",
    "__version__",
]
