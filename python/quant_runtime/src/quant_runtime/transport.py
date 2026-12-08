"""Connection plumbing: the only module that owns a ``grpc.Channel``.

Everything above this layer deals in plain values, so a transport swap (an
in-process binding for tests, a TLS-terminating proxy in deployment) is
confined to this file.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field

import grpc

from quant_runtime._generated.quant.v1 import system_pb2, system_pb2_grpc
from quant_runtime.errors import EngineError

#: Header carrying the shared token. Spelled here rather than imported from a
#: generated module because it is a contract with `engine-api/src/auth.rs`, not
#: a protobuf field — a rename there must fail a test, and
#: `tests/test_auth.py` asserts the two agree.
AUTH_HEADER = "x-quant-token"


@dataclass(frozen=True)
class TlsConfig:
    """Transport-security settings for one engine connection.

    Present means "speak TLS"; absent (``None`` on :class:`ChannelConfig`)
    means the local-first default of a plaintext loopback connection. There is
    no ``enabled`` flag on purpose: a boolean that can disagree with the rest of
    the block is how a deployment ends up believing it configured TLS when it
    did not.

    Attributes:
        ca_path: PEM bundle the server's certificate is verified against.
            Required: the engine's own certificates are self-signed or issued by
            a local CA, so the system trust store will not know them, and a
            client that fell back to it would silently trust the wrong thing.
        client_cert_path: PEM client certificate, for a deployment that enabled
            mutual TLS (``tls.client_ca_path`` on the engine side).
        client_key_path: PEM key matching ``client_cert_path``.
        server_name: name checked against the server certificate. Needed when
            the connection target is a bare IP, because certificate
            verification is by name and an IP literal fails that check even
            when the certificate is correct.
    """

    ca_path: str
    client_cert_path: str | None = None
    client_key_path: str | None = None
    server_name: str | None = None

    def __post_init__(self) -> None:
        if not self.ca_path.strip():
            raise ValueError("tls.ca_path must not be blank")
        has_cert = self.client_cert_path is not None
        has_key = self.client_key_path is not None
        if has_cert != has_key:
            raise ValueError(
                "tls client credentials must supply both client_cert_path and "
                "client_key_path, or neither"
            )

    def credentials(self) -> grpc.ChannelCredentials:
        """Builds the channel credentials described by this block."""
        with open(self.ca_path, "rb") as handle:
            root_certificates = handle.read()
        if not root_certificates.strip():
            raise ValueError(f"tls.ca_path {self.ca_path!r} is empty")

        private_key = None
        certificate_chain = None
        if self.client_cert_path is not None and self.client_key_path is not None:
            with open(self.client_key_path, "rb") as handle:
                private_key = handle.read()
            with open(self.client_cert_path, "rb") as handle:
                certificate_chain = handle.read()

        return grpc.ssl_channel_credentials(
            root_certificates=root_certificates,
            private_key=private_key,
            certificate_chain=certificate_chain,
        )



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
        token: shared credential for a deployment that enabled authentication.
            ``None`` keeps the local-first default: a loopback engine with
            ``[auth]`` absent admits every call.
        token_env: variable to read ``token`` from when it is not given
            directly. Kept as a name so a caller can pass configuration around
            without passing the secret through it.
        tls: transport security, or ``None`` for a plaintext connection. A
            deployment that binds the engine to anything other than loopback
            must set this — the engine refuses to start otherwise, so a client
            that omits it simply cannot connect.
    """

    target: str = "127.0.0.1:50051"
    timeout: float = 5.0
    client: str = "python-runtime/0.1.0"
    max_receive_bytes: int = 16 * 1024 * 1024
    token: str | None = None
    token_env: str = "QUANT_AUTH_TOKEN"
    tls: TlsConfig | None = None

    def __post_init__(self) -> None:
        if not self.target.strip():
            raise ValueError("target must not be blank")
        if not self.client.strip():
            raise ValueError("client must not be blank: calls would be anonymous")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")

    def resolved_token(self) -> str | None:
        """Returns the credential to send, or ``None`` for an anonymous call.

        An explicitly supplied token always wins over the environment: a
        supervisor that already holds the secret must not depend on how the
        process was launched. That holds even when the explicit value is blank,
        which is how a caller forces an anonymous call on a host where
        ``QUANT_AUTH_TOKEN`` happens to be exported — a test that means to
        exercise the unauthenticated path must not silently authenticate.

        Only a blank value *read from the environment* counts as absent: an
        empty secret is not a secret, and exporting one by accident should not
        make every call look credentialed in a packet capture.
        """
        if self.token is not None:
            trimmed = self.token.strip()
            return trimmed or None
        from_env = os.environ.get(self.token_env)
        if from_env is None:
            return None
        trimmed = from_env.strip()
        return trimmed or None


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
            tls = self.config.tls
            if tls is None:
                self._channel = grpc.insecure_channel(self.config.target, options=options)
            else:
                # The server name is an *option*, not a keyword argument: the
                # verification name can differ from the host in `target` (a
                # loopback IP reaching a certificate issued for `localhost`).
                if tls.server_name:
                    options.append(("grpc.ssl_target_name_override", tls.server_name))
                self._channel = grpc.secure_channel(
                    self.config.target,
                    tls.credentials(),
                    options=options,
                )
        return self._channel

    def metadata(self) -> tuple[tuple[str, str], ...]:
        """Headers attached to every call: identity, correlation, credential.

        Returned as one tuple so a caller cannot attach the identity without
        the credential by building metadata by hand — the whole point of
        keeping the channel in one module.
        """
        entries: list[tuple[str, str]] = [
            ("x-client-version", self.config.client),
            ("x-request-id", self.request_id),
        ]
        token = self.config.resolved_token()
        if token is not None:
            entries.append((AUTH_HEADER, token))
        return tuple(entries)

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
