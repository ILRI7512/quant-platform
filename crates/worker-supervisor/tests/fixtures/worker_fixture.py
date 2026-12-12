#!/usr/bin/env python3
"""Protocol fixture for worker-supervisor real-process tests.

The fixture is intentionally dumb: it exposes the handshake and the few
malformed shapes the supervisor must reject, and it writes its own pid before
any mode that can hang so the test can prove the child was reaped.
"""

import json
import os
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

    print("unknown fixture mode: " + mode, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
