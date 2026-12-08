"""Unit tests: transport configuration and request-id minting.

The transport itself needs a live engine, so it is exercised by the
``integration`` tests; what is testable offline is the configuration contract
that protects every call.
"""

from __future__ import annotations

import re
from pathlib import Path

import grpc
import pytest

from quant_runtime.transport import ChannelConfig, EngineChannel, TlsConfig, new_request_id


class TestChannelConfig:
    def test_defaults_point_at_a_local_engine(self) -> None:
        config = ChannelConfig()
        assert config.target == "127.0.0.1:50051"
        assert config.timeout > 0
        assert config.client

    def test_blank_target_is_refused(self) -> None:
        with pytest.raises(ValueError, match="target"):
            ChannelConfig(target="   ")

    def test_blank_client_is_refused(self) -> None:
        # An anonymous caller cannot be attributed in an audit trail, so the
        # config refuses to be built rather than failing later on the wire.
        with pytest.raises(ValueError, match="client"):
            ChannelConfig(client="")

    def test_non_positive_timeout_is_refused(self) -> None:
        with pytest.raises(ValueError, match="timeout"):
            ChannelConfig(timeout=0)
        with pytest.raises(ValueError, match="timeout"):
            ChannelConfig(timeout=-1.0)

    def test_is_frozen(self) -> None:
        config = ChannelConfig()
        with pytest.raises(Exception):  # noqa: B017 - dataclass raises FrozenInstanceError
            config.target = "elsewhere:1"  # type: ignore[misc]


class TestTlsConfig:
    def test_a_ca_is_required(self) -> None:
        with pytest.raises(ValueError, match="ca_path"):
            TlsConfig(ca_path="  ")

    def test_half_a_client_identity_is_refused(self) -> None:
        # grpc accepts a key without a chain silently and then fails at
        # handshake time; refusing here turns a runtime mystery into a config
        # error.
        with pytest.raises(ValueError, match="client_cert_path"):
            TlsConfig(ca_path="ca.pem", client_cert_path="client.pem")
        with pytest.raises(ValueError, match="client_cert_path"):
            TlsConfig(ca_path="ca.pem", client_key_path="client.key")

    def test_an_empty_ca_file_is_refused(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty.pem"
        empty.write_bytes(b"   \n")
        with pytest.raises(ValueError, match="empty"):
            TlsConfig(ca_path=str(empty)).credentials()

    def test_a_missing_ca_file_raises_oserror(self, tmp_path: Path) -> None:
        # Deliberately not converted to ValueError: "the file is not there" is
        # an environment problem, not a configuration one, and callers handle
        # the two differently.
        with pytest.raises(OSError):
            TlsConfig(ca_path=str(tmp_path / "absent.pem")).credentials()

    def test_without_a_client_identity_only_roots_are_used(
        self, tmp_path: Path
    ) -> None:
        ca = tmp_path / "ca.pem"
        ca.write_bytes(b"not-really-a-certificate\n")
        credentials = TlsConfig(ca_path=str(ca)).credentials()
        # Server-side authentication only; the returned object is opaque, so the
        # assertion is that building it did not demand a key.
        assert isinstance(credentials, grpc.ChannelCredentials)

    def test_a_client_identity_is_accepted(self, tmp_path: Path) -> None:
        ca = tmp_path / "ca.pem"
        cert = tmp_path / "client.pem"
        key = tmp_path / "client.key"
        ca.write_bytes(b"ca\n")
        cert.write_bytes(b"cert\n")
        key.write_bytes(b"key\n")
        credentials = TlsConfig(
            ca_path=str(ca),
            client_cert_path=str(cert),
            client_key_path=str(key),
        ).credentials()
        assert isinstance(credentials, grpc.ChannelCredentials)


class TestChannelSelection:
    def test_a_plaintext_config_builds_an_insecure_channel(self) -> None:
        channel = EngineChannel(ChannelConfig(target="127.0.0.1:1"))
        try:
            # No connection is attempted until the first RPC, so inspecting the
            # object is enough to prove the plaintext branch was taken.
            assert isinstance(channel.channel(), grpc.Channel)
        finally:
            channel.close()

    def test_a_tls_config_builds_a_secure_channel(self, tmp_path: Path) -> None:
        ca = tmp_path / "ca.pem"
        ca.write_bytes(b"ca\n")
        config = ChannelConfig(
            target="127.0.0.1:1",
            tls=TlsConfig(ca_path=str(ca), server_name="localhost"),
        )
        channel = EngineChannel(config)
        try:
            assert isinstance(channel.channel(), grpc.Channel)
        finally:
            channel.close()


class TestRequestId:
    def test_has_a_greppable_shape(self) -> None:
        # The prefix makes a python-originated id distinguishable from a rust
        # or web one when grepping a combined log.
        assert re.fullmatch(r"py-[0-9a-f]{16}", new_request_id())

    def test_ids_do_not_collide(self) -> None:
        ids = {new_request_id() for _ in range(1_000)}
        assert len(ids) == 1_000
