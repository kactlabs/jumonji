"""Database level operations, mirroring ``pymongo.database.Database``."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import TYPE_CHECKING, Any, Generic, NoReturn, TypeVar

from jumonji._match import compile_filter
from jumonji._store import ID_INDEX_NAME
from jumonji._values import encode_document
from jumonji.collection import Collection, validate_collection_name
from jumonji.cursor import CommandCursor
from jumonji.errors import CollectionInvalid, InvalidName, UnsupportedFeature

if TYPE_CHECKING:
    from jumonji.client import JumonjiClient

_DocumentType = TypeVar("_DocumentType", bound=MutableMapping[str, Any])

_INVALID_DB_CHARS = (" ", ".", "$", "/", "\\", "\x00", '"')

_CREATE_OPTIONS_LATER = {
    "validator": "J23",
    "validationLevel": "J23",
    "validationAction": "J23",
    "capped": "J10",
    "size": "J10",
    "max": "J10",
    "timeseries": "out of scope for v1",
    "expireAfterSeconds": "J11",
    "collation": "not in the 1FS32 spec",
    "viewOn": "J17",
    "pipeline": "J17",
    "changeStreamPreAndPostImages": "J22",
    "clusteredIndex": "J11",
    "encryptedFields": "out of scope for v1",
}


def validate_database_name(name: Any) -> None:
    if not isinstance(name, str):
        raise TypeError(f"name must be an instance of str, not {type(name)}")
    if not name:
        raise InvalidName("database name cannot be the empty string")
    for char in _INVALID_DB_CHARS:
        if char in name:
            raise InvalidName(f"database names cannot contain the character {char!r}")


class Database(Generic[_DocumentType]):
    """A Jumonji database, mirroring ``pymongo.database.Database``."""

    def __init__(
        self,
        client: JumonjiClient[_DocumentType],
        name: str,
        codec_options: Any | None = None,
        read_preference: Any | None = None,
        write_concern: Any | None = None,
        read_concern: Any | None = None,
    ) -> None:
        validate_database_name(name)
        if codec_options is not None:
            raise UnsupportedFeature("codec_options=", "J08")
        if write_concern is not None:
            raise UnsupportedFeature("write_concern=", "J13")
        self.__client = client
        self.__name = name

    @property
    def client(self) -> JumonjiClient[_DocumentType]:
        return self.__client

    @property
    def name(self) -> str:
        return self.__name

    def __getattr__(self, name: str) -> Collection[_DocumentType]:
        if name.startswith("_"):
            raise AttributeError(
                f"Database has no attribute {name!r}. To access the {name} collection, use "
                f"database[{name!r}]."
            )
        return self.__getitem__(name)

    def __getitem__(self, name: str) -> Collection[_DocumentType]:
        return Collection(self, name)

    def __repr__(self) -> str:
        return f"Database({self.__client!r}, {self.__name!r})"

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, Database):
            return self.__client == other.client and self.__name == other.name
        return NotImplemented

    def __ne__(self, other: Any) -> bool:
        return not self == other

    def __hash__(self) -> int:
        return hash((self.__client, self.__name))

    def __bool__(self) -> NoReturn:
        raise NotImplementedError(
            "Database objects do not implement truth value testing or bool(). Please "
            "compare with None instead: database is not None"
        )

    def __iter__(self) -> Database[_DocumentType]:
        return self

    def __next__(self) -> NoReturn:
        raise TypeError("'Database' object is not iterable")

    next = __next__

    def __call__(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise TypeError(
            f"'Database' object is not callable. If you meant to call the '{self.__name}' "
            "method on a 'JumonjiClient' object it is failing because no such method exists."
        )

    # ---- collections

    def get_collection(
        self,
        name: str,
        codec_options: Any | None = None,
        read_preference: Any | None = None,
        write_concern: Any | None = None,
        read_concern: Any | None = None,
    ) -> Collection[_DocumentType]:
        return Collection(
            self,
            name,
            codec_options=codec_options,
            read_preference=read_preference,
            write_concern=write_concern,
            read_concern=read_concern,
        )

    def _create_collection_data(
        self, name: str, options: Mapping[str, Any], check_exists: bool
    ) -> None:
        for option in options:
            if option in _CREATE_OPTIONS_LATER:
                raise UnsupportedFeature(
                    f"create_collection(..., {option}=...)", _CREATE_OPTIONS_LATER[option]
                )
            raise CollectionInvalid(f"unknown collection option: {option!r}")
        store = self.__client._store()
        with self.__client._store_lock():
            self.__client._check_open()
            if store.get(self.__name, name) is not None:
                if check_exists:
                    raise CollectionInvalid(f"collection {name} already exists")
                return
            store.ensure(self.__name, name)

    def create_collection(
        self,
        name: str,
        codec_options: Any | None = None,
        read_preference: Any | None = None,
        write_concern: Any | None = None,
        read_concern: Any | None = None,
        session: Any | None = None,
        check_exists: bool | None = True,
        **kwargs: Any,
    ) -> Collection[_DocumentType]:
        if session is not None:
            raise UnsupportedFeature("session=", "J20")
        validate_collection_name(name)
        self._create_collection_data(name, kwargs, check_exists=bool(check_exists))
        return self.get_collection(
            name,
            codec_options=codec_options,
            read_preference=read_preference,
            write_concern=write_concern,
            read_concern=read_concern,
        )

    def _collection_infos(self) -> list[dict[str, Any]]:
        store = self.__client._store()
        # Use store lock for database-level metadata operations
        with self.__client._store_lock():
            self.__client._check_open()
            names = store.collection_names(self.__name)
        return [
            {
                "name": name,
                "type": "collection",
                "options": {},
                "info": {"readOnly": False},
                "idIndex": {"v": 2, "key": {"_id": 1}, "name": ID_INDEX_NAME},
            }
            for name in names
        ]

    def list_collections(
        self,
        session: Any | None = None,
        filter: Mapping[str, Any] | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> CommandCursor[MutableMapping[str, Any]]:
        if session is not None:
            raise UnsupportedFeature("session=", "J20")
        infos = self._collection_infos()
        if filter:
            predicate = compile_filter(encode_document(filter))
            infos = [info for info in infos if predicate(info)]
        if kwargs.get("nameOnly"):
            infos = [{"name": info["name"], "type": info["type"]} for info in infos]
        documents: list[MutableMapping[str, Any]] = list(infos)
        return CommandCursor(documents)

    def list_collection_names(
        self,
        session: Any | None = None,
        filter: Mapping[str, Any] | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> list[str]:
        cursor = self.list_collections(session=session, filter=filter, comment=comment)
        return [info["name"] for info in cursor]

    def drop_collection(
        self,
        name_or_collection: str | Collection[Any],
        session: Any | None = None,
        comment: Any | None = None,
        encrypted_fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if session is not None:
            raise UnsupportedFeature("session=", "J20")
        if encrypted_fields is not None:
            raise UnsupportedFeature("encrypted_fields=", "out of scope for v1")
        name = name_or_collection
        if isinstance(name, Collection):
            name = name.name
        if not isinstance(name, str):
            raise TypeError("name_or_collection must be an instance of str")
        store = self.__client._store()
        with self.__client._store_lock():
            self.__client._check_open()
            data = store.drop_collection(self.__name, name)
        if data is None:
            return {"ok": 1.0}
        return {"ns": data.namespace, "nIndexesWas": len(data.indexes), "ok": 1.0}

    def command(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("Database.command()", "J29")

    def aggregate(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("Database.aggregate()", "J17")

    def watch(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("Database.watch()", "J22")
