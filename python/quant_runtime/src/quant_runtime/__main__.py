"""Command line entry point for the Python runtime.

The runtime is a client of the engine, so its job in M0 is narrow and honest:
verify the connection, report health, and expose the streaming path that later
phases will build on. It deliberately has no trading surface.

Usage::

    python -m quant_runtime --target 127.0.0.1:50051 check
    python -m quant_runtime --target 127.0.0.1:50051 stream --max-events 3
    python -m quant_runtime worker --heartbeat-interval-ms 1000

The ``worker`` subcommand is dispatched **before** any transport import, at the
top of :func:`main`. It has to be: the worker's contract is that it does not
import ``grpc`` (ADR-0015 section 4), and importing the client module pulls in
the whole transport stack. Dispatching early is what makes the contract true
rather than aspirational.
"""

from __future__ import annotations

import argparse
import json
import sys

WORKER_SUBCOMMAND = "worker"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-runtime",
        description="Quant Platform Python runtime (M0: connectivity only, no trading).",
    )
    parser.add_argument(
        "--target",
        default="127.0.0.1:50051",
        help="engine gRPC endpoint, host:port (default: %(default)s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="per-call deadline in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit machine-readable JSON instead of human text",
    )

    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="version, handshake and health in one shot")
    commands.add_parser("version", help="print the engine's identity")
    commands.add_parser(
        "worker",
        help="run as a supervised worker speaking JSONL over stdin/stdout",
        description=(
            "Run as a supervised worker. Speaks the JSONL stdio protocol from "
            "ADR-0015 section 4 and does not connect to the engine (that is M4)."
        ),
    )

    stream = commands.add_parser("stream", help="stream health frames")
    stream.add_argument(
        "--max-events",
        type=int,
        default=3,
        help="frames to read before stopping, 0 for open-ended (default: %(default)s)",
    )
    stream.add_argument(
        "--interval-ms",
        type=int,
        default=100,
        help="server-side delay between frames (default: %(default)s)",
    )
    return parser


def _cmd_check(client: SystemClient, as_json: bool) -> int:
    """Runs the full readiness probe a supervisor would use."""
    from quant_runtime.client import PROTOCOL_VERSION

    info = client.get_version()
    handshake = client.negotiate()
    health = client.get_health()
    latency = client.ping()

    compatible = handshake.compatible
    healthy = health.is_usable
    payload = {
        "ok": compatible and healthy,
        "server": info.describe(),
        "protocol": {
            "client": str(PROTOCOL_VERSION),
            "server": str(handshake.protocol),
            "compatible": compatible,
        },
        "health": {
            "status": health.status.name,
            "components": [
                {"component": c.component, "status": c.status.name, "detail": c.detail}
                for c in health.components
            ],
        },
        "latency_ms": round(latency, 3),
    }

    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"server      {payload['server']}")
        print(
            f"protocol    client {payload['protocol']['client']} "
            f"/ server {payload['protocol']['server']} "
            f"-> {'compatible' if compatible else 'MISMATCH'}"
        )
        print(f"health      {health.status.name}")
        for component in health.components:
            print(f"            {component}")
        print(f"latency     {latency:.2f} ms")
    return 0 if payload["ok"] else 1


def _cmd_version(client: SystemClient, as_json: bool) -> int:
    """Prints the engine's identity."""
    info = client.get_version()
    if as_json:
        print(
            json.dumps(
                {
                    "version": str(info.version),
                    "protocol": str(info.protocol),
                    "platform": info.platform,
                    "edition": info.edition,
                    "started_at": info.started_at,
                },
                indent=2,
            )
        )
    else:
        print(info.describe())
    return 0


def _cmd_stream(client: SystemClient, max_events: int, interval_ms: int, as_json: bool) -> int:
    """Reads health frames until the engine ends the stream."""
    seen = 0
    for event in client.stream_health(max_events=max_events, interval_ms=interval_ms):
        seen += 1
        if as_json:
            print(
                json.dumps(
                    {
                        "sequence": event.sequence,
                        "status": event.status.name,
                        "components": [str(c) for c in event.components],
                    }
                )
            )
        else:
            print(f"{event.sequence:>4}  {event.status.name}")
    if seen == 0:
        print("stream ended without a frame", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parses arguments, runs one command, returns a process exit code.

    The worker branch runs first and returns before any transport module is
    imported, so ``python -m quant_runtime worker`` never loads ``grpc``.
    """
    raw = list(sys.argv[1:] if argv is None else argv)

    # Dispatched on the *first* argument only. A membership test would also fire
    # on `--target worker`, which is a legitimate value for the client parser.
    if raw and raw[0] == WORKER_SUBCOMMAND:
        from quant_runtime import worker as worker_module

        # argparse handles --help itself by raising SystemExit; nothing to do
        # here but hand it the untouched tail.
        return worker_module.main(raw[1:])

    from quant_runtime.client import SystemClient
    from quant_runtime.errors import EngineError
    from quant_runtime.transport import ChannelConfig, EngineChannel

    args = _build_parser().parse_args(raw)
    config = ChannelConfig(target=args.target, timeout=args.timeout)

    try:
        with EngineChannel(config) as channel:
            client = SystemClient(channel)
            if args.command == "check":
                return _cmd_check(client, args.json)
            if args.command == "version":
                return _cmd_version(client, args.json)
            return _cmd_stream(client, args.max_events, args.interval_ms, args.json)
    except EngineError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
