"""Collection level operations, mirroring ``pymongo.collection.Collection``."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, Generic, NoReturn, TypeVar

from jumonji._codes import (
    ILLEGAL_OPERATION,
    INDEX_KEY_SPECS_CONFLICT,
    INDEX_OPTIONS_CONFLICT,
    INVALID_INDEX_SPECIFICATION_OPTION,
    INVALID_OPTIONS,
    NAMESPACE_EXISTS,
    NAMESPACE_NOT_FOUND,
    WriteFailure,
    command_failure,
)
from jumonji._match import compile_filter
from jumonji._query import compile_projection, resolve
from jumonji._store import ID_INDEX_NAME, CollectionData, IndexSpec
from jumonji._update import validate_replacement, validate_update_spec
from jumonji._values import Document, copy_value, decode_value, encode_document
from jumonji._writes import (
    BulkOp,
    execute_delete,
    execute_find_and_modify,
    execute_insert,
    execute_update,
    prepare_insert,
    run_bulk,
)
from jumonji.cursor import (
    COLLATION_SPEC_ID,
    CommandCursor,
    Cursor,
    evaluate_let,
    index_list,
    sort_unique,
)
from jumonji.errors import (
    BulkWriteError,
    InvalidName,
    InvalidOperation,
    OperationFailure,
    UnsupportedFeature,
)
from jumonji.operations import (
    DeleteMany,
    DeleteOne,
    InsertOne,
    ReplaceOne,
    UpdateMany,
    UpdateOne,
    WriteOp,
)
from jumonji.results import (
    BulkWriteResult,
    DeleteResult,
    InsertManyResult,
    InsertOneResult,
    UpdateResult,
)

if TYPE_CHECKING:
    from jumonji.database import Database

_DocumentType = TypeVar("_DocumentType", bound=MutableMapping[str, Any])
_T = TypeVar("_T")

_MAPPING_TYPE_ERROR = (
    "must be an instance of dict, bson.son.SON, or any other type that inherits from "
    "collections.Mapping"
)


class ReturnDocument:
    """Which version of the document ``find_one_and_*`` returns, as in PyMongo."""

    BEFORE = False
    AFTER = True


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
    _reject("collation", collation, COLLATION_SPEC_ID)
    _reject("hint", hint, "J12")
    _reject("let", let, "J18")
    _reject("sort", sort, "J06")


def _encode_array_filters(array_filters: Any) -> list[Mapping[str, Any]] | None:
    if array_filters is None:
        return None
    if not isinstance(array_filters, list):
        raise TypeError("array_filters must be a list")
    return [encode_document(f) for f in array_filters]


def _index_name(keys: list[tuple[str, int]]) -> str:
    return "_".join(f"{field}_{direction}" for field, direction in keys)


_INDEX_OPTIONS_LATER = {
    "sparse": "J11",
    "partialFilterExpression": "J11",
    "expireAfterSeconds": "J11",
    "collation": COLLATION_SPEC_ID,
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
        """Get a write lock for this collection."""
        return self.__database.client._collection_lock_manager().write(
            self.__database.name, self.__name
        )

    def _read_lock(self) -> AbstractContextManager[Any]:
        """Get a read lock for this collection."""
        return self.__database.client._collection_lock_manager().read(
            self.__database.name, self.__name
        )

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

    # ---- write execution helpers

    def _write(self, fn: Callable[[], _T]) -> _T:
        """Run one write under the store lock, raising mongod's single-write error shape."""
        with self._lock():
            self.__database.client._check_open()
            try:
                return fn()
            except WriteFailure as failure:
                raise failure.to_exception() from None

    # ---- inserts

    def insert_one(
        self,
        document: Any,
        bypass_document_validation: bool | None = None,
        session: Any | None = None,
        comment: Any | None = None,
    ) -> InsertOneResult:
        _reject_common(session=session)
        stored = prepare_insert(document)
        self._write(lambda: execute_insert(self._ensure_data, stored))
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
        originals = list(documents)
        ops = [
            BulkOp(index=i, kind="insert", op_echo=doc, doc=prepare_insert(doc))
            for i, doc in enumerate(originals)
        ]
        if not ops:
            raise TypeError("documents must be a non-empty list")
        self._run_bulk(ops, ordered)
        return InsertManyResult([doc["_id"] for doc in originals], True)

    # ---- updates

    def _update(
        self,
        filter: Any,
        update: Mapping[str, Any] | list,
        upsert: bool,
        multi: bool,
        replacement: bool,
        let: Mapping[str, Any] | None = None,
        array_filters: list[Mapping[str, Any]] | None = None,
    ) -> UpdateResult:
        _check_mapping("filter", filter)
        if not isinstance(upsert, bool):
            raise TypeError("upsert must be True or False")
        spec = encode_document(filter)
        # Pipeline-style updates are lists; skip encode_document for them.
        if isinstance(update, list):
            encoded: Any = update
        else:
            encoded = encode_document(update)
        variables = evaluate_let(let)  # let is None here; every public caller rejects it via _reject_common first
        encoded_filters = _encode_array_filters(array_filters)
        outcome = self._write(
            lambda: execute_update(
                self._data,
                self._ensure_data,
                spec,
                encoded,
                multi=multi,
                upsert=upsert,
                replacement=replacement,
                variables=variables,
                array_filters=encoded_filters,
            )
        )
        raw: dict[str, Any] = {"n": 1 if outcome.upserted else outcome.matched}
        if outcome.upserted:
            raw["upserted"] = self._decode_value(outcome.upserted_id)
        raw.update({"nModified": outcome.modified, "ok": 1.0, "updatedExisting": outcome.matched > 0})
        return UpdateResult(raw, True)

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
        _reject_common(session, collation, hint, let, sort=sort)
        validate_update_spec(update)
        return self._update(
            filter, update, upsert, multi=False, replacement=False,
            let=let, array_filters=array_filters,
        )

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
        _reject_common(session, collation, hint, let)
        validate_update_spec(update)
        return self._update(
            filter, update, upsert, multi=True, replacement=False,
            let=let, array_filters=array_filters,
        )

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
        return self._update(filter, replacement, upsert, multi=False, replacement=True, let=let)

    # ---- deletes

    def _delete(
        self, filter: Any, multi: bool, let: Mapping[str, Any] | None = None
    ) -> DeleteResult:
        _check_mapping("filter", filter)
        spec = encode_document(filter)
        variables = evaluate_let(let)  # let is None here; every public caller rejects it via _reject_common first
        deleted = self._write(
            lambda: execute_delete(self._data, spec, multi=multi, variables=variables)
        )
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
        return self._delete(filter, multi=False, let=let)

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
        return self._delete(filter, multi=True, let=let)

    # ---- bulk writes

    def _run_bulk(
        self, ops: list[BulkOp], ordered: bool, let: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        variables = evaluate_let(let)  # let is None here; bulk_write rejects it via _reject_common first
        with self._lock():
            self.__database.client._check_open()
            result = run_bulk(
                self._data, self._ensure_data, ops, ordered, self._decode_value, variables
            )
        if result["writeErrors"]:
            raise BulkWriteError(result)
        return result

    @staticmethod
    def _bulk_op(index: int, request: Any) -> BulkOp:
        """Client-side validation PyMongo performs when a request is added to a bulk."""
        if isinstance(request, InsertOne):
            return BulkOp(index, "insert", request._doc, doc=prepare_insert(request._doc))
        if isinstance(request, (UpdateOne, UpdateMany)):
            _reject_common(collation=request._collation, hint=request._hint, sort=request._sort)
            validate_update_spec(request._doc)
            upsert = bool(request._upsert)
            echo = {"q": request._filter, "u": request._doc, "multi": request.multi, "upsert": upsert}
            if request._array_filters is not None:
                echo["arrayFilters"] = request._array_filters
            # Pipeline-style updates are lists of stages and are not encoded as a document.
            encoded_update: Any = (
                request._doc if isinstance(request._doc, list)
                else encode_document(request._doc)
            )
            return BulkOp(
                index,
                "update",
                echo,
                spec=encode_document(request._filter),
                update=encoded_update,
                multi=request.multi,
                upsert=upsert,
                array_filters=_encode_array_filters(request._array_filters),
            )
        if isinstance(request, ReplaceOne):
            _reject_common(collation=request._collation, hint=request._hint, sort=request._sort)
            validate_replacement(request._doc)
            upsert = bool(request._upsert)
            echo = {"q": request._filter, "u": request._doc, "multi": False, "upsert": upsert}
            return BulkOp(
                index,
                "update",
                echo,
                spec=encode_document(request._filter),
                update=encode_document(request._doc),
                upsert=upsert,
                replacement=True,
            )
        if isinstance(request, (DeleteOne, DeleteMany)):
            _reject_common(collation=request._collation, hint=request._hint)
            echo = {"q": request._filter, "limit": 0 if request.multi else 1}
            return BulkOp(
                index, "delete", echo, spec=encode_document(request._filter), multi=request.multi
            )
        raise TypeError(f"{request!r} is not a valid request")

    def bulk_write(
        self,
        requests: Sequence[WriteOp],
        ordered: bool = True,
        bypass_document_validation: bool | None = None,
        session: Any | None = None,
        comment: Any | None = None,
        let: Mapping[str, Any] | None = None,
    ) -> BulkWriteResult:
        _reject_common(session=session, let=let)
        if not isinstance(requests, list):
            raise TypeError("requests must be a list")
        ops = [self._bulk_op(index, request) for index, request in enumerate(requests)]
        if not ops:
            raise InvalidOperation("No operations to execute")
        return BulkWriteResult(self._run_bulk(ops, ordered, let), True)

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
            raise command_failure(
                40415, f"BSON field 'aggregate.{next(iter(kwargs))}' is an unknown field."
            )
        cursor = self.find(filter, skip=skip, limit=limit, projection={"_id": 1})
        return sum(1 for _ in cursor)

    def estimated_document_count(self, comment: Any | None = None, **kwargs: Any) -> int:
        kwargs.pop("maxTimeMS", None)
        if kwargs:
            raise command_failure(40415, f"BSON field 'count.{next(iter(kwargs))}' is an unknown field.")
        with self._read_lock():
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
            raise command_failure(
                40415, f"BSON field 'distinct.{next(iter(kwargs))}' is an unknown field."
            )
        spec = encode_document(filter or {})
        predicate = compile_filter(spec)
        parts = key.split(".")
        values: list[Any] = []
        with self._read_lock():
            self.__database.client._check_open()
            data = self._data()
            if data is not None:
                for _, doc in data.iter_docs():
                    if predicate(doc):
                        for value in resolve(doc, parts):
                            values.extend(value if isinstance(value, list) else [value])
                values = [copy_value(v) for v in values]
        return [self._decode_value(v) for v in sort_unique(values)]

    # ---- aggregation

    def aggregate(
        self,
        pipeline: list[Mapping[str, Any]],
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> CommandCursor:
        """Execute an aggregation pipeline.
        
        Args:
            pipeline: List of aggregation stages like [{"$match": {...}}, {"$group": {...}}]
            session: Not supported yet (spec item J20)
            let: Not supported yet (spec item J18)
            comment: Ignored
            **kwargs: Additional options (mostly ignored or raise errors if unsupported)
        
        Returns:
            CommandCursor with the aggregation results
        
        Examples:
            >>> # Count documents by category
            >>> pipeline = [
            ...     {"$group": {"_id": "$category", "count": {"$sum": 1}}}
            ... ]
            >>> results = collection.aggregate(pipeline)
            >>> list(results)
            
            >>> # Complex pipeline with multiple stages
            >>> pipeline = [
            ...     {"$match": {"status": "active"}},
            ...     {"$group": {"_id": "$department", "avg_salary": {"$avg": "$salary"}}},
            ...     {"$sort": {"avg_salary": -1}},
            ...     {"$limit": 10}
            ... ]
            >>> list(collection.aggregate(pipeline))
        """
        from jumonji._aggregate import compile_pipeline
        
        _reject_common(session=session, let=let)
        kwargs.pop("maxTimeMS", None)
        kwargs.pop("allowDiskUse", None)
        kwargs.pop("batchSize", None)
        
        if kwargs:
            raise command_failure(
                40415, f"BSON field 'aggregate.{next(iter(kwargs))}' is an unknown field."
            )
        
        # Get collection accessor for $lookup and $graphLookup
        def get_collection(name: str) -> dict[Any, Document] | None:
            coll_data = self.__database.client._store().get(self.__database.name, name)
            return coll_data.docs if coll_data else None
        
        # Compile the pipeline
        pipeline_fn = compile_pipeline(pipeline, get_collection=get_collection)
        
        # Execute pipeline
        with self._read_lock():
            self.__database.client._check_open()
            data = self._data()
            if data is None:
                input_docs = []
            else:
                input_docs = [copy_value(doc) for _, doc in data.iter_docs()]
        
        result_docs = pipeline_fn(input_docs)
        
        # Decode and return as CommandCursor
        decoded = [self._decode(doc) for doc in result_docs]
        return CommandCursor(decoded)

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
            raise command_failure(
                INVALID_INDEX_SPECIFICATION_OPTION,
                f"The field '{next(iter(kwargs))}' is not valid for an index specification.",
            )
        spec = IndexSpec(name=name, keys=key_list, unique=unique)
        with self._lock():
            self.__database.client._check_open()
            data = self._ensure_data()
            existing = data.indexes.get(name)
            if existing is not None:
                if existing.keys == key_list and existing.unique == unique:
                    return name
                raise command_failure(
                    INDEX_KEY_SPECS_CONFLICT,
                    "An existing index has the same name as the requested index. When index "
                    "names are not specified, they are auto generated and can cause conflicts. "
                    f"Please refer to our documentation. Requested index: {spec.describe()}, "
                    f"existing index: {existing.describe()}",
                )
            for other in data.indexes.values():
                if other.keys == key_list:
                    raise command_failure(
                        INDEX_OPTIONS_CONFLICT,
                        f"Index already exists with a different name: {other.name}",
                    )
            try:
                data.add_index(spec)
            except WriteFailure as failure:
                build_id = uuid.uuid4()
                raise command_failure(
                    failure.code,
                    f"Index build failed: {build_id}: Collection {data.namespace} "
                    f"( {data.uuid} ) :: caused by :: {failure.errmsg}",
                    **failure.extra,
                ) from None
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
            if name == ID_INDEX_NAME:
                raise command_failure(INVALID_OPTIONS, "cannot drop _id index")
            # mongod 9.0 treats dropping a missing index or collection as a no-op.
            if data is None:
                return
            if name == "*":
                for index_name in list(data.indexes):
                    if index_name != ID_INDEX_NAME:
                        data.remove_index(index_name)
                return
            if name in data.indexes:
                data.remove_index(name)

    def drop_indexes(
        self, session: Any | None = None, comment: Any | None = None, **kwargs: Any
    ) -> None:
        self.drop_index("*", session=session, comment=comment, **kwargs)

    def list_indexes(
        self, session: Any | None = None, comment: Any | None = None
    ) -> CommandCursor[MutableMapping[str, Any]]:
        _reject_common(session=session)
        with self._read_lock():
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
        with self._read_lock():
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
            raise command_failure(
                40415, f"BSON field 'renameCollection.{next(iter(kwargs))}' is an unknown field."
            )
        db_name = self.__database.name
        store = self.__database.client._store()
        # Use store-wide lock for rename since it affects collection metadata
        with self.__database.client._store_lock():
            self.__database.client._check_open()
            if store.get(db_name, self.__name) is None:
                raise command_failure(
                    NAMESPACE_NOT_FOUND, f"Source collection {self.__full_name} does not exist"
                )
            if new_name == self.__name:
                raise command_failure(ILLEGAL_OPERATION, "Can't rename a collection to itself")
            if store.get(db_name, new_name) is not None:
                if not drop_target:
                    raise command_failure(NAMESPACE_EXISTS, "target namespace exists")
                store.drop_collection(db_name, new_name)
            store.rename_collection(db_name, self.__name, new_name)
        return {"ok": 1.0}

    def options(self, session: Any | None = None, comment: Any | None = None) -> MutableMapping[str, Any]:
        _reject_common(session=session)
        for info in self.__database.list_collections(filter={"name": self.__name}):
            return dict(info.get("options", {}))
        return {}

    # ---- find and modify

    def _find_and_modify(
        self,
        method: str,
        filter: Any,
        update: Mapping[str, Any] | list | None,
        projection: Mapping[str, Any] | Iterable[str] | None,
        sort: Any,
        upsert: bool,
        return_document: Any,
        replacement: bool,
        array_filters: Sequence[Mapping[str, Any]] | None,
        hint: Any,
        session: Any,
        let: Mapping[str, Any] | None,
        kwargs: dict[str, Any],
    ) -> _DocumentType | None:
        _check_mapping("filter", filter)
        if not isinstance(return_document, bool):
            raise TypeError(
                "return_document must be ReturnDocument.BEFORE or ReturnDocument.AFTER, "
                f"not {type(return_document)}"
            )
        if not isinstance(upsert, bool):
            raise TypeError("upsert must be True or False")
        _reject_common(session, kwargs.pop("collation", None), hint, let)
        # Server-side time limits and validation bypass have no effect on an in-memory store.
        for ignored in ("maxTimeMS", "bypassDocumentValidation"):
            kwargs.pop(ignored, None)
        for name in kwargs:
            raise UnsupportedFeature(f"{method}(..., {name}=...)", "J06")
        projector = compile_projection(projection, encode_document(filter) if filter is not None else None)
        sort_spec = index_list(sort) if sort is not None else None
        spec = encode_document(filter)
        encoded: Any = None
        if isinstance(update, list):
            encoded = update
        elif update is not None:
            encoded = encode_document(update)
        variables = evaluate_let(let)  # let is None here; _reject_common already raised if not
        filters = list(array_filters) if array_filters is not None else None
        with self._lock():
            self.__database.client._check_open()
            try:
                result = execute_find_and_modify(
                    self._data,
                    self._ensure_data,
                    spec,
                    encoded,
                    sort=sort_spec,
                    upsert=upsert,
                    replacement=replacement,
                    return_new=return_document,
                    ns=self.full_name,
                    variables=variables,
                    array_filters=filters,
                )
            except WriteFailure as failure:
                raise failure.to_command_exception() from None
        if result is None:
            return None
        return self._decode(projector(result) if projector else result)

    def find_one_and_delete(
        self,
        filter: Mapping[str, Any],
        projection: Mapping[str, Any] | Iterable[str] | None = None,
        sort: Any | None = None,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> _DocumentType | None:
        return self._find_and_modify(
            "find_one_and_delete", filter, None, projection, sort, False,
            ReturnDocument.BEFORE, False, None, hint, session, let, kwargs,
        )

    def find_one_and_replace(
        self,
        filter: Mapping[str, Any],
        replacement: Mapping[str, Any],
        projection: Mapping[str, Any] | Iterable[str] | None = None,
        sort: Any | None = None,
        upsert: bool = False,
        return_document: bool = False,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> _DocumentType | None:
        validate_replacement(replacement)
        return self._find_and_modify(
            "find_one_and_replace", filter, replacement, projection, sort, upsert,
            return_document, True, None, hint, session, let, kwargs,
        )

    def find_one_and_update(
        self,
        filter: Mapping[str, Any],
        update: Mapping[str, Any] | list[Mapping[str, Any]],
        projection: Mapping[str, Any] | Iterable[str] | None = None,
        sort: Any | None = None,
        upsert: bool = False,
        return_document: bool = False,
        array_filters: Sequence[Mapping[str, Any]] | None = None,
        hint: Any | None = None,
        session: Any | None = None,
        let: Mapping[str, Any] | None = None,
        comment: Any | None = None,
        **kwargs: Any,
    ) -> _DocumentType | None:
        validate_update_spec(update)
        if array_filters is not None and not isinstance(array_filters, list):
            raise TypeError(f"array_filters must be a list, not {type(array_filters)}")
        return self._find_and_modify(
            "find_one_and_update", filter, update, projection, sort, upsert,
            return_document, False, array_filters, hint, session, let, kwargs,
        )

    def watch(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedFeature("watch()", "J22")

