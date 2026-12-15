"""Schema version 1 Bar contract, validation and logical content hashing.

The contract is intentionally independent of MetaTrader5 and pyarrow. Fixtures
use the same normalization path as a real child result, so a passing test says
something about production rather than about a parallel test-only model.

Two identities are kept apart:

- bar content hash: fixed binary encoding excluding ingest_time;
- dataset content hash: SHA256 over the sorted concatenation of bar hashes.

Neither hashes the NDJSON bytes. A repeated backfill with a different ingest
time must produce the same dataset hash, and a differently paginated but
logically equal sequence must do the same.
"""

from __future__ import annotations

import hashlib
import math
import struct
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Iterable, Mapping, Sequence

from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.timeframes import (
    TIMEFRAME_ORDER,
    close_time_ms,
    is_aligned,
    parse_timeframe,
    timeframe_ms,
)

SCHEMA_VERSION = 1
# Dataset label, not proof of the broker identity. The A1 read-only smoke only
# proves a local MT5 terminal exposes XAUUSDm; provenance remains UNVERIFIED.
SOURCE = "exness-mt5"
SUPPORTED_SYMBOL = "XAUUSDm"
_PRICE_FIELDS = ("open", "high", "low", "close")
_INT64_MAX = (1 << 63) - 1
_INT32_MAX = (1 << 31) - 1
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MIN_UTC_MS = (datetime.min.replace(tzinfo=UTC) - _EPOCH) // timedelta(milliseconds=1)
_MAX_UTC_MS = (datetime.max.replace(tzinfo=UTC) - _EPOCH) // timedelta(milliseconds=1)


def is_bar_schema_version(value: object) -> bool:
    """The JSON version is an integer, even when true or 1.0 compares equal."""
    return type(value) is int and value == SCHEMA_VERSION


def iso_utc(timestamp_ms: int) -> str:
    """Formats epoch milliseconds as a Z-suffixed UTC timestamp."""
    return (
        datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def parse_utc_ms(value: str) -> int:
    """Parses an ISO 8601 timestamp that must be UTC.

    A naive datetime is rejected: silently assuming a local zone is how a
    backfill ends up shifted by hours.
    """
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, f"not an ISO 8601 timestamp: {value!r}"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            f"timestamp must carry an explicit UTC offset: {value!r}",
        )
    return int(parsed.timestamp() * 1000)


@dataclass(frozen=True, slots=True)
class Bar:
    """One schema_version=1 bar. Field order is the contract order."""

    schema_version: int
    source: str
    symbol: str
    timeframe: str
    timestamp: int
    close_time: int
    open: float
    high: float
    low: float
    close: float
    tick_volume: int
    real_volume: int
    spread_points: int | None
    synthetic: bool
    ingest_time: int

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.source, self.symbol, self.timeframe, self.timestamp)

    def to_json_dict(self) -> dict[str, object]:
        """Staging representation: UTC strings, fixed key order."""
        return {
            "schema_version": self.schema_version,
            "source": self.source,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "timestamp": iso_utc(self.timestamp),
            "close_time": iso_utc(self.close_time),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "tick_volume": self.tick_volume,
            "real_volume": self.real_volume,
            "spread_points": self.spread_points,
            "synthetic": self.synthetic,
            "ingest_time": iso_utc(self.ingest_time),
        }


@dataclass(frozen=True, slots=True)
class Revision:
    key: tuple[str, str, str, int]
    fields: tuple[str, ...]
    previous_ingest_time: int
    previous_hash: str
    new_hash: str
    previous: Bar
    current: Bar


@dataclass(frozen=True, slots=True)
class MergeResult:
    bars: tuple[Bar, ...]
    inserted: int
    unchanged: int
    revisions: tuple[Revision, ...]

    @property
    def revised(self) -> int:
        return len(self.revisions)


def _invalid(message: str, **details: object) -> DataError:
    return DataError(DataErrorCode.INVALID_BAR, message, details=dict(details))


class BarEncodingError(DataError):
    """A raw value that would be coerced or overflow the v1 binary encoding."""

    def __init__(self, field: str, requirement: str) -> None:
        super().__init__(
            DataErrorCode.INVALID_BAR, f"{field} must be {requirement}", details={"field": field}
        )


