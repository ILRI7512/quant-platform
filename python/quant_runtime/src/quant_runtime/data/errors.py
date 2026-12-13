"""Stable error taxonomy for the M4-A read-only market-data path.

The CLI has no trading surface, so these codes describe data and process
failures only. They are part of the A1 contract: a caller must be able to tell
"the market was closed and returned no bars" from "the terminal could not be
reached" and from "the child process timed out".
"""

from __future__ import annotations

from enum import Enum


class DataErrorCode(str, Enum):
    """Machine-readable classification of a market-data failure."""

    INVALID_ARGUMENT = "invalid_argument"
    MT5_UNAVAILABLE = "mt5_unavailable"
    TERMINAL_UNAVAILABLE = "terminal_unavailable"
    SYMBOL_NOT_FOUND = "symbol_not_found"
    SYMBOL_NOT_SELECTABLE = "symbol_not_selectable"
    API_ERROR = "api_error"
    API_RETURNED_NONE = "api_returned_none"
    EMPTY_RESULT = "empty_result"
    HISTORY_EXHAUSTED = "history_exhausted"
    PAGINATION_NO_PROGRESS = "pagination_no_progress"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    CHILD_EXIT = "child_exit"
    INVALID_BAR = "invalid_bar"
    SCHEMA_MISMATCH = "schema_mismatch"
    STAGING_INCOMPLETE = "staging_incomplete"
    STAGING_UNSAFE_ROOT = "staging_unsafe_root"
    STORE_LOCKED = "store_locked"
    MANIFEST_INVALID = "manifest_invalid"
    FILE_INTEGRITY = "file_integrity"
    REVISION_CONFLICT_IN_BATCH = "revision_conflict_in_batch"
    DATA_EXTRA_MISSING = "data_extra_missing"
    STORE_IO = "store_io"
    CLEANUP_UNSAFE = "cleanup_unsafe"
    RECOVERY_UNSAFE = "recovery_unsafe"
    LOCK_RECOVERY_UNSAFE = "lock_recovery_unsafe"
    CALENDAR_INVALID = "calendar_invalid"
    QUALITY_REPORT_INVALID = "quality_report_invalid"
    QUALITY_REPORT_CONFLICT = "quality_report_conflict"
    QUALITY_REPORT_NOT_FOUND = "quality_report_not_found"


_EXIT_CODES: dict[DataErrorCode, int] = {
    DataErrorCode.INVALID_ARGUMENT: 2,
    DataErrorCode.MT5_UNAVAILABLE: 3,
    DataErrorCode.TERMINAL_UNAVAILABLE: 3,
    DataErrorCode.SYMBOL_NOT_FOUND: 3,
    DataErrorCode.SYMBOL_NOT_SELECTABLE: 3,
    DataErrorCode.API_ERROR: 3,
    DataErrorCode.API_RETURNED_NONE: 3,
    DataErrorCode.EMPTY_RESULT: 4,
    DataErrorCode.HISTORY_EXHAUSTED: 4,
    DataErrorCode.PAGINATION_NO_PROGRESS: 4,
    DataErrorCode.TIMEOUT: 5,
    DataErrorCode.CANCELLED: 5,
    DataErrorCode.CHILD_EXIT: 6,
    DataErrorCode.INVALID_BAR: 4,
    DataErrorCode.SCHEMA_MISMATCH: 4,
    DataErrorCode.STAGING_INCOMPLETE: 6,
    DataErrorCode.STAGING_UNSAFE_ROOT: 2,
    DataErrorCode.STORE_LOCKED: 7,
    DataErrorCode.MANIFEST_INVALID: 6,
    DataErrorCode.FILE_INTEGRITY: 6,
    DataErrorCode.REVISION_CONFLICT_IN_BATCH: 4,
    DataErrorCode.DATA_EXTRA_MISSING: 2,
    DataErrorCode.STORE_IO: 6,
    DataErrorCode.CLEANUP_UNSAFE: 2,
    DataErrorCode.RECOVERY_UNSAFE: 7,
    DataErrorCode.LOCK_RECOVERY_UNSAFE: 7,
    DataErrorCode.CALENDAR_INVALID: 2,
    DataErrorCode.QUALITY_REPORT_INVALID: 6,
    DataErrorCode.QUALITY_REPORT_CONFLICT: 6,
    DataErrorCode.QUALITY_REPORT_NOT_FOUND: 4,
}


class DataError(Exception):
    """A classified data-path failure.

    The details mapping must stay safe to print: no terminal path, login,
    account number or credential is allowed here.
    """

    def __init__(
        self,
        code: DataErrorCode,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}

    @property
    def exit_code(self) -> int:
        return _EXIT_CODES.get(self.code, 1)

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code.value,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }

    def __str__(self) -> str:
        return f"[{self.code.value}] {self.message}"
