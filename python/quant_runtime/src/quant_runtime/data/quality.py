"""Read-only data quality engine for the authoritative M4-A2 Parquet store.

The engine consumes an already validated store snapshot and a versioned
TradingCalendar.  It never opens a write lock and never creates, replaces or
deletes a manifest, generation, revision, staging file, audit record or
quarantine directory.  All calculations happen in memory.

Quality status vocabulary is the existing manifest vocabulary so persisted and
reported values cannot drift:

    PASS                -> VALID
    PASS_WITH_WARNINGS  -> DEGRADED
    INCOMPLETE          -> INCOMPLETE
    INVALID             -> INVALID
    UNKNOWN             -> UNKNOWN

A report is always scoped to a requested UTC range.  It is not a global
certificate for the whole dataset.
"""

from __future__ import annotations

import hashlib
import time
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Sequence

from .calendar import (
    CALENDAR_STATUS_PROVISIONAL,
    CALENDAR_STATUS_VERIFIED,
    TradingCalendar,
    unavailable_calendar,
)
from .contract import validate_bar
from .errors import DataError, DataErrorCode
from .quality_time import quality_iso_utc, validate_quality_ms
from .store import StorePaths, ValidatedStore, validate_manifest_files
from .store_manifest import Manifest, parse_manifest_bytes, read_manifest_bytes
from .timeframes import TIMEFRAME_ORDER, is_aligned, timeframe_ms


QUALITY_RULE_VERSION = "a2-3.1.3"

STATUS_PASS = "PASS"
STATUS_WARN = "PASS_WITH_WARNINGS"
STATUS_INCOMPLETE = "INCOMPLETE"
STATUS_INVALID = "INVALID"
STATUS_UNKNOWN = "UNKNOWN"

QUALITY_STATUSES: tuple[str, ...] = (
    STATUS_PASS,
    STATUS_WARN,
    STATUS_INCOMPLETE,
    STATUS_INVALID,
    STATUS_UNKNOWN,
)

STATUS_ALIASES: dict[str, str] = {
    STATUS_PASS: "VALID",
    STATUS_WARN: "DEGRADED",
    STATUS_INCOMPLETE: "INCOMPLETE",
    STATUS_INVALID: "INVALID",
    STATUS_UNKNOWN: "UNKNOWN",
}

STATUS_PRIORITY: dict[str, int] = {
    STATUS_PASS: 0,
    STATUS_WARN: 1,
    STATUS_UNKNOWN: 2,
    STATUS_INCOMPLETE: 3,
    STATUS_INVALID: 4,
}

ISSUE_LIMIT = 500
GAP_LIMIT = 1000
CROSS_EXAMPLE_LIMIT = 10
EARLY_HISTORY_MIN_BARS = 10
EARLY_HISTORY_MIN_GAP_MS = 23 * 60 * 60 * 1000
EARLY_HISTORY_MAX_GAP_MS = 25 * 60 * 60 * 1000
CROSS_MISMATCH_TOLERANCE = 0.01
SPREAD_TOLERANCE_POINTS = 1

READ_ONLY_NOTES: tuple[str, ...] = (
    "Quality status is scoped to the requested UTC range, not a global store certificate.",
    "Read-only report: no manifest, parquet, revision, staging, lock, audit, cleanup or quarantine write.",
    "M1 aggregation is used only for consistency checks; it is never written as authoritative high-timeframe data.",
    "Deterministic fixture tests are not real MT5 operator acceptance.",
    "Requested ranges use left-closed, right-open [from, to) UTC boundaries.",
)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _iso(value: int | None) -> str | None:
    return None if value is None else quality_iso_utc(value)


def _max_status(*values: str) -> str:
    best = STATUS_PASS
    for value in values:
        if STATUS_PRIORITY[value] > STATUS_PRIORITY[best]:
            best = value
    return best


def _next_month(month: str) -> str:
    year_text, month_text = month.split("-")
    year = int(year_text)
    index = int(month_text)
    if index == 12:
        return f"{year + 1}-01"
    return f"{year}-{index + 1:02d}"


def _month_continuity(months: Sequence[str]) -> list[dict[str, str]]:
    gaps: list[dict[str, str]] = []
    ordered = list(months)
    for left, right in zip(ordered, ordered[1:]):
        if right != _next_month(left):
            gaps.append({"after": left, "before": right})
    return gaps


