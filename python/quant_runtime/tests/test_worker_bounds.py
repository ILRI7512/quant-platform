"""Tests for the worker protocol codec and line reader."""

from __future__ import annotations

import io

import pytest

from quant_runtime import protocol
from quant_runtime.worker import OVERSIZE, LineReader

# --------------------------------------------------------------------------
# codec: rendering
# --------------------------------------------------------------------------


def test_hello_is_the_first_field_order_the_supervisor_expects() -> None:
    line = protocol.hello(pid=4242, version="0.1.0")
    assert line.endswith(b"\n")
    assert not line.endswith(b"\r\n")

    payload = _decode(line)
    assert payload["type"] == "hello"
    assert payload["protocol"] == 1
    assert payload["worker"] == "python-runtime"
    assert payload["version"] == "0.1.0"
    assert payload["pid"] == 4242


def test_heartbeat_carries_a_monotonic_sequence() -> None:
    first = _decode(protocol.heartbeat(seq=1, at="2026-12-09T00:00:00Z"))
    second = _decode(protocol.heartbeat(seq=2, at="2026-12-09T00:00:01Z"))

    assert first["type"] == "heartbeat"
    assert first["status"] == "serving"
    assert second["seq"] - first["seq"] == 1


def test_a_non_ascii_detail_survives_the_wire() -> None:
    line = protocol.heartbeat(seq=7, at="2026-12-09T00:00:00Z", detail="\u4e2d\u6587")

    assert line.isascii(), "the wire must stay ASCII on a gbk host"
    assert _decode(line)["detail"] == "\u4e2d\u6587"


def test_an_unknown_log_level_is_downgraded_rather_than_raising() -> None:
    payload = _decode(protocol.log("catastrophe", "boom"))

    assert payload["level"] == "info"
    assert payload["message"] == "boom"


def test_bye_names_the_reason() -> None:
    payload = _decode(protocol.bye("shutdown requested"))

    assert payload == {"type": "bye", "reason": "shutdown requested"}


# --------------------------------------------------------------------------
# codec: parsing
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b'{"type":"stop"}',
        b'{"type":"stop"}\r',
        b'{"type":"stop"}\r\n',
        b'  {"type":"stop"}  ',
    ],
    ids=["plain", "cr", "crlf", "padded"],
)
def test_stop_is_recognised_whatever_the_line_ending(raw: bytes) -> None:
    assert protocol.parse_command(raw) == protocol.CMD_STOP


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"   ",
        b"\r\n",
        b"not json at all",
        b'{"type":"unknown-command"}',
        b'["not","an","object"]',
        b'{"no_type":"stop"}',
        b"\xff\xfe not utf8",
    ],
    ids=[
        "empty",
        "spaces",
        "blank-crlf",
        "garbage",
        "unknown-type",
        "array",
        "missing-type",
        "invalid-utf8",
    ],
)
def test_a_line_that_is_not_a_command_parses_to_none_instead_of_raising(
    raw: bytes,
) -> None:
    assert protocol.parse_command(raw) is None


def test_a_line_longer_than_the_bound_is_not_a_command() -> None:
    padded = b'{"type":"stop","pad":"' + b"x" * protocol.MAX_LINE_BYTES + b'"}'
    assert len(padded) > protocol.MAX_LINE_BYTES
    assert protocol.parse_command(padded) is None


# --------------------------------------------------------------------------
# line reader: the input length boundary
# --------------------------------------------------------------------------


def test_a_line_exactly_at_the_bound_is_accepted() -> None:
    payload = b"x" * protocol.MAX_LINE_BYTES + b"\n"
    reader = LineReader(io.BytesIO(payload), max_bytes=protocol.MAX_LINE_BYTES)

    line = reader.read_line()

    assert line == b"x" * protocol.MAX_LINE_BYTES
    assert reader.contaminated is False


def test_a_line_one_byte_over_the_bound_is_discarded() -> None:
    payload = b"x" * (protocol.MAX_LINE_BYTES + 1) + b"\n"
    reader = LineReader(io.BytesIO(payload), max_bytes=protocol.MAX_LINE_BYTES)

    assert reader.read_line() is OVERSIZE
    assert reader.read_line() is None


def test_the_reader_resynchronises_on_the_line_after_an_oversized_one() -> None:
    payload = (
        b"x" * (protocol.MAX_LINE_BYTES + 100)
        + b"\n"
        + b'{"type":"stop"}'
        + b"\n"
    )
    reader = LineReader(io.BytesIO(payload), max_bytes=protocol.MAX_LINE_BYTES)

    assert reader.read_line() is OVERSIZE
    assert reader.read_line() == b'{"type":"stop"}'
    assert reader.contaminated is False


def test_the_tail_of_an_oversized_line_is_never_offered_as_a_line() -> None:
    """The failure this guards against is the nastiest one available.

    Discarding only the bytes already buffered and then parsing the remainder
    would hand back a valid-looking line built from the middle of a discarded
    one. Assert that nothing resembling the forged payload is ever returned.
    """
    forged = b'{"type":"stop"}'
    payload = (
        b"a" * (protocol.MAX_LINE_BYTES + 10)
        + forged
        + b"\n"
        + b'{"type":"unknown"}'
        + b"\n"
    )
    reader = LineReader(io.BytesIO(payload), max_bytes=protocol.MAX_LINE_BYTES)

    first = reader.read_line()
    second = reader.read_line()

    assert first is OVERSIZE, "the whole oversized line must be one discard"
    assert second == b'{"type":"unknown"}', "resume at the line after, not inside"
    assert forged not in (first, second)


def test_consecutive_oversized_lines_do_not_accumulate_state() -> None:
    oversized = b"y" * (protocol.MAX_LINE_BYTES + 5) + b"\n"
    reader = LineReader(io.BytesIO(oversized * 3 + b'{"type":"stop"}\n'))

    assert reader.read_line() is OVERSIZE
    assert reader.read_line() is OVERSIZE
    assert reader.read_line() is OVERSIZE
    assert reader.read_line() == b'{"type":"stop"}'
    assert reader.contaminated is False


def test_an_oversized_line_without_a_trailing_newline_still_reports_oversize() -> None:
    payload = b"z" * (protocol.MAX_LINE_BYTES + 1)
    reader = LineReader(io.BytesIO(payload))

    assert reader.read_line() is OVERSIZE
    assert reader.read_line() is None


def test_a_short_final_line_without_a_newline_is_still_returned() -> None:
    reader = LineReader(io.BytesIO(b'{"type":"stop"}'))

    assert reader.read_line() == b'{"type":"stop"}'
    assert reader.read_line() is None


def _decode(line: bytes) -> dict[str, object]:
    import json

    return json.loads(line.decode("ascii"))
