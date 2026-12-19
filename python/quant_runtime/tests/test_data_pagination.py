"""Pagination, dedupe and empty-result classification tests (no MT5 terminal)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from quant_runtime.data.backfill import collect_range, classify_empty
from quant_runtime.data.contract import Bar
from quant_runtime.data.errors import DataError, DataErrorCode

BASE = 1_704_499_200_000  # 2024-01-06T00:00:00Z, a Saturday
HOUR = 3_600_000
DAY = 24 * HOUR


def row(ts: int) -> dict[str, object]:
    return {
        "time": ts // 1000,
        "open": 2000.0,
        "high": 2002.0,
        "low": 1998.0,
        "close": 2001.0,
        "tick_volume": 10,
        "real_volume": 2,
        "spread": 20,
    }


def bars_at(timestamps: Sequence[int]) -> list[dict[str, object]]:
    return [row(ts) for ts in timestamps]


class FakePages:
    """Serves a sorted timestamp list with inclusive page bounds."""

    def __init__(self, timestamps: Sequence[int], *, fail_on_page: int | None = None) -> None:
        self.timestamps = sorted(timestamps)
        self.calls: list[tuple[int, int]] = []
        self.fail_on_page = fail_on_page

    def fetch_range(self, timeframe: str, from_ms: int, to_ms: int) -> Sequence[object]:
        self.calls.append((from_ms, to_ms))
        if self.fail_on_page is not None and len(self.calls) == self.fail_on_page:
            raise DataError(DataErrorCode.API_ERROR, "terminal dropped mid-range")
        return bars_at([ts for ts in self.timestamps if from_ms <= ts <= to_ms])


class TestPaginationShape:
    def test_hour_pages_inside_h4_do_not_skip_opens_or_send_a_zero_length_tail(self) -> None:
        opens = [BASE + 4 * HOUR, BASE + 8 * HOUR]
        client = FakePages(opens)
        fetch = collect_range(
            client, timeframe="H4", start_ms=BASE + HOUR, end_ms=opens[-1], page_span_ms=HOUR
        )
        assert [bar.timestamp for bar in fetch.bars] == opens
        assert all(BASE + HOUR <= a < b <= opens[-1] and b - a < HOUR for a, b in client.calls)

    def test_single_bar_pages_include_the_closed_end_with_a_valid_final_request(self) -> None:
        client = FakePages([BASE, BASE + HOUR])
        fetch = collect_range(
            client, timeframe="H1", start_ms=BASE, end_ms=BASE + HOUR, page_span_ms=HOUR
        )
        assert len(fetch.bars) == 2
        assert all(BASE <= a < b <= BASE + HOUR and b - a < HOUR for a, b in client.calls)

    def test_single_page(self) -> None:
        client = FakePages([BASE, BASE + HOUR])
        fetch = collect_range(
            client, timeframe="H1", start_ms=BASE, end_ms=BASE + 2 * HOUR, page_span_ms=DAY
        )
        assert len(fetch.bars) == 2
        assert fetch.pages == 1
        assert fetch.inserted == 2
        assert fetch.unchanged == 0
        assert fetch.revisions == 0

    def test_multi_page_overlap_dedupes_and_counts_unchanged(self) -> None:
        ts = [BASE + index * HOUR for index in range(10)]
        client = FakePages(ts)
        fetch = collect_range(
            client,
            timeframe="H1",
            start_ms=BASE,
            end_ms=BASE + 10 * HOUR - 1,
            page_span_ms=3 * HOUR,
        )
        assert [bar.timestamp for bar in fetch.bars] == ts
        assert fetch.pages >= 4
        assert fetch.unchanged > 0
        assert fetch.revisions == 0
        assert all(left < right for left, right in zip(client.calls, client.calls[1:]))

    def test_empty_page_does_not_end_the_range(self) -> None:
        # Saturday and Sunday are empty; Friday and Monday bars still arrive.
        friday = BASE - 4 * HOUR  # 2024-01-05T20:00Z
        ts = [friday + 1 * HOUR, friday + 2 * HOUR, BASE + 2 * DAY, BASE + 2 * DAY + HOUR]
        fetch = collect_range(
            FakePages(ts),
            timeframe="H1",
            start_ms=friday,
            end_ms=BASE + 2 * DAY + 2 * HOUR,
            page_span_ms=DAY,
        )
        assert len(fetch.bars) == 4
        assert fetch.empty_pages >= 1
        assert not fetch.empty

    def test_one_bar_overlap_is_not_duplicated(self) -> None:
        ts = [BASE + index * HOUR for index in range(7)]
        fetch = collect_range(
            FakePages(ts),
            timeframe="H1",
            start_ms=BASE,
            end_ms=BASE + 7 * HOUR - 1,
            page_span_ms=2 * HOUR,
        )
        keys = [(bar.source, bar.symbol, bar.timeframe, bar.timestamp) for bar in fetch.bars]
        assert len(keys) == len(set(keys)) == 7


class TestPaginationFailures:
    def test_max_pages_is_a_hard_error_not_a_short_result(self) -> None:
        ts = [BASE + index * HOUR for index in range(20)]
        with pytest.raises(DataError) as exc:
            collect_range(
                FakePages(ts),
                timeframe="H1",
                start_ms=BASE,
                end_ms=BASE + 20 * HOUR - 1,
                page_span_ms=HOUR,
                max_pages=2,
            )
        assert exc.value.code is DataErrorCode.PAGINATION_NO_PROGRESS
        assert exc.value.details["pages"] == 2

    def test_mid_range_failure_propagates_without_a_partial_result(self) -> None:
        ts = [BASE + index * HOUR for index in range(20)]
        with pytest.raises(DataError) as exc:
            collect_range(
                FakePages(ts, fail_on_page=2),
                timeframe="H1",
                start_ms=BASE,
                end_ms=BASE + 20 * HOUR - 1,
                page_span_ms=2 * HOUR,
            )
        assert exc.value.code is DataErrorCode.API_ERROR

    def test_none_page_is_not_treated_as_the_end_of_history(self) -> None:
        class NoneClient:
            def fetch_range(self, timeframe: str, from_ms: int, to_ms: int) -> None:
                return None

        with pytest.raises(DataError) as exc:
            collect_range(NoneClient(), timeframe="H1", start_ms=BASE, end_ms=BASE + DAY)
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE

    def test_invalid_arguments_are_rejected(self) -> None:
        with pytest.raises(DataError):
            collect_range(FakePages([]), timeframe="H1", start_ms=BASE, end_ms=BASE)
        with pytest.raises(DataError):
            collect_range(FakePages([]), timeframe="H1", start_ms=BASE, end_ms=BASE + DAY, page_span_ms=0)


class TestEmptyClassification:
    def test_empty_saturday_is_only_a_weekend_heuristic(self) -> None:
        fetch = collect_range(
            FakePages([]), timeframe="M5", start_ms=BASE, end_ms=BASE + HOUR
        )
        assert fetch.empty
        label = classify_empty(fetch, from_ms=BASE, timeframe="M5", now=BASE)
        assert label == "weekend_closure_heuristic"

    def test_empty_weekday_is_not_called_a_weekend(self) -> None:
        monday = BASE + 2 * DAY
        fetch = collect_range(
            FakePages([]), timeframe="H1", start_ms=monday, end_ms=monday + HOUR
        )
        assert classify_empty(fetch, from_ms=monday, timeframe="H1", now=monday) != "weekend_closure_heuristic"

    def test_future_range_is_named(self) -> None:
        fetch = collect_range(
            FakePages([]), timeframe="H1", start_ms=BASE + DAY, end_ms=BASE + 2 * DAY
        )
        assert classify_empty(fetch, from_ms=BASE + DAY, timeframe="H1", now=BASE) == "future_range"

    def test_non_empty_is_not_classified_as_empty(self) -> None:
        fetch = collect_range(
            FakePages([BASE]), timeframe="H1", start_ms=BASE, end_ms=BASE + HOUR
        )
        assert classify_empty(fetch, from_ms=BASE, timeframe="H1", now=BASE) == "not_empty"
