"""Jumonji: an embedded, serverless, MongoDB-compatible document database for Python."""

from jumonji import errors
from jumonji.client import JumonjiClient, MongoClient
from jumonji.collection import Collection
from jumonji.cursor import ASCENDING, DESCENDING, CommandCursor, Cursor
from jumonji.database import Database
from jumonji.objectid import ObjectId
from jumonji.results import DeleteResult, InsertManyResult, InsertOneResult, UpdateResult

__version__ = "0.0.2"

__all__ = [
    "ASCENDING",
    "DESCENDING",
    "Collection",
    "CommandCursor",
    "Cursor",
    "Database",
    "DeleteResult",
    "InsertManyResult",
    "InsertOneResult",
    "JumonjiClient",
    "MongoClient",
    "ObjectId",
    "UpdateResult",
    "errors",
    "__version__",
]
