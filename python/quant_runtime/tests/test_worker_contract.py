"""Golden-line contract tests.

The supervisor is written in Rust and the worker in Python. Neither side can
import the other's types, so the only thing keeping them compatible is a shared
literal understanding of the bytes on the wire. This file pins that
understanding down.

Each expectation below is written as a **literal**, not as a call to the same
function that produced it. A test that asserts ``encode(decode(x)) == x`` proves
nothing about the format; it only proves the code is self-consistent. These
assert the format itself, so a change to field names, ordering or types fails
here before it can confuse a Rust decoder.
"""

from __future__ import annotations

import json

import pytest

from quant_runtime import protocol


def test_hello_has_the_exact_field_set_from_the_adr() -> None:
    payload = json.loads(protocol.hello(pid=4242, version="0.1.0"))

    assert payload == {
        "type": "hello",
        "protocol": 1,
        "worker": "python-runtime",
        "version": "0.1.0",
        "pid": 4242,
    }


def test_hello_serialises_to_the_documented_byte_sequence() -> None:
    """Pinned byte-for-byte so a Rust decoder can be checked against it."""
    assert protocol.hello(pid=4242, version="0.1.0") == (
        b'{"type":"hello","protocol":1,"worker":"python-runtime",'
        b'"version":"0.1.0","pid":4242}\n'
    )


def test_heartbeat_serialises_to_the_documented_byte_sequence() -> None:
    assert protocol.heartbeat(seq=17, at="2026-12-08T14:00:00Z") == (
        b'{"type":"heartbeat","seq":17,"at":"2026-12-08T14:00:00Z",'
        b'"status":"serving","detail":""}\n'
    )


def test_log_serialises_to_the_documented_byte_sequence() -> None:
    assert protocol.log("warn", "reconnect attempt 2") == (
        b'{"type":"log","level":"warn","message":"reconnect attempt 2"}\n'
    )


def test_bye_serialises_to_the_documented_byte_sequence() -> None:
    assert protocol.bye("shutdown requested") == (
        b'{"type":"bye","reason":"shutdown requested"}\n'
    )


def test_the_sequence_number_is_a_json_number_not_a_string() -> None:
    """A decoder that expects ``seq`` as a number would break on ``"17"``."""
    payload = json.loads(protocol.heartbeat(seq=17, at="2026-12-08T14:00:00Z"))

    assert isinstance(payload["seq"], int)
    assert not isinstance(payload["seq"], bool)


def test_the_protocol_field_is_an_integer_not_the_platform_version_pair() -> None:
    """ADR-0015 section 4: this is not ``PROTOCOL_MAJOR``.

    The platform wire protocol carries a major/minor pair. The worker handshake
    has a single integer and is versioned independently, so that a worker can be
    upgraded without a proto change and vice versa.
    """
    payload = json.loads(protocol.hello(pid=1, version="0.1.0"))

    assert payload["protocol"] == 1
    assert isinstance(payload["protocol"], int)


def test_the_pid_is_an_integer() -> None:
    payload = json.loads(protocol.hello(pid=4242, version="0.1.0"))

    assert isinstance(payload["pid"], int)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b'{"type":"stop"}', "stop"),
        (b'{"type":"stop","extra":true}', "stop"),
        (b'{"type":"stop"}\r\n', "stop"),
    ],
    ids=["minimal", "with-unknown-field", "crlf"],
)
def test_stop_is_accepted_in_every_shape_the_supervisor_may_send(
    raw: bytes, expected: str
) -> None:
    """Unknown fields and CRLF must not break the one command that exists."""
    assert protocol.parse_command(raw) == expected


def test_an_unknown_type_is_ignored_rather_than_rejected() -> None:
    """Forward compatibility: a newer supervisor may send lines we do not know."""
    assert protocol.parse_command(b'{"type":"future-command","x":1}') is None


def test_a_missing_type_is_ignored() -> None:
    assert protocol.parse_command(b'{"command":"stop"}') is None
