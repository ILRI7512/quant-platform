"""One-shot subprocess isolation with a hard deadline and tree termination.

MetaTrader5 is a Windows DLL. It must never be loaded in the gRPC server or in
the test process: a blocking terminal call would take the engine's runtime with
it. Every MT5 operation therefore goes through a fresh child, and every failure
path has to reap that child and anything it spawned.

The Windows tree kill uses taskkill /T (no shell). POSIX uses a new session and
kills the process group. Both are verified by real-child tests; this module does
not claim a tree was reaped merely because the direct child exited.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Mapping, Sequence

_DEFAULT_CAPTURE_BYTES = 64 * 1024
_READ_CHUNK = 8192
_CREATE_NO_WINDOW = 0x08000000
_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """Bounded result of one one-shot child."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool
    cancelled: bool
    stdout_truncated: bool
    stderr_truncated: bool
    duration_ms: int
    argv: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return (
            self.returncode == 0
            and not self.timed_out
            and not self.cancelled
            and not self.stdout_truncated
            and not self.stderr_truncated
        )

    def stdout_text(self) -> str:
        return self.stdout.decode("utf-8", "replace")

    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", "replace")


class _Capture:
    def __init__(self, limit: int) -> None:
        self.limit = max(0, limit)
        self.data = bytearray()
        self.total = 0
        self.error: str | None = None

    @property
    def truncated(self) -> bool:
        return self.total > len(self.data)


def _drain(pipe: object, capture: _Capture) -> None:
    """Reads until EOF, retaining at most the configured prefix."""
    try:
        while True:
            chunk = pipe.read(_READ_CHUNK)  # type: ignore[attr-defined]
            if not chunk:
                return
            capture.total += len(chunk)
            room = capture.limit - len(capture.data)
            if room > 0:
                capture.data.extend(chunk[:room])
    except (OSError, ValueError) as exc:
        capture.error = str(exc)


def _spawn_flags() -> int:
    if os.name == "nt":
        return _CREATE_NO_WINDOW
    return 0


def _terminate_tree(proc: subprocess.Popen[bytes]) -> None:
    """Terminates the child and its descendants, then waits for the direct child."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        taskkill = shutil.which("taskkill") or os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe"
        )
        if os.path.isfile(taskkill):
            try:
                subprocess.run(
                    [taskkill, "/F", "/T", "/PID", str(proc.pid)],
                    check=False,
                    capture_output=True,
                    timeout=15,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        if proc.poll() is None:
            proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def pid_alive(pid: int) -> bool:
    """Best-effort OS-level existence check used by real-child tests."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # A process we cannot open may still exist (access denied). Treat an
        # explicit invalid-parameter as dead, everything else as alive.
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER
    try:
        code = ctypes.c_ulong(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)



_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JobBasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_ulonglong),
        ("PerJobUserTimeLimit", ctypes.c_ulonglong),
        ("LimitFlags", ctypes.c_ulong),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_ulong),
        ("SchedulingClass", ctypes.c_ulong),
    ]


class _JobExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_job_windows() -> int | None:
    """Creates a kill-on-close job so a descendant cannot outlive the parent."""
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return None
    info = _JobExtendedLimits()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    configured = kernel32.SetInformationJobObject(
        ctypes.c_void_p(handle),
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not configured:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return None
    return int(handle)


def _assign_job_windows(job: int, process_handle: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(process_handle))


def _close_job_windows(job: int) -> None:
    """Closing a kill-on-close job terminates every process still in it."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle(ctypes.c_void_p(job))


def run_one_shot(
    argv: Sequence[str],
    *,
    stdin: bytes = b"",
    timeout_s: float,
    capture_limit: int = _DEFAULT_CAPTURE_BYTES,
    env: Mapping[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    cancel_event: threading.Event | None = None,
) -> ProcessResult:
    """Runs one child, never a shell, and returns a classified bounded result."""
    if not argv:
        raise ValueError("argv must not be empty")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")

    start = time.monotonic()
    job = _create_job_windows()
    creationflags = _spawn_flags()
    if os.name == "nt":
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=dict(env) if env is not None else None,
            creationflags=creationflags,
        )
    else:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=dict(env) if env is not None else None,
            start_new_session=True,
        )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    if job is not None:
        _assign_job_windows(job, int(proc._handle))  # type: ignore[attr-defined]

    out_capture = _Capture(capture_limit)
    err_capture = _Capture(capture_limit)
    out_thread = threading.Thread(
        target=_drain, args=(proc.stdout, out_capture), name="mt5-stdout", daemon=True
    )
    err_thread = threading.Thread(
        target=_drain, args=(proc.stderr, err_capture), name="mt5-stderr", daemon=True
    )
    out_thread.start()
    err_thread.start()

    try:
        if stdin:
            proc.stdin.write(stdin)
        proc.stdin.close()
    except (BrokenPipeError, OSError, ValueError):
        pass

    timed_out = False
    cancelled = False
    deadline = start + timeout_s
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        if time.monotonic() >= deadline:
            timed_out = True
            break
        time.sleep(0.01)

    if timed_out or cancelled:
        _terminate_tree(proc)
    else:
        try:
            proc.wait(timeout=max(0.1, deadline - time.monotonic() + 1.0))
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_tree(proc)

    # A direct child may exit while a grandchild still holds the pipes (the
    # D-43 shape). Closing the kill-on-close job / group cleans that up even
    # though the direct child is already gone.
    if job is not None:
        _close_job_windows(job)
    elif os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    out_thread.join(timeout=5.0)
    err_thread.join(timeout=5.0)
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        try:
            pipe.close()
        except (OSError, ValueError):
            pass

    return ProcessResult(
        returncode=proc.poll(),
        stdout=bytes(out_capture.data),
        stderr=bytes(err_capture.data),
        timed_out=timed_out,
        cancelled=cancelled,
        stdout_truncated=out_capture.truncated,
        stderr_truncated=err_capture.truncated,
        duration_ms=int((time.monotonic() - start) * 1000),
        argv=tuple(argv),
    )
