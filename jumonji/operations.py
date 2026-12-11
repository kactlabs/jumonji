"""Bulk write operation classes, mirroring ``pymongo.operations``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Generic, TypeVar

_DocumentType = TypeVar("_DocumentType", bound=Mapping[str, Any])

_FILTER_TYPE_ERROR = (
    "filter must be an instance of dict, bson.son.SON, or any other type that inherits from "
    "collections.Mapping"
)


def _check_filter(filter: Any) -> None:
    if not isinstance(filter, Mapping):
        raise TypeError(_FILTER_TYPE_ERROR)


def _check_upsert(upsert: Any) -> None:
    if upsert is not None and not isinstance(upsert, bool):
        raise TypeError("upsert must be True or False")


class InsertOne(Generic[_DocumentType]):
    """Represents an insert_one operation."""

    __slots__ = ("_doc", "_namespace")

    def __init__(self, document: _DocumentType, namespace: str | None = None) -> None:
        self._doc = document
        self._namespace = namespace

    def __repr__(self) -> str:
        if self._namespace:
            return f"{self.__class__.__name__}({self._doc!r}, {self._namespace!r})"
        return f"{self.__class__.__name__}({self._doc!r})"

    def __eq__(self, other: Any) -> bool:
        if type(other) is type(self):
            return bool(other._doc == self._doc)
        return NotImplemented

    def __ne__(self, other: Any) -> bool:
        return not self == other


class _DeleteOp:
    __slots__ = ("_filter", "_collation", "_hint", "_namespace")

    multi = False

    def __init__(
        self,
        filter: Mapping[str, Any],
        collation: Any | None = None,
        hint: Any | None = None,
        namespace: str | None = None,
    ) -> None:
        _check_filter(filter)
        self._filter = filter
        self._collation = collation
        self._hint = hint
        self._namespace = namespace

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._filter!r}, {self._collation!r}, {self._hint!r})"

    def __eq__(self, other: Any) -> bool:
        if type(other) is type(self):
            return (other._filter, other._collation, other._hint) == (
                self._filter,
                self._collation,
                self._hint,
            )
        return NotImplemented

    def __ne__(self, other: Any) -> bool:
        return not self == other


class DeleteOne(_DeleteOp):
    """Represents a delete_one operation."""

    __slots__ = ()


class DeleteMany(_DeleteOp):
    """Represents a delete_many operation."""

    __slots__ = ()
    multi = True


class ReplaceOne(Generic[_DocumentType]):
    """Represents a replace_one operation."""

    __slots__ = ("_filter", "_doc", "_upsert", "_collation", "_hint", "_namespace", "_sort")

    def __init__(
        self,
        filter: Mapping[str, Any],
        replacement: _DocumentType,
        upsert: bool | None = None,
        collation: Any | None = None,
        hint: Any | None = None,
        namespace: str | None = None,
        sort: Mapping[str, Any] | None = None,
    ) -> None:
        _check_filter(filter)
        _check_upsert(upsert)
        self._filter = filter
        self._doc = replacement
        self._upsert = upsert
        self._collation = collation
        self._hint = hint
        self._namespace = namespace
        self._sort = sort

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}({self._filter!r}, {self._doc!r}, {self._upsert!r}, "
            f"{self._collation!r}, {self._hint!r}, {self._sort!r})"
        )

    def __eq__(self, other: Any) -> bool:
        if type(other) is type(self):
            return (other._filter, other._doc, other._upsert, other._collation, other._hint) == (
                self._filter,
                self._doc,
                self._upsert,
                self._collation,
                self._hint,
            )
        return NotImplemented

    def __ne__(self, other: Any) -> bool:
        return not self == other


class _UpdateOp:
    __slots__ = (
        "_filter",
        "_doc",
        "_upsert",
        "_collation",
        "_array_filters",
        "_hint",
        "_namespace",
        "_sort",
    )

    multi = False

    def __init__(
        self,
        filter: Mapping[str, Any],
        doc: Mapping[str, Any] | list[Mapping[str, Any]],
        upsert: bool | None,
        collation: Any | None,
        array_filters: list[Mapping[str, Any]] | None,
        hint: Any | None,
        namespace: str | None,
        sort: Mapping[str, Any] | None,
    ) -> None:
        _check_filter(filter)
        _check_upsert(upsert)
        if array_filters is not None and not isinstance(array_filters, list):
            raise TypeError("array_filters must be a list")
        self._filter = filter
        self._doc = doc
        self._upsert = upsert
        self._collation = collation
        self._array_filters = array_filters
        self._hint = hint
        self._namespace = namespace
        self._sort = sort

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}({self._filter!r}, {self._doc!r}, {self._upsert!r}, "
            f"{self._collation!r}, {self._array_filters!r}, {self._hint!r}, {self._sort!r})"
        )

    def __eq__(self, other: Any) -> bool:
        if type(other) is type(self):
            return (
                other._filter,
                other._doc,
                other._upsert,
                other._collation,
                other._array_filters,
                other._hint,
                other._sort,
            ) == (
                self._filter,
                self._doc,
                self._upsert,
                self._collation,
                self._array_filters,
                self._hint,
                self._sort,
            )
        return NotImplemented

    def __ne__(self, other: Any) -> bool:
        return not self == other


class UpdateOne(_UpdateOp):
    """Represents an update_one operation."""

    __slots__ = ()

    def __init__(
        self,
        filter: Mapping[str, Any],
        update: Mapping[str, Any] | list[Mapping[str, Any]],
        upsert: bool | None = None,
        collation: Any | None = None,
        array_filters: list[Mapping[str, Any]] | None = None,
        hint: Any | None = None,
        namespace: str | None = None,
        sort: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(filter, update, upsert, collation, array_filters, hint, namespace, sort)


class UpdateMany(_UpdateOp):
    """Represents an update_many operation."""

    __slots__ = ()
    multi = True

    def __init__(
        self,
        filter: Mapping[str, Any],
        update: Mapping[str, Any] | list[Mapping[str, Any]],
        upsert: bool | None = None,
        collation: Any | None = None,
        array_filters: list[Mapping[str, Any]] | None = None,
        hint: Any | None = None,
        namespace: str | None = None,
    ) -> None:
        super().__init__(filter, update, upsert, collation, array_filters, hint, namespace, None)


WriteOp = InsertOne[Any] | DeleteOne | DeleteMany | ReplaceOne[Any] | UpdateOne | UpdateMany
