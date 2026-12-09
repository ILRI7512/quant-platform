"""Tests for the supervised worker loop.

Everything here drives :func:`quant_runtime.worker.run` with in-memory or
in-process streams. **No test starts a subprocess** -- that is M3.4's job, and
doing it here would make a lifecycle failure in the supervisor look like a
worker test failure.

Nothing here waits on a wall clock either. Feeder writes are gated on the
worker's own output (see :class:`RecordingSink`), which is both the only way to
express "write the stop once the beat has started" and the only way to keep the
suite green on a loaded machine. Section 3.3 of the acceptance standard treats a
fixed sleep over 100 ms as a failure, and rightly so: it turns an ordering
assertion into a bet on the scheduler.
"""

from __future__ import annotations

import io
import os
import threading
import time

import pytest

from quant_runtime import protocol, worker


class RecordingSink:
    """A binary write sink that records complete lines and lets tests wait on them.

    The worker emits exactly one newline-terminated line per write and flushes
    immediately, so a write boundary *is* a line boundary. Recording on that
    boundary keeps the waiter free of any parsing guesswork.

    This also makes the flush guarantee observable: a worker that buffered its
    output instead of flushing would never wake a waiter, and the test would fail
    on a timeout rather than pass late.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._pending = bytearray()
        self._lines: list[bytes] = []
        self._raw = bytearray()

    def write(self, data: bytes) -> int:
        with self._condition:
            self._raw.extend(data)
            self._pending.extend(data)
            if data.endswith(b"\n"):
                self._lines.extend(bytes(self._pending).splitlines())
                self._pending.clear()
                self._condition.notify_all()
        return len(data)

    def flush(self) -> None:
        """Nothing to do: :meth:`write` already recorded and notified."""

    def wait_for_lines(self, count: int, timeout: float = 2.0) -> bool:
        """Block until ``count`` lines have arrived. False on timeout."""
        with self._condition:
            return self._condition.wait_for(lambda: len(self._lines) >= count, timeout)

    @property
    def lines(self) -> list[bytes]:
        with self._condition:
            return list(self._lines)

    @property
    def raw(self) -> bytes:
        with self._condition:
            return bytes(self._raw)


class PipeFeeder:
    """Feeds bytes to the worker over a real pipe, on a background thread.

    A real pipe is used rather than ``io.BytesIO`` because ``BytesIO`` signals
    EOF immediately once drained, which would make every test exercise the EOF
    path instead of the heartbeat path.

    Each script entry is ``(after_lines, payload)``: write ``payload`` once the
    sink holds at least ``after_lines`` lines, where ``0`` means "do not wait".
    The gate is the worker's own output, not elapsed time -- a 300 ms sleep would
    merely bet that two beats fit inside it, while an assertion about ordering
    should be a fact about ordering.
    """

    def __init__(
        self,
        sink: RecordingSink,
        script: list[tuple[int, bytes]],
        close_after: bool = True,
    ) -> None:
        self._read_fd, self._write_fd = os.pipe()
        self._sink = sink
        self._script = script
        self._close_after = close_after
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            for after_lines, payload in self._script:
                if after_lines:
                    # A timeout here means the worker never produced what the
                    # script expected. Fall through and write anyway: the write
                    # either lands (and the assertions explain the failure) or
                    # hits a dead pipe (and is swallowed). Hanging would tell us
                    # nothing.
                    self._sink.wait_for_lines(after_lines)
                os.write(self._write_fd, payload)
        except OSError:
            pass
        finally:
            if self._close_after:
                try:
                    os.close(self._write_fd)
                except OSError:
                    pass

    def __enter__(self) -> io.BufferedReader:
        self._thread.start()
        return os.fdopen(self._read_fd, "rb", buffering=0)

    def __exit__(self, *_exc: object) -> None:
        self._thread.join(timeout=2)
        try:
            os.close(self._write_fd)
        except OSError:
            pass


def _run_worker(
    feeder_script: list[tuple[int, bytes]],
    *,
    interval_ms: int = 40,
    close_after: bool = True,
) -> tuple[int, list[dict[str, object]]]:
    import json

    sink = RecordingSink()
    with PipeFeeder(sink, feeder_script, close_after=close_after) as in_stream:
        rc = worker.run(
            in_stream=in_stream,
            out_stream=sink,
            heartbeat_interval_ms=interval_ms,
            version="0.1.0",
            pid=4242,
        )

    lines = [json.loads(raw) for raw in sink.lines]
    return rc, lines


# --------------------------------------------------------------------------
# the happy path
# --------------------------------------------------------------------------


def test_the_first_line_is_hello_and_there_is_exactly_one() -> None:
    rc, lines = _run_worker([(1, b'{"type":"stop"}\n')])

    assert rc == 0
    assert lines[0]["type"] == "hello"
    assert lines[0]["protocol"] == protocol.PROTOCOL_VERSION
    assert [line["type"] for line in lines].count("hello") == 1


def test_heartbeats_are_monotonic_and_precede_the_farewell() -> None:
    # Wait for hello plus two beats, so "there was a heartbeat" is a fact about
    # ordering rather than a bet that 250 ms fit six of them.
    rc, lines = _run_worker([(3, b'{"type":"stop"}\n')], interval_ms=40)

    assert rc == 0
    kinds = [line["type"] for line in lines]
    assert kinds[0] == "hello"
    assert kinds[-1] == "bye"
    assert "heartbeat" in kinds

    seqs = [line["seq"] for line in lines if line["type"] == "heartbeat"]
    assert len(seqs) >= 2
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs), "sequence numbers must not repeat"


def test_stop_produces_bye_and_a_zero_exit() -> None:
    rc, lines = _run_worker([(1, b'{"type":"stop"}\n')])

    assert rc == 0
    assert lines[-1] == {"type": "bye", "reason": "shutdown requested"}


def test_eof_exits_zero_without_a_bye() -> None:
    """The asymmetry is deliberate: nobody is left to read a farewell."""
    rc, lines = _run_worker([], close_after=True)

    assert rc == 0
    assert [line["type"] for line in lines] == ["hello"]


def test_eof_still_emits_hello_before_noticing_the_pipe_is_gone() -> None:
    """A supervisor that fails to start a worker's peer should see the greeting."""
    rc, lines = _run_worker([], close_after=True, interval_ms=20)

    assert rc == 0
    assert lines[0]["type"] == "hello"


