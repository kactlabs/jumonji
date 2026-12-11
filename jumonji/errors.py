"""Exception hierarchy mirroring ``pymongo.errors`` and ``bson.errors``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class JumonjiError(Exception):
    """Base class for all Jumonji exceptions (``pymongo.errors.PyMongoError``)."""

    def __init__(self, message: str = "", error_labels: list[str] | None = None) -> None:
        super().__init__(message)
        self._message = message
        self._error_labels = set(error_labels or [])

    def has_error_label(self, label: str) -> bool:
        return label in self._error_labels

    def _add_error_label(self, label: str) -> None:
        self._error_labels.add(label)

    def _remove_error_label(self, label: str) -> None:
        self._error_labels.discard(label)


PyMongoError = JumonjiError


class ConfigurationError(JumonjiError):
    """Raised when something is incorrectly configured."""


class InvalidOperation(JumonjiError):
    """Raised when a client attempts to perform an invalid operation."""


class InvalidName(JumonjiError):
    """Raised when an invalid name is used."""


class CollectionInvalid(JumonjiError):
    """Raised when collection validation fails."""


class InvalidDocument(JumonjiError):
    """Raised when a document cannot be stored (``bson.errors.InvalidDocument``)."""


class InvalidId(JumonjiError):
    """Raised when trying to create an ObjectId from invalid data."""


class UnsupportedFeature(JumonjiError, NotImplementedError):
    """Raised when a PyMongo feature is recognised but not implemented yet.

    ``spec_id`` names the Jumonji spec item that will deliver the feature.
    """

    def __init__(self, feature: str, spec_id: str) -> None:
        super().__init__(f"{feature} is not supported yet (planned in spec item {spec_id})")
        self.feature = feature
        self.spec_id = spec_id


class OperationFailure(JumonjiError):
    """Raised when a database operation fails."""

    def __init__(
        self,
        error: str,
        code: int | None = None,
        details: Mapping[str, Any] | None = None,
        max_wire_version: int | None = None,
    ) -> None:
        error_labels = None
        if details is not None:
            error_labels = details.get("errorLabels")
        super().__init__(_format_detailed_error(error, details), error_labels=error_labels)
        self.__code = code
        self.__details = details
        self.__max_wire_version = max_wire_version

    @property
    def code(self) -> int | None:
        return self.__code

    @property
    def details(self) -> Mapping[str, Any] | None:
        return self.__details

    @property
    def _max_wire_version(self) -> int | None:
        return self.__max_wire_version


class WriteError(OperationFailure):
    """Base exception type for errors raised during write operations."""


class DuplicateKeyError(WriteError):
    """Raised when an insert or update fails due to a duplicate key error."""


class BulkWriteError(OperationFailure):
    """Exception class for bulk write errors."""

    def __init__(self, results: Mapping[str, Any]) -> None:
        super().__init__("batch op errors occurred", 65, results)

    def __reduce__(self) -> tuple[Any, Any]:
        return self.__class__, (self.details,)


def _format_detailed_error(message: str, details: Mapping[str, Any] | None) -> str:
    if details is not None:
        return f"{message}, full error: {dict(details)}"
    return message
