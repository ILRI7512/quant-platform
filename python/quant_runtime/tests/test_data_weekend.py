"""Weekend behaviour without pretending a calendar has been verified.

The market is closed at the weekend; these tests prove code handles a gap, not
that any specific Exness session rule is true.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from quant_runtime.data.backfill import collect_range, classify_empty
from quant_runtime.data.contract import dataset_content_hash
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.timeframes import close_time_ms, is_aligned

HOUR = 3_600_000
DAY = 24 * HOUR
FRIDAY_20 = 1_704_456_000_000  # 2024-01-05T20:00:00Z
MONDAY_00 = FRIDAY_20 + 3 * DAY  # 2024-01-08T00:00:00Z


def row(ts: int) -> dict[str, object]:
    return {
        "time": ts // 1000,
        "open": 2000.0,
        "high": 2002.0,
        "low": 1998.0,
        "close": 2001.0,
        "tick_volume": 5,
        "real_volume": 1,
        "spread": 20,
    }


class Pages:
    def __init__(self, timestamps: Sequence[int], mode: str = "rows") -> None:
        self.timestamps = sorted(timestamps)
        self.mode = mode

    def fetch_range(self, timeframe: str, from_ms: int, to_ms: int) -> Sequence[object] | None:
        if self.mode == "none":
            return None
        if self.mode == "raise":
            raise DataError(DataErrorCode.API_ERROR, "terminal failed")
        return [row(ts) for ts in self.timestamps if from_ms <= ts <= to_ms]


class TestWeekendGap:
    def test_no_new_bars_is_an_empty_success_not_a_failure(self) -> None:
        fetch = collect_range(
            Pages([]),
            timeframe="M5",
            start_ms=MONDAY_00 - 2 * DAY,
            end_ms=MONDAY_00 - DAY,
            ingest_time=MONDAY_00 + 12 * HOUR,
        )
        assert fetch.empty
        assert fetch.bars == ()
        assert classify_empty(fetch, from_ms=MONDAY_00 - 2 * DAY, timeframe="M5", now=MONDAY_00 + DAY) == "weekend_closure_heuristic"

    def test_cross_week_pagination_keeps_bars_on_both_sides(self) -> None:
        timestamps = [
            FRIDAY_20 + 1 * HOUR,
            FRIDAY_20 + 2 * HOUR,
            MONDAY_00,
            MONDAY_00 + HOUR,
        ]
        fetch = collect_range(
            Pages(timestamps),
            timeframe="H1",
            start_ms=FRIDAY_20,
            end_ms=MONDAY_00 + 2 * HOUR,
            page_span_ms=DAY,
        )
        assert [bar.timestamp for bar in fetch.bars] == timestamps
        assert fetch.empty_pages >= 1
        assert not fetch.empty
        assert classify_empty(fetch, from_ms=FRIDAY_20, timeframe="H1", now=MONDAY_00 + DAY) == "not_empty"

    def test_repeated_weekend_backfill_has_the_same_logical_content(self) -> None:
        timestamps = [FRIDAY_20 + HOUR, MONDAY_00, MONDAY_00 + HOUR]
        first = collect_range(
            Pages(timestamps),
            timeframe="H1",
            start_ms=FRIDAY_20,
            end_ms=MONDAY_00 + 2 * HOUR,
            ingest_time=MONDAY_00 + 10 * HOUR,
        )
        second = collect_range(
            Pages(timestamps),
            timeframe="H1",
            start_ms=FRIDAY_20,
            end_ms=MONDAY_00 + 2 * HOUR,
            ingest_time=MONDAY_00 + 99 * HOUR,
        )
        assert len(first.bars) == len(second.bars)
        assert dataset_content_hash(first.bars) == dataset_content_hash(second.bars)

    def test_monday_open_bar_is_aligned_and_closes_inside_monday(self) -> None:
        assert is_aligned(MONDAY_00, "H1")
        assert close_time_ms(MONDAY_00, "H1") == MONDAY_00 + HOUR

    def test_empty_and_api_failure_are_different_outcomes(self) -> None:
        empty = collect_range(Pages([]), timeframe="H1", start_ms=MONDAY_00, end_ms=MONDAY_00 + DAY)
        assert empty.empty
        with pytest.raises(DataError) as exc:
            collect_range(Pages([], mode="none"), timeframe="H1", start_ms=MONDAY_00, end_ms=MONDAY_00 + DAY)
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE
        with pytest.raises(DataError) as exc:
            collect_range(Pages([], mode="raise"), timeframe="H1", start_ms=MONDAY_00, end_ms=MONDAY_00 + DAY)
        assert exc.value.code is DataErrorCode.API_ERROR

    def test_inside_known_history_with_no_bars_is_an_empty_interval(self) -> None:
        wednesday = MONDAY_00 + 2 * DAY
        fetch = collect_range(Pages([]), timeframe="H1", start_ms=wednesday, end_ms=wednesday + DAY)
        label = classify_empty(
            fetch,
            from_ms=wednesday,
            to_ms=wednesday + DAY,
            timeframe="H1",
            now=wednesday + DAY,
            oldest_ms=wednesday - 10 * DAY,
            latest_ms=wednesday + 10 * DAY,
        )
        assert label == "empty_result"

    def test_before_oldest_bar_is_history_exhaustion(self) -> None:
        fetch = collect_range(Pages([]), timeframe="H1", start_ms=MONDAY_00, end_ms=MONDAY_00 + DAY)
        label = classify_empty(
            fetch,
            from_ms=MONDAY_00,
            to_ms=MONDAY_00 + DAY,
            timeframe="H1",
            now=MONDAY_00 + 10 * DAY,
            oldest_ms=MONDAY_00 + 100 * DAY,
        )
        assert label == "history_exhausted"

    def test_weekend_after_latest_bar_stays_a_heuristic(self) -> None:
        saturday = MONDAY_00 + 5 * DAY
        fetch = collect_range(Pages([]), timeframe="H1", start_ms=saturday, end_ms=saturday + DAY)
        label = classify_empty(
            fetch,
            from_ms=saturday,
            to_ms=saturday + DAY,
            timeframe="H1",
            now=saturday + 10 * DAY,
            oldest_ms=MONDAY_00,
            latest_ms=MONDAY_00 + 4 * DAY,
        )
        assert label == "weekend_closure_heuristic"

    def test_after_latest_bar_is_a_source_gap(self) -> None:
        fetch = collect_range(Pages([]), timeframe="H1", start_ms=MONDAY_00, end_ms=MONDAY_00 + DAY)
        label = classify_empty(
            fetch,
            from_ms=MONDAY_00,
            to_ms=MONDAY_00 + DAY,
            timeframe="H1",
            now=MONDAY_00 + 10 * DAY,
            latest_ms=MONDAY_00 - DAY,
        )
        assert label == "source_unavailable"