@dataclass
class _IssueCollector:
    """Bounded, deterministic issue list for an auditable JSON report."""

    limit: int = ISSUE_LIMIT
    issues: list[dict[str, Any]] = field(default_factory=list)
    omitted: int = 0

    def add(
        self,
        code: str,
        severity: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if severity not in {"error", "warning", "info"}:
            raise ValueError(f"unknown severity: {severity}")
        if len(self.issues) >= self.limit:
            self.omitted += 1
            return
        item: dict[str, Any] = {
            "code": code,
            "severity": severity,
            "message": message,
        }
        if details:
            item["details"] = dict(details)
        self.issues.append(item)

    def count(self, severity: str) -> int:
        return sum(1 for item in self.issues if item["severity"] == severity)

    def first(self, severity: str) -> dict[str, Any] | None:
        for item in self.issues:
            if item["severity"] == severity:
                return item
        return None


def _check_bars(
    bars: Sequence[Any],
    timeframe: str,
    issues: _IssueCollector,
) -> dict[str, Any]:
    """Validate the A1 Bar contract and UTC alignment for the requested bars."""

    duration = timeframe_ms(timeframe)
    checks: dict[str, Any] = {
        "bar_contract": True,
        "alignment": True,
        "close_time": True,
        "duplicate_keys": True,
        "logical_hash": True,
        "zero_volume_bars": 0,
    }
    seen: set[tuple[str, str, str, int]] = set()
    zero_volume = 0

    for bar in bars:
        key = bar.key
        if key in seen:
            checks["duplicate_keys"] = False
            issues.add(
                "duplicate_bar",
                "error",
                "duplicate bar key in validated store",
                {"timestamp": bar.timestamp, "timeframe": timeframe},
            )
        else:
            seen.add(key)

        try:
            validate_bar(bar)
        except DataError as exc:
            checks["bar_contract"] = False
            issues.add(
                "invalid_bar",
                "error",
                exc.message,
                {
                    "code": exc.code.value,
                    "timestamp": getattr(bar, "timestamp", None),
                    **dict(exc.details),
                },
            )
            continue

        if not is_aligned(bar.timestamp, timeframe):
            checks["alignment"] = False
            issues.add(
                "unaligned_bar",
                "error",
                "bar open timestamp is not aligned to the timeframe",
                {"timestamp": bar.timestamp, "timeframe": timeframe},
            )

        if bar.close_time != bar.timestamp + duration:
            checks["close_time"] = False
            issues.add(
                "bar_close_time_mismatch",
                "error",
                "bar close_time does not equal open + timeframe duration",
                {
                    "timestamp": bar.timestamp,
                    "close_time": bar.close_time,
                    "expected_close_time": bar.timestamp + duration,
                },
            )

        if bar.tick_volume == 0:
            zero_volume += 1

    checks["zero_volume_bars"] = zero_volume
    if zero_volume:
        issues.add(
            "zero_volume",
            "warning",
            "bars with zero tick_volume are present in the requested range",
            {"bars": zero_volume, "timeframe": timeframe},
        )
    return checks


def _filter_bars(
    bars: Sequence[Any],
    start_ms: int | None,
    end_ms: int | None,
) -> list[Any]:
    if start_ms is None and end_ms is None:
        return list(bars)
    result: list[Any] = []
    for bar in bars:
        if start_ms is not None and bar.timestamp < start_ms:
            continue
        if end_ms is not None and bar.timestamp >= end_ms:
            continue
        result.append(bar)
    return result


def _early_history(
    bars: Sequence[Any],
    timeframe: str,
    start_ms: int | None,
    end_ms: int | None,
) -> dict[str, Any]:
    """Detect the A1-D09 daily-like early-history prefix without inferring completeness.

    A1 evidence (docs/M4-A1_DELIVERY_REPORT.md:591) showed early bars across
    timeframes sharing daily spacing and identical OHLC/tick_volume.  This is a
    diagnostic flag, never proof that minute data is complete.
    """

    result: dict[str, Any] = {
        "applicable": timeframe in {"M1", "M5", "M15"},
        "daily_like_prefix": False,
        "prefix_bars": 0,
        "method": "consecutive_open_gaps_23_to_25_hours",
        "early_history_end": None,
        "intersects_requested": False,
        "minute_completeness": "UNKNOWN",
        "note": (
            "Early-history daily-like spacing is reported as diagnostic evidence only; "
            "it does not establish that intraday bars are complete."
        ),
    }
    if not result["applicable"] or len(bars) < EARLY_HISTORY_MIN_BARS:
        return result

    prefix = 1
    while prefix < len(bars):
        gap = bars[prefix].timestamp - bars[prefix - 1].timestamp
        if EARLY_HISTORY_MIN_GAP_MS <= gap <= EARLY_HISTORY_MAX_GAP_MS:
            prefix += 1
        else:
            break
    result["prefix_bars"] = prefix
    if prefix < EARLY_HISTORY_MIN_BARS:
        return result

    early_end = bars[prefix - 1].timestamp + timeframe_ms(timeframe)
    result["daily_like_prefix"] = True
    result["early_history_end"] = _iso(early_end)
    if start_ms is not None and not (start_ms < early_end):
        return result
    if end_ms is not None and bars[0].timestamp >= end_ms:
        return result
    result["intersects_requested"] = True
    return result


def _calendar_summary(
    calendar: TradingCalendar,
    symbol: str,
    start_ms: int | None,
    end_ms: int | None,
) -> dict[str, Any]:
    payload = calendar.to_dict()
    covers = bool(
        start_ms is not None
        and end_ms is not None
        and calendar.covers_utc(start_ms, end_ms)
    )
    payload["verified"] = calendar.verified
    payload["available"] = calendar.available
    payload["instrument_matches"] = calendar.instrument.casefold() == symbol.casefold()
    payload["covers_request"] = covers
    # Only a validated, nonempty Store can supply the effective range.
    payload["covers_effective_range"] = False
    return payload


def _calendar_authority(
    calendar: TradingCalendar,
    symbol: str,
    covers_range: bool,
) -> tuple[bool, str | None]:
    if not calendar.verified:
        return False, f"calendar status is {calendar.verification_status}"
    if calendar.instrument.casefold() != symbol.casefold():
        return False, "calendar instrument does not match the requested symbol"
    if not covers_range:
        return False, "calendar does not cover the requested UTC range"
    return True, None


def _group_timestamps(
    timestamps: Sequence[int],
    duration: int,
) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    if not timestamps:
        return groups
    start = previous = timestamps[0]
    count = 1
    for timestamp in timestamps[1:]:
        if timestamp - previous == duration:
            count += 1
        else:
            if len(groups) < GAP_LIMIT:
                groups.append(
                    {
                        "start": _iso(start),
                        "end": _iso(previous),
                        "bars": count,
                        "start_ms": start,
                        "end_ms": previous,
                    }
                )
            start = timestamp
            count = 1
        previous = timestamp
    if len(groups) < GAP_LIMIT:
        groups.append(
            {
                "start": _iso(start),
                "end": _iso(previous),
                "bars": count,
                "start_ms": start,
                "end_ms": previous,
            }
        )
    return groups


def _calendar_gap_check(
    calendar: TradingCalendar,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    observed: set[int],
    issues: _IssueCollector,
    *,
    covers_range: bool,
) -> dict[str, Any]:
    duration = timeframe_ms(timeframe)
    result: dict[str, Any] = {
        "performed": False,
        "basis": "none",
        "definitive": False,
        "reason": None,
        "status_effect": None,
        "expected_bars": 0,
        "observed_bars": len(observed),
        "missing_bars": 0,
        "unexpected_bars": 0,
        "gaps": [],
        "unexpected_examples": [],
        "provisional_missing_bars": 0,
    }

    if calendar.instrument.casefold() != symbol.casefold():
        result["reason"] = "calendar instrument mismatch"
        issues.add(
            "calendar_instrument_mismatch",
            "info",
            "calendar instrument does not match the requested symbol; gaps are not asserted",
            {"calendar_instrument": calendar.instrument, "symbol": symbol},
        )
        return result

    if not covers_range:
        result["reason"] = "calendar does not cover the requested range"
        issues.add(
            "calendar_range_not_covered",
            "info",
            "calendar does not cover the requested UTC range; gaps are not asserted",
            {"from": _iso(start_ms), "to": _iso(end_ms)},
        )
        return result

    if calendar.verification_status not in {CALENDAR_STATUS_VERIFIED, CALENDAR_STATUS_PROVISIONAL}:
        result["reason"] = f"calendar status is {calendar.verification_status}"
        issues.add(
            "calendar_not_verified",
            "info",
            "no verified trading calendar is available; gap completeness cannot be asserted",
            {"verification_status": calendar.verification_status},
        )
        return result

    try:
        expected = set(calendar.expected_opens(timeframe, start_ms, end_ms))
    except DataError as exc:
        # A failed projection is not evidence that the request was too long.
        code, message = {
            "range_too_large": (
                "calendar_range_too_large", "calendar expected-bar enumeration exceeded the engine limit",
            ),
            "invalid_session": (
                "calendar_session_invalid", "calendar session boundaries are invalid",
            ),
            "date_out_of_range": (
                "calendar_date_out_of_range", "calendar session falls outside supported dates",
            ),
        }.get(exc.details.get("reason"), ("calendar_enumeration_failed", "expected bar enumeration failed"))
        result["reason"] = message
        result["status_effect"] = STATUS_UNKNOWN
        issues.add(
            code,
            "warning",
            message,
            {"code": exc.code.value, "message": exc.message, "from": _iso(start_ms), "to": _iso(end_ms)},
        )
        return result

    definitive = calendar.verification_status == CALENDAR_STATUS_VERIFIED
    result["performed"] = True
    result["basis"] = "verified_calendar" if definitive else "provisional_calendar"
    result["definitive"] = definitive
    result["expected_bars"] = len(expected)
    result["observed_bars"] = len(observed)

    missing = sorted(expected - observed)
    unexpected = sorted(observed - expected)
    result["missing_bars"] = len(missing)
    result["unexpected_bars"] = len(unexpected)
    result["gaps"] = _group_timestamps(missing, duration)
    result["unexpected_examples"] = [_iso(value) for value in unexpected[:CROSS_EXAMPLE_LIMIT]]

    if unexpected:
        issues.add(
            "unexpected_bars",
            "warning",
            "bars exist outside the trading calendar's expected sessions",
            {"bars": len(unexpected), "examples": result["unexpected_examples"]},
        )

    if missing:
        if definitive:
            result["status_effect"] = STATUS_INCOMPLETE
            for gap in result["gaps"]:
                issues.add(
                    "calendar_gap",
                    "error",
                    "expected trading-session bars are missing",
                    {
                        "gap_start": gap["start"],
                        "gap_end": gap["end"],
                        "missing_bars": gap["bars"],
                    },
                )
        else:
            result["provisional_missing_bars"] = len(missing)
            issues.add(
                "provisional_calendar_gap",
                "warning",
                "provisional calendar suggests missing bars; the result is not treated as a definitive gap",
                {"bars": len(missing), "gaps": len(result["gaps"])},
            )
    return result


def _dataset_payload(
    dataset: ValidatedStore,
    paths: StorePaths,
) -> dict[str, Any]:
    manifest = dataset.manifest
    return {
        "source": manifest.source,
        "symbol": manifest.symbol,
        "timeframe": manifest.timeframe,
        "dataset_dir": str(paths.dataset_dir),
        "manifest_revision": manifest.manifest_revision,
        "generation": manifest.generation,
        "months": [entry.month for entry in manifest.months],
        "files": [
            {
                "month": entry.month,
                "path": entry.path,
                "generation": entry.generation,
                "sha256": entry.sha256,
                "bytes": entry.bytes,
                "rows": entry.rows,
                "first_open_time": _iso(entry.first_open_time_ms),
                "last_open_time": _iso(entry.last_open_time_ms),
            }
            for entry in manifest.months
        ],
        "rows_total": manifest.rows_total,
        "first_timestamp": _iso(manifest.first_timestamp),
        "last_timestamp": _iso(manifest.last_timestamp),
        "store_content_hash": manifest.content_hash,
        "quality_status_in_manifest": manifest.quality_status,
        "quality_status_in_manifest_semantic": STATUS_ALIASES.get(
            manifest.quality_status, manifest.quality_status
        ),
    }


@dataclass(frozen=True, slots=True)
class _ManifestSnapshot:
    """Bind the digest to the bytes parsed, even if a writer replaces the file."""

    manifest: Manifest | None = None
    sha256: str | None = None
    error: DataError | None = None

    @classmethod
    def read(cls, paths: StorePaths) -> _ManifestSnapshot:
        digest = None
        try:
            raw = read_manifest_bytes(paths.dataset_dir)
            if raw is None:
                return cls()
            digest = hashlib.sha256(raw).hexdigest()
            return cls(manifest=parse_manifest_bytes(raw), sha256=digest)
        except DataError as exc:
            return cls(sha256=digest, error=exc)


def _inputs_payload(
    dataset: ValidatedStore,
    manifest_sha: str | None,
    calendar: TradingCalendar,
) -> dict[str, Any]:
    manifest = dataset.manifest
    return {
        "manifest_sha256": manifest_sha,
        "months": [
            {
                "month": entry.month,
                "path": entry.path,
                "sha256": entry.sha256,
                "bytes": entry.bytes,
                "rows": entry.rows,
            }
            for entry in manifest.months
        ],
        "revision_files": [
            {
                "revision_id": ref.revision_id,
                "path": ref.path,
                "sha256": ref.sha256,
                "entries": ref.entries,
            }
            for ref in manifest.revision_files
        ],
        "calendar_sha256": calendar.file_sha256,
        "store_content_hash": manifest.content_hash,
    }


def _skeleton(
    paths: StorePaths,
    calendar: TradingCalendar,
    start_ms: int | None,
    end_ms: int | None,
    rule_version: str,
    now_ms: int,
) -> dict[str, Any]:
    return {
        "report_schema_version": 1,
        # v1 permits a caller-supplied rule label. It cannot select the engine.
        "engine_version": QUALITY_RULE_VERSION,
        "rule_version": rule_version,
        "generated_at": _iso(now_ms),
        "read_only": True,
        "source": paths.source,
        "symbol": paths.symbol,
        "timeframe": paths.timeframe,
        "requested": {
            "from": _iso(start_ms),
            "to": _iso(end_ms),
            "from_ms": start_ms,
            "to_ms": end_ms,
            "boundary": "[from,to)",
        },
        "status": STATUS_UNKNOWN,
        "status_semantic": STATUS_ALIASES[STATUS_UNKNOWN],
        "status_priority": STATUS_PRIORITY[STATUS_UNKNOWN],
        "reason": None,
        "dataset": None,
        "bars": 0,
        "coverage": {
            "requested_from": _iso(start_ms),
            "requested_to": _iso(end_ms),
            "dataset_first": None,
            "dataset_last": None,
            "complete": False,
            "reason": None,
            "month_gaps": [],
        },
        "checks": {
            "store_integrity": "unknown",
            "bar_contract": None,
            "coverage": None,
            "calendar_gap": None,
            "cross_timeframe": None,
            "read_only": True,
        },
        "calendar": _calendar_summary(calendar, paths.symbol, start_ms, end_ms),
        "gaps": [],
        "unexpected_bars": [],
        "cross_timeframe": None,
        "early_history": {
            "applicable": False,
            "daily_like_prefix": False,
            "prefix_bars": 0,
            "method": "not_evaluated",
            "early_history_end": None,
            "intersects_requested": False,
            "minute_completeness": "UNKNOWN",
            "note": "early history was not evaluated for this report",
        },
        "inputs": {
            "manifest_sha256": None,
            "months": [],
            "revision_files": [],
            "calendar_sha256": calendar.file_sha256,
            "store_content_hash": None,
        },
        "counts": {"errors": 0, "warnings": 0, "info": 0, "issues_omitted": 0, "total": 0},
        "issues": [],
        "notes": list(READ_ONLY_NOTES),
    }


def _finalize(payload: dict[str, Any], issues: _IssueCollector) -> dict[str, Any]:
    payload["issues"] = list(issues.issues)
    payload["counts"] = {
        "errors": issues.count("error"),
        "warnings": issues.count("warning"),
        "info": issues.count("info"),
        "issues_omitted": issues.omitted,
        "total": len(issues.issues) + issues.omitted,
    }
    return payload


def _set_status(payload: dict[str, Any], status: str) -> None:
    payload["status"] = status
    payload["status_semantic"] = STATUS_ALIASES[status]
    payload["status_priority"] = STATUS_PRIORITY[status]


def _first_message(issues: _IssueCollector, severity: str) -> str | None:
    item = issues.first(severity)
    return None if item is None else str(item["message"])


def _invalid_report(
    paths: StorePaths,
    calendar: TradingCalendar,
    start_ms: int | None,
    end_ms: int | None,
    rule_version: str,
    now_ms: int,
    exc: DataError,
    manifest_sha: str | None,
) -> dict[str, Any]:
    issues = _IssueCollector()
    issues.add(
        "store_integrity",
        "error",
        exc.message,
        {"code": exc.code.value, **dict(exc.details)},
    )
    payload = _skeleton(paths, calendar, start_ms, end_ms, rule_version, now_ms)
    payload["inputs"]["manifest_sha256"] = manifest_sha
    payload["coverage"] = {
        "requested_from": _iso(start_ms),
        "requested_to": _iso(end_ms),
        "dataset_first": None,
        "dataset_last": None,
        "complete": False,
        "reason": "store_integrity_failed",
        "month_gaps": [],
    }
    payload["checks"]["store_integrity"] = "failed"
    payload["checks"]["coverage"] = {
        "complete": False,
        "reason": "store_integrity_failed",
    }
    _set_status(payload, STATUS_INVALID)
    payload["reason"] = exc.message
    return _finalize(payload, issues)


def _missing_report(
    paths: StorePaths,
    calendar: TradingCalendar,
    start_ms: int | None,
    end_ms: int | None,
    rule_version: str,
    now_ms: int,
) -> dict[str, Any]:
    issues = _IssueCollector()
    issues.add(
        "dataset_missing",
        "warning",
        "no committed Parquet store exists for this source/symbol/timeframe",
        {"dataset_dir": str(paths.dataset_dir)},
    )
    payload = _skeleton(paths, calendar, start_ms, end_ms, rule_version, now_ms)
    payload["coverage"] = {
        "requested_from": _iso(start_ms),
        "requested_to": _iso(end_ms),
        "dataset_first": None,
        "dataset_last": None,
        "complete": False,
        "reason": "dataset_missing",
        "month_gaps": [],
    }
    payload["checks"]["store_integrity"] = "missing"
    payload["checks"]["coverage"] = {
        "complete": False,
        "reason": "dataset_missing",
    }
    _set_status(payload, STATUS_INCOMPLETE)
    payload["reason"] = "no committed dataset for the requested store"
    return _finalize(payload, issues)


def _empty_report(
    paths: StorePaths,
    calendar: TradingCalendar,
    start_ms: int | None,
    end_ms: int | None,
    rule_version: str,
    now_ms: int,
    manifest: Manifest,
    manifest_sha: str | None,
) -> dict[str, Any]:
    issues = _IssueCollector()
    issues.add(
        "dataset_empty",
        "warning",
        "the authoritative manifest contains no committed month files",
        {"manifest_revision": manifest.manifest_revision},
    )
    payload = _skeleton(paths, calendar, start_ms, end_ms, rule_version, now_ms)
    payload["dataset"] = {
        "source": manifest.source,
        "symbol": manifest.symbol,
        "timeframe": manifest.timeframe,
        "dataset_dir": str(paths.dataset_dir),
        "manifest_revision": manifest.manifest_revision,
        "generation": manifest.generation,
        "months": [],
        "files": [],
        "rows_total": 0,
        "first_timestamp": None,
        "last_timestamp": None,
        "store_content_hash": manifest.content_hash,
        "quality_status_in_manifest": manifest.quality_status,
        "quality_status_in_manifest_semantic": STATUS_ALIASES.get(
            manifest.quality_status, manifest.quality_status
        ),
    }
    payload["inputs"]["manifest_sha256"] = manifest_sha
    payload["coverage"] = {
        "requested_from": _iso(start_ms),
        "requested_to": _iso(end_ms),
        "dataset_first": None,
        "dataset_last": None,
        "complete": False,
        "reason": "dataset_empty",
        "month_gaps": [],
    }
    payload["checks"]["store_integrity"] = "empty"
    payload["checks"]["coverage"] = {
        "complete": False,
        "reason": "dataset_empty",
    }
    _set_status(payload, STATUS_INCOMPLETE)
    payload["reason"] = "the authoritative store has no committed data"
    return _finalize(payload, issues)


def resolve_cross_pairs(
    timeframe: str,
    requested: Sequence[str] | None,
    auto_cross: bool,
    *,
    m1_available: bool,
) -> list[tuple[str, str]]:
    """Return (target_timeframe, reference_timeframe) pairs.

    M1 requested: explicit higher timeframes are targets, M1 is the reference.
    Higher timeframe requested: explicit lower timeframes are references, the
    requested timeframe is the target; when no explicit list is supplied and
    auto_cross is enabled, M1 is added if its manifest exists.
    """

    order = {name: index for index, name in enumerate(TIMEFRAME_ORDER)}
    if timeframe not in order:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            f"unsupported timeframe: {timeframe}",
        )

    names: list[str] = []
    if requested:
        names.extend(str(name).strip().upper() for name in requested if str(name).strip())

    pairs: list[tuple[str, str]] = []
    if timeframe == "M1":
        for name in names:
            if name not in order:
                raise DataError(DataErrorCode.INVALID_ARGUMENT, f"unsupported timeframe: {name}")
            if order[name] <= order["M1"]:
                raise DataError(
                    DataErrorCode.INVALID_ARGUMENT,
                    "cross-timeframe check against M1 requires a higher timeframe",
                )
            pairs.append((name, "M1"))
    else:
        for name in names:
            if name not in order:
                raise DataError(DataErrorCode.INVALID_ARGUMENT, f"unsupported timeframe: {name}")
            if order[name] >= order[timeframe]:
                raise DataError(
                    DataErrorCode.INVALID_ARGUMENT,
                    "cross-timeframe reference must be lower than the requested timeframe",
                )
            pairs.append((timeframe, name))
        if auto_cross and not names and m1_available:
            pairs.append((timeframe, "M1"))
    return pairs


