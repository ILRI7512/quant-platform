"""Plain-value models.

Nothing here imports protobuf or gRPC. Strategy code and future connectors are
written against these types, which is what lets the transport change without a
rename cascade through the runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class HealthStatus(IntEnum):
    """Mirror of ``quant.v1.common.HealthStatus``."""

    UNSPECIFIED = 0
    SERVING = 1
    DEGRADED = 2
    DOWN = 3

    @property
    def is_usable(self) -> bool:
        """True when the component can accept work at all.

        ``DEGRADED`` counts as usable: it means a reduced capability (for
        example an optional feed is offline), not a stopped service.
        """
        return self in (HealthStatus.SERVING, HealthStatus.DEGRADED)

    @classmethod
    def from_wire(cls, value: int) -> "HealthStatus":
        """Maps an unknown status onto ``UNSPECIFIED`` rather than raising."""
        try:
            return cls(value)
        except ValueError:
            return cls.UNSPECIFIED


@dataclass(frozen=True)
class Version:
    """A semantic version of one component."""

    major: int
    minor: int
    patch: int
    pre: str = ""
    git_sha: str = ""

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{self.pre}" if self.pre else base


@dataclass(frozen=True)
class ProtocolVersion:
    """A wire-protocol revision.

    Compatibility rule from ``common.proto``: same ``major`` and
    ``client.minor <= server.minor``. A newer client minor is refused so it can
    never be handed a field its own code does not understand.
    """

    major: int = 1
    minor: int = 1

    def __str__(self) -> str:
        return f"v{self.major}.{self.minor}"

    def is_compatible_with(self, server: "ProtocolVersion") -> bool:
        """True when a client speaking this revision can talk to ``server``."""
        return self.major == server.major and self.minor <= server.minor


@dataclass(frozen=True)
class ServerInfo:
    """Static identity of a running engine."""

    version: Version
    protocol: ProtocolVersion
    platform: str
    edition: str
    started_at: str = ""

    def describe(self) -> str:
        """One log-safe line: no hostnames, users or paths."""
        return (
            f"engine {self.version} (protocol {self.protocol}, "
            f"{self.platform}/{self.edition})"
        )


@dataclass(frozen=True)
class ComponentHealth:
    """Health of one named subsystem."""

    component: str
    status: HealthStatus
    detail: str = ""

    def __str__(self) -> str:
        suffix = f": {self.detail}" if self.detail else ""
        return f"{self.component}={self.status.name}{suffix}"


@dataclass(frozen=True)
class HealthReport:
    """Result of one health check."""

    status: HealthStatus
    components: tuple[ComponentHealth, ...] = ()

    @property
    def is_usable(self) -> bool:
        """True when the engine is serving, possibly with degradations."""
        return self.status.is_usable

    def unhealthy_components(self) -> tuple[ComponentHealth, ...]:
        """Components that are not serving."""
        return tuple(c for c in self.components if not c.status.is_usable)


@dataclass(frozen=True)
class Handshake:
    """Outcome of a protocol negotiation.

    ``compatible`` is false when the engine cannot speak the client's revision;
    ``error`` then explains which side must move.
    """

    compatible: bool
    protocol: ProtocolVersion
    error: str = ""

    def require_compatible(self) -> None:
        """Raises ``EngineError`` when the handshake failed."""
        if self.compatible:
            return
        # Imported lazily so models stay free of transport imports.
        from quant_runtime.errors import EngineError, ErrorCode  # noqa: PLC0415

        raise EngineError(
            ErrorCode.PROTOCOL_MISMATCH,
            self.error
            or f"engine speaks protocol {self.protocol}, which this client cannot use",
        )


@dataclass(frozen=True)
class Echo:
    """Result of a round-trip probe."""

    payload: str
    request_id: str
    processing_micros: int
    server_version: str


@dataclass(frozen=True)
class HealthEvent:
    """One frame of a health stream."""

    status: HealthStatus
    sequence: int
    components: tuple[ComponentHealth, ...] = ()
