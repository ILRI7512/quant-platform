"""Real-subprocess tests for the one-shot isolation boundary.

Nothing here mocks a child. A timeout, a non-zero exit, a process tree and an
oversized pipe are observed at the operating-system level.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from quant_runtime.data.proc import pid_alive, run_one_shot

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "proc_fixture.py"


def argv(mode: str) -> list[str]:
    return [sys.executable, str(FIXTURE), mode]


def wait_dead(pid: int, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return not pid_alive(pid)


class TestNormalExit:
    def test_zero_exit_collects_both_streams(self) -> None:
        result = run_one_shot(argv("exit0"), timeout_s=10)
        assert result.ok
        assert result.returncode == 0
        payload = json.loads(result.stdout_text())
        assert payload["mode"] == "exit0"
        assert "stderr noise" in result.stderr_text()
        assert result.stdout_truncated is False
        assert result.stderr_truncated is False

    def test_nonzero_exit_is_not_success(self) -> None:
        result = run_one_shot(argv("exit7"), timeout_s=10)
        assert result.returncode == 7
        assert not result.ok
        assert "deliberate failure" in result.stderr_text()


class TestTimeoutAndTree:
    def test_timeout_kills_the_direct_child(self) -> None:
        started = time.monotonic()
        result = run_one_shot(argv("sleep"), timeout_s=0.4)
        assert result.timed_out
        assert result.duration_ms < 8_000
        assert result.returncode is not None
        assert time.monotonic() - started < 8_000

    def test_timeout_reaps_the_grandchild(self) -> None:
        result = run_one_shot(argv("tree"), timeout_s=0.6)
        assert result.timed_out
        payload = json.loads(result.stdout_text().strip().splitlines()[-1])
        assert wait_dead(int(payload["pid"]))
        assert wait_dead(int(payload["grandchild"]))

    def test_cancellation_uses_the_same_reap_path(self) -> None:
        cancel = threading.Event()
        timer = threading.Timer(0.3, cancel.set)
        timer.start()
        try:
            result = run_one_shot(argv("sleep"), timeout_s=10, cancel_event=cancel)
        finally:
            timer.cancel()
        assert result.cancelled
        assert result.returncode is not None

    def test_grandchild_holding_pipes_does_not_survive(self) -> None:
        # The direct child exits zero immediately while its child keeps stdout
        # and stderr open. A naive wait/communicate leaves that child behind.
        result = run_one_shot(argv("hold-pipes"), timeout_s=3)
        payload = json.loads(result.stdout_text().strip().splitlines()[0])
        assert wait_dead(int(payload["grandchild"]))


class TestBoundedCapture:
    def test_oversized_stdout_and_stderr_are_bounded(self) -> None:
        result = run_one_shot(argv("noisy"), timeout_s=20, capture_limit=256)
        assert result.returncode == 0
        assert len(result.stdout) == 256
        assert len(result.stderr) == 256
        assert result.stdout_truncated
        assert result.stderr_truncated

    def test_pid_alive_reports_the_test_process_and_not_pid_zero(self) -> None:
        assert pid_alive(os.getpid())
        assert not pid_alive(0)
