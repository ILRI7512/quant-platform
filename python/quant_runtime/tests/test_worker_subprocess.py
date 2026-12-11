"""Real-subprocess tests for the worker runtime contract.

test_worker.py deliberately drives the loop with in-process streams. These
tests are the exception: they cover behavior that only exists against a real
process -- a real BufferedReader on stdin, a real heartbeat clock, and the
absence of any socket creation while the worker runs.

They do not exercise supervisor lifecycle (M3.4). They only prove the M3.3
worker contract: a short stop line is acted on while stdin is still open, an
oversized line does not prevent the following stop from being acted on, the
configured heartbeat cadence is observable, and normal startup, heartbeat and
shutdown create no socket.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

_RUNTIME_ROOT = Path(__file__).resolve().parents[1]
_STOP_LINE = b'{"type":"stop"}\n'
_OVERSIZED_LINE = b"x" * 8193 + b"\n"

_SOCKET_AUDIT_SITECUSTOMIZE = "\n".join(
    [
        "import os",
        "import sys",
        "",
        '_events_path = os.environ.get("WORKER_SOCKET_AUDIT_PATH")',
        "",
        "",
        "if _events_path:",
        '    with open(_events_path, "w", encoding="ascii") as handle:',
        '        handle.write("sitecustomize-loaded\\n")',
        "",
        "",
        "    def _record_socket_event(event, args):",
        '        if event.startswith("socket."):',
        '            with open(_events_path, "a", encoding="ascii") as handle:',
        '                handle.write(event + "\\n")',
        "                handle.flush()",
        "",
        "    sys.addaudithook(_record_socket_event)",
    ]
)


class _WorkerProcess:
    """A real worker subprocess with a bounded, deadlock-free stdout drain."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._thread = threading.Thread(
            target=self._drain_stdout, name="worker-stdout", daemon=True
        )
        self._thread.start()

    def _drain_stdout(self) -> None:
        try:
            assert self.proc.stdout is not None
            for line in self.proc.stdout:
                self._lines.put(line)
        finally:
            self._lines.put(None)

    @staticmethod
    def _decode(raw: bytes) -> dict[str, Any]:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"worker wrote a non-JSON line: {raw!r}") from exc
        assert isinstance(payload, dict), payload
        return payload

    def next_payload(self, timeout: float = 5.0) -> dict[str, Any]:
        """Read one protocol line, failing rather than blocking forever."""
        try:
            raw = self._lines.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(
                f"worker produced no output within {timeout:.1f}s"
            ) from None
        if raw is None:
            raise AssertionError("worker stdout closed before the expected line")
        return self._decode(raw)

    def send(self, payload: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()

    def wait_for_exit(self, timeout: float = 2.0) -> int:
        """Wait with a bound; kill and fail if stdin is still being waited on."""
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
            raise AssertionError(
                f"worker did not exit within {timeout:.1f}s with stdin still open"
            ) from None

    def remaining_payloads(self, timeout: float = 2.0) -> list[dict[str, Any]]:
        """Drain lines already written after the process exited."""
        payloads: list[dict[str, Any]] = []
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                raw = self._lines.get(timeout=remaining)
            except queue.Empty:
                break
            if raw is None:
                break
            payloads.append(self._decode(raw))
        return payloads

    def __enter__(self) -> _WorkerProcess:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=5)
        with contextlib.suppress(OSError, ValueError):
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        self._thread.join(timeout=2.0)
        with contextlib.suppress(OSError, ValueError):
            if self.proc.stdout is not None:
                self.proc.stdout.close()


def _python_env(
    extra: dict[str, str] | None = None,
    prepend_path: Path | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    parts = [str(_RUNTIME_ROOT / "src")]
    if prepend_path is not None:
        parts.insert(0, str(prepend_path))
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    if extra is not None:
        env.update(extra)
    return env


def _start_worker(
    interval_ms: int = 100,
    *,
    extra_env: dict[str, str] | None = None,
    prepend_path: Path | None = None,
) -> _WorkerProcess:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "quant_runtime",
            "worker",
            "--heartbeat-interval-ms",
            str(interval_ms),
        ],
        cwd=_RUNTIME_ROOT,
        env=_python_env(extra_env, prepend_path),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    return _WorkerProcess(proc)