def _as_float(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{field} must be a number", field=field)
    if isinstance(value, int) and abs(value) > sys.float_info.max:
        raise BarEncodingError(field, "within the finite float64 range")
    number = float(value)
    if not math.isfinite(number):
        raise _invalid(f"{field} must be finite", field=field)
    return number


def _as_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{field} must be an integer", field=field)
    return int(value)


def validate_bar(bar: Bar) -> None:
    """Raises INVALID_BAR instead of silently correcting anything."""
    if not is_bar_schema_version(bar.schema_version):
        raise DataError(
            DataErrorCode.SCHEMA_MISMATCH,
            f"unsupported schema_version {bar.schema_version}; expected {SCHEMA_VERSION}",
        )
    if bar.source != SOURCE:
        raise _invalid(f"source must be {SOURCE!r}", source=bar.source)
    if bar.symbol != SUPPORTED_SYMBOL:
        raise _invalid(f"symbol must be {SUPPORTED_SYMBOL!r}", symbol=bar.symbol)
    if bar.timeframe not in TIMEFRAME_ORDER:
        raise _invalid(f"unknown timeframe {bar.timeframe!r}")
    try:
        expected_close = close_time_ms(bar.timestamp, bar.timeframe)
    except KeyError as exc:
        raise _invalid(str(exc)) from exc
    if not isinstance(bar.timestamp, int) or isinstance(bar.timestamp, bool):
        raise _invalid("timestamp must be integer epoch milliseconds")
    if bar.timestamp < 0:
        raise _invalid("timestamp must not be negative")
    if not is_aligned(bar.timestamp, bar.timeframe):
        raise _invalid(
            "timestamp is not aligned to the timeframe boundary",
            timestamp=bar.timestamp,
            timeframe=bar.timeframe,
        )
    if bar.close_time != expected_close:
        raise _invalid(
            "close_time must equal timestamp plus the timeframe duration",
            close_time=bar.close_time,
            expected=expected_close,
        )
    if not isinstance(bar.ingest_time, int) or isinstance(bar.ingest_time, bool):
        raise _invalid("ingest_time must be integer epoch milliseconds")

    prices = {name: _as_float(getattr(bar, name), name) for name in _PRICE_FIELDS}
    for name, price in prices.items():
        if price <= 0.0:
            raise _invalid(f"{name} must be positive", field=name, value=price)
    if prices["high"] < prices["low"]:
        raise _invalid("high must not be below low")
    if prices["high"] < max(prices["open"], prices["close"]):
        raise _invalid("high must be at least open and close")
    if prices["low"] > min(prices["open"], prices["close"]):
        raise _invalid("low must be at most open and close")

    if not isinstance(bar.tick_volume, int) or isinstance(bar.tick_volume, bool):
        raise _invalid("tick_volume must be integer")
    if not isinstance(bar.real_volume, int) or isinstance(bar.real_volume, bool):
        raise _invalid("real_volume must be integer")
    if bar.tick_volume < 0 or bar.real_volume < 0:
        raise _invalid("volumes must not be negative")
    if bar.tick_volume > _INT64_MAX:
        raise BarEncodingError("tick_volume", "within the int64 range")
    if bar.real_volume > _INT64_MAX:
        raise BarEncodingError("real_volume", "within the int64 range")
    if bar.spread_points is not None:
        if isinstance(bar.spread_points, bool) or not isinstance(bar.spread_points, int):
            raise _invalid("spread_points must be null or integer")
        if bar.spread_points < 0:
            raise _invalid("spread_points must not be negative")
        if bar.spread_points > _INT32_MAX:
            raise BarEncodingError("spread_points", "within the int32 range")
    if not isinstance(bar.synthetic, bool):
        raise _invalid("synthetic must be a boolean")


def _field(row: object, name: str) -> object:
    if isinstance(row, Mapping):
        if name not in row:
            raise DataError(
                DataErrorCode.SCHEMA_MISMATCH, f"MT5 row is missing required field {name!r}"
            )
        return row[name]
    try:
        return row[name]  # type: ignore[index]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise DataError(
            DataErrorCode.SCHEMA_MISMATCH, f"MT5 row is missing required field {name!r}"
        ) from exc


def _seconds_to_ms(value: object, field: str) -> int:
    number = _as_float(value, field)
    if number != int(number):
        raise _invalid(f"{field} must be whole seconds")
    return int(number) * 1000


