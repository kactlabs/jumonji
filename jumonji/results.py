"""Result classes returned by write operations (mirrors ``pymongo.results``)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jumonji.errors import InvalidOperation


class _WriteResult:
    __slots__ = ("__acknowledged",)

    def __init__(self, acknowledged: bool) -> None:
        self.__acknowledged = acknowledged

    def _raise_if_unacknowledged(self, property_name: str) -> None:
        if not self.__acknowledged:
            raise InvalidOperation(
                f"A value for {property_name} is not available when the write is unacknowledged."
            )

    @property
    def acknowledged(self) -> bool:
        return self.__acknowledged


class InsertOneResult(_WriteResult):
    __slots__ = ("__inserted_id",)

    def __init__(self, inserted_id: Any, acknowledged: bool) -> None:
        self.__inserted_id = inserted_id
        super().__init__(acknowledged)

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}({self.__inserted_id!r}, acknowledged={self.acknowledged})"
        )

    @property
    def inserted_id(self) -> Any:
        return self.__inserted_id


class InsertManyResult(_WriteResult):
    __slots__ = ("__inserted_ids",)

    def __init__(self, inserted_ids: list[Any], acknowledged: bool) -> None:
        self.__inserted_ids = inserted_ids
        super().__init__(acknowledged)

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}({self.__inserted_ids!r}, acknowledged={self.acknowledged})"
        )

    @property
    def inserted_ids(self) -> list[Any]:
        return self.__inserted_ids


class UpdateResult(_WriteResult):
    __slots__ = ("__raw_result",)

    def __init__(self, raw_result: Mapping[str, Any] | None, acknowledged: bool) -> None:
        self.__raw_result = raw_result
        super().__init__(acknowledged)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self.__raw_result!r}, acknowledged={self.acknowledged})"

    @property
    def raw_result(self) -> Mapping[str, Any] | None:
        return self.__raw_result

    @property
    def matched_count(self) -> int:
        self._raise_if_unacknowledged("matched_count")
        assert self.__raw_result is not None
        if self.upserted_id is not None:
            return 0
        return int(self.__raw_result.get("n", 0))

    @property
    def modified_count(self) -> int:
        self._raise_if_unacknowledged("modified_count")
        assert self.__raw_result is not None
        return int(self.__raw_result.get("nModified", 0))

    @property
    def upserted_id(self) -> Any:
        self._raise_if_unacknowledged("upserted_id")
        assert self.__raw_result is not None
        return self.__raw_result.get("upserted")

    @property
    def did_upsert(self) -> bool:
        assert self.__raw_result is not None
        return self.__raw_result.get("upserted") is not None


class DeleteResult(_WriteResult):
    __slots__ = ("__raw_result",)

    def __init__(self, raw_result: Mapping[str, Any], acknowledged: bool) -> None:
        self.__raw_result = raw_result
        super().__init__(acknowledged)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self.__raw_result!r}, acknowledged={self.acknowledged})"

    @property
    def raw_result(self) -> Mapping[str, Any]:
        return self.__raw_result

    @property
    def deleted_count(self) -> int:
        self._raise_if_unacknowledged("deleted_count")
        return int(self.__raw_result.get("n", 0))
