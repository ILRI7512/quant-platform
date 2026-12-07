"""Quant Platform Python runtime.

The runtime is a **client** of the Rust core engine, never a peer that owns
platform state: every piece of authoritative state (protocol revision, health,
risk decisions, order lifecycle) lives in the engine and is observed here
through gRPC or the WebSocket push channel.

Layering, deliberately mirroring the Rust side:

``quant_runtime.transport``
    Connection plumbing only: channels, interceptors, retry, deadlines.
``quant_runtime.client``
    One thin wrapper per engine service, mapping protobuf onto plain Python.
``quant_runtime.models``
    Dataclasses that carry no protobuf or gRPC types outside this package.

Nothing above ``transport`` imports ``grpc`` directly, so the transport can be
swapped (a future in-process binding, for instance) without touching the rest.
"""

from __future__ import annotations

from quant_runtime.client import SystemClient
from quant_runtime.errors import EngineError, ErrorCode
from quant_runtime.transport import ChannelConfig, EngineChannel

__all__ = [
    "ChannelConfig",
    "EngineChannel",
    "EngineError",
    "ErrorCode",
    "SystemClient",
]

__version__ = "0.1.0"