def normalize_rates(
    rows: Iterable[object],
    *,
    symbol: str,
    timeframe: str,
    ingest_time: int,
    source: str = SOURCE,
) -> tuple[Bar, ...]:
    """Converts one MT5 response into sorted, duplicate-free contract bars.

    Within a single response an identical duplicate is collapsed, but a
    conflicting duplicate is a ProtocolError rather than last-write-wins. Across
    responses and runs the merge step is allowed to revise a row.
    """
    if source != SOURCE:
        raise _invalid(f"source must be {SOURCE!r}")
    if symbol != SUPPORTED_SYMBOL:
        raise _invalid(f"symbol must be {SUPPORTED_SYMBOL!r}")
    try:
        parse_timeframe(timeframe)
    except KeyError as exc:
        raise _invalid(str(exc)) from exc

    by_key: dict[tuple[str, str, str, int], Bar] = {}
    for row in rows:
        timestamp = _seconds_to_ms(_field(row, "time"), "time")
        spread_raw = _field(row, "spread")
        spread = None if spread_raw is None else _as_int(spread_raw, "spread")
        bar = Bar(
            schema_version=SCHEMA_VERSION,
            source=source,
            symbol=symbol,
            timeframe=timeframe,
            timestamp=timestamp,
            close_time=close_time_ms(timestamp, timeframe),
            open=_as_float(_field(row, "open"), "open"),
            high=_as_float(_field(row, "high"), "high"),
            low=_as_float(_field(row, "low"), "low"),
            close=_as_float(_field(row, "close"), "close"),
            tick_volume=_as_int(_field(row, "tick_volume"), "tick_volume"),
            real_volume=_as_int(_field(row, "real_volume"), "real_volume"),
            spread_points=spread,
            synthetic=False,
            ingest_time=ingest_time,
        )
        validate_bar(bar)
        existing = by_key.get(bar.key)
        if existing is None:
            by_key[bar.key] = bar
        elif bar_content_hash(existing) != bar_content_hash(bar):
            raise _invalid(
                "conflicting duplicate bar within one MT5 response",
                timestamp=bar.timestamp,
            )
    return tuple(sorted(by_key.values(), key=lambda item: item.timestamp))


def _encode_text(value: str) -> bytes:
    raw = value.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def bar_content_hash(bar: Bar) -> bytes:
    """Stable logical identity of one bar; ingest_time is excluded."""
    digest = hashlib.sha256()
    digest.update(struct.pack("<H", bar.schema_version))
    digest.update(_encode_text(bar.source))
    digest.update(_encode_text(bar.symbol))
    digest.update(_encode_text(bar.timeframe))
    digest.update(struct.pack("<q", bar.timestamp))
    digest.update(struct.pack("<q", bar.close_time))
    for name in _PRICE_FIELDS:
        digest.update(struct.pack("<d", float(getattr(bar, name))))
    digest.update(struct.pack("<q", bar.tick_volume))
    digest.update(struct.pack("<q", bar.real_volume))
    if bar.spread_points is None:
        digest.update(b"\x00")
    else:
        digest.update(b"\x01" + struct.pack("<i", bar.spread_points))
    digest.update(b"\x01" if bar.synthetic else b"\x00")
    return digest.digest()


def bar_content_hex(bar: Bar) -> str:
    return "sha256:" + bar_content_hash(bar).hex()


def revision_to_dict(revision: Revision) -> dict[str, object]:
    """Observable, JSON-safe revision record: key, fields and both versions."""
    return {
        "key": list(revision.key),
        "fields": list(revision.fields),
        "previous_ingest_time": iso_utc(revision.previous_ingest_time),
        "new_ingest_time": iso_utc(revision.current.ingest_time),
        "previous_hash": revision.previous_hash,
        "new_hash": revision.new_hash,
        "previous": revision.previous.to_json_dict(),
        "new": revision.current.to_json_dict(),
    }


def dataset_content_hash(bars: Sequence[Bar]) -> str:
    """SHA256 over sorted bar hashes; order is the canonical key order."""
    ordered = sorted(bars, key=lambda item: item.key)
    digest = hashlib.sha256()
    for bar in ordered:
        digest.update(bar_content_hash(bar))
    return "sha256:" + digest.hexdigest()


