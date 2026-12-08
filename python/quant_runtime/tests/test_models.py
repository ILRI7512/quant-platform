"""Unit tests: models and the error taxonomy. No engine, no network."""

from __future__ import annotations

from pathlib import Path

import pytest

from quant_runtime.errors import EngineError, ErrorCode
from quant_runtime.models import (
    ComponentHealth,
    Handshake,
    HealthReport,
    HealthStatus,
    ProtocolVersion,
    ServerInfo,
    Version,
)

#: Monorepo root, absent when this package is installed from a wheel.
REPO_ROOT = Path(__file__).resolve().parents[3]


class TestErrorCode:
    def test_values_mirror_the_proto_enum(self) -> None:
        # These numbers are the contract with the Rust side; a silent renumber
        # would make a Rust test and a Python test disagree about the same code.
        assert int(ErrorCode.UNSPECIFIED) == 0
        assert int(ErrorCode.INVALID_ARGUMENT) == 1
        assert int(ErrorCode.NOT_FOUND) == 2
        assert int(ErrorCode.PROTOCOL_MISMATCH) == 3
        assert int(ErrorCode.FORBIDDEN) == 4
        assert int(ErrorCode.UNAVAILABLE) == 5
        assert int(ErrorCode.RISK_REJECTED) == 6
        assert int(ErrorCode.INTERNAL) == 7
        assert int(ErrorCode.DEADLINE_EXCEEDED) == 8
        assert int(ErrorCode.UNAUTHENTICATED) == 9

    def test_every_code_in_the_proto_enum_has_an_equivalent(self) -> None:
        # Reads the .proto rather than restating the list, so adding a code on
        # the Rust side fails here until the Python mirror catches up. Without
        # this, a new code degrades to UNSPECIFIED and the caller loses the
        # information the engine went to the trouble of sending.
        proto = REPO_ROOT / "proto" / "quant" / "v1" / "common.proto"
        if not proto.is_file():
            pytest.skip(f"not in a monorepo checkout: {proto}")

        declared = {
            line.split("=")[0].strip().removeprefix("ERROR_CODE_")
            for line in proto.read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("ERROR_CODE_")
        }
        # The zero value has no Python name: it is what `from_wire` falls back
        # to for an unrecognised number, not something a server ever sends.
        declared.discard("UNSPECIFIED")
        known = {code.name for code in ErrorCode} - {"UNSPECIFIED"}
        assert declared == known, (
            "quant.v1.common.ErrorCode and quant_runtime.errors.ErrorCode drifted: "
            f"proto-only={sorted(declared - known)}, python-only={sorted(known - declared)}"
        )

    def test_the_committed_stubs_match_the_proto_sources(self) -> None:
        """The generated stubs must not lag behind `proto/`.

        `test_every_code_in_the_proto_enum_has_an_equivalent` compares the
        `.proto` against the hand-written `errors.py`, which cannot notice that
        the *generated* `common_pb2.py` was never regenerated. It did not: M2
        added `ERROR_CODE_UNAUTHENTICATED = 9` to the proto and the committed
        stub went without it, so a Python caller reading a structured
        `ErrorDetail` could not name the code the engine was sending.

        Regenerating is a manual step, so this test is the thing that makes the
        omission visible. It checks the code enum because that is the part a
        stale stub turns into a wrong answer rather than an ImportError.
        """
        from quant_runtime._generated.quant.v1 import common_pb2  # noqa: PLC0415

        proto = REPO_ROOT / "proto" / "quant" / "v1" / "common.proto"
        if not proto.is_file():
            pytest.skip(f"not in a monorepo checkout: {proto}")

        declared = {
            int(line.split("=")[1].split(";")[0])
            for line in proto.read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("ERROR_CODE_")
        }
        generated = {int(value) for value in common_pb2.ErrorCode.values()}
        assert declared == generated, (
            "the committed Python stub is stale; re-run "
            "python/quant_runtime/scripts/gen_proto.py — "
            f"proto-only={sorted(declared - generated)}, "
            f"stub-only={sorted(generated - declared)}"
        )

    def test_unknown_wire_value_degrades_instead_of_raising(self) -> None:
        # A newer engine may add a code this client has never seen; that must
        # not crash a running strategy.
        assert ErrorCode.from_wire(9999) is ErrorCode.UNSPECIFIED