def _cross_options(requested: Iterable[str] | None) -> tuple[str, ...]:
    """Freeze raw options for evaluation and publication, preserving spelling and repeats."""
    if requested is None:
        return ()
    if isinstance(requested, (str, bytes)):
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "expected a list of cross timeframes")
    try:
        names = tuple(requested)
    except TypeError as exc:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "expected a list of cross timeframes") from exc
    # Historical option replay ignores blank entries. Never let a new explicit
    # blank turn into an implicit M1 query.
    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "expected a non-empty cross timeframe")
    return names


def _aggregate_reference(
    reference_map: Mapping[int, Any],
    target_timestamp: int,
    target_duration: int,
    reference_duration: int,
) -> tuple[dict[str, Any] | None, list[int]]:
    if target_duration % reference_duration != 0:
        return None, []
    count = target_duration // reference_duration
    timestamps = [target_timestamp + index * reference_duration for index in range(count)]
    missing = [timestamp for timestamp in timestamps if timestamp not in reference_map]
    if missing:
        return None, missing
    rows = [reference_map[timestamp] for timestamp in timestamps]
    spreads = [row.spread_points for row in rows if row.spread_points is not None]
    return (
        {
            "open": rows[0].open,
            "high": max(row.high for row in rows),
            "low": min(row.low for row in rows),
            "close": rows[-1].close,
            "tick_volume": sum(row.tick_volume for row in rows),
            "spread_points": (sum(spreads) / len(spreads)) if spreads else None,
            "source_bars": count,
        },
        [],
    )


