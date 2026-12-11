"""The supervised worker process: JSONL over stdin/stdout, and nothing else.

This is the Python half of the M3 supervision loop. It is started by the Rust
supervisor, greets it with ``hello``, beats while it is alive, says ``bye`` when
told to stop, and exits. **It does not connect to the engine.** That is
deliberate: M3 is about getting process lifecycle right, and a worker that also
talked to the engine would make a lifecycle failure indistinguishable from a
transport failure. Engine connectivity is M4.

Why the I/O looks the way it does -- each point was measured on this host
before it was written down, and each would otherwise be a silent defect:

* **Written through ``stdout.buffer``, not ``stdout``.** In text mode Windows
  turns ``\\n`` into ``\\r\\n``, so a supervisor splitting on ``\\n`` would get a
  trailing ``\\r`` on every line and any ``endswith("\\n")`` check would be
  wrong. Bytes in, bytes out.
* **Flushed after every line.** A piped ``stdout`` is block-buffered, so an
  unflushed ``hello`` would strand until process exit and the supervisor's
  handshake would time out with no visible cause.
* **ASCII only** (see :mod:`quant_runtime.protocol`). This host's stdout
  encoding is ``gbk``; a non-ASCII ``detail`` would raise ``UnicodeEncodeError``
  on the only channel the worker has.

Shutdown has two paths that are deliberately **not** symmetric:

* ``stop`` on stdin  -> write ``bye``, exit ``0``.
* stdin EOF          -> no ``bye``, exit ``0``. The supervisor is gone, so
  there is nobody to read a farewell and the write might hit a closed pipe.
  Exiting non-zero here would also make the supervisor read its own shutdown as
  a worker crash and start restarting.
"""

from __future__ import annotations

import contextlib
import sys
import threading
from datetime import UTC, datetime
from typing import BinaryIO, Final

from quant_runtime import protocol

#: Chunk size for stdin reads. The reader never buffers more than
#: :data:`quant_runtime.protocol.MAX_LINE_BYTES` plus one chunk, so a single
#: oversized write cannot exhaust memory.
READ_CHUNK_BYTES: Final[int] = 4096

#: Returned by :meth:`LineReader.read_line` for a line that exceeded the bound.
#: A distinct sentinel rather than ``None``, because ``None`` already means EOF
#: and conflating "discarded an oversize line" with "input ended" would stop the
#: worker on a recoverable condition.
OVERSIZE: Final[object] = object()


class LineReader:
    """Splits a binary stream into lines, discarding any line over the bound.

    The bound is enforced while reading rather than after, so an oversized line
    never fully materialises in memory. Once a line exceeds the bound the reader
    enters a *contaminated* state and drains bytes until the next newline, then
    resynchronises.

    That drain is the part that matters. Discarding only the bytes already read
    and then parsing the remainder would turn one oversized line into a stream
    of plausible-looking garbage -- worse than crashing, because the garbage
    looks valid and could contain a forged command.
    """

    def __init__(self, stream: BinaryIO, max_bytes: int = protocol.MAX_LINE_BYTES) -> None:
        self._stream = stream
        self._max = max_bytes
        self._buffer = bytearray()
        self._contaminated = False

    @property
    def contaminated(self) -> bool:
        """Whether the reader is currently draining an oversized line."""
        return self._contaminated

    def _read_chunk(self) -> bytes:
        """Return whatever the stream has, without waiting for a full chunk.

        ``BufferedReader.read(n)`` waits until *n* bytes or EOF. A short
        ``stop`` line therefore sits in the buffer until the supervisor closes
        stdin or sends enough padding -- neither of which the shutdown
        protocol does. ``read1(n)`` returns as soon as at least one byte is
        available. Unbuffered streams (``FileIO``, ``BytesIO``) have no
        ``read1``, and their ``read(n)`` already returns what is available.
        """
        read1 = getattr(self._stream, "read1", None)
        if read1 is not None:
            return read1(READ_CHUNK_BYTES)
        return self._stream.read(READ_CHUNK_BYTES)

    def read_line(self) -> bytes | object | None:
        """Return the next line, :data:`OVERSIZE`, or ``None`` at EOF.

        The returned line carries no trailing newline, and no trailing ``\\r``
        is stripped here: :func:`quant_runtime.protocol.parse_command` handles
        that, so the rule about newlines lives in exactly one place.

        Order matters. The bound is checked **before** looking for a newline,
        because a chunk read can deliver a complete oversized line and its
        newline at once; testing for the newline first would return that line in
        full and the bound would never fire.
        """
        while True:
            if self._contaminated:
                # Drain to the end of the discarded line. Whatever is in the
                # buffer now belongs to a line we already refused to parse, so
                # the newline is the only thing worth looking for.
                newline = self._buffer.find(b"\n")
                if newline >= 0:
                    del self._buffer[: newline + 1]
                    self._contaminated = False
                    return OVERSIZE
                self._buffer.clear()
            else:
                newline = self._buffer.find(b"\n")
                if newline >= 0:
                    line = bytes(self._buffer[:newline])
                    del self._buffer[: newline + 1]
                    if len(line) > self._max:
                        # A newline-terminated line that is simply too long.
                        return OVERSIZE
                    return line

                if len(self._buffer) > self._max:
                    # Over the bound with no newline in sight: remember that
                    # the rest of this line is forfeit and stop accumulating.
                    self._contaminated = True
                    self._buffer.clear()

            chunk = self._read_chunk()
            if not chunk:
                if self._contaminated:
                    self._contaminated = False
                    return OVERSIZE
                if self._buffer:
                    tail = bytes(self._buffer)
                    self._buffer.clear()
                    return tail if len(tail) <= self._max else OVERSIZE
                return None

            self._buffer.extend(chunk)


