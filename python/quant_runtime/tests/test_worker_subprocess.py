"""Real-subprocess tests for the worker's stdin handling.

test_worker.py deliberately drives the loop with in-process streams. These two
tests are the exception: the defect they guard exists only when stdin is a real
BufferedReader (sys.stdin.buffer), where read(n) waits for n bytes or EOF. An
in-memory stream cannot reproduce that, so a unit test would pass while the
supervisor's shutdown hangs.

They do not exercise supervisor lifecycle (M3.4). They only prove the M3.3
worker's stdin contract: a short stop line is acted on while stdin is still
open, and an oversized line does not prevent the following stop from being
acted on.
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


def _start_worker() -> _WorkerProcess:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(_RUNTIME_ROOT / "src") + (
        os.pathsep + existing if existing else ""
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "quant_runtime",
            "worker",
            "--heartbeat-interval-ms",
            "100",
        ],
        cwd=_RUNTIME_ROOT,
        env=env,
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
