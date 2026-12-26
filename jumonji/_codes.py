"""MongoDB error codes and the shapes mongod uses to report them.

Single write operations report ``{index, code, errmsg[, keyPattern, keyValue]}``.
Commands report ``{ok: 0.0, errmsg, code, codeName[, ...]}``. Bulk writes collect
per-operation entries with an extra ``op`` field. The codes and messages were recorded
against a real mongod and are checked by ``tests/test_write_errors.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jumonji.errors import DuplicateKeyError, OperationFailure, WriteError

BAD_VALUE = 2
FAILED_TO_PARSE = 9
TYPE_MISMATCH = 14
ILLEGAL_OPERATION = 20
NAMESPACE_NOT_FOUND = 26
INDEX_NOT_FOUND = 27
PATH_NOT_VIABLE = 28
CONFLICTING_UPDATE_OPERATORS = 40
NAMESPACE_EXISTS = 48
DOLLAR_PREFIXED_FIELD_NAME = 52
INVALID_ID_FIELD = 53
EMPTY_FIELD_NAME = 56
IMMUTABLE_FIELD = 66
INVALID_OPTIONS = 72
INDEX_OPTIONS_CONFLICT = 85
INDEX_KEY_SPECS_CONFLICT = 86
INVALID_INDEX_SPECIFICATION_OPTION = 197
DUPLICATE_KEY = 11000

CODE_NAMES = {
    BAD_VALUE: "BadValue",
    FAILED_TO_PARSE: "FailedToParse",
    TYPE_MISMATCH: "TypeMismatch",
    ILLEGAL_OPERATION: "IllegalOperation",
    NAMESPACE_NOT_FOUND: "NamespaceNotFound",
    INDEX_NOT_FOUND: "IndexNotFound",
    PATH_NOT_VIABLE: "PathNotViable",
    CONFLICTING_UPDATE_OPERATORS: "ConflictingUpdateOperators",
    NAMESPACE_EXISTS: "NamespaceExists",
    DOLLAR_PREFIXED_FIELD_NAME: "DollarPrefixedFieldName",
    INVALID_ID_FIELD: "InvalidIdField",
    EMPTY_FIELD_NAME: "EmptyFieldName",
    IMMUTABLE_FIELD: "ImmutableField",
    INVALID_OPTIONS: "InvalidOptions",
    INDEX_OPTIONS_CONFLICT: "IndexOptionsConflict",
    INDEX_KEY_SPECS_CONFLICT: "IndexKeySpecsConflict",
    INVALID_INDEX_SPECIFICATION_OPTION: "InvalidIndexSpecificationOption",
    DUPLICATE_KEY: "DuplicateKey",
}

UPDATE_EXECUTOR_PREFIX = "Plan executor error during update :: caused by :: "


def code_name(code: int) -> str:
    return CODE_NAMES.get(code, f"Location{code}")


class WriteFailure(Exception):
    """Internal: a single write failed. Converted to the public error shape by callers."""

    def __init__(self, code: int, errmsg: str, extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(errmsg)
        self.code = code
        self.errmsg = errmsg
        self.extra = dict(extra or {})

    def prefixed(self, prefix: str) -> WriteFailure:
        return WriteFailure(self.code, prefix + self.errmsg, self.extra)

    def entry(self, index: int) -> dict[str, Any]:
        """The ``writeErrors`` entry mongod reports for this failure."""
        return {"index": index, "code": self.code, "errmsg": self.errmsg, **self.extra}

    def to_exception(self) -> WriteError:
        details = self.entry(0)
        if self.code == DUPLICATE_KEY:
            return DuplicateKeyError(self.errmsg, self.code, details)
        return WriteError(self.errmsg, self.code, details)

    def to_command_exception(self) -> OperationFailure:
        """The error a failed command such as ``findAndModify`` raises."""
        return command_failure(self.code, self.errmsg, **self.extra)


def from_operation_failure(exc: OperationFailure) -> WriteFailure:
    """Report a query-parse failure inside a write the way mongod does (as a write error)."""
    details = exc.details or {}
    errmsg = str(details.get("errmsg", exc))
    return WriteFailure(exc.code if exc.code is not None else BAD_VALUE, errmsg)


def command_failure(code: int, errmsg: str, **extra: Any) -> OperationFailure:
    """A failed command (index, rename, query) in mongod's reply shape."""
    details: dict[str, Any] = {"ok": 0.0, "errmsg": errmsg, "code": code, "codeName": code_name(code)}
    details.update(extra)
    if code == DUPLICATE_KEY:
        return DuplicateKeyError(errmsg, code, details)
    return OperationFailure(errmsg, code, details)
