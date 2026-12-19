"""Bounded historical pagination and idempotent accumulation.

Each request has a fixed maximum span and page count. Pages overlap by
one bar when possible. Short pages cover the window continuously, and
key-based deduplication removes overlap. An empty page advances the cursor
because a weekend inside a requested month does not end the history.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable, Protocol, Sequence

from quant_runtime.data.contract import Bar, merge_bars, normalize_rates
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.timeframes import DAY_MS, floor_to_timeframe, timeframe_ms

DEFAULT_PAGE_SPAN_MS = 7 * DAY_MS
DEFAULT_MAX_PAGES = 10_000
MAX_BARS = 5_000_000


class RangeClient(Protocol):
    def fetch_range(self, timeframe: str, from_ms: int, to_ms: int) -> Sequence[object]: ...


@dataclass(frozen=True, slots=True)
class RangeFetch:
    bars: tuple[Bar, ...]
    pages: int
    empty_pages: int
    inserted: int
    unchanged: int
    revisions: int
    empty: bool
    first_observed: int | None
    last_observed: int | None


def now_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)


def collect_range(
    client: RangeClient,
    *,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    ingest_time: int | None = None,
    page_span_ms: int = DEFAULT_PAGE_SPAN_MS,
    max_pages: int = DEFAULT_MAX_PAGES,
    symbol: str = "XAUUSDm",
    source: str = "exness-mt5",
) -> RangeFetch:
    """Fetches [start_ms, end_ms] in bounded pages and merges by canonical key."""
    duration = timeframe_ms(timeframe)
    if end_ms <= start_ms:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "end must be after start")
    if page_span_ms <= 0 or max_pages <= 0:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "page span and max pages must be positive")

    accepted_at = now_ms() if ingest_time is None else ingest_time
    accumulated: list[Bar] = []
    inserted = unchanged = revisions = 0
    empty_pages = 0
    pages = 0
    first_observed: int | None = None
    last_observed: int | None = None
    cursor = start_ms
    previous_cursor = -1

    while cursor <= end_ms:
        if pages >= max_pages:
            raise DataError(
                DataErrorCode.PAGINATION_NO_PROGRESS,
                f"range needed more than {max_pages} pages",
                details={"pages": pages, "cursor": cursor, "end": end_ms},
            )
        if cursor <= previous_cursor:
            raise DataError(
                DataErrorCode.PAGINATION_NO_PROGRESS,
                "pagination cursor did not advance",
                details={"cursor": cursor, "previous": previous_cursor},
            )
        previous_cursor = cursor
        page_end = min(end_ms, cursor + page_span_ms - 1)
        rows = client.fetch_range(timeframe, cursor, page_end)
        pages += 1
        if rows is None:
            raise DataError(
                DataErrorCode.API_RETURNED_NONE,
                "MT5 returned None while paginating",
                retryable=True,
                details={"page": pages, "cursor": cursor},
            )
        page_bars = normalize_rates(
            rows,
            symbol=symbol,
            timeframe=timeframe,
            ingest_time=accepted_at,
            source=source,
        )
        page_bars = tuple(bar for bar in page_bars if start_ms <= bar.timestamp <= end_ms)
        if not page_bars:
            empty_pages += 1
        else:
            merged = merge_bars(accumulated, page_bars)
            accumulated = list(merged.bars)
            inserted += merged.inserted
            unchanged += merged.unchanged
            revisions += merged.revised
            page_first = page_bars[0].timestamp
            page_last = page_bars[-1].timestamp
            first_observed = page_first if first_observed is None else min(first_observed, page_first)
            last_observed = page_last if last_observed is None else max(last_observed, page_last)
            if len(accumulated) > MAX_BARS:
                raise DataError(
                    DataErrorCode.INVALID_ARGUMENT,
                    f"range exceeds the {MAX_BARS} bar safety cap",
                )
        if page_end >= end_ms:
            break
        if page_span_ms <= duration:
            # Advancing a full bar can skip an open on a shorter page.
            # MT5 requires start < end even for a lone inclusive endpoint.
            next_cursor = min(page_end + 1, end_ms - 1)
        else:
            # Re-read the last aligned bar when possible and dedupe by key.
            next_cursor = max(cursor + duration, floor_to_timeframe(page_end, timeframe))
        if next_cursor <= cursor:
            raise DataError(
                DataErrorCode.PAGINATION_NO_PROGRESS,
                "pagination did not advance after a page",
                details={"cursor": cursor, "page_end": page_end},
            )
        cursor = next_cursor

    return RangeFetch(
        bars=tuple(accumulated),
        pages=pages,
        empty_pages=empty_pages,
        inserted=inserted,
        unchanged=unchanged,
        revisions=revisions,
        empty=not accumulated,
        first_observed=first_observed,
        last_observed=last_observed,
    )


def classify_empty(
    fetch: RangeFetch,
    *,
    from_ms: int,
    timeframe: str,
    now: int | None = None,
    to_ms: int | None = None,
    oldest_ms: int | None = None,
    latest_ms: int | None = None,
) -> str:
    """A conservative label for an empty result, never a calendar claim.

    Weekend closure is a heuristic until Exness trading sessions have been
    measured. When the caller supplies the symbol's observed bounds, a range
    that ends before the oldest bar is history exhaustion and a range that
    starts after the newest bar is a source gap; without bounds both stay the
    honest "empty" answer rather than being guessed.
    """
    if not fetch.empty:
        return "not_empty"
    current = now_ms() if now is None else now
    if from_ms > current:
        return "future_range"
    end = from_ms if to_ms is None else to_ms
    if oldest_ms is not None and end < oldest_ms:
        return "history_exhausted"
    if datetime.fromtimestamp(from_ms / 1000, tz=UTC).weekday() >= 5:
        return "weekend_closure_heuristic"
    if latest_ms is not None and from_ms > latest_ms:
        return "source_unavailable"
    return "empty_result"
