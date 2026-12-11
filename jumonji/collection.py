"""Collection level operations, mirroring ``pymongo.collection.Collection``."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, Generic, NoReturn, TypeVar

from jumonji._compare import hashable, values_equal
from jumonji._query import compile_filter, resolve
from jumonji._store import ID_INDEX_NAME, CollectionData, IndexSpec
from jumonji._update import (
    apply_update,
    upsert_seed,
    validate_replacement,
    validate_update_spec,
)
from jumonji._values import Document, copy_value, decode_value, encode_document
from jumonji.cursor import CommandCursor, Cursor, index_list, sort_unique
from jumonji.errors import (
    BulkWriteError,
    InvalidName,
    OperationFailure,
    UnsupportedFeature,
    WriteError,
)
from jumonji.objectid import ObjectId
from jumonji.results import DeleteResult, InsertManyResult, InsertOneResult, UpdateResult

if TYPE_CHECKING:
    from jumonji.database import Database

_DocumentType = TypeVar("_DocumentType", bound=MutableMapping[str, Any])

_MAPPING_TYPE_ERROR = (
    "must be an instance of dict, bson.son.SON, or any other type that inherits from "
    "collections.Mapping"
)


def _check_mapping(name: str, value: Any) -> None:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} {_MAPPING_TYPE_ERROR}")


def _reject(name: str, value: Any, spec_id: str) -> None:
    if value is not None:
        raise UnsupportedFeature(f"{name}=", spec_id)


def _reject_common(
    session: Any = None,
    collation: Any = None,
    hint: Any = None,
    let: Any = None,
    array_filters: Any = None,
    sort: Any = None,
) -> None:
    _reject("session", session, "J20")
    _reject("collation", collation, "J03")
    _reject("hint", hint, "J12")
    _reject("let", let, "J03")
    _reject("array_filters", array_filters, "J05")
    _reject("sort", sort, "J06")


def _index_name(keys: list[tuple[str, int]]) -> str:
    return "_".join(f"{field}_{direction}" for field, direction in keys)


_INDEX_OPTIONS_LATER = {
    "sparse": "J11",
    "partialFilterExpression": "J11",
    "expireAfterSeconds": "J11",
    "collation": "J03",
    "wildcardProjection": "J11",
    "weights": "J24",
    "default_language": "J24",
    "language_override": "J24",
    "hidden": "J12",
}
_INDEX_OPTIONS_NO_EFFECT = {"background", "comment", "maxTimeMS", "commitQuorum"}


def validate_collection_name(name: Any) -> None:
    if not isinstance(name, str):
        raise TypeError(f"name must be an instance of str, not {type(name)}")
    if not name or ".." in name:
        raise InvalidName("collection names cannot be empty")
    if "$" in name and not (name.startswith(("oplog.$main", "$cmd"))):
        raise InvalidName(f"collection names must not contain '$': {name!r}")
    if name[0] == "." or name[-1] == ".":
        raise InvalidName(f"collection names must not start or end with '.': {name!r}")
    if "\x00" in name:
        raise InvalidName("collection names must not contain the null character")


class Collection(Generic[_DocumentType]):
    """A Jumonji collection, mirroring ``pymongo.collection.Collection``."""

    def __init__(
        self,
        database: Database[_DocumentType],
        name: str,
        create: bool | None = False,
        codec_options: Any | None = None,
        read_preference: Any | None = None,
        write_concern: Any | None = None,
        read_concern: Any | None = None,
        session: Any | None = None,
        **kwargs: Any,
    ) -> None:
        validate_collection_name(name)
        _reject("codec_options", codec_options, "J08")
        _reject("write_concern", write_concern, "J13")
        _reject("session", session, "J20")
        self.__database = database
        self.__name = name
        self.__full_name = f"{database.name}.{name}"
        if create or kwargs:
            database._create_collection_data(name, kwargs, check_exists=True)

    # ---- identity

    @property
    def name(self) -> str:
        return self.__name

    @property
    def full_name(self) -> str:
        return self.__full_name

    @property
    def database(self) -> Database[_DocumentType]:
        return self.__database

    def __getattr__(self, name: str) -> Collection[_DocumentType]:
        if name.startswith("_"):
            full_name = f"{self.__name}.{name}"
            raise AttributeError(
                f"Collection has no attribute {name!r}. To access the {full_name} "
                f"collection, use database['{full_name}']."
            )
        return self.__getitem__(name)

    def __getitem__(self, name: str) -> Collection[_DocumentType]:
        return Collection(self.__database, f"{self.__name}.{name}")

    def __repr__(self) -> str:
        return f"Collection({self.__database!r}, {self.__name!r})"

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, Collection):
            return self.__database == other.database and self.__name == other.name
        return NotImplemented

    def __ne__(self, other: Any) -> bool:
        return not self == other

    def __hash__(self) -> int:
        return hash((self.__database, self.__name))

    def __bool__(self) -> NoReturn:
        raise NotImplementedError(
            "Collection objects do not implement truth value testing or bool(). Please "
            "compare with None instead: collection is not None"
        )

    def __iter__(self) -> Collection[_DocumentType]:
        return self

    def __next__(self) -> NoReturn:
        raise TypeError("'Collection' object is not iterable")

    next = __next__

    def __call__(self, *args: Any, **kwargs: Any) -> NoReturn:
        if "." not in self.__name:
            raise TypeError(
                f"'Collection' object is not callable. If you meant to call the "
                f"'{self.__name}' method on a 'Database' object it is failing because no "
                "such method exists."
            )
        raise TypeError(
            f"'Collection' object is not callable. If you meant to call the "
            f"'{self.__name.split('.')[-1]}' method on a 'Collection' object it is failing "
            "because no such method exists."
        )

    # ---- internal helpers used by Cursor

    def _lock(self) -> AbstractContextManager[Any]:
        return self.__database.client._store_lock()

    def _data(self) -> CollectionData | None:
        return self.__database.client._store().get(self.__database.name, self.__name)

    def _ensure_data(self) -> CollectionData:
        return self.__database.client._store().ensure(self.__database.name, self.__name)

    def _decode(self, doc: Document) -> _DocumentType:
        client = self.__database.client
        result: _DocumentType = decode_value(doc, client._document_class, client._tz_aware)
        return result

    def _decode_value(self, value: Any) -> Any:
        client = self.__database.client
        return decode_value(value, client._document_class, client._tz_aware)

    # ---- inserts

    @staticmethod
    def _prepare_insert(document: Any) -> Document:
        _check_mapping("document", document)
        if "_id" not in document:
            if isinstance(document, MutableMapping):
                document["_id"] = ObjectId()
            else:
                raise TypeError("document must be mutable so Jumonji can add an _id field")
        stored = encode_document(document)
        _id = stored.pop("_id")
        if isinstance(_id, list):
            raise WriteError("The '_id' value cannot be of type array", 53,
                             {"code": 53, "errmsg": "The '_id' value cannot be of type array"})
        return {"_id": _id, **stored}

    def insert_one(
        self,
        document: Any,
        bypass_document_validation: bool | None = None,
        session: Any | None = None,
        comment: Any | None = None,
    ) -> InsertOneResult:
        _reject_common(session=session)
        stored = self._prepare_insert(document)
        with self._lock():
            self.__database.client._check_open()
            self._ensure_data().insert(stored)
        return InsertOneResult(document["_id"], True)

    def insert_many(
        self,
        documents: Iterable[Any],
        ordered: bool = True,
        bypass_document_validation: bool | None = None,
        session: Any | None = None,
        comment: Any | None = None,
    ) -> InsertManyResult:
        _reject_common(session=session)
        if (
            not isinstance(documents, Iterable)
            or isinstance(documents, Mapping)
            or isinstance(documents, (str, bytes))
        ):
            raise TypeError("documents must be a non-empty list")
        prepared = [self._prepare_insert(doc) for doc in documents]
        if not prepared:
            raise TypeError("documents must be a non-empty list")
        inserted_ids = [doc["_id"] for doc in prepared]
        write_errors: list[dict[str, Any]] = []
        n_inserted = 0
        with self._lock():
            self.__database.client._check_open()
            data = self._ensure_data()
            for index, doc in enumerate(prepared):
                try:
                    data.insert(doc)
                    n_inserted += 1
                except WriteError as exc:
                    error = dict(exc.details or {})
                    error["index"] = index
                    error["op"] = doc
                    write_errors.append(error)
                    if ordered:
                        break
        if write_errors:
            raise BulkWriteError(
                {
                    "writeErrors": write_errors,
                    "writeConcernErrors": [],
                    "nInserted": n_inserted,
                    "nUpserted": 0,
                    "nMatched": 0,
                    "nModified": 0,
                    "nRemoved": 0,
                    "upserted": [],
                }
            )
        return InsertManyResult(inserted_ids, True)

    # ---- updates

    def _update(
        self,
        filter: Any,
        update: Mapping[str, Any],
        upsert: bool,
        multi: bool,
        replacement: bool,
    ) -> UpdateResult:
        _check_mapping("filter", filter)
        if not isinstance(upsert, bool):
            raise TypeError("upsert must be True or False")
        spec = encode_document(filter)
        predicate = compile_filter(spec)
        encoded_update = encode_document(update)
        matched = modified = 0
        upserted_id: Any = None
        with self._lock():
            self.__database.client._check_open()
            data = self._data()
            if data is not None:
                for doc_key, doc in data.iter_docs():
                    if not predicate(doc):
                        continue
                    matched += 1
                    if replacement:
                        new = self._replacement_doc(doc, encoded_update)
                    else:
                        new = apply_update(doc, encoded_update, is_insert=False)
                    if not values_equal(new, doc):
                        data.replace(doc_key, new)
                        modified += 1
                    if not multi:
                        break
            if matched == 0 and upsert:
                new = self._upsert_doc(spec, encoded_update, replacement)
                self._ensure_data().insert(new)
                upserted_id = new["_id"]
        raw: dict[str, Any] = {
            "n": matched if upserted_id is None else 1,
            "nModified": modified,
            "ok": 1.0,
            "updatedExisting": matched > 0,
        }
        if upserted_id is not None:
            raw["upserted"] = self._decode_value(upserted_id)
        return UpdateResult(raw, True)

    @staticmethod
    def _replacement_doc(doc: Document, replacement: Document) -> Document:
        if "_id" in replacement and hashable(replacement["_id"]) != hashable(doc["_id"]):
            message = (
                "After applying the update, the (immutable) field '_id' was found to have "
                f"been altered to _id: {replacement['_id']!r}"
            )
            raise WriteError(message, 66, {"code": 66, "errmsg": message, "index": 0})
        body = {k: copy_value(v) for k, v in replacement.items() if k != "_id"}
        return {"_id": doc["_id"], **body}

    @staticmethod
    def _upsert_doc(spec: Document, update: Document, replacement: bool) -> Document:
        seed = upsert_seed(spec)
        if replacement:
            new = {k: copy_value(v) for k, v in update.items()}
            if "_id" not in new and "_id" in seed:
                new["_id"] = seed["_id"]
        else:
            new = apply_update(seed, update, is_insert=True)
        if "_id" not in new:
            new["_id"] = ObjectId()
        _id = new.pop("_id")
        return {"_id": _id, **new}

    def update_one(
        self,
        filter: Mapping[str, Any],
        update: Mapping[str, Any] | list[Mapping[str, Any]],
        upsert: bool = False,
        bypass_document_validation: bool | None = None,
        collation: Any | None = None,
        array_filters: list[Mapping[str, Any]] | None = None,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        sort: Mapping[str, Any] | None = None,
        comment: Any | None = None,
    ) -> UpdateResult:
        _reject_common(session, collation, hint, let, array_filters, sort)
        validate_update_spec(update)
        assert isinstance(update, Mapping)
        return self._update(filter, update, upsert, multi=False, replacement=False)

    def update_many(
        self,
        filter: Mapping[str, Any],
        update: Mapping[str, Any] | list[Mapping[str, Any]],
        upsert: bool = False,
        array_filters: list[Mapping[str, Any]] | None = None,
        bypass_document_validation: bool | None = None,
        collation: Any | None = None,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        comment: Any | None = None,
    ) -> UpdateResult:
        _reject_common(session, collation, hint, let, array_filters)
        validate_update_spec(update)
        assert isinstance(update, Mapping)
        return self._update(filter, update, upsert, multi=True, replacement=False)

    def replace_one(
        self,
        filter: Mapping[str, Any],
        replacement: Mapping[str, Any],
        upsert: bool = False,
        bypass_document_validation: bool | None = None,
        collation: Any | None = None,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        sort: Mapping[str, Any] | None = None,
        comment: Any | None = None,
    ) -> UpdateResult:
        _reject_common(session, collation, hint, let, sort=sort)
        validate_replacement(replacement)
        return self._update(filter, replacement, upsert, multi=False, replacement=True)

    # ---- deletes

    def _delete(self, filter: Any, multi: bool) -> DeleteResult:
        _check_mapping("filter", filter)
        predicate = compile_filter(encode_document(filter))
        deleted = 0
        with self._lock():
            self.__database.client._check_open()
            data = self._data()
            if data is not None:
                for doc_key, doc in data.iter_docs():
                    if predicate(doc):
                        data.delete(doc_key)
                        deleted += 1
                        if not multi:
                            break
        return DeleteResult({"n": deleted, "ok": 1.0}, True)

    def delete_one(
        self,
        filter: Mapping[str, Any],
        collation: Any | None = None,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        comment: Any | None = None,
    ) -> DeleteResult:
        _reject_common(session, collation, hint, let)
        return self._delete(filter, multi=False)

    def delete_many(
        self,
        filter: Mapping[str, Any],
        collation: Any | None = None,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        comment: Any | None = None,
    ) -> DeleteResult:
        _reject_common(session, collation, hint, let)
        return self._delete(filter, multi=True)

    # ---- reads

    def find(self, *args: Any, **kwargs: Any) -> Cursor[_DocumentType]:
        self.__database.client._check_open()
        return Cursor(self, *args, **kwargs)

    def find_one(self, filter: Any | None = None, *args: Any, **kwargs: Any) -> _DocumentType | None:
        if filter is not None and not isinstance(filter, Mapping):
            filter = {"_id": filter}
        cursor = self.find(filter, *args, **kwargs)
        for result in cursor.limit(-1):
            return result
        return None

    def count_documents(
        self,
        filter: Mapping[str, Any],
        session: Any | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> int:
        _reject_common(session=session, collation=kwargs.pop("collation", None),
                       hint=kwargs.pop("hint", None))
        skip = kwargs.pop("skip", 0)
        limit = kwargs.pop("limit", 0)
        kwargs.pop("maxTimeMS", None)
        if kwargs:
            raise OperationFailure(
                f"BSON field 'count_documents.{next(iter(kwargs))}' is an unknown field.", 40415
            )
        cursor = self.find(filter, skip=skip, limit=limit, projection={"_id": 1})
        return sum(1 for _ in cursor)

    def estimated_document_count(self, comment: Any | None = None, **kwargs: Any) -> int:
        kwargs.pop("maxTimeMS", None)
        if kwargs:
            raise OperationFailure(
                f"BSON field 'count.{next(iter(kwargs))}' is an unknown field.", 40415
            )
        with self._lock():
            self.__database.client._check_open()
            data = self._data()
            return 0 if data is None else len(data.docs)

    def distinct(
        self,
        key: str,
        filter: Mapping[str, Any] | None = None,
        session: Any | None = None,
        comment: Any | None = None,
        hint: Any | None = None,
        **kwargs: Any,
    ) -> list[Any]:
        if not isinstance(key, str):
            raise TypeError("key must be an instance of str")
        _reject_common(session=session, hint=hint, collation=kwargs.pop("collation", None))
        kwargs.pop("maxTimeMS", None)
        if kwargs:
            raise OperationFailure(
                f"BSON field 'distinct.{next(iter(kwargs))}' is an unknown field.", 40415
            )
        spec = encode_document(filter or {})
        predicate = compile_filter(spec)
        parts = key.split(".")
        values: list[Any] = []
        with self._lock():
            self.__database.client._check_open()
            data = self._data()
            if data is not None:
                for _, doc in data.iter_docs():
                    if predicate(doc):
                        for value in resolve(doc, parts):
                            values.extend(value if isinstance(value, list) else [value])
                values = [copy_value(v) for v in values]
        return [self._decode_value(v) for v in sort_unique(values)]

    # ---- indexes

    def create_index(
        self,
        keys: Any,
        session: Any | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> str:
        _reject_common(session=session)
        key_list = index_list(keys)
        name = kwargs.pop("name", None) or _index_name(key_list)
        unique = bool(kwargs.pop("unique", False))
        for option in list(kwargs):
            if option in _INDEX_OPTIONS_LATER:
                raise UnsupportedFeature(f"create_index(..., {option}=...)", _INDEX_OPTIONS_LATER[option])
            if option in _INDEX_OPTIONS_NO_EFFECT:
                kwargs.pop(option)
        if kwargs:
            raise OperationFailure(
                f"The field '{next(iter(kwargs))}' is not valid for an index specification.", 197
            )
        spec = IndexSpec(name=name, keys=key_list, unique=unique)
        with self._lock():
            self.__database.client._check_open()
            data = self._ensure_data()
            existing = data.indexes.get(name)
            if existing is not None:
                if existing.keys != key_list:
                    raise OperationFailure(
                        f"An existing index has the same name as the requested index. "
                        f"Requested index: {spec.info()}, existing index: {existing.info()}",
                        86,
                    )
                if existing.unique != unique:
                    raise OperationFailure(
                        f"An existing index has the same name as the requested index. "
                        f"Requested index: {spec.info()}, existing index: {existing.info()}",
                        85,
                    )
                return name
            for other in data.indexes.values():
                if other.keys == key_list:
                    raise OperationFailure(
                        f"Index already exists with a different name: {other.name}", 85
                    )
            data.add_index(spec)
        return name

    def create_indexes(
        self,
        indexes: list[Any],
        session: Any | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> list[str]:
        names = []
        for model in indexes:
            document = getattr(model, "document", None)
            if not isinstance(document, Mapping):
                raise TypeError(f"{model!r} is not an instance of pymongo.operations.IndexModel")
            options = {k: v for k, v in document.items() if k != "key"}
            names.append(self.create_index(list(document["key"].items()), session=session, **options))
        return names

    def drop_index(
        self,
        index_or_name: Any,
        session: Any | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> None:
        _reject_common(session=session)
        name = index_or_name if isinstance(index_or_name, str) else _index_name(index_list(index_or_name))
        with self._lock():
            self.__database.client._check_open()
            data = self._data()
            if data is None:
                raise OperationFailure(f"ns not found {self.__full_name}", 26)
            if name == "*":
                for index_name in list(data.indexes):
                    if index_name != ID_INDEX_NAME:
                        data.remove_index(index_name)
                return
            if name == ID_INDEX_NAME:
                raise OperationFailure("cannot drop _id index", 72)
            if name not in data.indexes:
                raise OperationFailure(f"index not found with name [{name}]", 27)
            data.remove_index(name)

    def drop_indexes(
        self, session: Any | None = None, comment: Any | None = None, **kwargs: Any
    ) -> None:
        self.drop_index("*", session=session, comment=comment, **kwargs)

    def list_indexes(
        self, session: Any | None = None, comment: Any | None = None
    ) -> CommandCursor[MutableMapping[str, Any]]:
        _reject_common(session=session)
        with self._lock():
            self.__database.client._check_open()
            data = self._data()
            specs = [] if data is None else list(data.indexes.values())
        documents: list[MutableMapping[str, Any]] = []
        for spec in specs:
            info: dict[str, Any] = {"v": 2, "key": dict(spec.keys), "name": spec.name}
            if spec.unique and spec.name != ID_INDEX_NAME:
                info["unique"] = True
            documents.append(info)
        return CommandCursor(documents)

    def index_information(
        self, session: Any | None = None, comment: Any | None = None
    ) -> MutableMapping[str, Any]:
        _reject_common(session=session)
        with self._lock():
            self.__database.client._check_open()
            data = self._data()
            specs = [] if data is None else list(data.indexes.values())
        return {spec.name: spec.info() for spec in specs}

    # ---- collection management

    def drop(
        self,
        session: Any | None = None,
        comment: Any | None = None,
        encrypted_fields: Mapping[str, Any] | None = None,
    ) -> None:
        self.__database.drop_collection(self.__name, session=session, comment=comment,
                                       encrypted_fields=encrypted_fields)

    def rename(
        self,
        new_name: str,
        session: Any | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> MutableMapping[str, Any]:
        _reject_common(session=session)
        validate_collection_name(new_name)
        drop_target = bool(kwargs.pop("dropTarget", False))
        if kwargs:
            raise OperationFailure(
                f"BSON field 'renameCollection.{next(iter(kwargs))}' is an unknown field.", 40415
            )
        db_name = self.__database.name
        store = self.__database.client._store()
        with self._lock():
            self.__database.client._check_open()
            if store.get(db_name, self.__name) is None:
                raise OperationFailure("source namespace does not exist", 26)
            if new_name == self.__name:
                raise OperationFailure("Can't rename a collection to itself", 20)
            if store.get(db_name, new_name) is not None:
                if not drop_target:
                    raise OperationFailure("target namespace exists", 48)
                store.drop_collection(db_name, new_name)
            store.rename_collection(db_name, self.__name, new_name)
        return {"ok": 1.0}

    def options(self, session: Any | None = None, comment: Any | None = None) -> MutableMapping[str, Any]:
        _reject_common(session=session)
        for info in self.__database.list_collections(filter={"name": self.__name}):
            return dict(info.get("options", {}))
        return {}

    def find_one_and_update(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("find_one_and_update()", "J06")

    def find_one_and_replace(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("find_one_and_replace()", "J06")

    def find_one_and_delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("find_one_and_delete()", "J06")

    def bulk_write(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("bulk_write()", "J02")

    def aggregate(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("aggregate()", "J17")

    def watch(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("watch()", "J22")

