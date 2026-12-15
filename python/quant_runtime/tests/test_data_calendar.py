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


@pytest.mark.parametrize(
    "day, local_start, local_end, first_utc, count",
    [
        ("2026-03-08", "02:30", "04:00", "07:30", 30),  # Gap shifts to 03:30.
        ("2026-11-01", "01:30", "02:00", "05:30", 90),  # First 01:30, fold=0.
    ],
)
def test_session_boundary_inside_dst_transition(
    tmp_path: Path, day: str, local_start: str, local_end: str, first_utc: str, count: int
) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path,
        timezone="America/New_York",
        weekly_sessions=[{"weekday": 7, "start": local_start, "end": local_end}],
    ))
    starts = calendar.expected_opens(
        "M1", utc(f"{day}T04:00:00Z"), utc(f"{day}T09:00:00Z")
    )
    first = utc(f"{day}T{first_utc}:00Z")
    assert starts == tuple(first + i * 60_000 for i in range(count))


@pytest.mark.parametrize("overnight", [False, True])
def test_weekly_dst_overlap_without_a_holiday(tmp_path: Path, overnight: bool) -> None:
    first = {"weekday": 6, "start": "23:00"} if overnight else {"weekday": 7, "start": "01:00"}
    path = write_calendar(
        tmp_path, timezone="America/New_York",
        effective_from="2026-03-08", effective_to="2026-03-08",
        weekly_sessions=[
            {**first, "end": "02:30"}, {"weekday": 7, "start": "03:00", "end": "04:00"},
        ],
    )
    with pytest.raises(DataError) as error:
        load_calendar(path)
    assert error.value.code == DataErrorCode.CALENDAR_INVALID


@pytest.mark.parametrize("override", [False, True])
def test_dst_gap_delays_previous_close_into_first_day(tmp_path: Path, override: bool) -> None:
    # Nuuk skips the final local hour of Saturday, delaying the close to Sunday.
    saturday = {"start": "22:00", "end": "23:30"}
    weekly = [{"weekday": 7, "start": "00:00", "end": "01:00"}]
    holidays = []
    if override:
        holidays.append({"date": "2026-03-28", "closed": False, "sessions": [saturday]})
    else:
        weekly.append({"weekday": 6, **saturday})
    path = write_calendar(
        tmp_path, timezone="America/Nuuk",
        effective_from="2026-03-29", effective_to="2026-03-29",
        weekly_sessions=weekly, holidays=holidays,
    )
    with pytest.raises(DataError) as error:
        load_calendar(path)
    assert error.value.code == DataErrorCode.CALENDAR_INVALID


@pytest.mark.parametrize("override", [False, True])
@pytest.mark.parametrize("invalid", ["two_days", "inverted"])
def test_carry_in_session_checks_both_utc_bounds(
    tmp_path: Path, override: bool, invalid: str,
) -> None:
    if invalid == "two_days":
        # Friday's overnight close shifts from Saturday 23:30 to Sunday 00:30.
        day, weekday = "2026-03-27", 5
        session = {"start": "23:45", "end": "23:30"}
        weekly = [{"weekday": 7, "start": "00:00", "end": "01:00"}]
    else:
        # Saturday's opening shifts to Sunday 00:30, after the 00:15 close.
        day, weekday = "2026-03-28", 6
        session = {"start": "23:30", "end": "00:15"}
        weekly = [{"weekday": 1, "start": "12:00", "end": "13:00"}]
    holidays = []
    if override:
        holidays.append({"date": day, "closed": False, "sessions": [session]})
    else:
        weekly.append({"weekday": weekday, **session})
    path = write_calendar(
        tmp_path, timezone="America/Nuuk", effective_from="2026-03-29",
        effective_to="2026-03-29", weekly_sessions=weekly, holidays=holidays,
    )
    with pytest.raises(DataError) as error:
        load_calendar(path)
    assert error.value.code == DataErrorCode.CALENDAR_INVALID


def test_disjoint_sessions_can_change_order_during_a_gap(tmp_path: Path) -> None:
    path = write_calendar(
        tmp_path, timezone="America/New_York",
        weekly_sessions=[
            {"weekday": 7, "start": "02:30", "end": "02:45"},
            {"weekday": 7, "start": "03:00", "end": "03:15"},
        ],
    )
    calendar = load_calendar(path)
    assert len(calendar.expected_opens(
        "M1", utc("2026-03-08T07:00:00Z"), utc("2026-03-08T08:00:00Z"),
    )) == 30


