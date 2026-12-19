"""Export a bounded XAUUSDm replay on stdout, without a terminal or calendar.

Use --demo for a disposable fixture. Only --root with --from and --to reads
an existing Store. No staging, maintenance or lock operation runs on that root.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from dataclasses import replace
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

from .contract import SCHEMA_VERSION, SOURCE, SUPPORTED_SYMBOL, Bar
from .errors import DataError, DataErrorCode
from .quality_time import parse_quality_utc_ms, validate_quality_ms
from .staging import stage_bars
from .store import StorePaths, import_staging_file, validate_manifest_files
from .store_manifest import parse_manifest_bytes
from .timeframes import DAY_MS, MINUTE_MS, TIMEFRAME_ORDER, floor_to_timeframe, timeframe_ms

_START = parse_quality_utc_ms("2026-11-29T00:00:00Z")
_END = _START + 4 * DAY_MS
_GAP = parse_quality_utc_ms("2026-11-30T19:17:00Z")
_JS_INTEGER_MAX = 2**53 - 1


def _demo_minutes() -> list[Bar]:
    """Deterministic cents, with four-hour trends and varying intraday activity."""
    rng = random.Random(20261129)
    levels = (
        2632, 2639, 2636, 2641, 2650, 2647, 2654,
        2658, 2648, 2651, 2638, 2633, 2639,
        2636, 2647, 2651, 2660, 2656, 2664,
        2658, 2662, 2655, 2664, 2674, 2670,
    )
    close = levels[0] * 100
    minutes = []
    for i, t in enumerate(range(_START, _END, MINUTE_MS)):
        block, offset = divmod(i, 240)
        move = (levels[block + 1] - levels[block]) * 100
        target = levels[block] * 100 + move * (offset + 1) / 240
        activity = (13, 16, 22, 34, 28, 19)[block % 6]
        opening = close
        shock = sum(rng.random() for _ in range(4)) - 2
        close += round((target - opening) / 45 + activity * shock)
        high = max(opening, close) + round(rng.random() * activity)
        low = min(opening, close) - round(rng.random() * activity)
        ticks = round(activity * (2 + 6 * rng.random()) + (high - low) * 1.5)
        if _GAP <= t < _GAP + 3 * MINUTE_MS:
            continue
        # This isolated fixture exercises the same schema as Store tests. No
        # missing bar is filled. The exported dataset is labelled kind=demo.
        minutes.append(Bar(
            schema_version=SCHEMA_VERSION, source=SOURCE, symbol=SUPPORTED_SYMBOL,
            timeframe="M1", timestamp=t, close_time=t + MINUTE_MS,
            open=opening / 100, high=high / 100, low=low / 100, close=close / 100,
            tick_volume=ticks, real_volume=0, spread_points=None,
            synthetic=False, ingest_time=_END,
        ))
    return minutes


def _aggregate(minutes: list[Bar], timeframe: str) -> list[Bar]:
    step = timeframe_ms(timeframe)
    result = []
    for start, group in groupby(minutes, lambda bar: floor_to_timeframe(bar.timestamp, timeframe)):
        bucket = list(group)
        if len(bucket) != step // MINUTE_MS:
            continue
        result.append(replace(
            bucket[0], timeframe=timeframe, close_time=start + step,
            high=max(b.high for b in bucket), low=min(b.low for b in bucket),
            close=bucket[-1].close, tick_volume=sum(b.tick_volume for b in bucket),
        ))
    return result


def _demo() -> bytes:
    with TemporaryDirectory(prefix="quant-replay-demo-") as directory:
        root = Path(directory)
        minutes = _demo_minutes()
        for tf in TIMEFRAME_ORDER:
            staged = stage_bars(
                minutes if tf == "M1" else _aggregate(minutes, tf),
                root=root, timeframe=tf, requested_from=_START, requested_to=_END,
            )
            import_staging_file(staged, root=root, timeframe=tf, command="replay-demo")
        return _export(root, _START, _END, kind="demo")


def _series(paths: StorePaths, raw: bytes, start: int, end: int) -> dict:
    manifest = parse_manifest_bytes(raw)
    dataset = validate_manifest_files(paths, manifest)
    if manifest.manifest_revision > _JS_INTEGER_MAX:
        raise DataError(DataErrorCode.MANIFEST_INVALID, "revision exceeds safe JSON integer range")
    rows = []
    for month in manifest.months:
        # Enumerate before slicing so row numbers reference the original Parquet.
        for index, bar in enumerate(dataset.bars_by_month[month.month]):
            if bar.timestamp < start or bar.close_time > end:
                continue
            if bar.tick_volume > _JS_INTEGER_MAX:
                raise DataError(DataErrorCode.INVALID_BAR, "tick volume exceeds safe JSON integer range")
            rows.append([
                bar.timestamp, bar.open, bar.high, bar.low, bar.close,
                bar.tick_volume, month.path, index,
            ])
    if paths.timeframe == "M1" and not rows:
        raise DataError(DataErrorCode.EMPTY_RESULT, "window has no closed M1 bars")
    return {"revision": manifest.manifest_revision, "rows": rows}


def _export(root: Path, start: int, end: int, *, kind: str) -> bytes:
    # Pin all five commit points before validating any files, then detect a
    # concurrent Store update without acquiring a lock or changing the Store.
    datasets = [StorePaths(root, timeframe=tf) for tf in TIMEFRAME_ORDER]
    manifests = {paths: paths.manifest_path.read_bytes() for paths in datasets}
    series = {
        paths.timeframe: _series(paths, raw, start, end)
        for paths, raw in manifests.items()
    }
    if any(paths.manifest_path.read_bytes() != raw for paths, raw in manifests.items()):
        raise DataError(DataErrorCode.FILE_INTEGRITY, "Store changed during replay export")
    payload = json.dumps({
        "version": 1, "symbol": SUPPORTED_SYMBOL, "kind": kind,
        "from": start, "to": end, "series": series,
    }, allow_nan=False, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return json.dumps({"sha256": digest, "payload": payload}, separators=(",", ":")).encode("utf-8")


def _bound(text: str) -> int:
    if text.isascii() and text.isdecimal():
        return validate_quality_ms(int(text))
    return parse_quality_utc_ms(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="generate a temporary deterministic fixture")
    mode.add_argument("--root", help="local Store root containing market/ (read only)")
    parser.add_argument("--from", dest="start", help="inclusive ISO timestamp with offset or epoch ms")
    parser.add_argument("--to", dest="end", help="exclusive end, minute aligned, maximum 31 days")
    args = parser.parse_args(argv)
    try:
        if args.demo:
            if args.start is not None or args.end is not None:
                parser.error("--demo uses a fixed window")
            result = _demo()
        else:
            if not args.root.strip() or not args.start or not args.end:
                parser.error("an explicit --root, --from and --to are required")
            if args.root.replace("\\", "/").startswith("//") or "://" in args.root:
                parser.error("use a local Store directory")
            start, end = _bound(args.start), _bound(args.end)
            if (
                start < 0 or not 0 < end - start <= 31 * DAY_MS
                or start % MINUTE_MS or end % MINUTE_MS
            ):
                parser.error("expected an increasing, minute-aligned window of at most 31 days")
            result = _export(Path(args.root), start, end, kind="snapshot")
    except DataError as exc:
        print(exc, file=sys.stderr)
        return exc.exit_code
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        print("Cannot read or validate the offline Store", file=sys.stderr)
        return 6
    sys.stdout.buffer.write(result + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
