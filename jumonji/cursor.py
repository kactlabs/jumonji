"""Cursor classes mirroring ``pymongo.cursor.Cursor`` and ``pymongo.command_cursor``."""

from __future__ import annotations

import functools
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, MutableMapping
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from jumonji._codes import FAILED_TO_PARSE, command_failure
from jumonji._compare import compare
from jumonji._expr import compile_expression
from jumonji._match import compile_filter
from jumonji._query import compile_projection, resolve, sort_documents
from jumonji._values import Document, copy_value, encode_document, encode_value
from jumonji.errors import InvalidOperation, UnsupportedFeature

if TYPE_CHECKING:
    from typing_extensions import Self

    from jumonji.collection import Collection

_DocumentType = TypeVar("_DocumentType", bound=MutableMapping[str, Any])

ASCENDING = 1
DESCENDING = -1

# Collation is not part of any 1FS32 spec item yet.
COLLATION_SPEC_ID = "not in the 1FS32 spec"


def evaluate_let(let: Mapping[str, Any] | None) -> dict[str, Any]:
    """Evaluate ``let`` variable expressions (constants, available to ``$expr`` as ``$$name``)."""
    if not let:
        return {}
    variables: dict[str, Any] = {}
    for name, expression in let.items():
        if not name or not (name[0].islower() or not name[0].isascii()):
            raise command_failure(
                FAILED_TO_PARSE, f"'{name}' starts with an invalid character for a user variable name"
            )
        variables[name] = compile_expression(encode_value(expression))({}, variables)
    return variables

CursorType_NON_TAILABLE = 0


def _validate_direction(direction: Any) -> int:
    if direction in (ASCENDING, DESCENDING) and not isinstance(direction, bool):
        return int(direction)
    if isinstance(direction, str):
        raise UnsupportedFeature(f"index/sort direction {direction!r}", "J11")
    if isinstance(direction, Mapping) and "$meta" in direction:
        raise UnsupportedFeature("sorting by {$meta: ...}", "J24")
    raise ValueError("bad sort specification")


def index_list(key_or_list: Any, direction: Any = None) -> list[tuple[str, int]]:
    """Normalise PyMongo's accepted sort/index key forms to ``[(field, direction)]``."""
    if direction is not None:
        if not isinstance(key_or_list, str):
            raise TypeError("Expected a string and a direction")
        return [(key_or_list, _validate_direction(direction))]
    if isinstance(key_or_list, str):
        return [(key_or_list, ASCENDING)]
    if isinstance(key_or_list, Mapping):
        items = list(key_or_list.items())
    elif isinstance(key_or_list, (list, tuple)):
        items = []
        for item in key_or_list:
            if isinstance(item, str):
                items.append((item, ASCENDING))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                items.append((item[0], item[1]))
            else:
                raise TypeError("if no direction is specified, key_or_list must be an instance of list")
    else:
        raise TypeError("if no direction is specified, key_or_list must be an instance of list")
    out: list[tuple[str, int]] = []
    for key, value in items:
        if not isinstance(key, str):
            raise TypeError("first item in each key pair must be an instance of str")
        out.append((key, _validate_direction(value)))
    if not out:
        raise ValueError("key_or_list must not be empty")
    return out


