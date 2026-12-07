"""End-to-end tests against a running engine.

These are marked ``integration`` and skipped unless ``QUANT_GRPC_ENDPOINT`` is
set, because they need a real engine process: the whole point is to prove the
Rust server, the generated stubs and this client agree on the wire, which a
mock cannot show.

The one-click test runner sets the variable:

    ./scripts/integration.sh          # or scripts\\integration.ps1 on Windows
"""

from __future__ import annotations

import os

import pytest

from quant_runtime.client import PROTOCOL_VERSION, SystemClient
from quant_runtime.errors import EngineError, ErrorCode
from quant_runtime.transport import ChannelConfig, EngineChannel

ENDPOINT = os.environ.get("QUANT_GRPC_ENDPOINT", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not ENDPOINT, reason="set QUANT_GRPC_ENDPOINT to run integration tests"
    ),
]


@pytest.fixture()
def channel() -> EngineChannel:
    """A channel pointed at the engine under test."""
    config = ChannelConfig(target=ENDPOINT, timeout=10.0)
    with EngineChannel(config) as live:
        yield live


@pytest.fixture()
def client(channel: EngineChannel) -> SystemClient:
    """A system client over the shared channel."""
    return SystemClient(channel)


class TestIdentity:
    def test_get_version_reports_a_protocol(self, client: SystemClient) -> None:
        info = client.get_version()
        assert info.version.major == 0
        assert info.platform
        # The edition label is free-form by design (it names the build profile,
        # e.g. "local-first-dev"); only its presence is contractual.
        assert info.edition


class TestHandshake:
    def test_current_revision_is_compatible(self, client: SystemClient) -> None:
        handshake = client.negotiate()
        assert handshake.compatible
        assert handshake.protocol.major == PROTOCOL_VERSION.major

    def test_a_future_major_is_refused_without_failing_the_call(
        self, client: SystemClient
    ) -> None:
        # The proto contract says the call succeeds and the flag says no, so a
        # UI can explain the mismatch instead of reporting a transport failure.
        from quant_runtime.models import ProtocolVersion

        handshake = client.negotiate(protocol=ProtocolVersion(major=9, minor=0))
        assert not handshake.compatible
        with pytest.raises(EngineError) as caught:
            handshake.require_compatible()
        assert caught.value.code is ErrorCode.PROTOCOL_MISMATCH


class TestHealth:
    def test_engine_reports_serving(self, client: SystemClient) -> None:
        report = client.get_health()
        assert report.is_usable
        assert report.components, "an engine must report at least one component"

    def test_ping_round_trips(self, client: SystemClient) -> None:
        # A generous bound: this asserts the path works, not that the machine
        # is fast, so it stays green on a loaded CI box.
        assert 0.0 <= client.ping() < 5_000.0


class TestEcho:
    def test_payload_is_returned_and_the_request_id_is_echoed(
        self, client: SystemClient
    ) -> None:
        echo = client.echo("hello", request_id="it-echo-1")
        assert echo.payload == "hello"
        assert echo.request_id == "it-echo-1"
        assert echo.server_version

    def test_the_engine_generates_an_id_when_none_is_sent(
        self, client: SystemClient
    ) -> None:
        echo = client.echo("no-id")
        assert echo.request_id, "every call must be traceable"


class TestStreaming:
    def test_server_streaming_yields_ordered_frames(self, client: SystemClient) -> None:
        frames = list(client.stream_health(max_events=3, interval_ms=10))
        assert len(frames) == 3
        assert [f.sequence for f in frames] == [1, 2, 3]
        assert all(f.status.is_usable for f in frames)


class TestFailureModes:
    def test_an_unreachable_engine_fails_fast(self) -> None:
        # Port 1 on loopback is not listening; the call must surface a typed
        # error rather than hanging until the test runner gives up.
        config = ChannelConfig(target="127.0.0.1:1", timeout=1.0)
        with EngineChannel(config) as dead:
            with pytest.raises(EngineError) as caught:
                SystemClient(dead).get_health()
        assert caught.value.code in {ErrorCode.UNAVAILABLE, ErrorCode.DEADLINE_EXCEEDED}

    def test_a_short_deadline_is_reported_as_a_timeout(
        self, client: SystemClient
    ) -> None:
        # The stream is asked to trickle frames; a 100 ms deadline cannot see
        # them all, so the client must report DEADLINE_EXCEEDED, not an empty
        # stream.
        with pytest.raises(EngineError) as caught:
            list(
                client.stream_health(max_events=50, interval_ms=200, timeout=0.1)
            )
        assert caught.value.code is ErrorCode.DEADLINE_EXCEEDED
