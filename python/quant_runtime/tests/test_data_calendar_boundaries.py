"""Synthetic calendar regression cases for the A2-3 second review."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from quant_runtime.data.calendar import load_calendar
from quant_runtime.data.errors import DataError, DataErrorCode

from calendar_helpers import write_calendar


MINUTE = 60_000
ALL_DAYS = [{"weekday": i, "start": "00:00", "end": "24:00"} for i in range(1, 8)]
GAP_SESSION = {"weekday": 7, "start": "02:30", "end": "03:00"}


def _utc(text: str) -> int:
    delta = datetime.fromisoformat(text + "Z") - datetime(1970, 1, 1, tzinfo=UTC)
    return delta // timedelta(milliseconds=1)


@pytest.mark.parametrize("distance", [-3, -2, -1, 1, 2, 3])
@pytest.mark.parametrize("frame,count", [("M1", 240), ("M5", 48), ("M15", 16), ("H1", 4), ("H4", 1)])
def test_unrelated_dst_gap_outside_effective_day(
    tmp_path: Path, distance: int, frame: str, count: int,
) -> None:
    day = f"2026-03-{8 + distance:02d}"
    start = _utc(f"{day}T16:00")
    end = _utc(f"{day}T20:00")
    normal = [{"weekday": i, "start": "08:00", "end": "17:00"} for i in range(1, 7)]
    expected = tuple(range(start, end, (end - start) // count))
    for sessions in (normal, normal + [GAP_SESSION]):
        calendar = load_calendar(write_calendar(
            tmp_path, timezone="America/New_York", effective_from=day, effective_to=day,
            weekly_sessions=sessions,
        ))
        assert calendar.expected_opens(frame, start, end) == expected


def test_midnight_rollback_preserves_earlier_open_and_checks_entire_window(tmp_path: Path) -> None:
    # In St John's, Nov 1 00:01 jumped back to Oct 31 23:01. The session
    # opened at the first midnight, 02:30Z. The second midnight was 03:30Z.
    def schedule(first: str, last: str):
        return load_calendar(write_calendar(
            tmp_path, timezone="America/St_Johns", effective_from=first, effective_to=last,
            weekly_sessions=[{"weekday": 7, "start": "00:00", "end": "01:00"}],
        ))

    before, after = "2009-10-31", "2009-11-01"
    start = _utc("2009-11-01T02:30")
    calendar = schedule(before, after)
    for left, right in [(0, 1), (0, 15), (1, 15), (-1, 15), (0, 61)]:
        expected = tuple(start + i * MINUTE for i in range(max(0, left), right))
        assert calendar.expected_opens("M1", start + left * MINUTE, start + right * MINUTE) == expected

    october = schedule(before, before)
    assert october.covers_utc(start - MINUTE, start)
    assert not october.covers_utc(start - MINUTE, start + 15 * MINUTE)
    assert not october.covers_utc(start, start + 15 * MINUTE)
    november = schedule(after, after)
    assert november.covers_utc(start, start + MINUTE)
    assert not november.covers_utc(start, start + 61 * MINUTE)
    assert november.covers_utc(start + 60 * MINUTE, start + 61 * MINUTE)


def test_session_remains_open_during_rollback_to_yesterday(tmp_path: Path) -> None:
    # Casey rolled back from Fri 02:00 to Thu 23:00. Both ends of this
    # query are on Thursday, but Friday's 00:30 session has already opened.
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="Antarctica/Casey", effective_from="2010-03-04",
        effective_to="2010-03-05",
        weekly_sessions=[{"weekday": 5, "start": "00:30", "end": "02:30"}],
    ))
    t = _utc("2010-03-04T15:00")
    assert calendar.expected_opens("M1", t, t + 60 * MINUTE) == tuple(
        range(t, t + 60 * MINUTE, MINUTE)
    )


def test_two_day_carry_overlap_when_midnight_is_in_a_gap(tmp_path: Path) -> None:
    # The Saturday session's Sunday 23:45 close becomes Monday 00:45.
    # Monday midnight is also inside this gap, delaying the offset change
    # observed by the calendar's daily scan.
    path = write_calendar(
        tmp_path, timezone="America/Montreal", effective_from="1919-03-31",
        effective_to="1919-03-31",
        weekly_sessions=[{"weekday": 6, "start": "23:55", "end": "23:45"},
                         {"weekday": 1, "start": "00:30", "end": "01:00"}],
    )
    with pytest.raises(DataError) as error:
        load_calendar(path)
    assert error.value.details["reason"] == "invalid_session"


def test_last_day_session_inverted_by_gap_across_midnight(tmp_path: Path) -> None:
    path = write_calendar(
        tmp_path, timezone="America/Montreal", effective_from="1919-03-30",
        effective_to="1919-03-30",
        weekly_sessions=[{"weekday": 7, "start": "23:40", "end": "00:35"}],
    )
    with pytest.raises(DataError) as error:
        load_calendar(path)
    assert error.value.details["reason"] == "invalid_session"


@pytest.mark.parametrize("day", ["2025-12-31", "2027-01-01"])
def test_holiday_wall_overlap_rejected_even_outside_effective_dates(tmp_path: Path, day: str) -> None:
    path = write_calendar(
        tmp_path, holidays=[{"date": day, "closed": False, "sessions": [
            {"start": "11:00", "end": "12:00"}, {"start": "11:20", "end": "12:00"},
        ]}],
    )
    with pytest.raises(DataError) as error:
        load_calendar(path)
    assert error.value.details["reason"] == "invalid_session"


def test_real_open_with_close_shifted_across_erased_date(tmp_path: Path) -> None:
    # Thursday exists. Its Friday 23:30 close shifts an hour into Saturday.
    sessions = [{"weekday": 4, "start": "23:45", "end": "23:30"}]
    options = dict(timezone="Pacific/Apia", effective_from="2011-12-31", effective_to="2011-12-31")
    calendar = load_calendar(write_calendar(tmp_path, weekly_sessions=sessions, **options))
    t = _utc("2011-12-30T10:00")
    assert calendar.expected_opens("M1", t, t + 60 * MINUTE) == tuple(
        range(t, t + 30 * MINUTE, MINUTE)
    )
    sessions.append({"weekday": 6, "start": "00:00", "end": "01:00"})
    with pytest.raises(DataError) as error:
        load_calendar(write_calendar(tmp_path, weekly_sessions=sessions, **options))
    assert error.value.details["reason"] == "invalid_session"


def test_no_overlap_from_erased_opening_date_before_holiday(tmp_path: Path) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="Pacific/Apia", effective_from="2011-12-31",
        effective_to="2011-12-31",
        weekly_sessions=[{"weekday": 5, "start": "23:30", "end": "00:30"}],
        holidays=[{"date": "2011-12-31", "closed": False,
                   "sessions": [{"start": "00:00", "end": "00:30"}]}],
    ))
    t = _utc("2011-12-30T10:00")
    assert calendar.expected_opens("M15", t, t + 30 * MINUTE) == (t, t + 15 * MINUTE)


@pytest.mark.parametrize("close", ["00:00", "24:00"])
def test_close_at_first_midnight_is_exclusive_despite_dst(tmp_path: Path, close: str) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="America/Nuuk", effective_from="2026-03-29", effective_to="2026-03-29",
        weekly_sessions=[{"weekday": 6, "start": "23:30", "end": close},
                         {"weekday": 7, "start": "00:00", "end": "01:00"}],
    ))
    t = _utc("2026-03-29T01:00")
    assert calendar.expected_opens("H1", t, t + 60 * MINUTE) == (t,)


def test_in_scope_gap_still_invalidates_the_calendar(tmp_path: Path) -> None:
    path = write_calendar(
        tmp_path, timezone="America/New_York", effective_from="2026-03-08",
        effective_to="2026-03-08", weekly_sessions=[GAP_SESSION],
    )
    with pytest.raises(DataError) as error:
        load_calendar(path)
    assert error.value.code == DataErrorCode.CALENDAR_INVALID
    assert error.value.details["reason"] == "invalid_session"
    assert error.value.details["date"] == "2026-03-08"


def test_open_ended_calendar_validates_the_requested_day(tmp_path: Path) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="America/New_York", effective_to=None,
        verification_status="PENDING_OPERATOR",
        weekly_sessions=[GAP_SESSION, {"weekday": 1, "start": "08:00", "end": "17:00"}],
    ))
    monday = _utc("2026-03-09T16:00")
    assert calendar.expected_opens("H1", monday, monday + 60 * MINUTE) == (monday,)
    sunday = _utc("2026-03-08T07:00")
    with pytest.raises(DataError) as error:
        calendar.expected_opens("M1", sunday, sunday + MINUTE)
    assert error.value.code == DataErrorCode.CALENDAR_INVALID
    assert error.value.details["reason"] == "invalid_session"


@pytest.mark.parametrize("end", ["23:30", "24:00"])
def test_fully_skipped_day_outside_calendar_cannot_open_a_session(tmp_path: Path, end: str) -> None:
    # Apia jumped directly from Thursday to Saturday. A nonexistent Friday
    # cannot supply an overnight open, even if a shifted close reaches Saturday.
    sessions = [
        {"weekday": 5, "start": "08:00", "end": end},
        {"weekday": 6, "start": "08:00", "end": "12:00"},
    ]
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="Pacific/Apia", effective_from="2011-12-31",
        effective_to="2011-12-31", weekly_sessions=sessions,
    ))
    start = _utc("2011-12-30T10:00")
    stop = _utc("2011-12-30T22:00")
    assert calendar.expected_opens("M15", start, stop) == tuple(
        range(_utc("2011-12-30T18:00"), stop, 15 * MINUTE)
    )
    with pytest.raises(DataError) as error:
        load_calendar(write_calendar(
            tmp_path, timezone="Pacific/Apia", effective_from="2011-12-30",
            effective_to="2011-12-31", weekly_sessions=sessions,
        ))
    assert error.value.details["reason"] == "invalid_session"


@pytest.mark.parametrize("effective_from", ["2011-12-29", "2011-12-30", "2011-12-31"])
@pytest.mark.parametrize("override", ["weekly", "closed", "replacement"])
def test_shifted_open_on_skipped_date_uses_calendar_lifetime(
    tmp_path: Path, effective_from: str, override: str,
) -> None:
    # Friday never occurred in Apia. An in-scope 23:30 open can move to
    # Saturday 00:30 by the ordinary one-hour step. Moving the query start
    # to Saturday must not discard the remaining session.
    holidays = []
    if override != "weekly":
        holiday: dict[str, object] = {"date": "2011-12-30", "closed": override == "closed"}
        if override == "replacement":
            holiday["sessions"] = [{"start": "23:45", "end": "10:00"}]
        holidays.append(holiday)
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="Pacific/Apia", effective_from=effective_from, effective_to="2011-12-31",
        weekly_sessions=[{"weekday": 5, "start": "23:30", "end": "10:00"}], holidays=holidays,
    ))
    midnight = _utc("2011-12-30T10:00")
    end = _utc("2011-12-30T20:00")
    offset = 45 if override == "replacement" else 30
    for frame, first, step in (
        ("M1", offset, 1), ("M5", offset, 5), ("M15", offset, 15), ("H1", 60, 60), ("H4", 120, 240),
    ):
        expected = ()
        if effective_from != "2011-12-31" and override != "closed":
            expected = tuple(range(midnight + first * MINUTE, end, step * MINUTE))
        assert calendar.expected_opens(frame, midnight, end) == expected
        if effective_from == "2011-12-29":
            assert calendar.expected_opens(frame, midnight - MINUTE, end) == expected


@pytest.mark.parametrize("override", ["weekly", "closed", "replacement"])
def test_overnight_uses_holiday_on_its_opening_day(tmp_path: Path, override: str) -> None:
    # Monday is closed for new sessions. Sunday's session can still carry in.
    holidays = [{"date": "2026-01-05", "closed": True}]
    if override == "closed":
        holidays.append({"date": "2026-01-04", "closed": True})
    elif override == "replacement":
        holidays.append({
            "date": "2026-01-04", "closed": False,
            "sessions": [{"start": "23:59", "end": "00:01"}],
        })
    calendar = load_calendar(write_calendar(
        tmp_path, effective_from="2026-01-05", effective_to="2026-01-05",
        weekly_sessions=[{"weekday": 7, "start": "23:59", "end": "00:02"}],
        holidays=holidays,
    ))
    start = _utc("2026-01-05T00:00")
    expected = {"weekly": (start, start + MINUTE), "closed": (), "replacement": (start,)}
    assert calendar.expected_opens("M1", start, start + 2 * MINUTE) == expected[override]


@pytest.mark.parametrize("override", [False, True])
def test_shifted_overnight_close_can_reach_a_second_midnight(
    tmp_path: Path, override: bool,
) -> None:
    # Friday through Saturday 23:30 local. Nuuk's gap moves the close to Sunday 00:30.
    session = {"start": "23:45", "end": "23:30"}
    weekly = [{"weekday": 1, "start": "10:00", "end": "11:00"}]
    holidays = []
    if override:
        holidays.append({"date": "2026-03-27", "closed": False, "sessions": [session]})
    else:
        weekly.append({"weekday": 5, **session})
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="America/Nuuk", effective_from="2026-03-29",
        effective_to="2026-03-29", weekly_sessions=weekly, holidays=holidays,
    ))
    start = _utc("2026-03-29T01:00")
    assert calendar.expected_opens("M15", start, start + 60 * MINUTE) == (start, start + 15 * MINUTE)


def test_fall_back_uses_the_first_ambiguous_open(tmp_path: Path) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, timezone="America/New_York",
        weekly_sessions=[{"weekday": 7, "start": "01:00", "end": "02:00"}],
    ))
    start = _utc("2026-11-01T05:00")
    end = _utc("2026-11-01T07:00")
    assert calendar.expected_opens("M1", start - 60 * MINUTE, end + 60 * MINUTE) == tuple(
        range(start, end, MINUTE)
    )


def test_expansion_limit_has_a_distinct_reason(tmp_path: Path) -> None:
    calendar = load_calendar(write_calendar(tmp_path, effective_to="2038-12-31"))
    start = _utc("2026-01-01T00:00")
    with pytest.raises(DataError) as error:
        calendar.expected_opens("M1", start, start + 5_000_001 * MINUTE)
    assert error.value.code == DataErrorCode.CALENDAR_INVALID
    assert error.value.details["reason"] == "range_too_large"
    assert error.value.details["requested_bars"] == 5_000_001


@pytest.mark.parametrize(
    "when",
    ["0001-01-01T00:00", "1900-01-01T00:00", "9999-12-31T23:58"]
    + [f"9999-12-{day}T12:00" for day in range(27, 32)],
)
def test_representable_request_at_date_limits(tmp_path: Path, when: str) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, effective_from=when[:10], effective_to=when[:10], weekly_sessions=ALL_DAYS,
    ))
    start = _utc(when)
    assert calendar.covers_utc(start, start + MINUTE)
    assert calendar.expected_opens("M1", start, start + MINUTE) == (start,)
    assert calendar.expected_opens("M1", start + 1, start + MINUTE) == ()


@pytest.mark.parametrize("day,zone,when,start,end", [
    ("0001-01-01", "Etc/GMT-8", "13:00", "00:00", "01:00"),
    ("9999-12-31", "Etc/GMT+8", "11:00", "21:00", "23:00"),
])
def test_local_session_outside_utc_years_does_not_affect_window(
    tmp_path: Path, day: str, zone: str, when: str, start: str, end: str,
) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, timezone=zone, effective_from=day, effective_to=day,
        weekly_sessions=[{"weekday": i, "start": start, "end": end} for i in range(1, 8)],
    ))
    t = _utc(f"{day}T{when}")
    assert calendar.expected_opens("M1", t, t + MINUTE) == ()
    continuous = load_calendar(write_calendar(
        tmp_path, timezone=zone, effective_from=day, effective_to=day, weekly_sessions=ALL_DAYS,
    ))
    assert continuous.expected_opens("M1", t, t + MINUTE) == (t,)


def test_last_overnight_only_requires_an_unrepresentable_close_if_relevant(tmp_path: Path) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, effective_from="9999-12-31", effective_to="9999-12-31",
        weekly_sessions=[{"weekday": 5, "start": "23:00", "end": "01:00"}],
    ))
    opening = _utc("9999-12-31T23:00")
    assert calendar.expected_opens("M1", opening - MINUTE, opening) == ()
    with pytest.raises(DataError) as error:
        calendar.expected_opens("M1", opening, opening + MINUTE)
    assert error.value.code == DataErrorCode.CALENDAR_INVALID
    assert error.value.details["reason"] == "date_out_of_range"


@pytest.mark.parametrize(
    "zone,day,ms",
    [
        ("UTC", "0001-01-01", _utc("0001-01-01T00:00") - 1),
        ("UTC", "9999-12-31", _utc("9999-12-31T23:59") + MINUTE),
        ("Etc/GMT+8", "0001-01-01", _utc("0001-01-01T00:00")),
        ("Etc/GMT-8", "9999-12-31", _utc("9999-12-31T23:58")),
    ],
)
def test_unrepresentable_request_or_local_date_has_a_distinct_reason(
    tmp_path: Path, zone: str, day: str, ms: int,
) -> None:
    calendar = load_calendar(write_calendar(
        tmp_path, timezone=zone, effective_from=day, effective_to=day, weekly_sessions=ALL_DAYS,
    ))
    for operation in (calendar.covers_utc, lambda a, b: calendar.expected_opens("M1", a, b)):
        with pytest.raises(DataError) as error:
            operation(ms, ms + MINUTE)
        assert error.value.code == DataErrorCode.CALENDAR_INVALID
        assert error.value.details["reason"] == "date_out_of_range"