def merge_bars(existing: Sequence[Bar], incoming: Sequence[Bar]) -> MergeResult:
    """Idempotent key merge with explicit revision detection.

    An identical incoming row keeps the existing ingest_time. A changed row wins,
    because MT5 can legitimately revise the most recent bars, and the revision is
    reported with the changed fields.
    """
    by_key: dict[tuple[str, str, str, int], Bar] = {bar.key: bar for bar in existing}
    inserted = 0
    unchanged = 0
    revisions: list[Revision] = []
    for bar in sorted(incoming, key=lambda item: item.timestamp):
        current = by_key.get(bar.key)
        if current is None:
            by_key[bar.key] = bar
            inserted += 1
            continue
        if bar_content_hash(current) == bar_content_hash(bar):
            unchanged += 1
            continue
        changed = tuple(
            name
            for name in (
                "close_time",
                "open",
                "high",
                "low",
                "close",
                "tick_volume",
                "real_volume",
                "spread_points",
                "synthetic",
            )
            if getattr(current, name) != getattr(bar, name)
        )
        revisions.append(
            Revision(
                key=bar.key,
                fields=changed or ("ingest_time",),
                previous_ingest_time=current.ingest_time,
                previous_hash=bar_content_hex(current),
                new_hash=bar_content_hex(bar),
                previous=current,
                current=bar,
            )
        )
        by_key[bar.key] = bar
    return MergeResult(
        bars=tuple(sorted(by_key.values(), key=lambda item: item.timestamp)),
        inserted=inserted,
        unchanged=unchanged,
        revisions=tuple(revisions),
    )


def reingest(bars: Iterable[Bar], ingest_time: int) -> tuple[Bar, ...]:
    """Returns the same bars with a new ingest_time, for staging tests."""
    return tuple(replace(bar, ingest_time=ingest_time) for bar in bars)


def strict_sorted_unique(bars: Sequence[Bar]) -> None:
    """Raises if a sequence is not ascending and unique by canonical key."""
    seen: set[tuple[str, str, str, int]] = set()
    previous = -1
    for bar in bars:
        if bar.timestamp <= previous:
            raise _invalid("bars are not strictly ascending", timestamp=bar.timestamp)
        previous = bar.timestamp
        if bar.key in seen:
            raise _invalid("duplicate bar key", timestamp=bar.timestamp)
        seen.add(bar.key)


def bar_from_json_dict(payload: Mapping[str, object]) -> Bar:
    """Parses one staging line back into a Bar and validates it."""
    required = (
        "schema_version",
        "source",
        "symbol",
        "timeframe",
        "timestamp",
        "close_time",
        "open",
        "high",
        "low",
        "close",
        "tick_volume",
        "real_volume",
        "spread_points",
        "synthetic",
        "ingest_time",
    )
    missing = [name for name in required if name not in payload]
    if missing:
        raise DataError(
            DataErrorCode.STAGING_INCOMPLETE,
            f"staging bar is missing fields: {', '.join(missing)}",
        )
    for name in ("timestamp", "close_time", "ingest_time"):
        if not isinstance(payload[name], str):
            raise DataError(
                DataErrorCode.STAGING_INCOMPLETE, f"staging {name} must be a UTC string"
            )
    synthetic = payload["synthetic"]
    if not isinstance(synthetic, bool):
        raise BarEncodingError("synthetic", "a boolean")
    bar = Bar(
        schema_version=_as_int(payload["schema_version"], "schema_version"),
        source=str(payload["source"]),
        symbol=str(payload["symbol"]),
        timeframe=str(payload["timeframe"]),
        timestamp=parse_utc_ms(str(payload["timestamp"])),
        close_time=parse_utc_ms(str(payload["close_time"])),
        open=_as_float(payload["open"], "open"),
        high=_as_float(payload["high"], "high"),
        low=_as_float(payload["low"], "low"),
        close=_as_float(payload["close"], "close"),
        tick_volume=_as_int(payload["tick_volume"], "tick_volume"),
        real_volume=_as_int(payload["real_volume"], "real_volume"),
        spread_points=None
        if payload["spread_points"] is None
        else _as_int(payload["spread_points"], "spread_points"),
        synthetic=synthetic,
        ingest_time=parse_utc_ms(str(payload["ingest_time"])),
    )
    # An offset can take a four-digit local year outside the UTC calendar.
    for name in ("timestamp", "close_time", "ingest_time"):
        if not _MIN_UTC_MS <= getattr(bar, name) <= _MAX_UTC_MS:
            raise BarEncodingError(name, "within UTC years 0001 through 9999")
    validate_bar(bar)
    # The partition reader uses the platform UTC conversion. Offset arithmetic
    # and some Windows dates can exceed its range despite a valid ISO spelling.
    try:
        datetime.fromtimestamp(bar.timestamp / 1000, tz=UTC)
    except (OSError, OverflowError, ValueError) as exc:
        raise BarEncodingError("timestamp", "representable as a UTC Store month") from exc
    return bar
