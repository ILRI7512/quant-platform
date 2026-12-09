"""The worker side of the supervisor's stdio protocol.

This module is deliberately free of I/O, clocks and thread scheduling: it turns
values into lines and lines into values. Everything that needs a file
descriptor, a thread or a timing decision lives in :mod:`quant_runtime.worker`,
so the parts that can be wrong in interesting ways stay directly testable.

The protocol is JSONL over a pipe, defined in ADR-0015 section 4. Four line
kinds exist and only the first is mandatory::

    {"type":"hello","protocol":1,"worker":"python-runtime","version":"0.1.0","pid":4242}
    {"type":"heartbeat","seq":17,"at":"2026-12-08T14:00:00Z","status":"serving","detail":""}
    {"type":"log","level":"warn","message":"reconnect attempt 2"}
    {"type":"bye","reason":"shutdown requested"}

Two properties of this module are load-bearing and easy to lose:

* Lines are rendered with ``ensure_ascii=True``, so the wire is pure ASCII even
  when the host's stdout encoding is not UTF-8 (this machine reports ``gbk``).
  A non-ASCII byte on the wire would be a decoding bug waiting for a different
  platform.
* :func:`parse_command` never raises on malformed input. A worker that dies
  because its supervisor sent something unexpected is a worker that cannot be
  diagnosed.
"""

from __future__ import annotations

import json
from typing import Any, Final

#: Version of *this* protocol, independent of the platform's wire protocol.
#: ADR-0015 section 4 states the independence explicitly, because conflating a
#: worker handshake version with ``PROTOCOL_MAJOR`` from ``quant_proto`` is the
#: kind of mistake that survives review by looking reasonable.
PROTOCOL_VERSION: Final[int] = 1

#: Longest input line the worker will accept, excluding any trailing newline.
#: Longer lines are discarded up to the next newline; see
#: :class:`quant_runtime.worker.LineReader`. The bound exists so a single
#: oversized write cannot exhaust the worker's memory.
MAX_LINE_BYTES: Final[int] = 8192

#: Line kinds the worker emits.
TYPE_HELLO: Final[str] = "hello"
TYPE_HEARTBEAT: Final[str] = "heartbeat"
TYPE_LOG: Final[str] = "log"
TYPE_BYE: Final[str] = "bye"

#: The only line kind the worker accepts from its supervisor.
CMD_STOP: Final[str] = "stop"

#: Names reported in ``hello``. The supervisor does not interpret them; they
#: exist so a human reading a journal can tell which worker was talking.
WORKER_NAME: Final[str] = "python-runtime"

#: Log levels the worker may emit. Mirrors the platform's vocabulary rather
#: than inventing a second one.
LOG_LEVELS: Final[frozenset[str]] = frozenset(
    {"trace", "debug", "info", "warn", "error"}
)


def encode_line(payload: dict[str, Any]) -> bytes:
    """Render ``payload`` as one JSONL line, newline included, ASCII only.

    ``separators`` is pinned so the output is byte-stable across Python
    versions; golden-line tests in ``test_worker_contract.py`` depend on that.
    The trailing newline is a bare ``\\n``, never ``\\r\\n``: the caller writes
    through :attr:`sys.stdout.buffer`, which does not translate newlines.
    """
    text = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=False,
    )
    return text.encode("ascii") + b"\n"


def hello(pid: int, version: str) -> bytes:
    """Build the mandatory first line."""
    return encode_line(
        {
            "type": TYPE_HELLO,
            "protocol": PROTOCOL_VERSION,
            "worker": WORKER_NAME,
            "version": version,
            "pid": pid,
        }
    )


def heartbeat(
    seq: int,
    at: str,
    status: str = "serving",
    detail: str = "",
) -> bytes:
    """Build one heartbeat line.

    ``at`` is a human-readable UTC timestamp and carries no authority: the
    supervisor decides liveness by arrival time (ADR-0015 section 4), so a
    worker with a wrong clock still reports correctly. It is included because
    a journal that says *when* a worker thought it was speaking is easier to
    read than one with only sequence numbers.
    """
    return encode_line(
        {
            "type": TYPE_HEARTBEAT,
            "seq": seq,
            "at": at,
            "status": status,
            "detail": detail,
        }
    )


def log(level: str, message: str) -> bytes:
    """Build one log line, downgrading an unknown level rather than raising.

    A worker that crashes while trying to report a problem is worse than a
    worker that reports it at the wrong level.
    """
    if level not in LOG_LEVELS:
        level = "info"
    return encode_line({"type": TYPE_LOG, "level": level, "message": message})


def bye(reason: str) -> bytes:
    """Build the farewell line, sent on ``stop`` and never on EOF."""
    return encode_line({"type": TYPE_BYE, "reason": reason})


def parse_command(raw: bytes) -> str | None:
    """Return the command named by one raw input line, or ``None``.

    ``None`` covers every case that is not a command this worker understands:
    empty lines, malformed JSON, JSON that is not an object, an unknown
    ``type``, and the ``stop`` command with a missing or non-string value.
    None of those are errors worth terminating over -- an unrecognised line is
    what a newer supervisor would send to an older worker, and the right answer
    to that is to keep heartbeating.

    The line may carry a trailing ``\\r`` if it was written in text mode; JSON
    tolerates it and so does this function. Stripping it explicitly keeps the
    behaviour identical on a host where text mode does translation and one
    where it does not.
    """
    if not raw:
        return None

    text = raw.strip()
    if not text:
        return None

    try:
        decoded = text.decode("utf-8")
    except UnicodeDecodeError:
        # A non-UTF-8 line is not a command. Surfacing it as an error would
        # turn a single bad byte into a dead worker.
        return None

    if len(decoded.encode("utf-8")) > MAX_LINE_BYTES:
        return None

    try:
        payload = json.loads(decoded)
    except (ValueError, TypeError):
        return None

    if not isinstance(payload, dict):
        return None

    command = payload.get("type")
    if command == CMD_STOP:
        return CMD_STOP
    return None
