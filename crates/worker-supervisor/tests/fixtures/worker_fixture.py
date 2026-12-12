#!/usr/bin/env python3
"""Protocol fixture for worker-supervisor real-process tests.

The fixture is intentionally dumb: it exposes the handshake and the few
malformed shapes the supervisor must reject, and it writes its own pid before
any mode that can hang so the test can prove the child was reaped.
"""

import json
import os
import sys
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

    print("unknown fixture mode: " + mode, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
