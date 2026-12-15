"""First phase of the second read-only quality alignment."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from quant_runtime.data.early_history import build_early_history_diagnostic
from quant_runtime.data.errors import DataError
from quant_runtime.data.quality import build_quality_report
from quant_runtime.data.quality_binding import check_quality_binding
from quant_runtime.data.quality_reports import (
    build_report_record,
    list_quality_reports,
    persist_quality_report,
    verify_quality_reports,
)
from store_helpers import BASE, bars, paths
from test_data_quality import m1_to_timeframe
from test_data_quality_reports import import_bars, verified_calendar


@pytest.mark.parametrize("verified", [False, True])
def test_incomplete_reason_uses_only_a_check_that_lowered_the_rating(
    tmp_path: Path, verified: bool,
) -> None:
    minutes = bars(15)
    first, _, last = m1_to_timeframe(minutes, "M5")
    import_bars(tmp_path, minutes)
    import_bars(tmp_path, [replace(first, close=2001.25), last], "M5")
    calendar = verified_calendar(
        tmp_path, verification_status="VERIFIED" if verified else "PROVISIONAL",
    )
    store = paths(tmp_path, "M5")
    control = build_quality_report(store, calendar, auto_cross=False)
    assert control["status"] == ("INCOMPLETE" if verified else "UNKNOWN")
    report = build_quality_report(store, calendar, cross_timeframes=["M1"])
    gap = report["checks"]["calendar_gap"]
    assert gap["missing_bars"] == 1 and gap["definitive"] is verified
    assert gap["status_effect"] == ("INCOMPLETE" if verified else None)
    pair, = report["cross_timeframe"]["reports"]
    assert (pair["compared"], pair["mismatched"]) == (2, 1)
    assert pair["status"] == report["status"] == "INCOMPLETE"
    assert {"calendar_gap" if verified else "provisional_calendar_gap",
            "cross_timeframe_mismatch"} <= {item["code"] for item in report["issues"]}
    assert ("trading-session" if verified else "cross-timeframe") in report["reason"]


@pytest.mark.parametrize("present", [False, True])
def test_skipped_date_in_scope_does_not_hide_verified_gaps(tmp_path: Path, present: bool) -> None:
    calendar = verified_calendar(
        tmp_path, timezone="Pacific/Apia", effective_from="2011-12-29", effective_to="2011-12-31",
        weekly_sessions=[{"weekday": 5, "start": "23:30", "end": "02:00"}],
    )
    start = datetime(2011, 12, 30, 10, tzinfo=UTC)
    ms = (start - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)
    offsets = [-2, 30, 119, 120] if present else [-2, 120]
    import_bars(tmp_path, [bars(1, start=ms + offset * 60_000)[0] for offset in offsets])
    for lower in (ms - 60_000, ms):
        report = build_quality_report(
            paths(tmp_path), calendar, requested_from=lower, requested_to=ms + 120 * 60_000,
        )
        gap = report["checks"]["calendar_gap"]
        assert gap["performed"] and gap["definitive"]
        assert gap["expected_bars"] == 90
        assert gap["missing_bars"] == (88 if present else 90)
        assert gap["unexpected_bars"] == 0
        assert gap["status_effect"] == report["status"] == "INCOMPLETE"


def test_bad_session_in_open_ended_calendar_is_not_an_expansion_limit(tmp_path: Path) -> None:
    # Exercise an enumeration failure through the Python API. A file containing
    # this session within its lifetime would already fail at load time.
    start = BASE + 66 * 86_400_000 + 7 * 3_600_000  # 2026-03-08 07:00 UTC
    calendar = verified_calendar(
        tmp_path, timezone="America/New_York", effective_to="2026-03-05",
        weekly_sessions=[{"weekday": 7, "start": "02:30", "end": "03:00"}],
    )
    calendar = replace(calendar, effective_to=None)
    import_bars(tmp_path, bars(2, start=start))
    report = build_quality_report(paths(tmp_path), calendar)
    assert report["status"] == "UNKNOWN"
    assert not report["checks"]["calendar_gap"]["performed"]
    issue, = report["issues"]
    assert issue["code"] == "calendar_session_invalid"
    assert issue["details"]["code"] == "calendar_invalid"
    assert "limit" not in issue["message"]


def test_actual_calendar_limit_is_still_identified(tmp_path: Path) -> None:
    calendar = verified_calendar(tmp_path, effective_to="2038-12-31")
    import_bars(tmp_path, bars(1))
    report = build_quality_report(
        paths(tmp_path), calendar, requested_from=BASE, requested_to=BASE + 5_000_001 * 60_000,
    )
    assert report["status"] == "INCOMPLETE"  # coverage outranks failed enumeration
    assert report["checks"]["calendar_gap"]["status_effect"] == "UNKNOWN"
    assert [item["code"] for item in report["issues"]] == ["calendar_range_too_large"]


@pytest.mark.parametrize("year", [2004, 2243, 2514, 3000])
def test_exact_utc_aliases_creation_filters_and_binding(tmp_path: Path, year: int) -> None:
    first = datetime(year, 6, 1, tzinfo=UTC)
    ms = (first - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1) + 1
    store = paths(tmp_path)
    import_bars(tmp_path, bars(2))
    report = build_quality_report(store, requested_from=ms, requested_to=ms + 1, now_ms=ms)
    expected = f"{year}-06-01T00:00:00.001Z"
    assert report["requested"]["from"] == report["coverage"]["requested_from"] == expected
    assert report["generated_at"] == expected
    old = persist_quality_report(store, report)
    assert list_quality_reports(tmp_path, created_from=ms, created_to=ms + 1)["total"] == 1
    assert list_quality_reports(tmp_path, created_to=ms)["total"] == 0
    assert verify_quality_reports(tmp_path)["ok"]
    assert check_quality_binding(store, old["report_id"])["quality_binding"]["state"] == "MATCH"
    changed = build_quality_report(store, requested_from=ms - 1, requested_to=ms + 1, now_ms=ms)
    assert build_report_record(changed)["report_id"] != old["report_id"]


@pytest.mark.parametrize("bad", [-62_135_596_800_001, 253_402_300_800_000, 10**100])
def test_unrepresentable_quality_time_is_an_argument_error(tmp_path: Path, bad: int) -> None:
    with pytest.raises(DataError) as exc:
        build_quality_report(paths(tmp_path), requested_from=bad)
    assert exc.value.exit_code == 2
    with pytest.raises(DataError) as exc:
        list_quality_reports(tmp_path, created_to=bad)
    assert exc.value.exit_code == 2
    with pytest.raises(DataError) as exc:
        build_early_history_diagnostic(paths(tmp_path), requested_to=bad)
    assert exc.value.exit_code == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("previous", [None, "a2-3.1.1"])
def test_only_old_engines_accept_historic_rounded_utc_aliases(tmp_path: Path, previous) -> None:
    import_bars(tmp_path, bars(1))
    store = paths(tmp_path)
    # Original v1 used float seconds. On the old writer this millisecond was
    # formatted as .000 even though the numeric fingerprint retains .001.
    ms = 8_628_076_800_001
    report = build_quality_report(store, requested_from=ms, now_ms=BASE)
    old_iso = "2243-06-01T00:00:00.000Z"
    report["requested"]["from"] = report["coverage"]["requested_from"] = old_iso
    with pytest.raises(DataError) as exc:
        build_report_record(report)
    assert exc.value.exit_code == 6
    if previous:
        report["engine_version"] = previous
    else:
        del report["engine_version"]
    old = persist_quality_report(store, report)
    file = Path(old["path"])
    before = file.read_bytes(), file.stat().st_mtime_ns
    assert verify_quality_reports(tmp_path)["ok"]
    assert check_quality_binding(store, old["report_id"])["quality_binding"]["state"] == "STALE"
    assert (file.read_bytes(), file.stat().st_mtime_ns) == before
    report["requested"]["from"] = "2243-06-01T00:00:00.002Z"
    with pytest.raises(DataError):
        build_report_record(report)
