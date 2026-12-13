"""Staging selection must use market time, not filesystem mtime."""

from __future__ import annotations

from pathlib import Path

from quant_runtime.data.contract import SOURCE, Bar
from quant_runtime.data.staging import select_latest_staging, stage_bars

BASE = 1_704_499_200_000  # Saturday 00:00Z
HOUR = 3_600_000


def bar(timestamp: int, *, timeframe: str = "H1", close: float = 2001.0) -> Bar:
    return Bar(
        schema_version=1,
        source=SOURCE,
        symbol="XAUUSDm",
        timeframe=timeframe,
        timestamp=timestamp,
        close_time=timestamp + HOUR,
        open=2000.0,
        high=2002.0,
        low=1998.0,
        close=close,
        tick_volume=10,
        real_volume=2,
        spread_points=20,
        synthetic=False,
        ingest_time=BASE + 10 * HOUR,
    )


def write(
    root: Path,
    bars: list[Bar],
    *,
    base: int = BASE,
    timeframe: str = "H1",
    requested_from: int | None = None,
    requested_to: int | None = None,
) -> Path:
    return stage_bars(
        bars,
        root=root,
        timeframe=timeframe,
        requested_from=base if requested_from is None else requested_from,
        requested_to=base + 20 * HOUR if requested_to is None else requested_to,
    )


class TestContentSelection:
    def test_mtime_does_not_beat_a_newer_market_timestamp(self, tmp_path: Path) -> None:
        newer = write(
            tmp_path,
            [bar(BASE + 5 * HOUR), bar(BASE + 6 * HOUR)],
            base=BASE + 5 * HOUR,
        )
        older = write(
            tmp_path,
            [bar(BASE), bar(BASE + HOUR)],
            base=BASE,
        )
        # Rewrite the older range last so its mtime is the newest in the tree.
        write(tmp_path, [bar(BASE), bar(BASE + HOUR)], base=BASE)
        selection = select_latest_staging(
            tmp_path, source=SOURCE, symbol="XAUUSDm", timeframe="H1"
        )
        assert selection is not None
        assert selection.path == newer
        assert selection.path != older
        assert selection.last_timestamp == BASE + 6 * HOUR
        assert "latest last-bar timestamp" in selection.basis

    def test_incomplete_newer_file_is_skipped(self, tmp_path: Path) -> None:
        valid = write(tmp_path, [bar(BASE)])
        broken = write(tmp_path, [bar(BASE + 5 * HOUR)], base=BASE + 5 * HOUR)
        lines = broken.read_text(encoding="utf-8").splitlines()
        broken.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        selection = select_latest_staging(
            tmp_path, source=SOURCE, symbol="XAUUSDm", timeframe="H1"
        )
        assert selection is not None
        assert selection.path == valid
        candidate = next(item for item in selection.candidates if item.path == broken)
        assert candidate.complete is False
        assert candidate.reason is not None

    def test_ties_use_requested_to_deterministically(self, tmp_path: Path) -> None:
        bars = [bar(BASE), bar(BASE + HOUR)]
        earlier = write(tmp_path, bars, requested_to=BASE + HOUR)
        later = write(tmp_path, bars, requested_to=BASE + 20 * HOUR)
        selection = select_latest_staging(
            tmp_path, source=SOURCE, symbol="XAUUSDm", timeframe="H1"
        )
        assert selection is not None
        assert selection.path == later
        assert selection.path != earlier
        assert selection.requested_to == BASE + 20 * HOUR

    def test_complete_but_empty_file_is_not_a_baseline(self, tmp_path: Path) -> None:
        write(tmp_path, [])
        assert (
            select_latest_staging(tmp_path, source=SOURCE, symbol="XAUUSDm", timeframe="H1")
            is None
        )

    def test_timeframe_symbol_and_source_are_isolated(self, tmp_path: Path) -> None:
        write(tmp_path, [bar(BASE, timeframe="M5")], timeframe="M5")
        assert (
            select_latest_staging(tmp_path, source=SOURCE, symbol="XAUUSDm", timeframe="H1")
            is None
        )
        assert (
            select_latest_staging(tmp_path, source=SOURCE, symbol="OTHER", timeframe="M5")
            is None
        )
        assert (
            select_latest_staging(tmp_path, source="other", symbol="XAUUSDm", timeframe="M5")
            is None
        )
