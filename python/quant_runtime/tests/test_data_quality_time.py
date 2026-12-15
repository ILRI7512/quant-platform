"""Exact UTC milliseconds for quality CLI windows, independent of Bar decoding."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from quant_runtime.data import cli
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality import build_quality_report
from quant_runtime.data.quality_time import (
    parse_quality_utc_ms,
    quality_epoch_ms,
    quality_iso_utc,
    quality_utc_datetime,
)
from store_helpers import bar, paths
from test_data_quality_binding_readonly import _snapshot
from test_data_quality_reports import import_bars, persist

FIRST = 1_086_048_000_000  # 2004-06-01T00:00:00Z
ONE_MS = "2004-06-01T00:00:00.001Z"


@pytest.mark.parametrize(("year", "june_ms"), [
    (2004, FIRST), (2014, 1_401_580_800_000), (2026, 1_780_272_000_000),
    (2100, 4_115_491_200_000), (2243, 8_628_076_800_000),
    (2514, 17_180_035_200_000), (3000, 32_516_726_400_000),
])
def test_each_millisecond_round_trips_in_sampled_second(year: int, june_ms: int) -> None:
    for offset in range(1_000):
        expected = f"{year}-06-01T00:00:00.{offset:03}Z"
        assert parse_quality_utc_ms(expected) == june_ms + offset
        assert quality_iso_utc(june_ms + offset) == expected


@pytest.mark.parametrize(("value", "expected"), [
    (" 2004-06-01 00:00Z ", FIRST),
    ("20040601T054500+0545", FIRST),
    ("2004-06-01T08+08", FIRST),
    ("2004-W23-2T00:00:00-00:00", FIRST),
    ("0001-01-01T23:59:00+23:59", -62_135_596_800_000),
    ("9999-12-31T00:00:59.999-23:59", 253_402_300_799_999),
])
def test_explicit_offsets_and_old_iso_forms(value: str, expected: int) -> None:
    assert parse_quality_utc_ms(value) == expected
    assert quality_utc_datetime(expected).tzinfo is UTC


@pytest.mark.parametrize("value", [
    "2004-06-01T00:00:00", "2004-06-01T00:00:00+24:00", "2004-06-01T00:00:00-2360",
    "2004-06-01T00:00:00+00:00:01", "2004-06-01T24:00:00Z", "2004-06-01T00:59:60Z",
    "2004-02-30T00:00:00Z", "2004-06-01X00:00:00Z", "2004-06-01T00:00:00.0010000001Z",
])
def test_do_not_normalize_invalid_or_ambiguous_times(value: str) -> None:
    with pytest.raises(DataError) as exc:
        parse_quality_utc_ms(value)
    assert exc.value.code is DataErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize("value", [True, 1.0, 10**100, -62_135_596_800_001, 253_402_300_800_000])
def test_formatter_rejects_non_integer_or_out_of_range(value) -> None:
    with pytest.raises(DataError) as exc:
        quality_iso_utc(value)
    assert exc.value.code is DataErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize("value", [
    datetime(2004, 6, 1), datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
])
def test_naive_and_fractional_datetime_cannot_be_floored(value: datetime) -> None:
    with pytest.raises(DataError) as exc:
        quality_epoch_ms(value)
    assert exc.value.code is DataErrorCode.INVALID_ARGUMENT


def quality(root: Path, capsys, command: str, *args: str, exit_code: int = 0) -> dict:
    code = cli.main(["quality", command, "--root", str(root), "--json", *args])
    out, err = capsys.readouterr()
    assert not err
    assert code == exit_code, out
    return json.loads(out)


@pytest.mark.parametrize(("start", "end", "offset", "limit", "count"), [
    (ONE_MS, "2004-06-01T00:01:00.000Z", 1, 60_000, 0),
    ("2004-06-01T00:00:00.000Z", ONE_MS, 0, 1, 1),
    ("2004-06-01T05:45:00,001000000+05:45", "2004-06-01T00:01:00Z", 1, 60_000, 0),
])
def test_report_and_diagnostic_match_integer_window(
    tmp_path: Path, capsys, start: str, end: str, offset: int, limit: int, count: int
) -> None:
    import_bars(tmp_path, [bar(FIRST)])
    before = _snapshot(tmp_path)
    api = build_quality_report(
        paths(tmp_path), requested_from=FIRST + offset, requested_to=FIRST + limit
    )
    bounds = ["--from", start, "--to", end]
    report = quality(tmp_path, capsys, "report", "--timeframe", "M1", *bounds)
    early = quality(tmp_path, capsys, "early-history", "--all-timeframes", *bounds)
    assert report["bars"] == api["bars"] == count
    assert report["requested"] == api["requested"]
    assert report["requested"]["from_ms"] == early["requested"]["from_ms"] == FIRST + offset
    assert report["requested"]["to_ms"] == early["requested"]["to_ms"] == FIRST + limit
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(("option", "total"), [
    ("--from", 0), ("--to", 1), ("--created-from", 0), ("--created-to", 1),
])
def test_list_filters_preserve_one_millisecond(tmp_path: Path, capsys, option: str, total: int) -> None:
    rows = [bar(FIRST)]
    import_bars(tmp_path, rows)
    persist(tmp_path, None, rows, requested_to=FIRST + 1, now_ms=FIRST)
    before = _snapshot(tmp_path)
    result = quality(tmp_path, capsys, "list", option, ONE_MS)
    assert result["ok"] and result["total"] == total
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(("value", "expected"), [
    ("0001-01-01T00:00:00.000Z", -62_135_596_800_000),
    ("1900-01-01T00:00:00.001Z", -2_208_988_799_999),
    ("1969-12-31T23:59:59.999Z", -1),
    ("9999-01-01T00:00:00.001Z", 253_370_764_800_001),
    ("9999-12-31T23:59:59.999Z", 253_402_300_799_999),
])
def test_year_extremes_need_no_platform_timestamp(
    tmp_path: Path, capsys, value: str, expected: int
) -> None:
    root = tmp_path / "absent"
    report = quality(root, capsys, "report", "--timeframe", "M1", "--from", value)
    assert report["requested"]["from_ms"] == expected
    assert report["requested"]["from"] == report["coverage"]["requested_from"] == value
    assert quality(root, capsys, "list", "--created-from", value)["total"] == 0
    assert not root.exists()


@pytest.mark.parametrize(("command", "args", "value"), [
    ("report", ["--timeframe", "M1", "--persist", "--from"], "2004-06-01T00:00:00.0000001Z"),
    ("report", ["--timeframe", "M1", "--persist", "--to"], "2004-06-01T00:00:00+02:65"),
    ("report", ["--timeframe", "M1", "--from"], "0000-01-01T00:00:00Z"),
    ("report", ["--timeframe", "M1", "--to"], "10000-01-01T00:00:00Z"),
    ("report", ["--timeframe", "M1", "--to"], "9999-12-31T23:59:59.999-00:01"),
    ("list", ["--from"], "2004-06-01T00:00:00-00:60"),
    ("list", ["--to"], "2004-06-01T00:00:00+00:00:00.001"),
    ("list", ["--created-from"], "0001-01-01T00:00:00+00:01"),
    ("list", ["--created-to"], "2004-06-01T00:00:00,001001Z"),
    ("early-history", ["--all-timeframes", "--from"], "0001-01-01T00:00:00+00:01"),
    ("early-history", ["--all-timeframes", "--to"], "9999-12-31T23:59:59.999-00:01"),
    ("early-history", ["--all-timeframes", "--to"], "2004-06-01T00:00Z"),
    ("early-history", ["--all-timeframes", "--to"], "20040601T000000+0000"),
    ("report", ["--timeframe", "M1"], "--from=-0001-01-01T00:00:00Z"),
    ("report", ["--timeframe", "M1", "--from"], "-0001-01-01T00:00:00Z"),
    ("list", ["--created-to"], "-0001-01-01T00:00:00Z"),
    ("report", ["--timeframe", "M1", "--persist"], "--from="),
    ("list", [], "--created-to="),
])
def test_invalid_bounds_return_json_before_publication(
    tmp_path: Path, capsys, command: str, args: list[str], value: str
) -> None:
    root = tmp_path / "absent"
    payload = quality(root, capsys, command, *args, value, exit_code=2)
    assert payload["ok"] is False and payload["error"]["code"] == "invalid_argument"
    assert not root.exists()