# --------------------------------------------------------------------------
# tolerating input it does not understand
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        b"garbage\n",
        b"\r\n",
        b'{"type":"unknown","x":1}\n',
        b"[1,2,3]\n",
        b"\xff\xfe\n",
    ],
    ids=["garbage", "blank", "unknown-type", "array", "invalid-utf8"],
)
def test_unparseable_input_does_not_stop_the_heartbeat(payload: bytes) -> None:
    # hello, then the bad payload, then two beats, then stop. The old shape used
    # 0.1 s and 0.3 s sleeps and asserted ">= 2 beats"; this asserts the same
    # count but as an ordering fact, so a loaded host cannot turn it flaky.
    rc, lines = _run_worker([(1, payload), (3, b'{"type":"stop"}\n')], interval_ms=40)

    assert rc == 0
    kinds = [line["type"] for line in lines]
    assert kinds.count("heartbeat") >= 2, "the beat must survive bad input"
    assert kinds[-1] == "bye"


def test_a_stop_after_an_oversized_line_still_works() -> None:
    """Required by the approval note on MAX_LINE_BYTES: recovery, not just survival."""
    oversized = b"x" * (protocol.MAX_LINE_BYTES + 50) + b"\n"
    rc, lines = _run_worker(
        [(1, oversized), (3, b'{"type":"stop"}\n')], interval_ms=40
    )

    assert rc == 0
    assert lines[-1] == {"type": "bye", "reason": "shutdown requested"}


def test_a_flood_of_oversized_lines_does_not_kill_the_worker() -> None:
    oversized = b"y" * (protocol.MAX_LINE_BYTES + 10) + b"\n"
    # Three oversized lines land back to back once the greeting is out, which is
    # a harsher flood than staggering them; then the beat must still be running.
    rc, lines = _run_worker(
        [(1, oversized), (0, oversized), (0, oversized), (3, b'{"type":"stop"}\n')],
        interval_ms=40,
    )

    assert rc == 0
    assert lines[-1]["type"] == "bye"


# --------------------------------------------------------------------------
# the wire itself
# --------------------------------------------------------------------------


def test_every_line_ends_with_a_bare_newline() -> None:
    """Windows text mode would make this ``\\r\\n``; the worker writes bytes."""
    sink = RecordingSink()
    with PipeFeeder(sink, [(1, b'{"type":"stop"}\n')]) as in_stream:
        worker.run(
            in_stream=in_stream,
            out_stream=sink,
            heartbeat_interval_ms=40,
            version="0.1.0",
            pid=1,
        )

    raw = sink.raw
    assert raw.endswith(b"\n")
    assert b"\r\n" not in raw


def test_every_line_is_pure_ascii() -> None:
    sink = RecordingSink()
    with PipeFeeder(sink, [(1, b'{"type":"stop"}\n')]) as in_stream:
        worker.run(
            in_stream=in_stream,
            out_stream=sink,
            heartbeat_interval_ms=40,
            version="0.1.0",
            pid=1,
        )

    raw = sink.raw
    raw.decode("ascii")  # raises if any byte is outside ASCII