class Cursor(Generic[_DocumentType]):
    """A lazily evaluated query result, mirroring ``pymongo.cursor.Cursor``."""

    def __init__(
        self,
        collection: Collection[_DocumentType],
        filter: Mapping[str, Any] | None = None,
        projection: Mapping[str, Any] | Iterable[str] | None = None,
        skip: int = 0,
        limit: int = 0,
        no_cursor_timeout: bool = False,
        cursor_type: int = CursorType_NON_TAILABLE,
        sort: Any | None = None,
        allow_partial_results: bool = False,
        oplog_replay: bool = False,
        batch_size: int = 0,
        collation: Any | None = None,
        hint: Any | None = None,
        max_scan: int | None = None,
        max_time_ms: int | None = None,
        max: Any | None = None,
        min: Any | None = None,
        return_key: bool | None = None,
        show_record_id: bool | None = None,
        snapshot: bool | None = None,
        comment: Any | None = None,
        session: Any | None = None,
        allow_disk_use: bool | None = None,
        let: Mapping[str, Any] | None = None,
    ) -> None:
        self.__collection = collection
        self.__killed = False
        self.__started = False
        self.__buffer: deque[_DocumentType] = deque()
        self.__retrieved = 0

        if filter is None:
            filter = {}
        if not isinstance(filter, Mapping):
            raise TypeError(
                "filter must be an instance of dict, bson.son.SON, or any other type that "
                "inherits from collections.Mapping"
            )
        if cursor_type != CursorType_NON_TAILABLE:
            raise UnsupportedFeature("tailable cursors", "J22")
        for name, value, spec_id in (
            ("collation", collation, COLLATION_SPEC_ID),
            ("hint", hint, "J12"),
            ("max", max, "J12"),
            ("min", min, "J12"),
            ("session", session, "J20"),
        ):
            if value is not None:
                raise UnsupportedFeature(f"find(..., {name}=...)", spec_id)
        if return_key or show_record_id:
            raise UnsupportedFeature("find(..., return_key/show_record_id=True)", "J12")
        if max_scan is not None:
            raise InvalidOperation("max_scan was removed in MongoDB 4.2")
        if snapshot:
            raise InvalidOperation("snapshot was removed in MongoDB 4.0")
        if oplog_replay:
            raise UnsupportedFeature("oplog_replay", "J22")
        if not isinstance(no_cursor_timeout, bool):
            raise TypeError("no_cursor_timeout must be an instance of bool")
        if not isinstance(allow_partial_results, bool):
            raise TypeError("allow_partial_results must be an instance of bool")

        if let is not None and not isinstance(let, Mapping):
            raise TypeError("let must be an instance of dict, bson.son.SON, or any other type that inherits from collections.Mapping")
        # Like PyMongo, the filter is encoded and parsed when the query runs, so invalid
        # queries raise on first iteration rather than when find() is called.
        self.__filter = filter
        self.__let = let
        self.__predicate: Callable[[Mapping[str, Any]], bool] | None = None
        self.__projection = projection
        self.__projector = compile_projection(projection, encode_document(filter) if filter is not None else None)
        self.__skip = 0
        self.__limit = 0
        self.__sort: list[tuple[str, int]] | None = None
        self.__comment = comment
        self.__max_time_ms: int | None = None
        self.__batch_size = 0
        self.__allow_disk_use = allow_disk_use
        self.skip(skip)
        self.limit(limit)
        self.batch_size(batch_size)
        self.max_time_ms(max_time_ms)
        if sort is not None:
            self.__sort = index_list(sort)

    # ---- properties

    @property
    def collection(self) -> Collection[_DocumentType]:
        return self.__collection

    @property
    def retrieved(self) -> int:
        return self.__retrieved

    @property
    def alive(self) -> bool:
        return not self.__killed and (not self.__started or bool(self.__buffer))

    @property
    def cursor_id(self) -> int | None:
        return 0 if self.__started else None

    @property
    def address(self) -> None:
        return None

    @property
    def session(self) -> None:
        return None

    # ---- modifiers

    def __check_okay_to_chain(self) -> None:
        if self.__started or self.__killed:
            raise InvalidOperation("cannot set options after executing query")

    def skip(self, skip: int) -> Self:
        if not isinstance(skip, int) or isinstance(skip, bool):
            raise TypeError("skip must be an instance of int")
        if skip < 0:
            raise ValueError("skip must be >= 0")
        self.__check_okay_to_chain()
        self.__skip = skip
        return self

    def limit(self, limit: int) -> Self:
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise TypeError("limit must be an instance of int")
        self.__check_okay_to_chain()
        self.__limit = limit
        return self

    def batch_size(self, batch_size: int) -> Self:
        if not isinstance(batch_size, int) or isinstance(batch_size, bool):
            raise TypeError("batch_size must be an integer")
        if batch_size < 0:
            raise ValueError("batch_size must be >= 0")
        self.__check_okay_to_chain()
        self.__batch_size = batch_size
        return self

    def sort(self, key_or_list: Any, direction: int | str | None = None) -> Self:
        self.__check_okay_to_chain()
        self.__sort = index_list(key_or_list, direction)
        return self

    def max_time_ms(self, max_time_ms: int | None) -> Self:
        if max_time_ms is not None and (
            not isinstance(max_time_ms, int) or isinstance(max_time_ms, bool)
        ):
            raise TypeError("max_time_ms must be an integer or None")
        self.__check_okay_to_chain()
        self.__max_time_ms = max_time_ms
        return self

    def comment(self, comment: Any) -> Self:
        self.__check_okay_to_chain()
        self.__comment = comment
        return self

    def allow_disk_use(self, allow_disk_use: bool) -> Self:
        if not isinstance(allow_disk_use, bool):
            raise TypeError("allow_disk_use must be a bool")
        self.__check_okay_to_chain()
        self.__allow_disk_use = allow_disk_use
        return self

    def hint(self, index: Any) -> Self:
        raise UnsupportedFeature("Cursor.hint()", "J12")

    def explain(self) -> dict[str, Any]:
        """Return query execution diagnostics without consuming the cursor.

        Runs the same filter → sort → skip → limit pipeline the cursor uses on
        normal iteration, without touching ``__started``, ``__buffer`` or
        ``__retrieved``.  The cursor can still be iterated normally afterwards.

        The returned structure mirrors MongoDB's ``executionStats`` verbosity:

        * ``queryPlanner.winningPlan.stage`` is always ``"COLLSCAN"`` because
          Jumonji does not perform index-based query execution.
        * ``executionStats.totalDocsExamined`` is the number of documents that
          existed in the collection at the moment of the scan.  It is captured
          in the same lock window as the filter pass, so it is always consistent
          with the scan results even under concurrent writes.
        * ``executionStats.totalKeysExamined`` is always ``0``.
        * ``executionStats.nReturned`` reflects the full pipeline including
          sort, skip and limit, matching what a real iteration would return.
        * ``executionStats.executionTimeMillis`` covers the entire pipeline:
          filter scan + sort + skip/limit arithmetic.
        """
        collection = self.__collection

        # Time the entire pipeline — filter, sort, skip, limit — matching
        # exactly what __execute() does (minus projection and decode, which
        # are output-formatting steps that do not affect which documents are
        # selected or counted).
        t0 = time.monotonic()

        # __scan() returns (matched, examined) under a single read-lock window,
        # so examined_count is always consistent with the matched list.
        matched, examined_count = self.__scan()

        if self.__sort:
            matched = sort_documents(matched, self.__sort, collection.full_name)
        result_docs = matched
        if self.__skip:
            result_docs = result_docs[self.__skip:]
        if self.__limit:
            result_docs = result_docs[: abs(self.__limit)]

        elapsed_ms = int((time.monotonic() - t0) * 1000)

        n_returned = len(result_docs)

        parsed_query: dict[str, Any] = dict(self.__filter)

        winning_plan: dict[str, Any] = {
            "stage": "COLLSCAN",
            "direction": "forward",
        }
        if self.__filter:
            winning_plan["filter"] = parsed_query

        execution_stage: dict[str, Any] = {
            "stage": "COLLSCAN",
            "nReturned": n_returned,
            "executionTimeMillisEstimate": elapsed_ms,
            "docsExamined": examined_count,
            "direction": "forward",
        }
        if self.__filter:
            execution_stage["filter"] = parsed_query

        return {
            "queryPlanner": {
                "namespace": collection.full_name,
                "indexFilterSet": False,
                "parsedQuery": parsed_query,
                "winningPlan": winning_plan,
                "rejectedPlans": [],
            },
            "executionStats": {
                "executionSuccess": True,
                "nReturned": n_returned,
                "executionTimeMillis": elapsed_ms,
                "totalKeysExamined": 0,
                "totalDocsExamined": examined_count,
                "executionStages": execution_stage,
            },
            "ok": 1.0,
        }

    def collation(self, collation: Any) -> Self:
        raise UnsupportedFeature("Cursor.collation()", COLLATION_SPEC_ID)

    def where(self, code: Any) -> Self:
        raise UnsupportedFeature("Cursor.where() / $where", "out of scope for v1")

    def min(self, spec: Any) -> Self:
        raise UnsupportedFeature("Cursor.min()", "J12")

    def max(self, spec: Any) -> Self:
        raise UnsupportedFeature("Cursor.max()", "J12")

    def add_option(self, mask: int) -> Self:
        raise UnsupportedFeature("Cursor.add_option()", "J22")

    def remove_option(self, mask: int) -> Self:
        raise UnsupportedFeature("Cursor.remove_option()", "J22")

    # ---- execution

    def __compiled_predicate(self) -> Callable[[Mapping[str, Any]], bool]:
        if self.__predicate is None:
            variables = evaluate_let(self.__let)
            self.__predicate = compile_filter(encode_document(self.__filter), variables)
        return self.__predicate

    def __scan(self) -> tuple[list[Document], int]:
        """Scan the collection under a single read lock.

        Returns ``(matched_docs, examined_count)`` where ``examined_count`` is
        the number of stored documents that existed at the moment of the scan —
        the same value ``totalDocsExamined`` should report for a COLLSCAN.  Both
        are captured inside one lock window so they are always consistent with
        each other, even if a concurrent writer modifies the collection.
        """
        predicate = self.__compiled_predicate()
        collection = self.__collection
        with collection._read_lock():
            data = collection._data()
            if data is None:
                return [], 0
            examined = len(data.docs)
            matched = [doc for _, doc in data.iter_docs() if predicate(doc)]
        return matched, examined

    def __matching_documents(self) -> list[Document]:
        matched, _ = self.__scan()
        return matched

    def __execute(self) -> None:
        self.__started = True
        docs = self.__matching_documents()
        if self.__sort:
            docs = sort_documents(docs, self.__sort, self.__collection.full_name)
        if self.__skip:
            docs = docs[self.__skip :]
        if self.__limit:
            docs = docs[: abs(self.__limit)]
        projector = self.__projector
        decode = self.__collection._decode
        for doc in docs:
            self.__buffer.append(decode(projector(doc) if projector else doc))

    def next(self) -> _DocumentType:
        if self.__killed:
            raise StopIteration
        if not self.__started:
            self.__execute()
        if self.__buffer:
            self.__retrieved += 1
            return self.__buffer.popleft()
        raise StopIteration

    __next__ = next

    def __iter__(self) -> Cursor[_DocumentType]:
        return self

    def to_list(self, length: int | None = None) -> list[_DocumentType]:
        if length is not None and length < 1:
            raise ValueError("to_list() length must be greater than 0")
        out: list[_DocumentType] = []
        for doc in self:
            out.append(doc)
            if length is not None and len(out) >= length:
                break
        return out

    def close(self) -> None:
        self.__killed = True
        self.__buffer.clear()

    def rewind(self) -> Cursor[_DocumentType]:
        self.__started = False
        self.__killed = False
        self.__buffer.clear()
        self.__retrieved = 0
        return self

    def clone(self) -> Cursor[_DocumentType]:
        cursor: Cursor[_DocumentType] = Cursor(
            self.__collection,
            filter=self.__filter,
            projection=self.__projection,
            let=self.__let,
            skip=self.__skip,
            limit=self.__limit,
            sort=self.__sort,
            batch_size=self.__batch_size,
            max_time_ms=self.__max_time_ms,
            comment=self.__comment,
            allow_disk_use=self.__allow_disk_use,
        )
        return cursor

    def __copy__(self) -> Cursor[_DocumentType]:
        return self.clone()

    def __deepcopy__(self, memo: Any) -> Cursor[_DocumentType]:
        return self.clone()

    def distinct(self, key: str) -> list[Any]:
        values: list[Any] = []
        parts = key.split(".")
        for doc in self.__matching_documents():
            for value in resolve(doc, parts):
                values.extend(value if isinstance(value, list) else [value])
        decode = self.__collection._decode_value
        return [decode(v) for v in sort_unique(values)]

    def __getitem__(self, index: int | slice) -> Any:
        if self.__started:
            raise InvalidOperation("cannot set options after executing query")
        if isinstance(index, slice):
            if index.step is not None:
                raise IndexError("Cursor instances do not support slice steps")
            start = index.start or 0
            if start < 0:
                raise IndexError("Cursor instances do not support negative indices")
            limit = 0
            if index.stop is not None:
                limit = index.stop - start
                if limit < 0:
                    raise IndexError(
                        f"stop index must be greater than start index for slice {index!r}"
                    )
                if limit == 0:
                    # An empty slice yields no documents.
                    self.__killed = True
            self.__skip = start
            self.__limit = limit
            return self
        if isinstance(index, int):
            if index < 0:
                raise IndexError("Cursor instances do not support negative indices")
            clone = self.clone()
            clone.skip(index + self.__skip)
            clone.limit(-1)
            for doc in clone:
                return doc
            raise IndexError("no such item for Cursor instance")
        raise TypeError(f"index {index!r} cannot be applied to Cursor instances")

    def __enter__(self) -> Cursor[_DocumentType]:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class CommandCursor(Generic[_DocumentType]):
    """A cursor over command results (``list_indexes``, ``list_collections``)."""

    def __init__(self, documents: Iterable[_DocumentType]) -> None:
        self.__buffer: deque[_DocumentType] = deque(documents)
        self.__killed = False

    @property
    def alive(self) -> bool:
        return not self.__killed and bool(self.__buffer)

    @property
    def cursor_id(self) -> int:
        return 0

    def next(self) -> _DocumentType:
        if self.__killed or not self.__buffer:
            raise StopIteration
        return self.__buffer.popleft()

    __next__ = next

    def __iter__(self) -> Iterator[_DocumentType]:
        return self

    def to_list(self, length: int | None = None) -> list[_DocumentType]:
        out: list[_DocumentType] = []
        for doc in self:
            out.append(doc)
            if length is not None and len(out) >= length:
                break
        return out

    def close(self) -> None:
        self.__killed = True
        self.__buffer.clear()

    def __enter__(self) -> CommandCursor[_DocumentType]:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def sort_unique(values: list[Any]) -> list[Any]:
    """Distinct values in BSON order, as mongod returns them from a collection scan."""
    ordered = sorted(values, key=functools.cmp_to_key(compare))
    out: list[Any] = []
    for value in ordered:
        if not out or compare(out[-1], value) != 0:
            out.append(value)
    return out
