"""Typed wrappers over the engine's gRPC services.

Each client is a thin translation layer: accept plain values, build the
protobuf request, attach the request context, run the call, convert failures and
convert the response back to plain values. No business logic lives here — that
belongs to the runtime, which is why these stay easy to test against a fake
engine.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import TYPE_CHECKING

import grpc
from google.protobuf import empty_pb2

from quant_runtime._generated.quant.v1 import common_pb2, system_pb2
from quant_runtime.errors import EngineError
from quant_runtime.models import (
    ComponentHealth,
    Echo,
    Handshake,
    HealthEvent,
    HealthReport,
    HealthStatus,
    ProtocolVersion,
    ServerInfo,
    Version,
)
from quant_runtime.transport import EngineChannel, new_request_id, wrap_rpc_error

if TYPE_CHECKING:  # pragma: no cover - typing only
    from google.protobuf.timestamp_pb2 import Timestamp

#: Protocol revision this client speaks. Keep in step with
#: ``crates/proto-gen/src/lib.rs`` (``PROTOCOL_MAJOR``/``PROTOCOL_MINOR``).
PROTOCOL_VERSION = ProtocolVersion(major=1, minor=0)

#: Identity sent when the caller does not override it.
DEFAULT_CLIENT = "python-runtime/0.1.0"


def _context(request_id: str, client: str) -> common_pb2.RequestContext:
    """Builds the request envelope every call carries."""
    return common_pb2.RequestContext(request_id=request_id, client=client)


def _timestamp_json(stamp: "Timestamp | None") -> str:
    """Renders a timestamp as RFC 3339, or empty when unset."""
    if stamp is None or not stamp.seconds:
        return ""
    return stamp.ToJsonString()


def _components(items: object) -> tuple[ComponentHealth, ...]:
    """Converts repeated ``ComponentHealth`` protos into models."""
    return tuple(
        ComponentHealth(
            component=item.component,
            status=HealthStatus.from_wire(item.status),
            detail=item.detail,
        )
        for item in items  # type: ignore[union-attr]
    )


class SystemClient:
    """Calls against ``quant.v1.system.SystemService``.

    Every method takes an optional ``request_id`` so a caller can correlate the
    call with a UI action or a log line; where the engine reports the id back it
    is included in the result (``Echo.request_id``), and on failure it is
    included in the raised error.
    """

    def __init__(self, channel: EngineChannel) -> None:
        self._channel = channel
        self._stub = channel.stub()
        self._client = DEFAULT_CLIENT

    def with_client_name(self, client: str) -> "SystemClient":
        """Returns the same client, introducing itself as ``client``.

        Chainable so a worker can label its calls without a second constructor
        argument on every entry point.
        """
        if not client.strip():
            raise ValueError("client name must not be blank")
        clone = SystemClient.__new__(SystemClient)
        clone._channel = self._channel  # noqa: SLF001 - same class
        clone._stub = self._stub  # noqa: SLF001
        clone._client = client  # noqa: SLF001
        return clone

    # -- identity ---------------------------------------------------------

    def get_version(self, *, timeout: float | None = None) -> ServerInfo:
        """Fetches the engine's identity."""
        try:
            response = self._stub.GetVersion(
                system_pb2.GetVersionRequest(),
                timeout=self._channel.call_timeout(timeout),
                metadata=self._channel.metadata(),
            )
        except grpc.RpcError as error:
            raise wrap_rpc_error(error) from error
        return _server_info(response.server)

    # -- handshake --------------------------------------------------------

    def negotiate(
        self,
        *,
        protocol: ProtocolVersion | None = None,
        client: str | None = None,
        request_id: str | None = None,
        timeout: float | None = None,
    ) -> Handshake:
        """Negotiates the protocol revision.

        Returns a ``Handshake`` whose ``compatible`` flag is false on a mismatch;
        call ``require_compatible()`` to turn that into an exception. The call
        itself succeeds in that case, matching the proto contract, so a UI can
        explain the mismatch instead of showing a banner-less failure.
        """
        wanted = protocol or PROTOCOL_VERSION
        identity = client or self._client
        request = system_pb2.NegotiateRequest(
            protocol=common_pb2.ProtocolVersion(
                major=wanted.major, minor=wanted.minor
            ),
            client=identity,
            context=_context(request_id or new_request_id(), identity),
        )
        try:
            response = self._stub.Negotiate(
                request,
                timeout=self._channel.call_timeout(timeout),
                metadata=self._channel.metadata(),
            )
        except grpc.RpcError as error:
            raise wrap_rpc_error(error) from error

        detail = response.error
        return Handshake(
            compatible=response.compatible,
            protocol=ProtocolVersion(
                major=response.protocol.major, minor=response.protocol.minor
            ),
            error=f"[{detail.code}] {detail.message}" if detail.message else "",
        )

    # -- health -----------------------------------------------------------

    def get_health(
        self,
        *,
        request_id: str | None = None,
        timeout: float | None = None,
    ) -> HealthReport:
        """Fetches current health."""
        # ``GetHealthRequest`` carries no context field: the engine stamps its
        # own request id, and inventing one here would be untraceable server
        # side. The deadline still travels in the gRPC metadata.
        try:
            response = self._stub.GetHealth(
                system_pb2.GetHealthRequest(),
                timeout=self._channel.call_timeout(timeout),
                metadata=self._channel.metadata(),
            )
        except grpc.RpcError as error:
            raise wrap_rpc_error(error) from error
        return HealthReport(
            status=HealthStatus.from_wire(response.status),
            components=_components(response.components),
        )

    # -- probes -----------------------------------------------------------

    def ping(self, *, timeout: float | None = None) -> float:
        """Round-trips an empty message; returns the elapsed milliseconds.

        Measured client-side on purpose: the interesting number is the latency
        the caller experiences, not the server's own processing time.
        """
        started = time.perf_counter()
        try:
            self._stub.Ping(
                empty_pb2.Empty(),
                timeout=self._channel.call_timeout(timeout),
                metadata=self._channel.metadata(),
            )
        except grpc.RpcError as error:
            raise wrap_rpc_error(error) from error
        return (time.perf_counter() - started) * 1_000.0

    def echo(
        self,
        payload: str,
        *,
        request_id: str | None = None,
        timeout: float | None = None,
    ) -> Echo:
        """Sends ``payload`` and returns the engine's echo."""
        correlation = request_id or new_request_id()
        request = system_pb2.EchoRequest(
            context=_context(correlation, self._client),
            payload=payload,
        )
        try:
            response = self._stub.Echo(
                request,
                timeout=self._channel.call_timeout(timeout),
                metadata=self._channel.metadata(),
            )
        except grpc.RpcError as error:
            raise wrap_rpc_error(error) from error
        return Echo(
            payload=response.payload,
            request_id=response.request_id,
            processing_micros=response.processing_micros,
            server_version=response.server_version,
        )

    # -- streaming --------------------------------------------------------

    def stream_health(
        self,
        *,
        max_events: int = 0,
        interval_ms: int = 0,
        request_id: str | None = None,
        timeout: float | None = None,
    ) -> Iterator[HealthEvent]:
        """Yields health frames as the engine produces them.

        Errors surface lazily while iterating: a stream that fails after the
        first frame must not be mistaken for a short one.
        """
        request = system_pb2.StreamHealthRequest(
            context=_context(request_id or new_request_id(), self._client),
            max_events=max_events,
            interval_ms=interval_ms,
        )
        call = self._stub.StreamHealth(
            request,
            timeout=self._channel.call_timeout(timeout),
            metadata=self._channel.metadata(),
        )
        try:
            for frame in call:
                yield HealthEvent(
                    status=HealthStatus.from_wire(frame.status),
                    sequence=frame.sequence,
                    components=_components(frame.components),
                )
        except grpc.RpcError as error:
            raise wrap_rpc_error(error) from error
        finally:
            call.cancel()


def _server_info(info: system_pb2.ServerInfo) -> ServerInfo:
    """Converts a ``ServerInfo`` proto into a model."""
    return ServerInfo(
        version=Version(
            major=info.version.major,
            minor=info.version.minor,
            patch=info.version.patch,
            pre=info.version.pre,
            git_sha=info.version.git_sha,
        ),
        protocol=ProtocolVersion(
            major=info.protocol.major, minor=info.protocol.minor
        ),
        platform=info.platform,
        edition=info.edition,
        started_at=_timestamp_json(info.started_at),
    )


__all__ = ["DEFAULT_CLIENT", "PROTOCOL_VERSION", "EngineError", "SystemClient"]
