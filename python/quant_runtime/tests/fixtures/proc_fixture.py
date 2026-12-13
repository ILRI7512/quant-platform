"""Real subprocess fixture for data/proc.py tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "exit0"
    if mode == "exit0":
        print(json.dumps({"mode": mode, "pid": os.getpid()}))
        print("stderr noise", file=sys.stderr)
        return 0
    if mode == "exit7":
        print("stdout before failure")
        print("deliberate failure", file=sys.stderr)
        return 7
    if mode == "sleep":
        time.sleep(30)
        return 0
    if mode == "tree":
        child = subprocess.Popen(
            [sys.executable, __file__, "sleep"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print(json.dumps({"mode": mode, "pid": os.getpid(), "grandchild": child.pid}), flush=True)
        time.sleep(30)
        return 0
    if mode == "noisy":
        chunk = b"x" * 8192
        for _ in range(128):
            os.write(1, chunk)
            os.write(2, chunk)
        return 0
    if mode == "hold-pipes":
        child = subprocess.Popen(
            [sys.executable, __file__, "sleep"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        print(json.dumps({"grandchild": child.pid}), flush=True)
        return 0
    raise SystemExit(f"unknown mode {mode}")


if __name__ == "__main__":
    raise SystemExit(main())
