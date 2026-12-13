"""A2-3.1 trading-calendar contract: boundaries, DST, holidays and provenance."""

from __future__ import annotations

from pathlib import Path

import pytest

from quant_runtime.data.calendar import (
    CALENDAR_STATUS_PENDING_OPERATOR,
    unavailable_calendar,
    load_calendar,
)
from quant_runtime.data.contract import parse_utc_ms
from quant_runtime.data.errors import DataError, DataErrorCode

from calendar_helpers import calendar_payload, weekday_sessions, write_calendar


def utc(text: str) -> int:
    return parse_utc_ms(text)


def test_weekend_boundary_is_not_an_expected_session(tmp_path: Path) -> None:
    calendar = load_calendar(write_calendar(tmp_path))
    starts = calendar.expected_opens(
        "H1", utc("2026-01-02T23:00:00Z"), utc("2026-01-05T01:00:00Z")
    )
    assert starts == (
        utc("2026-01-02T23:00:00Z"),
        utc("2026-01-05T00:00:00Z"),
    )


def test_cross_midnight_session_is_expanded_correctly(tmp_path: Path) -> None:
    target = write_calendar(
        tmp_path,
        weekly_sessions=[{"weekday": 5, "start": "22:00", "end": "02:00"}],
    )
    calendar = load_calendar(target)
    starts = calendar.expected_opens(
        "H1", utc("2026-01-02T21:00:00Z"), utc("2026-01-03T03:00:00Z")
    )
    assert starts == (
        utc("2026-01-02T22:00:00Z"),
        utc("2026-01-02T23:00:00Z"),
        utc("2026-01-03T00:00:00Z"),
        utc("2026-01-03T01:00:00Z"),
    )


def test_dst_changes_utc_boundaries_instead_of_fixed_offset(tmp_path: Path) -> None:
    target = write_calendar(
        tmp_path,
        timezone="America/New_York",
        weekly_sessions=weekday_sessions("09:30", "16:00"),
    )
    calendar = load_calendar(target)
    before = calendar.expected_opens(
        "M1", utc("2026-03-06T00:00:00Z"), utc("2026-03-07T00:00:00Z")
    )
    after = calendar.expected_opens(
        "M1", utc("2026-03-09T00:00:00Z"), utc("2026-03-10T00:00:00Z")
    )
    assert before[0] == utc("2026-03-06T14:30:00Z")
    assert after[0] == utc("2026-03-09T13:30:00Z")
    assert len(before) == len(after) == 390


def test_closed_holiday_has_no_expected_opens(tmp_path: Path) -> None:
    target = write_calendar(
        tmp_path,
        holidays=[{"date": "2026-01-01", "closed": True, "note": "fixture holiday"}],
    )
    calendar = load_calendar(target)
    assert calendar.expected_opens(
        "H1", utc("2026-01-01T00:00:00Z"), utc("2026-01-02T00:00:00Z")
    ) == ()


def test_special_holiday_session_replaces_weekly_sessions(tmp_path: Path) -> None:
    target = write_calendar(
        tmp_path,
        holidays=[
            {
                "date": "2026-01-02",
                "closed": False,
                "sessions": [{"start": "09:00", "end": "12:00"}],
            }
        ],
    )
    calendar = load_calendar(target)
    starts = calendar.expected_opens(
        "H1", utc("2026-01-02T00:00:00Z"), utc("2026-01-03T00:00:00Z")
    )
    assert starts == (
        utc("2026-01-02T09:00:00Z"),
        utc("2026-01-02T10:00:00Z"),
        utc("2026-01-02T11:00:00Z"),
    )


def test_calendar_versions_are_distinct_and_auditable(tmp_path: Path) -> None:
    first = load_calendar(write_calendar(tmp_path, name="v1.json"))
    second = load_calendar(
        write_calendar(
            tmp_path,
            name="v2.json",
            calendar_version="2026.2",
            weekly_sessions=weekday_sessions("01:00", "23:00"),
        )
    )
    assert first.calendar_version == "2026.1"
    assert second.calendar_version == "2026.2"
    assert first.file_sha256 != second.file_sha256
    assert first.expected_opens(
        "H1", utc("2026-01-02T00:00:00Z"), utc("2026-01-03T00:00:00Z")
    ) != second.expected_opens(
        "H1", utc("2026-01-02T00:00:00Z"), utc("2026-01-03T00:00:00Z")
    )