def _cross_timeframe_report(
    paths: StorePaths,
    dataset: ValidatedStore,
    target_tf: str,
    reference_tf: str,
    start_ms: int | None,
    end_ms: int | None,
    issues: _IssueCollector,
) -> dict[str, Any]:
    primary_is_target = target_tf == paths.timeframe
    # The requested targets are known even when a chosen reference is absent.
    target_bars = _filter_bars(dataset.bars, start_ms, end_ms) if primary_is_target else []
    aux_tf = reference_tf if primary_is_target else target_tf
    aux_role = "reference" if primary_is_target else "target"
    auxiliary_input: dict[str, Any] = {
        "timeframe": aux_tf,
        "generation": None,
        "manifest_hash": None,
        "store_content_hash": None,
    }
    result: dict[str, Any] = {
        "target_timeframe": target_tf,
        "reference_timeframe": reference_tf,
        "auxiliary_input": auxiliary_input,
        "status": STATUS_UNKNOWN,
        "reason": None,
        "target_bars": len(target_bars),
        "compared": 0,
        "insufficient": len(target_bars),
        "mismatched": 0,
        "volume_mismatches": 0,
        "spread_warnings": 0,
        "mismatch_ratio": None,
        "examples": [],
        "volume_examples": [],
        "note": "M1 aggregation is validation-only and never written as authoritative data.",
    }

    try:
        target_duration = timeframe_ms(target_tf)
        reference_duration = timeframe_ms(reference_tf)
    except DataError as exc:
        result["reason"] = exc.message
        return result
    if target_duration % reference_duration != 0:
        result["reason"] = "target timeframe is not an integer multiple of the reference timeframe"
        issues.add(
            "cross_timeframe_invalid_pair",
            "warning",
            result["reason"],
            {"target": target_tf, "reference": reference_tf},
        )
        return result

    aux_paths = replace(paths, timeframe=aux_tf)
    snapshot = _ManifestSnapshot.read(aux_paths)
    auxiliary_input["manifest_hash"] = snapshot.sha256
    try:
        if snapshot.error is not None:
            raise snapshot.error
        if snapshot.manifest is None:
            result["reason"] = f"{aux_role} dataset is missing: {aux_tf}"
            issues.add(
                f"cross_timeframe_{aux_role}_missing",
                "warning",
                f"{aux_role} timeframe dataset is missing; cross-check cannot be performed",
                {aux_role: aux_tf},
            )
            return result
        aux_store = validate_manifest_files(aux_paths, snapshot.manifest)
    except DataError as exc:
        result["reason"] = f"{aux_role} dataset is not readable: {exc.message}"
        issues.add(
            f"cross_timeframe_{aux_role}_unreadable",
            "warning",
            result["reason"],
            {"code": exc.code.value, aux_role: aux_tf},
        )
        return result

    auxiliary_input["generation"] = aux_store.manifest.generation
    auxiliary_input["store_content_hash"] = aux_store.manifest.content_hash
    if not primary_is_target:
        target_bars = _filter_bars(aux_store.bars, start_ms, end_ms)
        result["target_bars"] = len(target_bars)
    result["insufficient"] = 0
    reference_store = aux_store if primary_is_target else dataset

    reference_map = {bar.timestamp: bar for bar in reference_store.bars}

    for target in target_bars:
        aggregate, missing = _aggregate_reference(
            reference_map,
            target.timestamp,
            target_duration,
            reference_duration,
        )
        if aggregate is None:
            result["insufficient"] += 1
            if missing and len(result["examples"]) < CROSS_EXAMPLE_LIMIT:
                result["examples"].append(
                    {
                        "kind": "insufficient_reference",
                        "timestamp": _iso(target.timestamp),
                        "missing_reference_bars": [_iso(value) for value in missing[:5]],
                    }
                )
            continue

        result["compared"] += 1
        mismatch = (
            target.open != aggregate["open"]
            or target.high != aggregate["high"]
            or target.low != aggregate["low"]
            or target.close != aggregate["close"]
        )
        if mismatch:
            result["mismatched"] += 1
            if len(result["examples"]) < CROSS_EXAMPLE_LIMIT:
                result["examples"].append(
                    {
                        "kind": "ohlc_mismatch",
                        "timestamp": _iso(target.timestamp),
                        "target": {
                            "open": target.open,
                            "high": target.high,
                            "low": target.low,
                            "close": target.close,
                        },
                        "aggregate": {
                            "open": aggregate["open"],
                            "high": aggregate["high"],
                            "low": aggregate["low"],
                            "close": aggregate["close"],
                        },
                    }
                )
        if target.tick_volume != aggregate["tick_volume"]:
            result["volume_mismatches"] += 1
            if len(result["volume_examples"]) < CROSS_EXAMPLE_LIMIT:
                result["volume_examples"].append(
                    {
                        "timestamp": _iso(target.timestamp),
                        "target_tick_volume": target.tick_volume,
                        "aggregate_tick_volume": aggregate["tick_volume"],
                    }
                )
        if (
            target.spread_points is not None
            and aggregate["spread_points"] is not None
            and abs(target.spread_points - aggregate["spread_points"]) > SPREAD_TOLERANCE_POINTS
        ):
            result["spread_warnings"] += 1

    if result["compared"] == 0:
        result["status"] = STATUS_UNKNOWN
        if result["target_bars"] == 0:
            result["reason"] = "no target bars in the requested range"
        else:
            result["reason"] = "no target bar has a complete reference composition"
        issues.add(
            "cross_timeframe_unverifiable",
            "warning",
            "cross-timeframe consistency cannot be verified for the requested range",
            {
                "target": target_tf,
                "reference": reference_tf,
                "target_bars": result["target_bars"],
                "insufficient": result["insufficient"],
            },
        )
        return result

    # Report what was compared even if other targets lack a complete reference.
    # Coverage still controls whether the threshold can be applied.
    ratio = result["mismatched"] / result["compared"]
    result["mismatch_ratio"] = round(ratio, 6)
    if result["insufficient"] > 0:
        result["status"] = STATUS_UNKNOWN
        result["reason"] = "reference data is incomplete for one or more target bars"
        issues.add(
            "cross_timeframe_insufficient_reference",
            "warning",
            "reference bars are missing for some target bars; those bars were not compared",
            {
                "target": target_tf,
                "reference": reference_tf,
                "insufficient": result["insufficient"],
            },
        )
        return result

    if result["mismatched"] == 0:
        if result["volume_mismatches"] or result["spread_warnings"]:
            result["status"] = STATUS_WARN
            result["reason"] = "OHLC matches; volume or spread differences are diagnostic warnings"
            issues.add(
                "cross_timeframe_volume_or_spread",
                "warning",
                result["reason"],
                {
                    "target": target_tf,
                    "reference": reference_tf,
                    "volume_mismatches": result["volume_mismatches"],
                    "spread_warnings": result["spread_warnings"],
                },
            )
        else:
            result["status"] = STATUS_PASS
            result["reason"] = "target OHLC matches the reference aggregation"
        return result

    details = {
        "target": target_tf,
        "reference": reference_tf,
        "mismatched": result["mismatched"],
        "compared": result["compared"],
        "ratio": result["mismatch_ratio"],
    }
    if ratio <= CROSS_MISMATCH_TOLERANCE:
        result["status"] = STATUS_WARN
        result["reason"] = "a small fraction of target OHLC differs from the reference aggregation"
        issues.add(
            "cross_timeframe_mismatch",
            "warning",
            result["reason"],
            details,
        )
    else:
        result["status"] = STATUS_INCOMPLETE
        result["reason"] = "target OHLC differs materially from the reference aggregation"
        issues.add(
            "cross_timeframe_mismatch",
            "error",
            result["reason"],
            details,
        )
    return result


