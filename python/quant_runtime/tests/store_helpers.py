"""Shared deterministic fixtures for the A2-1 store tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

from quant_runtime.data.contract import (
    SOURCE,
    SUPPORTED_SYMBOL,
    Bar,
    dataset_content_hash,
    iso_utc,
)
from quant_runtime.data.staging import stage_bars, staging_path
from quant_runtime.data.store import StorePaths
from quant_runtime.data.timeframes import timeframe_ms

BASE = 1_767_225_600_000  # 2026-01-01T00:00:00Z
MONTH_MS = 31 * 24 * 3_600_000


def bar(
    timestamp: int,
    *,
    timeframe: str = "M1",
    close: float = 2001.0,
    ingest_time: int | None = None,
) -> Bar:
    return Bar(
        schema_version=1,
        source=SOURCE,
        symbol=SUPPORTED_SYMBOL,
        timeframe=timeframe,
        timestamp=timestamp,
        close_time=timestamp + timeframe_ms(timeframe),
        open=2000.0,
        high=max(2000.0, close) + 2.0,
        low=min(2000.0, close) - 2.0,
        close=close,
        tick_volume=10,
        real_volume=2,
        spread_points=20,
        synthetic=False,
        ingest_time=ingest_time if ingest_time is not None else timestamp + 5_000,
    )


def bars(count: int = 3, *, timeframe: str = "M1", start: int = BASE) -> list[Bar]:
    step = timeframe_ms(timeframe)
    return [bar(start + index * step, timeframe=timeframe) for index in range(count)]


def stage(root: Path, items: Sequence[Bar], timeframe: str = "M1") -> Path:
    return stage_bars(
        items,
        root=root,
        timeframe=timeframe,
        requested_from=items[0].timestamp,
        requested_to=items[-1].timestamp + timeframe_ms(timeframe),
    )


def raw_staging(
    root: Path,
    items: Sequence[Bar],
    *,
    timeframe: str = "M1",
    header_source: str = SOURCE,
    header_timeframe: str | None = None,
) -> Path:
    """Writes a complete but not necessarily valid staging file for negative tests."""
    start = items[0].timestamp
    end = items[-1].timestamp + timeframe_ms(timeframe)
    target = staging_path(
        root,
        source=SOURCE,
        symbol=SUPPORTED_SYMBOL,
        timeframe=timeframe,
        requested_from=start,
        requested_to=end,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    content_hash = dataset_content_hash(items)
    header = {
        "type": "header",
        "schema_version": 1,
        "source": header_source,
        "symbol": SUPPORTED_SYMBOL,
        "timeframe": header_timeframe or timeframe,
        "requested_from": iso_utc(start),
        "requested_to": iso_utc(end),
        "bars": len(items),
        "content_hash": content_hash,
        "writer": "test",
    }
    footer = {"type": "complete", "bars": len(items), "content_hash": content_hash}
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(header, separators=(",", ":")) + "\n")
        for item in items:
            handle.write(json.dumps(item.to_json_dict(), separators=(",", ":")) + "\n")
        handle.write(json.dumps(footer, separators=(",", ":")) + "\n")
    return target


def paths(root: Path, timeframe: str = "M1") -> StorePaths:
    return StorePaths(root=root, timeframe=timeframe)


def dataset_dir(root: Path, timeframe: str = "M1") -> Path:
    return paths(root, timeframe).dataset_dir
