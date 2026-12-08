"""Unit tests: how the client presents a credential.

The engine side of authentication is tested in Rust (``crates/engine-server/
tests/auth.rs``), where the policy actually lives. What is testable here is the
client half, and one thing in particular that no single-language suite can
check: that both sides spell the header the same way.

A client that sends the right token under the wrong header name fails with
"unauthenticated" and looks like a bad credential, which is a slow bug to find.
The contract test below fails at the spelling instead.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from quant_runtime.transport import AUTH_HEADER, ChannelConfig, EngineChannel

#: Root of the monorepo, or absent when this package is used from a wheel
#: outside the checkout (then the cross-language test has nothing to read).
REPO_ROOT = Path(__file__).resolve().parents[3]
RUST_AUTH_SOURCE = REPO_ROOT / "crates" / "engine-api" / "src" / "auth.rs"


class TestHeaderContract:
    def test_python_and_rust_agree_on_the_header_name(self) -> None:
        if not RUST_AUTH_SOURCE.is_file():
            pytest.skip(f"not in a monorepo checkout: {RUST_AUTH_SOURCE}")

        source = RUST_AUTH_SOURCE.read_text(encoding="utf-8")
        assert f'AUTH_HEADER: &str = "{AUTH_HEADER}"' in source, (
            "the header name drifted between python/quant_runtime/transport.py "
            f"and {RUST_AUTH_SOURCE}: python sends {AUTH_HEADER!r}"
        )

    def test_the_header_is_an_http_token(self) -> None:
        # Header names are case-insensitive tokens; a space or underscore here
        # would be dropped by some proxies rather than rejected outright.
        assert AUTH_HEADER == AUTH_HEADER.strip()
        assert " " not in AUTH_HEADER and "_" not in AUTH_HEADER


class TestResolvedToken:
    def test_an_explicit_token_is_used(self) -> None:
        config = ChannelConfig(token="s3cret")
        assert config.resolved_token() == "s3cret"

    def test_the_environment_is_the_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("QUANT_AUTH_TOKEN", "from-env")
        assert ChannelConfig().resolved_token() == "from-env"

    def test_an_explicit_token_outranks_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A supervisor that already holds the secret must not depend on how the
        # process was launched; inheriting a stale variable would be worse.
        monkeypatch.setenv("QUANT_AUTH_TOKEN", "from-env")
        assert ChannelConfig(token="explicit").resolved_token() == "explicit"

    def test_the_variable_name_is_configurable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OTHER_TOKEN", "other")
        config = ChannelConfig(token_env="OTHER_TOKEN")
        assert config.resolved_token() == "other"

    def test_an_absent_token_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("QUANT_AUTH_TOKEN", raising=False)
        assert ChannelConfig().resolved_token() is None

    @pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
    def test_a_blank_token_counts_as_absent(
        self, blank: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # An empty secret is not a secret: sending it would present a credential
        # that looks real to the engine and to anyone reading a packet capture.
        monkeypatch.setenv("QUANT_AUTH_TOKEN", blank)
        assert ChannelConfig().resolved_token() is None

    def test_a_blank_explicit_token_forces_an_anonymous_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A caller passing "" (typically from an unset config field, or a test
        # that means to exercise the unauthenticated path) is saying "I have
        # none" — not "inherit whatever this shell exported".
        monkeypatch.setenv("QUANT_AUTH_TOKEN", "from-env")
        assert ChannelConfig(token="  ").resolved_token() is None


class TestMetadata:
    def test_identity_and_correlation_are_always_present(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("QUANT_AUTH_TOKEN", raising=False)
        channel = EngineChannel(
            ChannelConfig(target="127.0.0.1:1", client="unit-test/1")
        )
        keys = dict(channel.metadata())
        assert keys["x-client-version"] == "unit-test/1"
        assert keys["x-request-id"] == channel.request_id
        assert AUTH_HEADER not in keys

    def test_a_token_is_attached_when_configured(self) -> None:
        channel = EngineChannel(ChannelConfig(target="127.0.0.1:1", token="s3cret"))
        keys = dict(channel.metadata())
        assert keys[AUTH_HEADER] == "s3cret"

    def test_metadata_is_a_tuple_so_it_cannot_be_mutated_in_place(self) -> None:
        # gRPC accepts a tuple of pairs; returning a list would invite a caller
        # to append to what it got and quietly change another call's headers.
        channel = EngineChannel(ChannelConfig(target="127.0.0.1:1", token="s3cret"))
        assert isinstance(channel.metadata(), tuple)

    def test_the_request_id_is_stable_across_calls(self) -> None:
        # One channel reports one correlation id unless the caller sets one, so
        # a log line can be matched to the connection that produced it.
        channel = EngineChannel(ChannelConfig(target="127.0.0.1:1"))
        first = dict(channel.metadata())["x-request-id"]
        second = dict(channel.metadata())["x-request-id"]
        assert first == second == channel.request_id
