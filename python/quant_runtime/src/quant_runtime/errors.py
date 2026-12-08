"""Error taxonomy shared by every transport.

The numeric codes are the ones in ``quant.v1.common.ErrorCode``; keeping a
Python enum with the same values means a failure is identified identically in a
Rust test, a Python log line and a browser console message.
"""

from __future__ import annotations

from enum import IntEnum


class ErrorCode(IntEnum):
    """Mirror of ``quant.v1.common.ErrorCode``."""

    UNSPECIFIED = 0
    INVALID_ARGUMENT = 1
    NOT_FOUND = 2
    PROTOCOL_MISMATCH = 3
    FORBIDDEN = 4
    UNAVAILABLE = 5
    RISK_REJECTED = 6
    INTERNAL = 7
    DEADLINE_EXCEEDED = 8
    # No credential, or one the engine does not accept. Distinct from
    # FORBIDDEN: retrying with the same credential cannot succeed, so a caller
    # must re-authenticate rather than treat it as a permission problem.
    UNAUTHENTICATED = 9

    @classmethod
    def from_wire(cls, value: int) -> "ErrorCode":
        """Maps an unknown numeric code onto ``UNSPECIFIED``.

        An engine from a newer minor version may legitimately introduce a code
        this client has never seen; refusing to decode it would turn a
        recoverable situation into a crash.
        """
        try:
            return cls(value)
        except ValueError:
            return cls.UNSPECIFIED


class EngineError(Exception):
    """A failure reported by, or while reaching, the core engine.

    Attributes:
        code: machine-readable classification.
        message: human readable text, safe to display and to log.
        request_id: correlation id of the call, when the engine reported one.
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        request_id: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.request_id = request_id

    def __str__(self) -> str:
        if self.request_id:
            return f"[{self.code.name}] {self.message} (request_id={self.request_id})"
        return f"[{self.code.name}] {self.message}"

    @classmethod
    def from_status(cls, status: object) -> "EngineError":
        """Builds an error from a ``grpc.RpcError``.

        The engine attaches a structured ``quant.v1.common.ErrorDetail`` to
        every failing status; when it is absent (a transport-level failure such
        as an unreachable port) the gRPC status code is mapped instead so the
        caller still gets a meaningful classification.
        """
        # Imported here so that this module stays importable without grpc
        # installed, which keeps the models usable in a pure unit test.
        import grpc  # noqa: PLC0415

        detail = _extract_detail(status)
        if detail is not None:
            return cls(
                ErrorCode.from_wire(detail.code),
                detail.message,
                request_id=detail.request_id,
            )

        code = status.code() if hasattr(status, "code") else None  # type: ignore[attr-defined]
        message = status.details() if hasattr(status, "details") else str(status)  # type: ignore[attr-defined]
        return cls(_from_grpc_status(code, grpc), message or "engine call failed")


def _from_grpc_status(code: object, grpc: object) -> ErrorCode:
    """Maps a gRPC status code onto the platform taxonomy."""
    mapping = {
        grpc.StatusCode.INVALID_ARGUMENT: ErrorCode.INVALID_ARGUMENT,
        grpc.StatusCode.NOT_FOUND: ErrorCode.NOT_FOUND,
        grpc.StatusCode.PERMISSION_DENIED: ErrorCode.FORBIDDEN,
        # A transport-level 401 has no structured detail to read, so the
        # status itself is the only evidence. Folding it into FORBIDDEN would
        # tell a caller "not allowed" when the truth is "not identified".
        grpc.StatusCode.UNAUTHENTICATED: ErrorCode.UNAUTHENTICATED,
        grpc.StatusCode.UNAVAILABLE: ErrorCode.UNAVAILABLE,
        grpc.StatusCode.DEADLINE_EXCEEDED: ErrorCode.DEADLINE_EXCEEDED,
        grpc.StatusCode.INTERNAL: ErrorCode.INTERNAL,
    }
    return mapping.get(code, ErrorCode.INTERNAL)


def _extract_detail(status: object) -> object | None:
    """Pulls ``ErrorDetail`` out of a failing status, if present."""
    from quant_runtime._generated.quant.v1 import common_pb2  # noqa: PLC0415

    try:
        details = status.trailing_metadata() or ()  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - defensive: metadata can be absent
        return None

    for item in details:
        key = getattr(item, "key", None)
        if key not in ("grpc-status-details-bin", "quant-error-bin"):
            continue
        value = getattr(item, "value", None)
        if not isinstance(value, (bytes, bytearray)):
            continue
        try:
            from google.protobuf import any_pb2  # noqa: PLC0415

            envelope = any_pb2.Any()
            envelope.ParseFromString(bytes(value))
            detail = common_pb2.ErrorDetail()
            if envelope.Unpack(detail):
                return detail
        except Exception:  # pragma: no cover - malformed metadata
            continue
    return None