def test_stop_is_honoured_on_a_real_subprocess_without_closing_stdin() -> None:
    with _start_worker() as worker:
        hello = worker.next_payload()
        assert hello["type"] == "hello"
        assert hello["pid"] == worker.proc.pid

        beat = worker.next_payload()
        assert beat["type"] == "heartbeat"
        assert beat["seq"] >= 1

        # Deliberately keep stdin open: that is the supervisor's shutdown path.
        worker.send(_STOP_LINE)
        returncode = worker.wait_for_exit()
        payloads = [hello, beat, *worker.remaining_payloads()]

    assert returncode == 0
    assert payloads[-1]["type"] == "bye"
    assert payloads[-1]["reason"] == "shutdown requested"


def test_stop_after_an_oversized_line_on_a_real_subprocess() -> None:
    with _start_worker() as worker:
        hello = worker.next_payload()
        assert hello["type"] == "hello"

        beat = worker.next_payload()
        assert beat["type"] == "heartbeat"
        assert beat["seq"] >= 1

        # One line over MAX_LINE_BYTES, then a legal stop. The oversized line
        # must be discarded, and the stop must still be acted on.
        worker.send(_OVERSIZED_LINE)
        worker.send(_STOP_LINE)
        returncode = worker.wait_for_exit()
        payloads = [hello, beat, *worker.remaining_payloads()]

    assert returncode == 0
    assert payloads[-1]["type"] == "bye"
    assert payloads[-1]["reason"] == "shutdown requested"
    # The discarded line must not become a protocol message.
    assert all(
        payload["type"] in {"hello", "heartbeat", "bye"} for payload in payloads
    )


def test_heartbeats_follow_the_configured_interval() -> None:
    """The sequence check in test_worker.py cannot prove the cadence.

    Read four consecutive beats and time their arrival with time.monotonic().
    The configured interval is 200 ms; each gap must stay within 0.6x-2x of
    it. The lower bound rejects a beat that is far too fast (a zero or 50 ms
    interval), and the upper bound rejects the 1000 ms default or a missing
    beat, while leaving room for Windows' timer granularity and CI scheduling.
    """
    interval_ms = 200
    with _start_worker(interval_ms=interval_ms) as worker:
        hello = worker.next_payload()
        assert hello["type"] == "hello"

        arrivals: list[float] = []
        seqs: list[int] = []
        for _ in range(4):
            beat = worker.next_payload()
            assert beat["type"] == "heartbeat"
            seqs.append(beat["seq"])
            arrivals.append(time.monotonic())

        worker.send(_STOP_LINE)
        returncode = worker.wait_for_exit()
        payloads = [hello, *worker.remaining_payloads()]

    assert returncode == 0
    assert seqs == [1, 2, 3, 4], f"heartbeat sequence was {seqs}"
    assert payloads[-1]["type"] == "bye"

    intervals = [later - earlier for earlier, later in zip(arrivals, arrivals[1:])]
    lower = interval_ms / 1000.0 * 0.6
    upper = interval_ms / 1000.0 * 2.0
    assert all(lower <= interval <= upper for interval in intervals), (
        f"configured {interval_ms}ms; observed "
        f"{[round(interval * 1000, 1) for interval in intervals]}ms"
    )


def test_no_socket_is_created_during_startup_heartbeat_or_stop(tmp_path: Path) -> None:
    """Run the real entry point under an audit hook that records socket events.

    This is a runtime check, not a source check: it catches an indirect
    dependency that creates a socket even when worker.py does not import
    socket directly. The hook records every socket.* audit event, including
    socket.__new__, so a connection attempt is not required.
    """
    site_dir = tmp_path / "site-packages"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        _SOCKET_AUDIT_SITECUSTOMIZE, encoding="ascii"
    )
    events_path = tmp_path / "socket-events.txt"
    with _start_worker(
        interval_ms=50,
        extra_env={"WORKER_SOCKET_AUDIT_PATH": str(events_path)},
        prepend_path=site_dir,
    ) as worker:
        hello = worker.next_payload()
        assert hello["type"] == "hello"

        beat = worker.next_payload()
        assert beat["type"] == "heartbeat"
        assert beat["seq"] >= 1

        worker.send(_STOP_LINE)
        returncode = worker.wait_for_exit()
        payloads = [hello, beat, *worker.remaining_payloads()]

    assert returncode == 0
    assert payloads[-1]["type"] == "bye"
    events = (
        events_path.read_text(encoding="ascii").splitlines()
        if events_path.exists()
        else []
    )
    assert events[:1] == ["sitecustomize-loaded"], (
        "the audit hook did not run; the socket check would be vacuous"
    )
    assert events[1:] == [], (
        f"socket creation or connection was observed: {events[1:]}"
    )
