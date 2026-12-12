#!/usr/bin/env python3
"""Protocol fixture for worker-supervisor real-process tests.

The fixture is intentionally dumb: it exposes the handshake and the few
malformed shapes the supervisor must reject, and it writes its own pid before
any mode that can hang so the test can prove the child was reaped.
"""

import json
import os
import subprocess
import sys
import threading
import time


def hello() -> None:
    print(
        json.dumps(
            {
                "type": "hello",
                "protocol": 1,
                "worker": "fixture",
                "version": "0.1",
                "pid": os.getpid(),
            }
        ),
        flush=True,
    )


def write_pid(path: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()))


def emit(payload: dict) -> None:
    print(json.dumps(payload), flush=True)


def beat(seq: int) -> None:
    emit(
        {
            "type": "heartbeat",
            "seq": seq,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "status": "ok",
            "detail": "fixture",
        }
    )


def watch_stop() -> threading.Event:
    stopped = threading.Event()

    def reader() -> None:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("type") == "stop":
                stopped.set()
                return
        stopped.set()

    threading.Thread(target=reader, daemon=True).start()
    return stopped


def wait_for_stop() -> None:
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if message.get("type") == "stop":
            return


def heartbeat_loop(pause_after: int, pause_ms: int) -> None:
    stopped = watch_stop()
    seq = 0
    while not stopped.is_set():
        beat(seq)
        seq += 1
        if pause_after and seq == pause_after:
            time.sleep(pause_ms / 1000.0)
        time.sleep(0.05)
    emit({"type": "bye", "reason": "stop requested"})

def write_json(payload: dict, lock=None) -> None:
    data = json.dumps(payload)
    try:
        if lock is None:
            print(data, flush=True)
        else:
            with lock:
                print(data, flush=True)
    except (BrokenPipeError, OSError):
        raise SystemExit(0)


def write_stderr_line(text: str) -> None:
    try:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()
    except (BrokenPipeError, OSError):
        raise SystemExit(0)