def build_quality_report(
    paths: StorePaths,
    calendar: TradingCalendar | None = None,
    *,
    requested_from: int | None = None,
    requested_to: int | None = None,
    cross_timeframes: Iterable[str] | None = None,
    auto_cross: bool = True,
    rule_version: str = QUALITY_RULE_VERSION,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build a deterministic, read-only quality report for one store.

    The function does not create a lock.  It loads the manifest and all monthly
    Parquet files through the existing validating reader, so a corrupt file
    yields INVALID rather than a partial silent read.
    """

    if not isinstance(rule_version, str) or not rule_version.strip():
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "rule_version must be a non-empty label")
    for value in (requested_from, requested_to, now_ms):
        if value is not None:
            validate_quality_ms(value)
    if requested_from is not None and requested_to is not None and requested_from >= requested_to:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            "requested_from must be strictly earlier than requested_to",
        )

    # Validate every explicit direction before any Store access, including the
    # missing, empty and invalid primary paths. Automatic discovery stays lazy.
    pairs = resolve_cross_pairs(
        paths.timeframe, _cross_options(cross_timeframes), auto_cross, m1_available=False,
    )
    calendar_obj = calendar if calendar is not None else unavailable_calendar()
    now = _now_ms() if now_ms is None else now_ms

    snapshot = _ManifestSnapshot.read(paths)
    try:
        if snapshot.error is not None:
            raise snapshot.error
        if snapshot.manifest is None:
            return _missing_report(
                paths, calendar_obj, requested_from, requested_to, rule_version, now
            )
        manifest = snapshot.manifest
        # Only a matching empty manifest represents this dataset. Let the
        # normal Store validator diagnose any misplaced manifest.
        if not manifest.months and (
            manifest.source, manifest.symbol, manifest.timeframe
        ) == (paths.source, paths.symbol, paths.timeframe):
            return _empty_report(
                paths, calendar_obj, requested_from, requested_to, rule_version,
                now, manifest, snapshot.sha256,
            )
        dataset = validate_manifest_files(paths, manifest)
    except DataError as exc:
        return _invalid_report(
            paths, calendar_obj, requested_from, requested_to, rule_version,
            now, exc, snapshot.sha256,
        )

    issues = _IssueCollector()
    payload = _skeleton(paths, calendar_obj, requested_from, requested_to, rule_version, now)
    payload["dataset"] = _dataset_payload(dataset, paths)
    payload["inputs"] = _inputs_payload(dataset, snapshot.sha256, calendar_obj)
    payload["checks"]["store_integrity"] = "passed"

    duration = timeframe_ms(paths.timeframe)
    manifest = dataset.manifest
    first = manifest.first_timestamp
    last = manifest.last_timestamp
    effective_from = requested_from if requested_from is not None else first
    effective_to = requested_to if requested_to is not None else (
        last + duration if last is not None else None
    )
    # Two explicit bounds were already validated. Only filling an omitted
    # endpoint can leave a nonpositive window. Keep those bounds for filtering:
    # passing two None values to the primary or auxiliary would select all bars.
    outside = (
        effective_from is not None and effective_to is not None and effective_from >= effective_to
    )

    coverage_complete = True
    coverage_reason: str | None = None
    if first is None or last is None:
        coverage_complete = False
        coverage_reason = "empty_dataset"
    elif outside:
        coverage_complete = False
        coverage_reason = "requested_range_outside_dataset"
    else:
        if effective_from is not None and effective_from < first:
            coverage_complete = False
            coverage_reason = "requested_range_starts_before_dataset"
        if effective_to is not None and effective_to > last + duration:
            coverage_complete = False
            coverage_reason = "requested_range_ends_after_dataset"

    month_gaps = _month_continuity([entry.month for entry in manifest.months])
    if month_gaps:
        coverage_complete = False
        if not outside:
            coverage_reason = "month_gap"
        for gap in month_gaps:
            issues.add(
                "month_gap",
                "warning",
                "committed month files are not contiguous",
                {"after": gap["after"], "before": gap["before"]},
            )

    coverage = {
        "requested_from": _iso(requested_from),
        "requested_to": _iso(requested_to),
        "effective_from": None if outside else _iso(effective_from),
        "effective_to": None if outside else _iso(effective_to),
        "dataset_first": _iso(first),
        "dataset_last": _iso(last),
        "complete": coverage_complete,
        "reason": coverage_reason,
        "month_gaps": month_gaps,
    }
    payload["coverage"] = coverage
    payload["checks"]["coverage"] = {
        "complete": coverage_complete,
        "reason": coverage_reason,
    }

    range_bars = _filter_bars(dataset.bars, effective_from, effective_to)
    payload["bars"] = len(range_bars)
    base_checks = _check_bars(range_bars, paths.timeframe, issues)
    payload["checks"]["bar_contract"] = base_checks

    early = _early_history(dataset.bars, paths.timeframe, effective_from, effective_to)
    payload["early_history"] = early
    if early["daily_like_prefix"] and early["intersects_requested"]:
        issues.add(
            "early_history_daily_like",
            "warning",
            "the requested range intersects a daily-like early-history prefix; minute completeness is UNKNOWN",
            {
                "prefix_bars": early["prefix_bars"],
                "early_history_end": early["early_history_end"],
                "minute_completeness": "UNKNOWN",
            },
        )

    observed = {bar.timestamp for bar in range_bars}
    if effective_from is None or effective_to is None or outside:
        gap_result = {
            "performed": False,
            "basis": "none",
            "definitive": False,
            "reason": "no effective requested range",
            "status_effect": None,
            "expected_bars": 0,
            "observed_bars": len(observed),
            "missing_bars": 0,
            "unexpected_bars": 0,
            "gaps": [],
            "unexpected_examples": [],
            "provisional_missing_bars": 0,
        }
    else:
        # An unrelated calendar must not project an implicit date into its zone.
        if payload["calendar"]["instrument_matches"]:
            payload["calendar"]["covers_effective_range"] = (
                payload["calendar"]["covers_request"]
                if requested_from is not None and requested_to is not None
                else calendar_obj.covers_utc(effective_from, effective_to)
            )
        gap_result = _calendar_gap_check(
            calendar_obj,
            paths.symbol,
            paths.timeframe,
            effective_from,
            effective_to,
            observed,
            issues,
            covers_range=payload["calendar"]["covers_effective_range"],
        )
    payload["checks"]["calendar_gap"] = gap_result
    payload["gaps"] = gap_result["gaps"]
    payload["unexpected_bars"] = gap_result["unexpected_examples"]

    if (
        not pairs and auto_cross and paths.timeframe != "M1"
        and replace(paths, timeframe="M1").manifest_path.is_file()
    ):
        pairs.append((paths.timeframe, "M1"))
    # With a fixed primary each distinct pair identifies one auxiliary input.
    # Replay bounded results and findings in request order, never whole datasets.
    evaluated: dict[tuple[str, str], tuple[dict[str, Any], _IssueCollector]] = {}
    cross_reports: list[dict[str, Any]] = []
    cross_overall: dict[str, Any] | None = None
    for pair in pairs:
        if pair not in evaluated:
            findings = _IssueCollector()
            pair_report = _cross_timeframe_report(
                paths, dataset, *pair, effective_from, effective_to, findings,
            )
            evaluated[pair] = pair_report, findings
        else:
            pair_report, findings = evaluated[pair]
            pair_report = deepcopy(pair_report)
        cross_reports.append(pair_report)
        for finding in findings.issues:
            issues.add(**finding)
        issues.omitted += findings.omitted
    if cross_reports:
        cross_status = STATUS_PASS
        for report in cross_reports:
            cross_status = _max_status(cross_status, report["status"])
        cross_overall = {
            "status": cross_status,
            "reports": cross_reports,
        }
    payload["cross_timeframe"] = cross_overall
    payload["checks"]["cross_timeframe"] = None if cross_overall is None else cross_overall["status"]

    status = STATUS_PASS
    if not base_checks["bar_contract"]:
        status = _max_status(status, STATUS_INVALID)
    if not coverage_complete:
        status = _max_status(status, STATUS_INCOMPLETE)
    if gap_result["status_effect"]:
        status = _max_status(status, gap_result["status_effect"])
    if cross_overall is not None:
        status = _max_status(status, cross_overall["status"])

    if status == STATUS_PASS:
        if (
            base_checks["zero_volume_bars"]
            or gap_result["unexpected_bars"]
            or (early["daily_like_prefix"] and early["intersects_requested"])
        ):
            status = STATUS_WARN

    authority, authority_reason = _calendar_authority(
        calendar_obj, paths.symbol, payload["calendar"]["covers_effective_range"],
    )
    if status in {STATUS_PASS, STATUS_WARN} and not authority:
        status = STATUS_UNKNOWN

    _set_status(payload, status)

    if status == STATUS_INVALID:
        payload["reason"] = _first_message(issues, "error") or "data contract validation failed"
    elif status == STATUS_INCOMPLETE:
        if not coverage_complete:
            payload["reason"] = coverage_reason or "requested range is not fully covered"
        elif gap_result["status_effect"] == STATUS_INCOMPLETE:
            payload["reason"] = f"{gap_result['missing_bars']} expected trading-session bars are missing"
        elif cross_overall is not None and cross_overall["status"] == STATUS_INCOMPLETE:
            payload["reason"] = "cross-timeframe consistency failed materially"
        else:
            payload["reason"] = "the requested range is incomplete"
    elif status == STATUS_UNKNOWN:
        if not authority:
            payload["reason"] = authority_reason or "quality cannot be determined without a verified calendar"
        elif gap_result["status_effect"] == STATUS_UNKNOWN:
            payload["reason"] = gap_result["reason"] or "gap assessment could not be completed"
        elif cross_overall is not None and cross_overall["status"] == STATUS_UNKNOWN:
            payload["reason"] = "cross-timeframe consistency could not be verified"
        else:
            payload["reason"] = "quality cannot be determined from the available evidence"
    elif status == STATUS_WARN:
        payload["reason"] = _first_message(issues, "warning") or "non-fatal quality findings are present"
    else:
        payload["reason"] = "all enabled quality rules passed for the requested range"

    return _finalize(payload, issues)