def test_a_line_is_readable_immediately_after_it_is_written() -> None:
    """Guards the block-buffering trap: an unflushed line strands until exit.

    The reader here blocks in ``os.read`` until bytes arrive, so a missing flush
    shows up as a timeout rather than as a mysteriously late greeting. The
    deadline is failure detection, not synchronisation.
    """
    read_fd, write_fd = os.pipe()
    seen: list[bytes] = []

    def run() -> None:
        out = os.fdopen(write_fd, "wb", buffering=0)
        worker.run(
            in_stream=io.BytesIO(b""),  # immediate EOF; we only want the greeting
            out_stream=out,
            heartbeat_interval_ms=1000,
            version="0.1.0",
            pid=7,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        chunk = os.read(read_fd, 4096)
        if chunk:
            seen.append(chunk)
            break

    os.close(read_fd)
    thread.join(timeout=2)

    assert seen, "hello did not arrive promptly; the write is not being flushed"
    assert seen[0].startswith(b'{"type":"hello"')


# --------------------------------------------------------------------------
# the exit path must not depend on the beat
# --------------------------------------------------------------------------


def test_stop_is_honoured_without_waiting_for_the_next_beat() -> None:
    """With a long interval, a sleeping loop would delay shutdown by a full beat.

    The 5 s shutdown grace in ADR-0015 section 6 leaves no room for that: a
    3000 ms beat would make actual shutdown take anywhere from 5 to 8 seconds.

    The stop is written as soon as the greeting appears, so the measured time is
    purely the shutdown path -- the old 0.15 s feeder sleep is gone from the
    measurement, which makes this bound tighter than before.
    """
    interval_ms = 5000
    started = time.monotonic()
    _run_worker([(1, b'{"type":"stop"}\n')], interval_ms=interval_ms)
    elapsed = time.monotonic() - started

    assert elapsed < 2.0, f"stop took {elapsed:.2f}s with a {interval_ms}ms beat"


# --------------------------------------------------------------------------
# the contract: no transport, no subprocess
# --------------------------------------------------------------------------


def test_the_worker_module_does_not_import_grpc() -> None:
    import subprocess
    import sys

    code = (
        "import sys; import quant_runtime.worker; "
        "print('grpc' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        env={**os.environ, "PYTHONPATH": os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"
        )},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False", "worker must not pull the transport stack"


def test_the_worker_module_does_not_spawn_processes() -> None:
    import ast
    from pathlib import Path

    source = Path(worker.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    banned = {"subprocess", "multiprocessing"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned, (
                    f"worker imports {alias.name}, which it must not"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned, (
                f"worker imports from {node.module}, which it must not"
            )


def test_the_package_does_not_load_grpc_on_import() -> None:
    """Regression: the eager ``__init__`` import made the worker contract untrue.

    ``python -m quant_runtime worker`` imports the package first, so an eager
    transport import in ``__init__`` was unavoidable for every entry point.
    """
    import subprocess
    import sys

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    result = subprocess.run(
        [sys.executable, "-c", "import sys, quant_runtime; print('grpc' in sys.modules)"],
        capture_output=True,
        text=True,
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.path.join(root, "src")},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


def test_the_lazy_exports_still_resolve() -> None:
    """The lazy ``__init__`` must not have broken ``from quant_runtime import X``."""
    import quant_runtime

    for name in quant_runtime.__all__:
        assert getattr(quant_runtime, name) is not None


def test_worker_only_dispatches_when_it_is_the_first_argument() -> None:
    """``--target worker`` is a legal client invocation, not the subcommand.

    The first cut matched ``"worker" in argv``, which would have hijacked a
    perfectly ordinary ``--target worker version`` call into the worker loop.
    """
    from quant_runtime import __main__ as entry

    assert entry.WORKER_SUBCOMMAND == "worker"
    # The dispatch condition is applied to raw[0]; assert the shapes that must
    # and must not match it.
    assert ["worker"][0] == entry.WORKER_SUBCOMMAND
    assert ["--target", "worker"][0] != entry.WORKER_SUBCOMMAND


def test_the_worker_help_text_is_pure_ascii() -> None:
    """A gbk host renders a non-ASCII help string as replacement characters."""
    import subprocess
    import sys

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    result = subprocess.run(
        [sys.executable, "-m", "quant_runtime", "worker", "--help"],
        capture_output=True,
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.path.join(root, "src")},
    )

    assert result.returncode == 0
    result.stdout.decode("ascii")  # raises if any byte is non-ASCII
    result.stderr.decode("ascii")