def test_verified_calendar_requires_a_source(tmp_path: Path) -> None:
    target = write_calendar(tmp_path, source_reference=None)
    with pytest.raises(DataError) as excinfo:
        load_calendar(target)
    assert excinfo.value.code is DataErrorCode.CALENDAR_INVALID


def test_verified_calendar_requires_effective_to(tmp_path: Path) -> None:
    target = write_calendar(tmp_path, effective_to=None)
    with pytest.raises(DataError) as excinfo:
        load_calendar(target)
    assert excinfo.value.code is DataErrorCode.CALENDAR_INVALID


def test_pending_operator_calendar_can_have_no_sessions(tmp_path: Path) -> None:
    target = write_calendar(
        tmp_path,
        verification_status=CALENDAR_STATUS_PENDING_OPERATOR,
        weekly_sessions=[],
        holidays=[],
        effective_from=None,
        effective_to=None,
        source_reference=None,
        retrieved_at=None,
        verification_notes=None,
    )
    calendar = load_calendar(target)
    assert calendar.verification_status == CALENDAR_STATUS_PENDING_OPERATOR
    assert calendar.available is False
    assert calendar.expected_opens(
        "M1", utc("2026-01-02T00:00:00Z"), utc("2026-01-03T00:00:00Z")
    ) == ()


def test_unavailable_calendar_has_no_rules(tmp_path: Path) -> None:
    calendar = unavailable_calendar()
    assert calendar.available is False
    assert calendar.verified is False
    assert calendar.expected_opens(
        "M1", utc("2026-01-02T00:00:00Z"), utc("2026-01-03T00:00:00Z")
    ) == ()


def test_unavailable_calendar_rejects_sessions(tmp_path: Path) -> None:
    target = write_calendar(
        tmp_path,
        verification_status="UNAVAILABLE",
        effective_from=None,
        effective_to=None,
    )
    with pytest.raises(DataError) as excinfo:
        load_calendar(target)
    assert excinfo.value.code is DataErrorCode.CALENDAR_INVALID


def test_calendar_timezone_must_be_iana(tmp_path: Path) -> None:
    target = write_calendar(tmp_path, timezone="UTC+3")
    with pytest.raises(DataError) as excinfo:
        load_calendar(target)
    assert excinfo.value.code is DataErrorCode.CALENDAR_INVALID


def test_overlapping_sessions_are_rejected(tmp_path: Path) -> None:
    target = write_calendar(
        tmp_path,
        weekly_sessions=[
            {"weekday": 5, "start": "00:00", "end": "12:00"},
            {"weekday": 5, "start": "11:00", "end": "24:00"},
        ],
    )
    with pytest.raises(DataError) as excinfo:
        load_calendar(target)
    assert excinfo.value.code is DataErrorCode.CALENDAR_INVALID


def test_utc_and_market_timezone_produce_different_boundaries(tmp_path: Path) -> None:
    utc_calendar = load_calendar(write_calendar(tmp_path, name="utc.json"))
    ny_calendar = load_calendar(
        write_calendar(
            tmp_path,
            name="ny.json",
            timezone="America/New_York",
            weekly_sessions=weekday_sessions("00:00", "24:00"),
        )
    )
    start = utc("2026-01-05T00:00:00Z")
    end = utc("2026-01-05T08:00:00Z")
    assert len(utc_calendar.expected_opens("H1", start, end)) == 8
    assert ny_calendar.expected_opens("H1", start, end) == (
        utc("2026-01-05T05:00:00Z"),
        utc("2026-01-05T06:00:00Z"),
        utc("2026-01-05T07:00:00Z"),
    )


def test_calendar_lifecycle_is_not_silently_extended(tmp_path: Path) -> None:
    target = write_calendar(tmp_path, effective_to="2026-01-10")
    calendar = load_calendar(target)
    assert calendar.covers_utc(
        utc("2026-01-05T00:00:00Z"), utc("2026-01-06T00:00:00Z")
    )
    assert not calendar.covers_utc(
        utc("2026-01-11T00:00:00Z"), utc("2026-01-12T00:00:00Z")
    )
    assert calendar.expected_opens(
        "H1", utc("2026-01-11T00:00:00Z"), utc("2026-01-12T00:00:00Z")
    ) == ()
