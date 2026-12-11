"""In-memory storage used by the client.

The typed, pluggable ``StorageEngine`` contract and the SQLite and LMDB engines are spec
items J09 and J10. This module keeps the same responsibilities in one place so the
public API layer never touches storage internals directly.
"""

from __future__ import annotations

import itertools
import re
import threading
import uuid
from collections.abc import Hashable, Iterator
from dataclasses import dataclass, field
from typing import Any

from jumonji._codes import DUPLICATE_KEY, INVALID_ID_FIELD, WriteFailure
from jumonji._compare import hashable
from jumonji._format import mongo_repr
from jumonji._query import resolve
from jumonji._values import Document

ID_INDEX_NAME = "_id_"


@dataclass
class IndexSpec:
    name: str
    keys: list[tuple[str, int]]
    unique: bool = False

    def info(self) -> dict[str, Any]:
        out: dict[str, Any] = {"v": 2, "key": list(self.keys)}
        if self.unique and self.name != ID_INDEX_NAME:
            out["unique"] = True
        return out

    def describe(self) -> str:
        """The index spec as mongod prints it, e.g. ``{ v: 2, key: { a: 1 }, name: "a_1" }``."""
        spec: dict[str, Any] = {"v": 2}
        if self.unique and self.name != ID_INDEX_NAME:
            spec["unique"] = True
        spec["key"] = dict(self.keys)
        spec["name"] = self.name
        return mongo_repr(spec)

    def keys_for(self, doc: Document) -> set[Hashable]:
        per_field: list[list[Hashable]] = []
        for path, _direction in self.keys:
            resolved = resolve(doc, path.split("."))
            values: list[Any] = []
            for value in resolved:
                if isinstance(value, list) and value:
                    values.extend(value)
                else:
                    values.append(value)
            per_field.append([hashable(v) for v in values] or [hashable(None)])
        return set(itertools.product(*per_field))


def check_id(value: Any) -> None:
    """mongod rejects arrays and regexes as ``_id`` values (code 53)."""
    if isinstance(value, list):
        raise WriteFailure(INVALID_ID_FIELD, "The '_id' value cannot be of type array")
    if isinstance(value, re.Pattern):
        raise WriteFailure(INVALID_ID_FIELD, "The '_id' value cannot be of type regex")


@dataclass
class CollectionData:
    namespace: str
    uuid: uuid.UUID = field(default_factory=uuid.uuid4)
    docs: dict[Hashable, Document] = field(default_factory=dict)
    indexes: dict[str, IndexSpec] = field(default_factory=dict)
    unique_maps: dict[str, dict[Hashable, Hashable]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if ID_INDEX_NAME not in self.indexes:
            self.indexes[ID_INDEX_NAME] = IndexSpec(ID_INDEX_NAME, [("_id", 1)], unique=True)

    # ---- unique-index bookkeeping

    def duplicate(self, spec: IndexSpec, doc: Document) -> WriteFailure:
        key_pattern = dict(spec.keys)
        key_value: dict[str, Any] = {}
        for path, _ in spec.keys:
            found = resolve(doc, path.split("."))
            key_value[path] = found[0] if found else None
        message = (
            f"E11000 duplicate key error collection: {self.namespace} index: {spec.name} "
            f"dup key: {mongo_repr(key_value)}"
        )
        return WriteFailure(
            DUPLICATE_KEY, message, {"keyPattern": key_pattern, "keyValue": key_value}
        )

    def _check_unique(self, doc_key: Hashable, doc: Document) -> dict[str, set[Hashable]]:
        new_keys: dict[str, set[Hashable]] = {}
        for name, spec in self.indexes.items():
            if not spec.unique or name == ID_INDEX_NAME:
                continue
            keys = spec.keys_for(doc)
            owners = self.unique_maps[name]
            for key in keys:
                owner = owners.get(key)
                if owner is not None and owner != doc_key:
                    raise self.duplicate(spec, doc)
            new_keys[name] = keys
        return new_keys

    def _remove_keys(self, doc_key: Hashable, doc: Document) -> None:
        for name, spec in self.indexes.items():
            if not spec.unique or name == ID_INDEX_NAME:
                continue
            owners = self.unique_maps[name]
            for key in spec.keys_for(doc):
                if owners.get(key) == doc_key:
                    del owners[key]

    # ---- document operations (all raise WriteFailure)

    def insert(self, doc: Document) -> None:
        check_id(doc["_id"])
        doc_key = hashable(doc["_id"])
        if doc_key in self.docs:
            raise self.duplicate(self.indexes[ID_INDEX_NAME], doc)
        new_keys = self._check_unique(doc_key, doc)
        self.docs[doc_key] = doc
        for name, keys in new_keys.items():
            for key in keys:
                self.unique_maps[name][key] = doc_key

    def replace(self, doc_key: Hashable, doc: Document) -> None:
        new_keys = self._check_unique(doc_key, doc)
        self._remove_keys(doc_key, self.docs[doc_key])
        self.docs[doc_key] = doc
        for name, keys in new_keys.items():
            for key in keys:
                self.unique_maps[name][key] = doc_key

    def delete(self, doc_key: Hashable) -> None:
        doc = self.docs.pop(doc_key)
        self._remove_keys(doc_key, doc)

    def iter_docs(self) -> Iterator[tuple[Hashable, Document]]:
        return iter(list(self.docs.items()))

    # ---- index operations

    def add_index(self, spec: IndexSpec) -> None:
        """Build an index. Raises :class:`WriteFailure` if a unique build finds duplicates."""
        if spec.unique:
            owners: dict[Hashable, Hashable] = {}
            for doc_key, doc in self.docs.items():
                for key in spec.keys_for(doc):
                    if key in owners and owners[key] != doc_key:
                        raise self.duplicate(spec, doc)
                    owners[key] = doc_key
            self.unique_maps[spec.name] = owners
        self.indexes[spec.name] = spec

    def remove_index(self, name: str) -> None:
        del self.indexes[name]
        self.unique_maps.pop(name, None)


class MemoryStore:
    """Databases and collections held in process memory, guarded by one lock."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._databases: dict[str, dict[str, CollectionData]] = {}

    def get(self, db_name: str, coll_name: str) -> CollectionData | None:
        return self._databases.get(db_name, {}).get(coll_name)

    def ensure(self, db_name: str, coll_name: str) -> CollectionData:
        collections = self._databases.setdefault(db_name, {})
        data = collections.get(coll_name)
        if data is None:
            data = CollectionData(namespace=f"{db_name}.{coll_name}")
            collections[coll_name] = data
        return data

    def drop_collection(self, db_name: str, coll_name: str) -> CollectionData | None:
        collections = self._databases.get(db_name)
        if collections is None:
            return None
        data = collections.pop(coll_name, None)
        if not collections:
            del self._databases[db_name]
        return data

    def rename_collection(self, db_name: str, old: str, new: str) -> None:
        collections = self._databases[db_name]
        data = collections.pop(old)
        data.namespace = f"{db_name}.{new}"
        collections[new] = data

    def drop_database(self, db_name: str) -> None:
        self._databases.pop(db_name, None)

    def database_names(self) -> list[str]:
        return [name for name, colls in self._databases.items() if colls]

    def collection_names(self, db_name: str) -> list[str]:
        return list(self._databases.get(db_name, {}))
