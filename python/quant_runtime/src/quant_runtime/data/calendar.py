"""Versioned, auditable trading-calendar contract for M4-A2-3.1.

The calendar is an operator-supplied, versioned artifact. It is deliberately
separate from the quality engine so a missing real Exness session table is
reported as UNAVAILABLE/PENDING_OPERATOR instead of being guessed from generic
FX hours. The loader never downloads, repairs or silently replaces a calendar.

Times in weekly/holiday sessions are local wall-clock times in the declared IANA
timezone. The engine converts each session boundary to UTC using zoneinfo, so a
DST transition changes the UTC boundary instead of being modelled as a fixed
offset. A boundary in a DST gap advances in one-hour steps for up to three
hours. Ambiguous boundaries use the earlier occurrence (fold=0).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from quant_runtime.data.contract import SUPPORTED_SYMBOL, parse_utc_ms
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality_time import quality_utc_datetime
from quant_runtime.data.timeframes import TIMEFRAME_ORDER, timeframe_ms

CALENDAR_SCHEMA_VERSION = 1
CALENDAR_STATUS_VERIFIED = "VERIFIED"
CALENDAR_STATUS_PROVISIONAL = "PROVISIONAL"
CALENDAR_STATUS_PENDING_OPERATOR = "PENDING_OPERATOR"
CALENDAR_STATUS_UNAVAILABLE = "UNAVAILABLE"
CALENDAR_STATUSES = (
    CALENDAR_STATUS_VERIFIED,
    CALENDAR_STATUS_PROVISIONAL,
    CALENDAR_STATUS_PENDING_OPERATOR,
    CALENDAR_STATUS_UNAVAILABLE,
)
MAX_EXPECTED_BARS = 5_000_000
_DAY_MINUTES = 24 * 60
_GAP_SHIFT_HOURS = 3
_CLOCK_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
_CLOCK_END_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00$")


def _invalid(message: str, **details: object) -> DataError:
    return DataError(DataErrorCode.CALENDAR_INVALID, message, details=dict(details))


def _invalid_session(message: str, day: date, **details: object) -> DataError:
    return _invalid(message, reason="invalid_session", date=day.isoformat(), **details)


def _date_error(zone: ZoneInfo) -> DataError:
    return _invalid(
        "calendar time outside supported dates", reason="date_out_of_range", timezone=zone.key,
    )


def _require(payload: Mapping[str, Any], fields: Sequence[str], what: str) -> None:
    missing = [field for field in fields if field not in payload]
    if missing:
        raise _invalid(f"{what} is missing required fields", missing=missing)


def _as_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{field} must be a non-empty string")
    return value.strip()


def _as_optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _as_text(value, field)


def _as_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{field} must be a boolean")
    return value


def _parse_date(value: object, field: str) -> date:
    text = _as_text(value, field)
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise _invalid(f"{field} must be an ISO date", value=text) from exc


def _parse_clock(value: object, field: str, *, allow_24: bool = False) -> int:
    text = _as_text(value, field)
    pattern = _CLOCK_END_RE if allow_24 else _CLOCK_RE
    if not pattern.fullmatch(text):
        raise _invalid(f"{field} must be HH:MM", value=text)
    if text == "24:00":
        if not allow_24:
            raise _invalid(f"{field} must be before 24:00", value=text)
        return 24 * 60
    hour, minute = text.split(":", 1)
    return int(hour) * 60 + int(minute)


def _clock_text(minutes: int) -> str:
    if minutes == 24 * 60:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@dataclass(frozen=True, slots=True)
class WeeklySession:
    """One recurring local session. weekday is ISO: 1=Monday, 7=Sunday."""

    weekday: int
    start: str
    end: str

    @property
    def start_minute(self) -> int:
        return _parse_clock(self.start, "weekly_sessions.start")

    @property
    def end_minute(self) -> int:
        return _parse_clock(self.end, "weekly_sessions.end", allow_24=True)

    def to_dict(self) -> dict[str, object]:
        return {"weekday": self.weekday, "start": self.start, "end": self.end}


@dataclass(frozen=True, slots=True)
class HolidayRule:
    day: date
    closed: bool
    sessions: tuple[tuple[str, str], ...]
    note: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "date": self.day.isoformat(),
            "closed": self.closed,
            "sessions": [{"start": start, "end": end} for start, end in self.sessions],
            "note": self.note,
        }


@dataclass(frozen=True, slots=True)
class TradingCalendar:
    calendar_schema_version: int
    source_name: str
    source_reference: str | None
    instrument: str
    timezone: str
    calendar_version: str
    effective_from: date | None
    effective_to: date | None
    retrieved_at: str | None
    verification_status: str
    verification_notes: str | None
    weekly_sessions: tuple[WeeklySession, ...]
    holidays: tuple[HolidayRule, ...]
    file_sha256: str | None
    raw: Mapping[str, Any]

    @property
    def verified(self) -> bool:
        return self.verification_status == CALENDAR_STATUS_VERIFIED

    @property
    def available(self) -> bool:
        return bool(self.weekly_sessions or self.holidays)

    def covers_utc(self, start_ms: int, end_ms: int) -> bool:
        """True when the whole requested UTC interval is inside the calendar life.

        Calendar life is expressed in local dates. A request that starts or ends
        outside effective_from/effective_to is not silently treated as covered.
        A date that cannot be projected into the zone raises CALENDAR_INVALID.
        """
        return self._covered_dates(start_ms, end_ms) is not None

    def _covered_dates(self, start_ms: int, end_ms: int) -> tuple[ZoneInfo, date, date] | None:
        if self.effective_from is None or start_ms >= end_ms:
            return None
        try:
            zone = ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError:
            return None
        try:
            start_local = quality_utc_datetime(start_ms).astimezone(zone).date()
            end_local = quality_utc_datetime(end_ms - 1).astimezone(zone).date()
        except (DataError, OverflowError, ValueError) as exc:
            raise _date_error(zone) from exc
        first, last = sorted((start_local, end_local))
        # A rollback can cross midnight and hide an entire date between
        # endpoints, e.g. St John's 2009-11-01 00:01 -> 23:01 the day before.
        # The instant before the second midnight disambiguates a rollback
        # across dates from one that merely repeats the first hour.
        repeat = _repeated_midnight(first, zone)
        if repeat and start_ms < repeat[1] <= end_ms:
            prior = quality_utc_datetime(repeat[1] - 1).astimezone(zone).date()
            first = min(first, prior)
        if last < date.max:
            tomorrow = last + timedelta(days=1)
            repeat = _repeated_midnight(tomorrow, zone)
            if repeat and start_ms <= repeat[0] < end_ms:
                last = tomorrow
        if first < self.effective_from:
            return None
        if self.effective_to is not None and last > self.effective_to:
            return None
        return zone, first, last

    def expected_opens(self, timeframe: str, start_ms: int, end_ms: int) -> tuple[int, ...]:
        """Return expected bar-open timestamps in [start_ms, end_ms), UTC.

        A bar is expected only when it is fully contained in a session. Weekend
        and holiday closures therefore produce no expected opens, and a request
        spanning a closure is not automatically a data gap.
        """
        if timeframe not in TIMEFRAME_ORDER:
            raise _invalid(f"unsupported timeframe {timeframe!r}")
        if start_ms >= end_ms:
            return ()
        if not self.weekly_sessions and not self.holidays:
            return ()
        dates = self._covered_dates(start_ms, end_ms)
        if dates is None:
            return ()
        duration = timeframe_ms(timeframe)
        rough = max(0, (end_ms - start_ms) // duration)
        if rough > MAX_EXPECTED_BARS:
            raise _invalid(
                "requested calendar expansion is too large",
                reason="range_too_large",
                timeframe=timeframe,
                requested_bars=rough,
            )
        zone, local_start, local_end = dates
        first = local_start.toordinal()
        out: set[int] = set()
        holiday_map = {rule.day: rule for rule in self.holidays}
        # During a rollback the following date's first midnight may already
        # have occurred before this window. Its session can still be open.
        if local_end < date.max:
            tomorrow = local_end + timedelta(days=1)
            repeat = _repeated_midnight(tomorrow, zone)
            if repeat and repeat[0] < start_ms < repeat[1]:
                local_end = tomorrow
        # A prior overnight close may shift across a second midnight.
        for ordinal in range(max(date.min.toordinal(), first - 2), local_end.toordinal() + 1):
            day = date.fromordinal(ordinal)
            for start_minute, end_minute in self._sessions_for_day(day, holiday_map):
                if ordinal < first:
                    close = _carry_close(
                        day, start_minute, end_minute, first, zone, effective_from=self.effective_from,
                    )
                    if close is None or _session_ms(close) <= start_ms:
                        continue
                if day == local_end and end_minute < start_minute:
                    # Do not require the next day to exist for an overnight
                    # session that has not opened by the exclusive request end.
                    if _session_ms(_localize(day, start_minute, zone)) >= end_ms:
                        continue
                session_start, session_end = _session_bounds(day, start_minute, end_minute, zone)
                left = max(start_ms, session_start)
                right = min(end_ms, session_end)
                if left >= right:
                    continue
                current = _ceil_to(left, duration)
                while current + duration <= right:
                    out.add(current)
                    current += duration
        return tuple(sorted(out))

    def _sessions_for_day(
        self, day: date, holiday_map: Mapping[date, HolidayRule]
    ) -> list[tuple[int, int]]:
        rule = holiday_map.get(day)
        if rule is not None:
            if rule.closed:
                return []
            return [
                (_parse_clock(start, "holiday.sessions.start"), _parse_clock(end, "holiday.sessions.end", allow_24=True))
                for start, end in rule.sessions
            ]
        weekday = day.isoweekday()
        return [
            (session.start_minute, session.end_minute)
            for session in self.weekly_sessions
            if session.weekday == weekday
        ]

    def to_dict(self) -> dict[str, object]:
        return {
            "calendar_schema_version": self.calendar_schema_version,
            "source_name": self.source_name,
            "source_reference": self.source_reference,
            "instrument": self.instrument,
            "timezone": self.timezone,
            "calendar_version": self.calendar_version,
            "effective_from": self.effective_from.isoformat()
            if self.effective_from is not None
            else None,
            "effective_to": self.effective_to.isoformat() if self.effective_to is not None else None,
            "retrieved_at": self.retrieved_at,
            "verification_status": self.verification_status,
            "verification_notes": self.verification_notes,
            "weekly_sessions": [session.to_dict() for session in self.weekly_sessions],
            "holidays": [rule.to_dict() for rule in self.holidays],
            "file_sha256": self.file_sha256,
        }


def unavailable_calendar(*, instrument: str = SUPPORTED_SYMBOL) -> TradingCalendar:
    """The explicit no-calendar value. It never authorises a gap conclusion."""
    return TradingCalendar(
        calendar_schema_version=CALENDAR_SCHEMA_VERSION,
        source_name="unavailable",
        source_reference=None,
        instrument=instrument,
        timezone="UTC",
        calendar_version="unavailable",
        effective_from=None,
        effective_to=None,
        retrieved_at=None,
        verification_status=CALENDAR_STATUS_UNAVAILABLE,
        verification_notes="no calendar artifact was supplied",
        weekly_sessions=(),
        holidays=(),
        file_sha256=None,
        raw={},
    )


def _ceil_to(timestamp_ms: int, duration_ms: int) -> int:
    remainder = timestamp_ms % duration_ms
    if remainder == 0:
        return timestamp_ms
    return timestamp_ms + (duration_ms - remainder)


def _session_ms(boundary: datetime) -> int:
    # A local session can extend past UTC year 0001 or 9999. Keep the
    # unbounded integer until intersecting it with the valid UTC request.
    return (boundary - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


def _repeated_midnight(day: date, zone: ZoneInfo) -> tuple[int, int] | None:
    midnight = datetime.combine(day, time.min, tzinfo=zone)
    early = _session_ms(midnight)
    late = _session_ms(midnight.replace(fold=1))
    return (early, late) if early < late else None


def _localize(day: date, minutes: int, zone: ZoneInfo) -> datetime:
    """Localize a wall-clock minute, shifting forward across a DST gap.

    If the boundary still cannot be represented after the largest known DST gap,
    the calendar is rejected rather than silently mapped to another wall time.
    """
    try:
        base = datetime.combine(day, time.min) + timedelta(minutes=minutes)
        for shift_hours in range(_GAP_SHIFT_HOURS + 1):
            naive = base + timedelta(hours=shift_hours)
            candidate = naive.replace(tzinfo=zone, fold=0)
            # An unambiguous wall time needs no UTC datetime round trip,
            # which could overflow even for a valid local session.
            if candidate.utcoffset() == candidate.replace(fold=1).utcoffset():
                return candidate
            roundtrip = candidate.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
            if roundtrip == naive:
                return candidate
    except (OverflowError, ValueError) as exc:
        raise _date_error(zone) from exc
    raise _invalid_session(
        "session boundary falls into a DST gap and cannot be represented",
        day,
        minutes=minutes,
    )


def _erased_day(day: date, zone: ZoneInfo) -> bool:
    # A date-line jump can erase an entire local day (e.g. Apia).
    return all(
        zone.utcoffset(wall.replace(fold=1)) - zone.utcoffset(wall) >= timedelta(days=1)
        for wall in (datetime.combine(day, time.min), datetime.combine(day, time.max))
    )


def _carry_close(
    day: date, start: int, end: int, first: int, zone: ZoneInfo, *, effective_from: date | None,
) -> datetime | None:
    """Only project a preceding session if its close could reach the first day."""
    wall_close = day.toordinal() * _DAY_MINUTES + end + (_DAY_MINUTES if end < start else 0)
    if wall_close + _GAP_SHIFT_HOURS * 60 < first * _DAY_MINUTES:
        return None
    # A skipped date before the calendar starts supplies no opening. Within
    # its lifetime, a late opening can shift into the next day even when
    # the query starts on that next day.
    if effective_from is not None and day < effective_from and _erased_day(day, zone):
        return None
    end_day, minutes = divmod(wall_close, _DAY_MINUTES)
    # A real opening can precede a skipped closing date. Keep the standard
    # forward shift when its close can still reach the first valid day.
    close = _localize(date.fromordinal(end_day), minutes, zone)
    return close if close.date().toordinal() >= first else None


def _session_bounds(
    day: date, start_minute: int, end_minute: int, zone: ZoneInfo
) -> tuple[int, int]:
    if start_minute == end_minute:
        raise _invalid_session("session start and end must differ", day)
    start = _localize(day, start_minute, zone)
    start_ms = _session_ms(start)
    if end_minute < start_minute:
        end_minute += _DAY_MINUTES
    if day == date.max and end_minute == _DAY_MINUTES:
        # The exclusive end of the last representable local day can be
        # expressed as an integer without constructing year 10000.
        last = datetime.combine(day, time(23, 59, 59, 999000), tzinfo=zone)
        end_ms = _session_ms(last) + 1
    else:
        end_ms = _session_ms(_localize(day, end_minute, zone))
    if end_ms <= start_ms:
        raise _invalid_session("session end must be after session start", day)
    return start_ms, end_ms


def _validate_session(start: object, end: object, field: str) -> tuple[str, str]:
    start_minute = _parse_clock(start, f"{field}.start")
    end_minute = _parse_clock(end, f"{field}.end", allow_24=True)
    if start_minute == 24 * 60:
        raise _invalid(f"{field}.start must be before 24:00")
    if start_minute == end_minute:
        raise _invalid(f"{field}.start and {field}.end must differ")
    return _clock_text(start_minute), _clock_text(end_minute)


def _overlap_intervals(
    sessions: Sequence[WeeklySession],
) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    for session in sessions:
        start = session.start_minute
        end = session.end_minute
        offset = (session.weekday - 1) * 24 * 60
        if end == 24 * 60:
            duration = 24 * 60 - start
        elif end > start:
            duration = end - start
        else:
            duration = 24 * 60 - start + end
        intervals.append((offset + start, offset + start + duration))
    return intervals


def _validate_no_overlap(sessions: Sequence[WeeklySession]) -> None:
    intervals = _overlap_intervals(sessions)
    week = 7 * 24 * 60
    for index, (start_a, end_a) in enumerate(intervals):
        for start_b, end_b in intervals[index + 1 :]:
            for shift in (-week, 0, week):
                if start_a < end_b + shift and start_b + shift < end_a:
                    raise _invalid("weekly sessions overlap")


def _validate_effective_sessions(calendar: TradingCalendar, zone: ZoneInfo) -> None:
    # The weekly wall-clock table was checked above. Its projection can
    # change on offset transitions, independently of any date overrides.
    holidays = {rule.day: rule for rule in calendar.holidays}
    special = {day.toordinal() for day in holidays}
    first = (calendar.effective_from or date.min).toordinal()
    last = (calendar.effective_to or date.max).toordinal()
    if (
        calendar.effective_from and calendar.effective_to
        and calendar.weekly_sessions and zone.key != "UTC"
    ):
        # Compare consecutive local midnights. Only expand actual sessions
        # near changes, even for a calendar covering many years.
        scan_from = max(date.min.toordinal(), first - 1)
        offset = zone.utcoffset(datetime.fromordinal(scan_from))
        # When midnight itself is inside the gap, fold=0 still has the
        # previous offset. Look one midnight further for a final-day shift.
        for ordinal in range(scan_from, min(last + 2, date.max.toordinal())):
            following = zone.utcoffset(datetime.fromordinal(ordinal + 1))
            if following != offset:
                special.add(ordinal)
            offset = following

    # As in enumeration, a shifted overnight close can reach a second
    # midnight. Check both possible opening dates and their overrides.
    days = {day + delta for day in special for delta in (-2, -1, 0, 1)}
    previous_end = 0
    utc_sessions: list[tuple[int, int, date]] = []
    for ordinal in sorted(days):
        if not date.min.toordinal() <= ordinal <= date.max.toordinal():
            continue
        day = date.fromordinal(ordinal)
        midnight = ordinal * 24 * 60
        for start, end in sorted(calendar._sessions_for_day(day, holidays)):
            if midnight + start < previous_end:
                raise _invalid_session("overlapping calendar sessions", day)
            previous_end = midnight + end + (_DAY_MINUTES if end < start else 0)
            if ordinal > last:
                continue
            if ordinal < first:
                close = _carry_close(day, start, end, first, zone, effective_from=calendar.effective_from)
                if close is None or (close.date().toordinal() == first and close.time() == time.min):
                    continue
            utc_start, utc_end = _session_bounds(day, start, end, zone)
            utc_sessions.append((utc_start, utc_end, day))
        # Still check the internal structure of every holiday override.
        # A skipped opening day cannot overlap the next day's schedule.
        if ordinal < first and _erased_day(day, zone):
            previous_end = 0

    # A gap can change the order of two otherwise disjoint sessions.
    utc_sessions.sort()
    for prior, current in pairwise(utc_sessions):
        if current[0] < prior[1]:
            raise _invalid_session("calendar sessions overlap in UTC", current[2])


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise _invalid("calendar numbers must be finite")
    return value


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _invalid("calendar contains a duplicate JSON key")
    return fields


def load_calendar(path: Path) -> TradingCalendar:
    """Load and validate one calendar artifact. Never writes or downloads."""
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise _invalid("calendar file could not be read", path=str(path)) from exc
    try:
        payload = json.loads(
            raw_bytes.decode("utf-8"),
            parse_constant=_finite_float,
            parse_float=_finite_float,
            object_pairs_hook=_unique_fields,
        )
    except (ValueError, RecursionError) as exc:
        raise _invalid("calendar file is not valid UTF-8 JSON", path=str(path)) from exc
    if not isinstance(payload, Mapping):
        raise _invalid("calendar root must be an object")
    _require(
        payload,
        (
            "calendar_schema_version",
            "source_name",
            "instrument",
            "timezone",
            "calendar_version",
            "verification_status",
        ),
        "calendar",
    )
    schema_version = payload["calendar_schema_version"]
    if type(schema_version) is not int or schema_version != CALENDAR_SCHEMA_VERSION:
        raise _invalid(
            f"unsupported calendar_schema_version {schema_version!r}",
            expected=CALENDAR_SCHEMA_VERSION,
        )
    status = _as_text(payload["verification_status"], "verification_status")
    if status not in CALENDAR_STATUSES:
        raise _invalid("unknown verification_status", value=status)
    timezone_name = _as_text(payload["timezone"], "timezone")
    if "\\" in timezone_name:
        raise _invalid("timezone is not an IANA zone", timezone=timezone_name)
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError, RecursionError) as exc:
        raise _invalid("timezone is not an IANA zone", timezone=timezone_name) from exc
    source_name = _as_text(payload["source_name"], "source_name")
    source_reference = _as_optional_text(
        payload.get("source_url") or payload.get("source_reference"), "source_reference"
    )
    instrument = _as_text(payload["instrument"], "instrument")
    calendar_version = _as_text(payload["calendar_version"], "calendar_version")
    effective_from_raw = payload.get("effective_from")
    effective_to_raw = payload.get("effective_to")
    effective_from = (
        _parse_date(effective_from_raw, "effective_from")
        if effective_from_raw is not None
        else None
    )
    effective_to = (
        _parse_date(effective_to_raw, "effective_to") if effective_to_raw is not None else None
    )
    if effective_to is not None and effective_from is not None and effective_to < effective_from:
        raise _invalid("effective_to must not precede effective_from")
    retrieved_raw = payload.get("retrieved_at")
    retrieved_at = _as_optional_text(retrieved_raw, "retrieved_at")
    if retrieved_at is not None:
        try:
            parse_utc_ms(retrieved_at)
        except DataError as exc:
            raise _invalid("retrieved_at must be an ISO UTC timestamp") from exc
    verification_notes = _as_optional_text(payload.get("verification_notes"), "verification_notes")
    if status == CALENDAR_STATUS_VERIFIED:
        if source_reference is None:
            raise _invalid("VERIFIED calendar requires source_url or source_reference")
        if effective_from is None:
            raise _invalid("VERIFIED calendar requires effective_from")
        if retrieved_at is None:
            raise _invalid("VERIFIED calendar requires retrieved_at")
        if verification_notes is None:
            raise _invalid("VERIFIED calendar requires verification_notes")

    sessions_payload = payload.get("weekly_sessions", [])
    if not isinstance(sessions_payload, list):
        raise _invalid("weekly_sessions must be a list")
    sessions: list[WeeklySession] = []
    seen_sessions: set[tuple[int, str, str]] = set()
    for index, item in enumerate(sessions_payload):
        if not isinstance(item, Mapping):
            raise _invalid("weekly_sessions entries must be objects", index=index)
        _require(item, ("weekday", "start", "end"), "weekly session")
        weekday = item["weekday"]
        if isinstance(weekday, bool) or not isinstance(weekday, int) or not 1 <= weekday <= 7:
            raise _invalid("weekly session weekday must be 1..7 (ISO)", index=index)
        start, end = _validate_session(item["start"], item["end"], f"weekly_sessions[{index}]")
        key = (weekday, start, end)
        if key in seen_sessions:
            raise _invalid("duplicate weekly session", index=index)
        seen_sessions.add(key)
        sessions.append(WeeklySession(weekday=weekday, start=start, end=end))
    if status in {CALENDAR_STATUS_VERIFIED, CALENDAR_STATUS_PROVISIONAL} and not sessions:
        raise _invalid(f"{status} calendar requires at least one weekly session")
    if status == CALENDAR_STATUS_UNAVAILABLE and (sessions or payload.get("holidays")):
        raise _invalid("UNAVAILABLE calendar must not define sessions or holidays")
    _validate_no_overlap(sessions)

    holidays_payload = payload.get("holidays", [])
    if not isinstance(holidays_payload, list):
        raise _invalid("holidays must be a list")
    holidays: list[HolidayRule] = []
    seen_days: set[date] = set()
    for index, item in enumerate(holidays_payload):
        if not isinstance(item, Mapping):
            raise _invalid("holidays entries must be objects", index=index)
        _require(item, ("date", "closed"), "holiday")
        day = _parse_date(item["date"], f"holidays[{index}].date")
        if day in seen_days:
            raise _invalid("duplicate holiday date", date=day.isoformat())
        seen_days.add(day)
        closed = _as_bool(item["closed"], f"holidays[{index}].closed")
        note = _as_optional_text(item.get("note"), f"holidays[{index}].note")
        raw_sessions = item.get("sessions", [])
        if not isinstance(raw_sessions, list):
            raise _invalid("holiday sessions must be a list", index=index)
        special: list[tuple[str, str]] = []
        for session_index, session in enumerate(raw_sessions):
            if not isinstance(session, Mapping):
                raise _invalid("holiday session entries must be objects", index=index)
            _require(session, ("start", "end"), "holiday session")
            special.append(
                _validate_session(
                    session["start"],
                    session["end"],
                    f"holidays[{index}].sessions[{session_index}]",
                )
            )
        if closed and special:
            raise _invalid("closed holiday must not define sessions", date=day.isoformat())
        if not closed and not special:
            raise _invalid(
                "non-closed holiday requires explicit sessions", date=day.isoformat()
            )
        holidays.append(
            HolidayRule(day=day, closed=closed, sessions=tuple(special), note=note)
        )

    if status in {CALENDAR_STATUS_VERIFIED, CALENDAR_STATUS_PROVISIONAL}:
        if effective_from is None:
            raise _invalid(f"{status} calendar requires effective_from")
        if effective_to is None:
            raise _invalid(f"{status} calendar requires effective_to")
    calendar = TradingCalendar(
        calendar_schema_version=CALENDAR_SCHEMA_VERSION,
        source_name=source_name,
        source_reference=source_reference,
        instrument=instrument,
        timezone=timezone_name,
        calendar_version=calendar_version,
        effective_from=effective_from,
        effective_to=effective_to,
        retrieved_at=retrieved_at,
        verification_status=status,
        verification_notes=verification_notes,
        weekly_sessions=tuple(sessions),
        holidays=tuple(holidays),
        file_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        raw=payload,
    )
    _validate_effective_sessions(calendar, zone)
    return calendar
