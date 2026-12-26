"""The write executor shared by single writes, ``insert_many`` and ``bulk_write``.

Every write path goes through the same three functions, so the error codes, messages and
result counts are identical however a write is issued. Errors are raised as
:class:`~jumonji._codes.WriteFailure` and converted by the caller: single writes raise
``WriteError``/``DuplicateKeyError``, bulk writes collect ``writeErrors`` entries.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from jumonji._codes import (
    IMMUTABLE_FIELD,
    UPDATE_EXECUTOR_PREFIX,
    WriteFailure,
    from_operation_failure,
)
from jumonji._compare import hashable, identical
from jumonji._expr import Variables
from jumonji._format import mongo_repr
from jumonji._match import Predicate, compile_filter
from jumonji._positional import positional_index
from jumonji._query import id_lookup_key, sort_documents
from jumonji._store import CollectionData, check_id
from jumonji._update import (
    IMMUTABLE_ID_MESSAGE,
    CompiledUpdate,
    PipelineUpdate,
    compile_pipeline_update,
    compile_update,
    upsert_seed,
)
from jumonji._values import Document, copy_value, encode_document
from jumonji.errors import OperationFailure
from jumonji.objectid import ObjectId
from jumonji._clock import next_timestamp
from jumonji.timestamp import Timestamp

DataGetter = Callable[[], CollectionData | None]
DataEnsurer = Callable[[], CollectionData]


def prepare_insert(document: Any) -> Document:
    """Client-side insert preparation: add ``_id`` to the caller's document and encode it."""
    if not isinstance(document, Mapping):
        raise TypeError(
            "document must be an instance of dict, bson.son.SON, bson.raw_bson.RawBSONDocument,"
            " or a type that inherits from collections.MutableMapping"
        )
    if "_id" not in document:
        if not isinstance(document, MutableMapping):
            raise TypeError("document must be mutable so Jumonji can add an _id field")
        document["_id"] = ObjectId()
    stored = encode_document(document)
    _id = stored.pop("_id")
    return {"_id": _id, **stored}


def _compile_write_filter(spec: Document, variables: Variables | None) -> Predicate:
    try:
        return compile_filter(spec, variables)
    except OperationFailure as exc:
        raise from_operation_failure(exc) from None


def _candidates(
    data: CollectionData, spec: Mapping[str, Any]
) -> Iterable[tuple[Hashable, Document]]:
    """Documents a filter can match: one hash lookup for a literal ``_id``, else a scan."""
    key = id_lookup_key(spec)
    if key is None:
        return data.iter_docs()
    doc = data.docs.get(key)
    return [(key, doc)] if doc is not None else []


# --------------------------------------------------------------------------- single operations


def execute_insert(ensure: DataEnsurer, doc: Document) -> None:
    # mongod validates _id before it implicitly creates the collection.
    check_id(doc["_id"])
    # mongod replaces an empty Timestamp(0, 0) in a top-level field with the current
    # timestamp when the document is inserted.
    for key, value in doc.items():
        if isinstance(value, Timestamp) and value.time == 0 and value.inc == 0:
            doc[key] = next_timestamp()
    ensure().insert(doc)


@dataclass
class UpdateOutcome:
    matched: int = 0
    modified: int = 0
    upserted_id: Any = None
    upserted: bool = False


def execute_update(
    get: DataGetter,
    ensure: DataEnsurer,
    spec: Document,
    update: Document | list,
    *,
    multi: bool,
    upsert: bool,
    replacement: bool,
    variables: Variables | None = None,
    array_filters: list[Mapping[str, Any]] | None = None,
) -> UpdateOutcome:
    if upsert:
        # mongod creates the collection for an upsert before parsing the update, so the
        # collection exists even when the upsert then fails.
        ensure()
    compiled: CompiledUpdate | PipelineUpdate | None
    if isinstance(update, list):
        compiled = compile_pipeline_update(update)
    elif replacement:
        compiled = None
    else:
        compiled = compile_update(update, array_filters)
    predicate = _compile_write_filter(spec, variables)
    outcome = UpdateOutcome()
    try:
        data = get()
        if data is not None:
            for doc_key, doc in _candidates(data, spec):
                if not predicate(doc):
                    continue
                outcome.matched += 1
                if compiled is None:
                    new = _replacement_doc(doc, update)
                    changed = True
                else:
                    index = (
                        positional_index(spec, doc, variables or {})
                        if compiled.uses_positional
                        else None
                    )
                    new = compiled.apply(doc, is_insert=False, positional=index)
                    changed = not identical(new, doc)
                if changed:
                    data.replace(doc_key, new)
                    outcome.modified += 1
                if not multi:
                    break
        if outcome.matched == 0 and upsert:
            new = _upsert_doc(spec, update, compiled)
            ensure().insert(new)
            outcome.upserted_id = new["_id"]
            outcome.upserted = True
    except WriteFailure as failure:
        raise failure.prefixed(UPDATE_EXECUTOR_PREFIX) from None
    return outcome


def _replacement_doc(doc: Document, replacement: Document) -> Document:
    if "_id" in replacement and not identical(replacement["_id"], doc["_id"]):
        raise WriteFailure(
            IMMUTABLE_FIELD,
            "After applying the update, the (immutable) field '_id' was found to have been "
            f"altered to _id: {mongo_repr(replacement['_id'])}",
        )
    body = {k: copy_value(v) for k, v in replacement.items() if k != "_id"}
    return {"_id": doc["_id"], **body}