@pytest.mark.parametrize("scenario", ["closed", "replacement", "outside", "touching"])
def test_weekly_dst_checks_respect_effective_schedule(tmp_path: Path, scenario: str) -> None:
    overrides = {
        "closed": {"holidays": [{"date": "2026-03-08", "closed": True}]},
        "replacement": {"holidays": [{
            "date": "2026-03-08", "closed": False,
            "sessions": [{"start": "04:00", "end": "06:00"}],
        }]},
        "outside": {
            "effective_from": "2026-03-09", "holidays": [{"date": "2026-03-09", "closed": True}],
        },
        "touching": {},
    }
    second = "03:30" if scenario == "touching" else "03:00"
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="America/New_York",
        weekly_sessions=[
            {"weekday": 7, "start": "01:00", "end": "02:30"},
            {"weekday": 7, "start": second, "end": "04:00"},
        ], **overrides[scenario],
    ))
    opens = calendar.expected_opens("M1", utc("2026-03-08T06:00:00Z"), utc("2026-03-08T08:00:00Z"))
    assert len(opens) == (120 if scenario == "touching" else 0)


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


@pytest.mark.parametrize("next_open", ["03:00", "03:30"])
def test_special_sessions_after_dst_gap_shift(tmp_path: Path, next_open: str) -> None:
    path = write_calendar(
        tmp_path, timezone="America/New_York",
        holidays=[{
            "date": "2026-03-08", "closed": False,
            "sessions": [
                {"start": "01:00", "end": "02:30"},
                {"start": next_open, "end": "04:00"},
            ],
        }],
    )
    # The nonexistent close shifts to 03:30. Only the adjacent session is valid.
    if next_open == "03:00":
        with pytest.raises(DataError) as error:
            load_calendar(path)
        assert error.value.code is DataErrorCode.CALENDAR_INVALID
    else:
        assert load_calendar(path).holidays


@pytest.mark.parametrize("previous_special", [False, True])
def test_holiday_cannot_overlap_previous_overnight_session(
    tmp_path: Path, previous_special: bool,
) -> None:
    overnight = {"start": "22:00", "end": "02:00"}
    holidays = [{
        "date": "2026-01-02", "closed": False,
        "sessions": [{"start": "01:00", "end": "04:00"}],
    }]
    if previous_special:
        holidays.append({"date": "2026-01-01", "closed": False, "sessions": [overnight]})
    target = write_calendar(
        tmp_path,
        weekly_sessions=weekday_sessions() if previous_special else [{"weekday": 4, **overnight}],
        holidays=holidays,
    )
    with pytest.raises(DataError) as error:
        load_calendar(target)
    assert error.value.code is DataErrorCode.CALENDAR_INVALID


def test_holidays_replace_weekdays_and_allow_touching_sessions(tmp_path: Path) -> None:
    target = write_calendar(tmp_path, holidays=[
        {"date": "2026-01-01", "closed": False, "sessions": [
            {"start": "22:00", "end": "02:00"}, {"start": "20:00", "end": "22:00"},
        ]},
        {"date": "2026-01-02", "closed": False, "sessions": [
            {"start": "02:00", "end": "03:00"},
        ]},
    ])
    calendar = load_calendar(target)
    assert calendar.expected_opens("H1", utc("2026-01-01T21:00Z"), utc("2026-01-02T04:00Z")) == (
        utc("2026-01-01T21:00Z"), utc("2026-01-01T22:00Z"), utc("2026-01-01T23:00Z"),
        utc("2026-01-02T00:00Z"), utc("2026-01-02T01:00Z"), utc("2026-01-02T02:00Z"),
    )


def test_holiday_validation_at_date_limits(tmp_path: Path) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, effective_from="0001-01-01", effective_to="9999-12-31",
        holidays=[
            {"date": day, "closed": False, "sessions": [{"start": "10:00", "end": "11:00"}]}
            for day in ("0001-01-01", "9999-12-31")
        ],
    ))
    assert len(calendar.holidays) == 2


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
