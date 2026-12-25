"""The Jumonji client, mirroring ``pymongo.mongo_client.MongoClient``.

J01 ships the in-memory store only. Each client owns its own data, so two clients never
share documents. On-disk engines (SQLite, LMDB) are spec items J09 and J10.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, MutableMapping, Sequence
from contextlib import AbstractContextManager
from typing import Any, Generic, NoReturn, TypeVar, cast
from urllib.parse import unquote, urlsplit

from jumonji._store import MemoryStore
from jumonji.database import Database, validate_database_name
from jumonji.errors import ConfigurationError, InvalidOperation, UnsupportedFeature

_DocumentType = TypeVar("_DocumentType", bound=MutableMapping[str, Any])

MEMORY_URI = "memory://"

# PyMongo connection options that describe networking, pooling, TLS or authentication.
# They have no effect on an embedded database, so they are accepted and ignored.
_NETWORK_OPTIONS = frozenset(
    option.lower()
    for option in (
        "appname", "authMechanism", "authMechanismProperties", "authSource", "compressors",
        "connect", "connectTimeoutMS", "directConnection", "heartbeatFrequencyMS",
        "loadBalanced", "localThresholdMS", "maxConnecting", "maxIdleTimeMS", "maxPoolSize",
        "minPoolSize", "password", "readPreference", "readPreferenceTags", "readConcernLevel",
        "replicaSet", "retryReads", "retryWrites", "serverMonitoringMode",
        "serverSelectionTimeoutMS", "socketTimeoutMS", "srvMaxHosts", "srvServiceName",
        "timeoutMS", "tls", "tlsAllowInvalidCertificates", "tlsAllowInvalidHostnames",
        "tlsCAFile", "tlsCertificateKeyFile", "tlsCertificateKeyFilePassword", "tlsCRLFile",
        "tlsDisableOCSPEndpointCheck", "tlsInsecure", "username", "waitQueueTimeoutMS",
        "zlibCompressionLevel", "driver", "server_api", "event_listeners",
        "uuidRepresentation", "unicode_decode_error_handler",
    )
)
_LATER_OPTIONS = {
    "w": "J13",
    "journal": "J13",
    "wtimeoutms": "J13",
    "type_registry": "J08",
    "datetime_conversion": "J08",
    "tzinfo": "J08",
    "auto_encryption_opts": "out of scope for v1",
    "mongo_version": "J07",
}


def _is_memory_host(host: str) -> bool:
    if host == MEMORY_URI or host.startswith(("mongodb://", "mongodb+srv://")):
        return True
    hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return hostname in ("localhost", "127.0.0.1", "::1", "[::1]")


def _default_database_from_uri(host: str) -> str | None:
    if not host.startswith(("mongodb://", "mongodb+srv://")):
        return None
    path = urlsplit(host).path.lstrip("/")
    if not path:
        return None
    return unquote(path)


class JumonjiClient(Generic[_DocumentType]):
    """An embedded, PyMongo-compatible client.

    ``JumonjiClient()``, ``JumonjiClient("localhost", 27017)``,
    ``JumonjiClient("mongodb://localhost:27017/")`` and ``JumonjiClient("memory://")`` all
    open a private in-memory database, so PyMongo tutorial code runs unchanged.
    """

    HOST = "localhost"
    PORT = 27017

    def __init__(
        self,
        host: str | Sequence[str] | None = None,
        port: int | None = None,
        document_class: type[_DocumentType] | None = None,
        tz_aware: bool | None = None,
        connect: bool | None = None,
        type_registry: Any | None = None,
        **kwargs: Any,
    ) -> None:
        if port is not None and (not isinstance(port, int) or isinstance(port, bool)):
            raise TypeError("port must be an instance of int")
        if type_registry is not None:
            raise UnsupportedFeature("type_registry=", "J08")
        hosts: list[str]
        if host is None:
            hosts = [self.HOST]
        elif isinstance(host, str):
            hosts = [host]
        elif isinstance(host, Sequence):
            hosts = list(host)
        else:
            raise TypeError("host must be a string, a sequence of strings, or None")
        for entry in hosts:
            if not isinstance(entry, str):
                raise TypeError("host must be a string, a sequence of strings, or None")
            if not _is_memory_host(entry):
                raise ConfigurationError(
                    f"Cannot open {entry!r}: on-disk storage engines are not available yet "
                    "(spec items J09/J10). Use JumonjiClient() or JumonjiClient('memory://') "
                    "for an in-memory database."
                )
        for option in kwargs:
            lowered = option.lower()
            if lowered in _LATER_OPTIONS:
                raise UnsupportedFeature(f"JumonjiClient({option}=...)", _LATER_OPTIONS[lowered])
            if lowered not in _NETWORK_OPTIONS:
                raise ConfigurationError(f"Unknown option {option}")
        if document_class is None:
            document_class = cast("type[_DocumentType]", dict)
        if not (isinstance(document_class, type) and issubclass(document_class, MutableMapping)):
            raise TypeError(
                "document_class must be dict, bson.son.SON, bson.raw_bson.RawBSONDocument, or "
                "a subclass of collections.MutableMapping"
            )
        if tz_aware is not None and not isinstance(tz_aware, bool):
            raise TypeError("tz_aware must be True or False")

        self.__hosts = hosts
        self.__port = port if port is not None else self.PORT
        self.__default_database_name = _default_database_from_uri(hosts[0])
        self._document_class: type[_DocumentType] = document_class
        self._tz_aware = bool(tz_aware)
        self.__store = MemoryStore()
        self.__closed = False
        self.__close_lock = threading.Lock()

    # ---- internals used by Database and Collection

    def _store(self) -> MemoryStore:
        return self.__store

    def _store_lock(self) -> AbstractContextManager[Any]:
        return self.__store.lock.acquire()

    def _collection_lock_manager(self) -> Any:
        """Get the collection-level lock manager for fine-grained locking."""
        return self.__store.get_collection_lock_manager()

    def _check_open(self) -> None:
        if self.__closed:
            raise InvalidOperation("Cannot use JumonjiClient after close")

    # ---- identity

    @property
    def codec_options(self) -> Mapping[str, Any]:
        return {"document_class": self._document_class, "tz_aware": self._tz_aware}

    @property
    def address(self) -> tuple[str, int]:
        return (self.__hosts[0], self.__port)

    def __repr__(self) -> str:
        return f"JumonjiClient(host={self.__hosts!r}, document_class={self._document_class.__name__}, tz_aware={self._tz_aware})"

    def __eq__(self, other: Any) -> bool:
        return self is other

    def __ne__(self, other: Any) -> bool:
        return self is not other

    def __hash__(self) -> int:
        return id(self)

    def __getattr__(self, name: str) -> Database[_DocumentType]:
        if name.startswith("_"):
            raise AttributeError(
                f"JumonjiClient has no attribute {name!r}. To access the {name} database, "
                f"use client[{name!r}]."
            )
        return self.__getitem__(name)

    def __getitem__(self, name: str) -> Database[_DocumentType]:
        return Database(self, name)

    def __iter__(self) -> JumonjiClient[_DocumentType]:
        return self

    def __next__(self) -> NoReturn:
        raise TypeError("'JumonjiClient' object is not iterable")

    next = __next__

    def __enter__(self) -> JumonjiClient[_DocumentType]:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ---- databases

    def get_database(
        self,
        name: str | None = None,
        codec_options: Any | None = None,
        read_preference: Any | None = None,
        write_concern: Any | None = None,
        read_concern: Any | None = None,
    ) -> Database[_DocumentType]:
        if name is None:
            if self.__default_database_name is None:
                raise ConfigurationError("No default database name defined or provided.")
            name = self.__default_database_name
        return Database(
            self,
            name,
            codec_options=codec_options,
            read_preference=read_preference,
            write_concern=write_concern,
            read_concern=read_concern,
        )

    def get_default_database(
        self,
        default: str | None = None,
        codec_options: Any | None = None,
        read_preference: Any | None = None,
        write_concern: Any | None = None,
        read_concern: Any | None = None,
    ) -> Database[_DocumentType]:
        name = self.__default_database_name or default
        if name is None:
            raise ConfigurationError("No default database name defined or provided.")
        return self.get_database(name, codec_options, read_preference, write_concern, read_concern)

    def list_database_names(
        self, session: Any | None = None, comment: Any | None = None
    ) -> list[str]:
        if session is not None:
            raise UnsupportedFeature("session=", "J20")
        with self.__store.lock.acquire():
            self._check_open()
            return self.__store.database_names()

    def list_databases(
        self, session: Any | None = None, comment: Any | None = None, **kwargs: Any
    ) -> Any:
        from jumonji.cursor import CommandCursor

        names = self.list_database_names(session=session, comment=comment)
        documents: list[MutableMapping[str, Any]] = [
            {"name": name, "sizeOnDisk": 0, "empty": False} for name in names
        ]
        if kwargs.get("nameOnly"):
            documents = [{"name": doc["name"]} for doc in documents]
        return CommandCursor(documents)

    def drop_database(
        self,
        name_or_database: str | Database[Any],
        session: Any | None = None,
        comment: Any | None = None,
    ) -> None:
        if session is not None:
            raise UnsupportedFeature("session=", "J20")
        name = name_or_database
        if isinstance(name, Database):
            name = name.name
        if not isinstance(name, str):
            raise TypeError("name_or_database must be an instance of str or a Database")
        validate_database_name(name)
        with self.__store.lock.acquire():
            self._check_open()
            self.__store.drop_database(name)

    def start_session(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("start_session()", "J19")

    def watch(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("JumonjiClient.watch()", "J22")

    def close(self) -> None:
        with self.__close_lock:
            self.__closed = True


MongoClient = JumonjiClient
