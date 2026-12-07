"""Unit tests: transport configuration and request-id minting.

The transport itself needs a live engine, so it is exercised by the
``integration`` tests; what is testable offline is the configuration contract
that protects every call.
"""

from __future__ import annotations

import re

import pytest

from quant_runtime.transport import ChannelConfig, new_request_id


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


class TestRequestId:
    def test_has_a_greppable_shape(self) -> None:
        # The prefix makes a python-originated id distinguishable from a rust
        # or web one when grepping a combined log.
        assert re.fullmatch(r"py-[0-9a-f]{16}", new_request_id())

    def test_ids_do_not_collide(self) -> None:
        ids = {new_request_id() for _ in range(1_000)}
        assert len(ids) == 1_000
