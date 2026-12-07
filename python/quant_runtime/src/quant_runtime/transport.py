"""Connection plumbing: the only module that owns a ``grpc.Channel``.

Everything above this layer deals in plain values, so a transport swap (an
in-process binding for tests, a TLS-terminating proxy in deployment) is
confined to this file.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

import grpc

from quant_runtime._generated.quant.v1 import system_pb2, system_pb2_grpc
from quant_runtime.errors import EngineError


@dataclass(frozen=True)
class ChannelConfig:
    """How to reach one engine process.

    Attributes:
        target: ``host:port`` of the gRPC listener.
        timeout: default per-call deadline in seconds. A call that exceeds it
            fails with ``DEADLINE_EXCEEDED`` instead of hanging forever, which
            is what makes a wedged engine diagnosable.
        client: identity sent with every call, e.g. ``python-runtime/0.1.0``.
            The engine rejects a blank identity on mutating calls, so it is
            never empty here either.
        max_receive_bytes: upper bound on a single inbound message.
    """

    target: str = "127.0.0.1:50051"
    timeout: float = 5.0
    client: str = "python-runtime/0.1.0"
    max_receive_bytes: int = 16 * 1024 * 1024

    def __post_init__(self) -> None:
        if not self.target.strip():
            raise ValueError("target must not be blank")
        if not self.client.strip():
            raise ValueError("client must not be blank: calls would be anonymous")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")


def new_request_id() -> str:
    """Mints a correlation id for one logical request.

    Short, log-safe and unique enough to be grepped across three languages'
    logs without a shared counter.
    """
    return f"py-{uuid.uuid4().hex[:16]}"


@dataclass
class EngineChannel:
    """A live connection to one engine.

    Used as a context manager so the underlying socket is always closed::

        with EngineChannel(ChannelConfig()) as channel:
            client = SystemClient(channel)
            client.get_health()

    Attributes:
        config: how the channel was configured.
        request_id: id attached to calls made without an explicit one.
    """

    config: ChannelConfig = field(default_factory=ChannelConfig)
    request_id: str = field(default_factory=new_request_id)
    _channel: grpc.Channel | None = field(default=None, init=False, repr=False)

    def channel(self) -> grpc.Channel:
        """Returns the underlying gRPC channel, creating it on first use."""
        if self._channel is None:
            options = [
                ("grpc.max_receive_message_length", self.config.max_receive_bytes),
                # Keep the connection alive across an idle stretch so the first
                # call after a pause does not pay a reconnect.
                ("grpc.keepalive_time_ms", 30_000),
                ("grpc.keepalive_timeout_ms", 10_000),
            ]
            self._channel = grpc.insecure_channel(self.config.target, options=options)
        return self._channel

    def stub(self) -> system_pb2_grpc.SystemServiceStub:
        """Builds a ``SystemService`` stub over this channel."""
        return system_pb2_grpc.SystemServiceStub(self.channel())

    def call_timeout(self, timeout: float | None = None) -> float:
        """Resolves the deadline for one call."""
        return self.config.timeout if timeout is None else timeout

    def close(self) -> None:
        """Closes the channel; safe to call more than once."""
        if self._channel is not None:
            self._channel.close()
            self._channel = None

    def __enter__(self) -> "EngineChannel":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def wrap_rpc_error(error: grpc.RpcError) -> EngineError:
    """Converts a gRPC failure into the platform's error type."""
    return EngineError.from_status(error)


__all__ = [
    "ChannelConfig",
    "EngineChannel",
    "new_request_id",
    "wrap_rpc_error",
    "system_pb2",
]