def _utc_now() -> str:
    """Return an ISO-8601 UTC timestamp with a ``Z`` suffix.

    This value is informational only. The supervisor judges liveness by arrival
    time (ADR-0015 section 4), so a worker with a skewed clock still reports
    correctly.
    """
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def run(
    *,
    in_stream: BinaryIO,
    out_stream: BinaryIO,
    heartbeat_interval_ms: int,
    version: str,
    pid: int,
) -> int:
    """Run the worker protocol until ``stop`` or EOF, returning an exit code.

    Reading and beating run on separate threads on purpose. A single-threaded
    loop would have to choose between blocking on stdin and beating on time, and
    whichever it chose, the other would be wrong: a beat blocked behind a quiet
    stdin would look like a stalled worker.

    The heartbeat wait uses :meth:`threading.Event.wait` rather than
    ``time.sleep``. That is not a micro-optimisation -- with a 5000 ms shutdown
    grace and a 3000 ms beat, a sleeping loop would make actual shutdown time
    vary between 5 s and 8 s for no reason.
    """
    interval_s = heartbeat_interval_ms / 1000.0
    write_lock = threading.Lock()

    stop_requested = threading.Event()
    input_closed = threading.Event()
    shutdown = threading.Event()

    def emit(payload: bytes) -> bool:
        """Write one line under the lock. False if the pipe is gone."""
        with write_lock:
            try:
                out_stream.write(payload)
                out_stream.flush()
            except (BrokenPipeError, OSError, ValueError):
                return False
        return True

    def read_loop() -> None:
        reader = LineReader(in_stream)
        try:
            while not shutdown.is_set():
                line = reader.read_line()
                if line is None:
                    input_closed.set()
                    shutdown.set()
                    return
                if line is OVERSIZE:
                    # A discarded line is not a command and not fatal; keep
                    # reading so a later `stop` still lands.
                    continue
                assert isinstance(line, bytes)
                if protocol.parse_command(line) == protocol.CMD_STOP:
                    stop_requested.set()
                    shutdown.set()
                    return
        except (OSError, ValueError):
            # The input pipe died under us. Treat it exactly like EOF.
            input_closed.set()
            shutdown.set()

    reader_thread = threading.Thread(
        target=read_loop, name="quant-worker-stdin", daemon=True
    )
    reader_thread.start()

    if not emit(protocol.hello(pid=pid, version=version)):
        return 0

    seq = 0
    while True:
        # Waits for one beat or for a shutdown signal, whichever comes first.
        if shutdown.wait(interval_s):
            break
        seq += 1
        if not emit(protocol.heartbeat(seq=seq, at=_utc_now())):
            # Nobody is listening any more; do not manufacture a `bye`.
            return 0

    if stop_requested.is_set():
        emit(protocol.bye("shutdown requested"))
    elif input_closed.is_set():
        # Deliberately silent: the reader is gone, so a write is pointless and
        # may fail. Exit code stays 0 so the supervisor does not read its own
        # shutdown as a crash.
        pass

    # Give the reader a moment to observe the shutdown flag before the process
    # tears the threads down; daemon threads make this cosmetic, but it keeps
    # the exit ordering obvious in a debugger.
    reader_thread.join(timeout=0.05)
    return 0


def main(
    argv: list[str] | None = None,
    *,
    in_stream: BinaryIO | None = None,
    out_stream: BinaryIO | None = None,
) -> int:
    """Parse the worker's own arguments and run it.

    Kept separate from :func:`run` so tests can drive the loop with in-memory
    streams and never spawn a subprocess.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="quant-runtime worker",
        description=(
            "Supervised worker speaking the JSONL stdio protocol "
            "(ADR-0015 section 4). This process does not connect to the "
            "engine; that is M4."
        ),
    )
    parser.add_argument(
        "--heartbeat-interval-ms",
        type=int,
        default=1000,
        help="milliseconds between heartbeats (default: %(default)s)",
    )
    parser.add_argument(
        "--version",
        default="0.1.0",
        help="version reported in the hello line (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    if args.heartbeat_interval_ms <= 0:
        parser.error("--heartbeat-interval-ms must be positive")

    return run(
        in_stream=in_stream if in_stream is not None else sys.stdin.buffer,
        out_stream=out_stream if out_stream is not None else sys.stdout.buffer,
        heartbeat_interval_ms=args.heartbeat_interval_ms,
        version=args.version,
        pid=__import__("os").getpid(),
    )


if __name__ == "__main__":  # pragma: no cover - exercised via `python -m`
    with contextlib.suppress(BrokenPipeError):
        raise SystemExit(main())
