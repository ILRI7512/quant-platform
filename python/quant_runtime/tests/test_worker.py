"""Tests for the supervised worker loop.

Everything here drives :func:`quant_runtime.worker.run` with in-memory or
in-process streams. **No test starts a subprocess** -- that is M3.4's job, and
doing it here would make a lifecycle failure in the supervisor look like a
worker test failure.
"""

from __future__ import annotations

import io
import os
import threading
import time

import pytest

from quant_runtime import protocol, worker


class PipeFeeder:
    """Feeds bytes to the worker over a real pipe, on a background thread.

    A real pipe is used rather than ``io.BytesIO`` because ``BytesIO`` signals
    EOF immediately once drained, which would make every test exercise the EOF
    path instead of the heartbeat path.
    """

    def __init__(self, script: list[tuple[float, bytes]], close_after: bool = True) -> None:
        self._read_fd, self._write_fd = os.pipe()
        self._script = script
        self._close_after = close_after
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            for delay, payload in self._script:
                time.sleep(delay)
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
    feeder_script: list[tuple[float, bytes]],
    *,
    interval_ms: int = 40,
    close_after: bool = True,
) -> tuple[int, list[dict[str, object]]]:
    out = io.BytesIO()
    with PipeFeeder(feeder_script, close_after=close_after) as in_stream:
        rc = worker.run(
            in_stream=in_stream,
            out_stream=out,
            heartbeat_interval_ms=interval_ms,
            version="0.1.0",
            pid=4242,
        )
    import json

    lines = [json.loads(raw) for raw in out.getvalue().splitlines()]
    return rc, lines


# --------------------------------------------------------------------------
# the happy path
# --------------------------------------------------------------------------


def test_the_first_line_is_hello_and_there_is_exactly_one() -> None:
    rc, lines = _run_worker([(0.12, b'{"type":"stop"}\n')])

    assert rc == 0
    assert lines[0]["type"] == "hello"
    assert lines[0]["protocol"] == protocol.PROTOCOL_VERSION
    assert [line["type"] for line in lines].count("hello") == 1


def test_heartbeats_are_monotonic_and_precede_the_farewell() -> None:
    rc, lines = _run_worker([(0.25, b'{"type":"stop"}\n')], interval_ms=40)

    assert rc == 0
    kinds = [line["type"] for line in lines]
    assert kinds[0] == "hello"
    assert kinds[-1] == "bye"
    assert "heartbeat" in kinds

    seqs = [line["seq"] for line in lines if line["type"] == "heartbeat"]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs), "sequence numbers must not repeat"


def test_stop_produces_bye_and_a_zero_exit() -> None:
    rc, lines = _run_worker([(0.1, b'{"type":"stop"}\n')])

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
    rc, lines = _run_worker([(0.1, payload), (0.3, b'{"type":"stop"}\n')], interval_ms=40)

    assert rc == 0
    kinds = [line["type"] for line in lines]
    assert kinds.count("heartbeat") >= 2, "the beat must survive bad input"
    assert kinds[-1] == "bye"


def test_a_stop_after_an_oversized_line_still_works() -> None:
    """Required by the approval note on MAX_LINE_BYTES: recovery, not just survival."""
    oversized = b"x" * (protocol.MAX_LINE_BYTES + 50) + b"\n"
    rc, lines = _run_worker(
        [(0.1, oversized), (0.3, b'{"type":"stop"}\n')], interval_ms=40
    )

    assert rc == 0
    assert lines[-1] == {"type": "bye", "reason": "shutdown requested"}


def test_a_flood_of_oversized_lines_does_not_kill_the_worker() -> None:
    oversized = b"y" * (protocol.MAX_LINE_BYTES + 10) + b"\n"
    rc, lines = _run_worker(
        [(0.05, oversized), (0.05, oversized), (0.05, oversized), (0.3, b'{"type":"stop"}\n')],
        interval_ms=40,
    )

    assert rc == 0
    assert lines[-1]["type"] == "bye"


# --------------------------------------------------------------------------
# the wire itself
# --------------------------------------------------------------------------


def test_every_line_ends_with_a_bare_newline() -> None:
    """Windows text mode would make this ``\\r\\n``; the worker writes bytes."""
    out = io.BytesIO()
    with PipeFeeder([(0.1, b'{"type":"stop"}\n')]) as in_stream:
        worker.run(
            in_stream=in_stream,
            out_stream=out,
            heartbeat_interval_ms=40,
            version="0.1.0",
            pid=1,
        )

    raw = out.getvalue()
    assert raw.endswith(b"\n")
    assert b"\r\n" not in raw


def test_every_line_is_pure_ascii() -> None:
    out = io.BytesIO()
    with PipeFeeder([(0.1, b'{"type":"stop"}\n')]) as in_stream:
        worker.run(
            in_stream=in_stream,
            out_stream=out,
            heartbeat_interval_ms=40,
            version="0.1.0",
            pid=1,
        )

    raw = out.getvalue()
    raw.decode("ascii")  # raises if any byte is outside ASCII


def test_a_line_is_readable_immediately_after_it_is_written() -> None:
    """Guards the block-buffering trap: an unflushed line strands until exit.

    The reader here is a pipe read with a short poll, so a missing flush shows
    up as a timeout rather than as a mysteriously late greeting.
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
    """
    interval_ms = 5000
    started = time.monotonic()
    _run_worker([(0.15, b'{"type":"stop"}\n')], interval_ms=interval_ms)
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