class TestEngineError:
    def test_str_includes_code_and_request_id(self) -> None:
        error = EngineError(ErrorCode.UNAVAILABLE, "engine down", request_id="req-1")
        assert str(error) == "[UNAVAILABLE] engine down (request_id=req-1)"

    def test_str_omits_empty_request_id(self) -> None:
        error = EngineError(ErrorCode.INTERNAL, "boom")
        assert str(error) == "[INTERNAL] boom"


class TestProtocolVersion:
    def test_same_major_and_older_minor_is_compatible(self) -> None:
        assert ProtocolVersion(1, 1).is_compatible_with(ProtocolVersion(1, 2))

    def test_newer_client_minor_is_refused(self) -> None:
        # The client would otherwise be handed fields it cannot decode.
        assert not ProtocolVersion(1, 3).is_compatible_with(ProtocolVersion(1, 2))

    def test_different_major_is_refused(self) -> None:
        assert not ProtocolVersion(2, 0).is_compatible_with(ProtocolVersion(1, 9))


class TestHandshake:
    def test_require_compatible_is_a_no_op_when_compatible(self) -> None:
        Handshake(True, ProtocolVersion(1, 1)).require_compatible()

    def test_require_compatible_raises_with_the_server_reason(self) -> None:
        handshake = Handshake(False, ProtocolVersion(1, 9), error="client too old")
        with pytest.raises(EngineError) as caught:
            handshake.require_compatible()
        assert caught.value.code is ErrorCode.PROTOCOL_MISMATCH
        assert "client too old" in caught.value.message

    def test_require_compatible_synthesises_a_reason_when_absent(self) -> None:
        with pytest.raises(EngineError) as caught:
            Handshake(False, ProtocolVersion(1, 9)).require_compatible()
        assert "v1.9" in caught.value.message


class TestHealth:
    def test_serving_and_degraded_are_usable(self) -> None:
        assert HealthStatus.SERVING.is_usable
        assert HealthStatus.DEGRADED.is_usable
        assert not HealthStatus.DOWN.is_usable
        assert not HealthStatus.UNSPECIFIED.is_usable

    def test_report_lists_only_unhealthy_components(self) -> None:
        report = HealthReport(
            status=HealthStatus.DEGRADED,
            components=(
                ComponentHealth("engine", HealthStatus.SERVING),
                ComponentHealth("connector.mt5", HealthStatus.DOWN, "offline"),
            ),
        )
        unhealthy = report.unhealthy_components()
        assert [c.component for c in unhealthy] == ["connector.mt5"]
        assert report.is_usable

    def test_component_str_reads_like_a_log_line(self) -> None:
        assert (
            str(ComponentHealth("connector.mt5", HealthStatus.DOWN, "no bridge"))
            == "connector.mt5=DOWN: no bridge"
        )
        assert str(ComponentHealth("engine", HealthStatus.SERVING)) == "engine=SERVING"


class TestServerInfo:
    def test_describe_is_log_safe(self) -> None:
        info = ServerInfo(
            version=Version(0, 1, 0, git_sha="abc123"),
            protocol=ProtocolVersion(1, 1),
            platform="linux",
            edition="development",
        )
        described = info.describe()
        assert described == "engine 0.1.0 (protocol v1.1, linux/development)"
        # No path, hostname or user may leak into a log line.
        assert "abc123" not in described

    def test_version_str_includes_pre_release(self) -> None:
        assert str(Version(1, 2, 3)) == "1.2.3"
        assert str(Version(1, 2, 3, pre="rc1")) == "1.2.3-rc1"
