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

The names below are exported **lazily**. Importing this package used to pull in
``grpc`` eagerly, which made it impossible for the supervised worker to honour
its own contract of not importing ``grpc``: ``python -m quant_runtime worker``
imports this module first, so the dependency was unavoidable. Resolving the
imports on first attribute access keeps ``from quant_runtime import
SystemClient`` working exactly as before while letting the worker entry point
start without a transport stack it never uses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing aid only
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

#: Maps an exported name to the module that defines it. Kept as data so a
#: missing name in ``__all__`` is a test failure rather than a runtime surprise.
_EXPORTS = {
    "SystemClient": "quant_runtime.client",
    "EngineError": "quant_runtime.errors",
    "ErrorCode": "quant_runtime.errors",
    "ChannelConfig": "quant_runtime.transport",
    "EngineChannel": "quant_runtime.transport",
}


def __getattr__(name: str) -> Any:
    """Resolve an exported name on first use (PEP 562).

    ``importlib`` is used rather than a plain ``from ... import`` so the module
    is looked up once and cached in ``globals()``, making the second access a
    normal dictionary hit.
    """
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    import importlib

    module = importlib.import_module(module_name)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """Include the lazy exports so tab-completion still sees them."""
    return sorted(set(globals()) | set(__all__))