def log_stream(stream: str, total_bytes: int, line_bytes: int, beat: bool) -> None:
    hello()
    stopped = threading.Event()
    lock = threading.Lock()

    if beat:
        def beats() -> None:
            seq = 0
            while not stopped.is_set():
                write_json(
                    {
                        "type": "heartbeat",
                        "seq": seq,
                        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "status": "ok",
                        "detail": "fixture",
                    },
                    lock,
                )
                seq += 1
                time.sleep(0.05)

        threading.Thread(target=beats, daemon=True).start()

    message = "x" * max(1, line_bytes)
    payload = {"type": "log", "level": "info", "message": message}
    stdout_line = len(json.dumps(payload)) + 1
    stdout_count = max(1, (total_bytes + stdout_line - 1) // stdout_line)
    stderr_chunk = "x" * max(1, line_bytes - 1)
    stderr_line_bytes = len(stderr_chunk) + 1
    stderr_count = max(1, (total_bytes + stderr_line_bytes - 1) // stderr_line_bytes)

    def stdout_writer() -> None:
        for _ in range(stdout_count):
            if stopped.is_set():
                break
            write_json(payload, lock)

    def stderr_writer() -> None:
        for _ in range(stderr_count):
            if stopped.is_set():
                break
            write_stderr_line(stderr_chunk)

    if stream == "stdout":
        stdout_writer()
    elif stream == "stderr":
        stderr_writer()
    else:
        first = threading.Thread(target=stdout_writer)
        second = threading.Thread(target=stderr_writer)
        first.start()
        second.start()
        first.join()
        second.join()

    time.sleep(0.3)
    stopped.set()
    write_json({"type": "bye", "reason": "fixture complete"}, lock)


def log_flood(stream: str, line_bytes: int, beat: bool) -> None:
    hello()
    stopped = watch_stop()
    lock = threading.Lock()

    if beat:
        def beats() -> None:
            seq = 0
            while not stopped.is_set():
                write_json(
                    {
                        "type": "heartbeat",
                        "seq": seq,
                        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "status": "ok",
                        "detail": "fixture",
                    },
                    lock,
                )
                seq += 1
                time.sleep(0.02)

        threading.Thread(target=beats, daemon=True).start()

    message = "x" * max(1, line_bytes)
    payload = {"type": "log", "level": "info", "message": message}
    stderr_chunk = "x" * max(1, line_bytes - 1)
    while not stopped.is_set():
        if stream in ("stdout", "both"):
            write_json(payload, lock)
        if stream in ("stderr", "both"):
            write_stderr_line(stderr_chunk)
    write_json({"type": "bye", "reason": "stop requested"}, lock)


def log_long_line(stream: str, line_bytes: int) -> None:
    hello()
    payload = "x" * max(1, line_bytes)
    if stream == "stdout":
        try:
            sys.stdout.write(payload + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, OSError):
            return
    else:
        write_stderr_line(payload)
    time.sleep(0.1)
    heartbeat_loop(0, 0)


def main() -> None:
    mode = sys.argv[1]
    output = sys.argv[2] if len(sys.argv) > 2 else None

    if mode == "hello":
        hello()
        time.sleep(0.1)
        return

    if mode == "silent":
        write_pid(output)
        time.sleep(60)
        return

    if mode in ("malformed", "wrong_type", "wrong_protocol"):
        write_pid(output)
        if mode == "malformed":
            print("{not json", flush=True)
        elif mode == "wrong_type":
            print(json.dumps({"type": "heartbeat", "protocol": 1}), flush=True)
        else:
            print(json.dumps({"type": "hello", "protocol": 2}), flush=True)
        return

    if mode == "env":
        with open(output, "w", encoding="utf-8") as handle:
            json.dump(dict(os.environ), handle)
        hello()
        time.sleep(0.2)
        return

    if mode == "args":
        with open(output, "w", encoding="utf-8") as handle:
            json.dump(sys.argv[3:], handle)
        hello()
        time.sleep(0.2)
        return


    if mode == "log-stream":
        stream = sys.argv[3]
        total_bytes = int(sys.argv[4])
        line_bytes = int(sys.argv[5])
        beat = len(sys.argv) > 6 and sys.argv[6] == "beat"
        log_stream(stream, total_bytes, line_bytes, beat)
        return

    if mode == "log-flood":
        stream = sys.argv[3]
        line_bytes = int(sys.argv[4])
        beat = len(sys.argv) > 5 and sys.argv[5] == "beat"
        log_flood(stream, line_bytes, beat)
        return

    if mode == "log-long-line":
        stream = sys.argv[3]
        line_bytes = int(sys.argv[4])
        log_long_line(stream, line_bytes)
        return

    if mode == "heartbeat":
        write_pid(output)
        pause_after = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        pause_ms = int(sys.argv[4]) if len(sys.argv) > 4 else 0
        hello()
        heartbeat_loop(pause_after, pause_ms)
        return

    if mode == "exit-after":
        hello()
        delay_ms = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        code = int(sys.argv[4]) if len(sys.argv) > 4 else 0
        time.sleep(delay_ms / 1000.0)
        sys.exit(code)

    if mode == "ignore-stop":
        write_pid(output)
        hello()
        time.sleep(60)
        return

    if mode == "exit-on-stop":
        write_pid(output)
        hello()
        wait_for_stop()
        delay_ms = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        time.sleep(delay_ms / 1000.0)
        emit({"type": "bye", "reason": "stop requested"})
        return

    if mode == "beat-during-stop":
        write_pid(output)
        hello()
        wait_for_stop()
        late_ms = int(sys.argv[3]) if len(sys.argv) > 3 else 200
        deadline = time.monotonic() + late_ms / 1000.0
        seq = 0
        while time.monotonic() < deadline:
            beat(seq)
            seq += 1
            time.sleep(0.03)
        emit({"type": "bye", "reason": "stop requested"})
        return

    if mode == "eof-exit":
        write_pid(output)
        hello()
        os.close(sys.stdout.fileno())
        time.sleep(0.05)
        return

    if mode == "eof-live":
        write_pid(output)
        hello()
        os.close(sys.stdout.fileno())
        time.sleep(60)
        return

    if mode == "invalid":
        write_pid(output)
        hello()
        print("{not json", flush=True)
        time.sleep(60)
        return

    if mode == "orphan-pipes":
        # D-43 real-pipe injection: start a grandchild that inherits both
        # pipes, report its pid, then exit. The pipes stay open after this
        # process is reaped, so both readers outlive the READER_SETTLE_GRACE
        # and take the abort path for real. The grandchild exits on its own,
        # and the test kills it as soon as it has observed the abort.
        holder = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=sys.stdout,
            stderr=sys.stderr,
        )
        with open(output, "w", encoding="utf-8") as handle:
            handle.write(str(holder.pid))
        hello()
        return

    print("unknown fixture mode: " + mode, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