def _upsert_doc(
    spec: Document,
    update: Document | list,
    compiled: CompiledUpdate | PipelineUpdate | None,
) -> Document:
    seed = upsert_seed(spec)
    if compiled is None:
        # replacement
        new = {k: copy_value(v) for k, v in update.items()}  # type: ignore[union-attr]
        if "_id" in seed:
            if "_id" in new and not identical(new["_id"], seed["_id"]):
                raise WriteFailure(IMMUTABLE_FIELD, IMMUTABLE_ID_MESSAGE)
            new["_id"] = seed["_id"]
    else:
        new = compiled.apply(seed, is_insert=True)
        if "_id" in seed and ("_id" not in new or not identical(new["_id"], seed["_id"])):
            raise WriteFailure(IMMUTABLE_FIELD, IMMUTABLE_ID_MESSAGE)
    _id = new.pop("_id") if "_id" in new else ObjectId()
    return {"_id": _id, **new}


def execute_delete(
    get: DataGetter, spec: Document, *, multi: bool, variables: Variables | None = None
) -> int:
    predicate = _compile_write_filter(spec, variables)
    data = get()
    if data is None:
        return 0
    deleted = 0
    for doc_key, doc in _candidates(data, spec):
        if predicate(doc):
            data.delete(doc_key)
            deleted += 1
            if not multi:
                break
    return deleted


FIND_AND_MODIFY_PREFIX = "Plan executor error during findAndModify :: caused by :: "


def execute_find_and_modify(
    get: DataGetter,
    ensure: DataEnsurer,
    spec: Document,
    update: Document | list | None,
    *,
    sort: list[tuple[str, int]] | None,
    upsert: bool,
    replacement: bool,
    return_new: bool,
    ns: str,
    variables: Variables | None = None,
    array_filters: list[Mapping[str, Any]] | None = None,
) -> Document | None:
    """mongod's ``findAndModify``: change or remove the first match in ``sort`` order.

    ``update=None`` removes the document. Returns the document before the change, or
    after it when ``return_new`` is true, or ``None`` when nothing matched (and, for an
    upsert, when ``return_new`` is false). Errors in the update document are raised
    before any document is read, as for ``update_one``.
    """
    compiled: CompiledUpdate | PipelineUpdate | None = None
    if isinstance(update, list):
        compiled = compile_pipeline_update(update)
    elif update is not None and not replacement:
        compiled = compile_update(update, array_filters)
    predicate = compile_filter(spec, variables)
    if upsert:
        ensure()
    data = get()
    target: Document | None = None
    if data is not None:
        if sort:
            matches = [doc for _, doc in _candidates(data, spec) if predicate(doc)]
            if matches:
                target = sort_documents(matches, sort, ns)[0]
        else:
            target = next((doc for _, doc in _candidates(data, spec) if predicate(doc)), None)
    try:
        if target is None:
            if update is None or not upsert:
                return None
            new = _upsert_doc(spec, update, compiled)
            ensure().insert(new)
            return new if return_new else None
        assert data is not None
        doc_key = hashable(target["_id"])
        if update is None:
            data.delete(doc_key)
            return target
        if compiled is None:
            new = _replacement_doc(target, update)  # type: ignore[arg-type]
        else:
            index = (
                positional_index(spec, target, variables or {})
                if compiled.uses_positional
                else None
            )
            new = compiled.apply(target, is_insert=False, positional=index)
        if compiled is None or not identical(new, target):
            data.replace(doc_key, new)
        return new if return_new else target
    except WriteFailure as failure:
        raise failure.prefixed(FIND_AND_MODIFY_PREFIX) from None


# --------------------------------------------------------------------------- bulk operations


@dataclass
class BulkOp:
    """One validated request inside a bulk write."""

    index: int
    kind: str  # "insert", "update" or "delete"
    op_echo: Any  # what mongod echoes back as ``op`` in a writeErrors entry
    doc: Document = field(default_factory=dict)
    spec: Document = field(default_factory=dict)
    update: Document = field(default_factory=dict)
    multi: bool = False
    upsert: bool = False
    replacement: bool = False
    array_filters: list[Any] | None = None


def run_bulk(
    get: DataGetter,
    ensure: DataEnsurer,
    ops: list[BulkOp],
    ordered: bool,
    decode: Callable[[Any], Any],
    variables: Variables | None = None,
) -> dict[str, Any]:
    """Execute a bulk write. Returns mongod's bulk API result document.

    Unordered bulks run all inserts, then all updates, then all deletes, which is how
    PyMongo groups unordered operations before sending them.
    """
    result: dict[str, Any] = {
        "writeErrors": [],
        "writeConcernErrors": [],
        "nInserted": 0,
        "nUpserted": 0,
        "nMatched": 0,
        "nModified": 0,
        "nRemoved": 0,
        "upserted": [],
    }
    if ordered:
        sequence = ops
    else:
        sequence = [op for kind in ("insert", "update", "delete") for op in ops if op.kind == kind]
    for op in sequence:
        try:
            if op.kind == "insert":
                execute_insert(ensure, op.doc)
                result["nInserted"] += 1
            elif op.kind == "update":
                outcome = execute_update(
                    get,
                    ensure,
                    op.spec,
                    op.update,
                    multi=op.multi,
                    upsert=op.upsert,
                    replacement=op.replacement,
                    variables=variables,
                    array_filters=op.array_filters,
                )
                result["nMatched"] += outcome.matched
                result["nModified"] += outcome.modified
                if outcome.upserted:
                    result["nUpserted"] += 1
                    result["upserted"].append({"index": op.index, "_id": decode(outcome.upserted_id)})
            else:
                result["nRemoved"] += execute_delete(
                    get, op.spec, multi=op.multi, variables=variables
                )
        except WriteFailure as failure:
            entry = failure.entry(op.index)
            entry["op"] = op.op_echo
            result["writeErrors"].append(entry)
            if ordered:
                break
    result["writeErrors"].sort(key=lambda e: e["index"])
    result["upserted"].sort(key=lambda u: u["index"])
    return result
