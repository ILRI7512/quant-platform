"""Request validation and half-open coverage on isolated synthetic Stores."""

import json
from pathlib import Path

import pytest

from quant_runtime.data import cli, quality
from quant_runtime.data.calendar import load_calendar
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality_binding import check_quality_binding
from quant_runtime.data.quality_reports import (
    generate_and_persist_quality_report,
    load_quality_report,
    persist_quality_report,
)
from quant_runtime.data.store_manifest import build_manifest, write_manifest_atomic

from calendar_helpers import write_calendar
from store_helpers import BASE, bar, bars, paths
from test_data_quality import m1_to_timeframe
from test_data_quality_binding_readonly import _snapshot
from test_data_quality_reports import import_bars, verified_calendar


def _prepare(root: Path, timeframe: str, state: str) -> None:
    store = paths(root, timeframe)
    if state == "normal":
        import_bars(root, bars(3, timeframe=timeframe), timeframe)
    elif state == "broken":
        store.dataset_dir.mkdir(parents=True)
        store.manifest_path.write_bytes(b"{broken")
    elif state == "empty":
        empty = build_manifest(
            source=store.source, symbol=store.symbol, timeframe=timeframe,
            months=(), revision_files=(), manifest_revision=1,
            created_at="2026-01-01T00:00:00.000Z", last_command="test", writer={},
        )
        write_manifest_atomic(store.dataset_dir, empty)
    else:
        assert state == "missing"


@pytest.mark.parametrize("state", ["missing", "empty", "broken", "normal"])
@pytest.mark.parametrize("primary,other", [("M1", "M1"), ("M5", "M15")])
@pytest.mark.parametrize("persist", [False, True])
def test_invalid_pair_is_a_request_error_in_every_store_state(
    tmp_path, capsys, state, primary, other, persist,
):
    root = tmp_path / "data"
    _prepare(root, primary, state)
    before = _snapshot(tmp_path)
    code = cli.main([
        "quality", "report", "--json", "--root", str(root), "--timeframe", primary,
        "--cross-timeframe", other, *(["--persist"] if persist else []),
    ])
    output = capsys.readouterr()
    assert code == 2 and not output.err
    payload = json.loads(output.out)
    assert payload["ok"] is False and payload["error"]["code"] == "invalid_argument"
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("other", ["", "M2", "m1", " M1 ", "M15"])
def test_invalid_cli_cross_value_is_json_before_calendar_or_publication(tmp_path, capsys, other):
    code = cli.main([
        "quality", "report", "--timeframe", "M5", "--root", str(tmp_path), "--json",
        "--cross-timeframe", "M1", "--cross-timeframe", other,
        "--calendar", str(tmp_path / "absent.json"), "--persist",
    ])
    output = capsys.readouterr()
    assert code == 2 and not output.err
    assert json.loads(output.out)["error"]["code"] == "invalid_argument"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("evaluate", [quality.build_quality_report, generate_and_persist_quality_report])
@pytest.mark.parametrize("others", [["M1", "M15"], ["M5"], ["M1", " "], ["M2"]])
def test_invalid_explicit_pair_precedes_first_store_read(tmp_path, monkeypatch, evaluate, others):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid request started reading the Store")

    monkeypatch.setattr(quality, "read_manifest_bytes", forbidden)
    with pytest.raises(DataError) as error:
        evaluate(paths(tmp_path, "M5"), cross_timeframes=iter(others))
    assert error.value.code == DataErrorCode.INVALID_ARGUMENT
    assert not list(tmp_path.iterdir())


def test_direct_publisher_rejects_invalid_explicit_pair(tmp_path):
    store = paths(tmp_path, "M5")
    report = quality.build_quality_report(store)
    with pytest.raises(DataError) as error:
        persist_quality_report(store, report, cross_timeframes=["M15"])
    assert error.value.code == DataErrorCode.INVALID_ARGUMENT
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("other", ["../M5", "M15"])
def test_direct_publisher_rejects_corrupt_evaluated_pairs(tmp_path, other):
    _prepare(tmp_path, "M5", "normal")
    store = paths(tmp_path, "M5")
    report = quality.build_quality_report(store, cross_timeframes=["M1"])
    pair, = report["cross_timeframe"]["reports"]
    pair["reference_timeframe"] = pair["auxiliary_input"]["timeframe"] = other
    before = _snapshot(tmp_path)
    with pytest.raises(DataError) as error:
        persist_quality_report(store, report, cross_timeframes=["M1"])
    assert error.value.code == DataErrorCode.QUALITY_REPORT_INVALID
    assert _snapshot(tmp_path) == before


def test_m1_publication_cannot_substitute_a_pair_between_two_other_series(tmp_path):
    _prepare(tmp_path, "M1", "normal")
    store = paths(tmp_path)
    report = quality.build_quality_report(store, cross_timeframes=["M15"])
    pair, = report["cross_timeframe"]["reports"]
    pair["reference_timeframe"] = "M5"
    with pytest.raises(DataError) as error:
        persist_quality_report(store, report, cross_timeframes=["M15"])
    assert error.value.code == DataErrorCode.QUALITY_REPORT_INVALID
    assert not (tmp_path / "quality-reports").exists()


@pytest.mark.parametrize("state,status", [
    ("missing", "INCOMPLETE"), ("empty", "INCOMPLETE"), ("broken", "INVALID"), ("normal", "PASS"),
])
def test_unusable_primary_or_no_auto_cross_never_probes_m1(tmp_path, monkeypatch, state, status):
    _prepare(tmp_path, "M5", state)
    store = paths(tmp_path, "M5")
    m1 = paths(tmp_path).manifest_path
    calendar = verified_calendar(tmp_path)
    is_file = Path.is_file
    read = quality.read_manifest_bytes

    def check_probe(path, *args, **kwargs):
        assert path != m1
        return is_file(path, *args, **kwargs)

    def check_read(directory):
        assert directory == store.dataset_dir
        return read(directory)

    monkeypatch.setattr(Path, "is_file", check_probe)
    monkeypatch.setattr(quality, "read_manifest_bytes", check_read)
    report = quality.build_quality_report(store, calendar, auto_cross=state != "normal")
    assert report["status"] == status
    assert report["cross_timeframe"] is None


def test_repeated_explicit_pairs_keep_order_and_raw_options_for_replay(tmp_path):
    minutes = bars(15)
    import_bars(tmp_path, minutes)
    for timeframe in ("M5", "M15"):
        import_bars(tmp_path, m1_to_timeframe(minutes, timeframe), timeframe)
    store = paths(tmp_path, "M15")
    options = ["m5 ", "M1", "M5"]
    calendar = verified_calendar(tmp_path)
    result = generate_and_persist_quality_report(store, calendar, cross_timeframes=iter(options))
    checks = result["quality_report"]["cross_timeframe"]["reports"]
    assert [item["reference_timeframe"] for item in checks] == ["M5", "M1", "M5"]
    assert result["record"]["fingerprint"]["input"]["quality_options"]["cross_timeframes"] == options
    replay = check_quality_binding(store, result["report_id"], calendar=calendar)
    assert replay["quality_binding"]["state"] == "MATCH"


@pytest.mark.parametrize("side,bound,offset", [
    ("from", "2026-01-01T00:03:00.000Z", 180_000),
    ("from", "2026-01-01T00:04:00.000Z", 240_000),
    ("to", "2026-01-01T00:00:00.000Z", 0),
    ("to", "2025-12-31T23:59:59.999Z", -1),
])
@pytest.mark.parametrize("persist", [False, True])
def test_one_sided_empty_window_is_insufficient_coverage(tmp_path, capsys, side, bound, offset, persist):
    root = tmp_path / "data"
    import_bars(root, bars(3))
    calendar_path = write_calendar(tmp_path)
    before = _snapshot(root / "market" if persist else root)
    code = cli.main([
        "quality", "report", "--root", str(root), "--timeframe", "M1", "--json",
        "--calendar", str(calendar_path), "--" + side, bound, *(["--persist"] if persist else []),
    ])
    output = capsys.readouterr()
    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert _snapshot(root / "market" if persist else root) == before
    report = result["quality_report"] if persist else result
    assert report["status"] == "INCOMPLETE" and report["bars"] == 0
    coverage = report["coverage"]
    assert report["requested"][side + "_ms"] == BASE + offset
    assert coverage["requested_" + side] == report["requested"][side] == bound
    assert coverage["requested_to" if side == "from" else "requested_from"] is None
    assert coverage["effective_from"] is coverage["effective_to"] is None
    assert coverage["complete"] is report["checks"]["coverage"]["complete"] is False
    assert report["reason"] == coverage["reason"] == "requested_range_outside_dataset"
    assert report["checks"]["coverage"]["reason"] == report["reason"]
    gap = report["checks"]["calendar_gap"]
    assert not gap["performed"] and not gap["definitive"] and gap["status_effect"] is None
    assert not any(item["code"].startswith("calendar_") for item in report["issues"])
    assert report["calendar"]["covers_request"] is False
    assert report["calendar"]["covers_effective_range"] is False
    if persist:
        assert load_quality_report(Path(result["path"]))["quality_report"] == report
        replay = check_quality_binding(paths(root), result["report_id"], calendar=load_calendar(calendar_path))
        assert replay["quality_binding"]["state"] == "MATCH"


@pytest.mark.parametrize("primary,other", [("M1", "M5"), ("M5", "M1")])
def test_outside_window_does_not_select_all_bars_when_calendar_unavailable(tmp_path, primary, other):
    minutes = bars(5)
    import_bars(tmp_path, minutes)
    import_bars(tmp_path, m1_to_timeframe(minutes, "M5"), "M5")
    store = paths(tmp_path, primary)
    result = generate_and_persist_quality_report(store, requested_to=BASE, cross_timeframes=[other])
    report = result["quality_report"]
    assert report["status"] == "INCOMPLETE" and report["bars"] == 0
    assert report["reason"] == "requested_range_outside_dataset"
    pair, = report["cross_timeframe"]["reports"]
    assert pair["target_bars"] == pair["compared"] == 0
    assert check_quality_binding(store, result["report_id"])["quality_binding"]["state"] == "MATCH"


@pytest.mark.parametrize("start,end,count,status", [
    (None, None, 3, "PASS"),
    (60_000, None, 2, "PASS"),
    (None, 120_000, 2, "PASS"),
    (None, 150_000, 3, "PASS_WITH_WARNINGS"),  # open in range, close clipped
    (0, 180_000, 3, "PASS"),
    (240_000, 300_000, 0, "INCOMPLETE"),  # two explicit bounds still drive the calendar
])
def test_calendar_distinguishes_explicit_and_filled_ranges(tmp_path, start, end, count, status):
    import_bars(tmp_path, bars(3))
    report = quality.build_quality_report(
        paths(tmp_path), verified_calendar(tmp_path),
        requested_from=None if start is None else BASE + start,
        requested_to=None if end is None else BASE + end,
    )
    assert report["bars"] == count and report["status"] == status
    assert report["checks"]["calendar_gap"]["definitive"] is True
    assert report["calendar"]["covers_request"] is (start is not None and end is not None)
    assert report["calendar"]["covers_effective_range"] is True
    if start == 240_000:
        assert report["reason"] == "requested_range_ends_after_dataset"


@pytest.mark.parametrize("delta", [0, -1])
def test_explicit_nonpositive_width_is_still_an_argument_error(tmp_path, delta):
    with pytest.raises(DataError) as error:
        generate_and_persist_quality_report(paths(tmp_path), requested_from=BASE, requested_to=BASE + delta)
    assert error.value.code == DataErrorCode.INVALID_ARGUMENT
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("side", ["before", "after"])
def test_no_effective_range_keeps_month_gap_evidence_without_losing_cause(tmp_path, side):
    march = BASE + 59 * 86_400_000
    import_bars(tmp_path, [*bars(3), bar(march)])
    request = {"requested_to": BASE} if side == "before" else {"requested_from": march + 60_000}
    report = quality.build_quality_report(paths(tmp_path), verified_calendar(tmp_path), **request)
    assert report["status"] == "INCOMPLETE" and report["bars"] == 0
    assert report["reason"] == report["coverage"]["reason"] == "requested_range_outside_dataset"
    assert report["checks"]["coverage"]["reason"] == report["reason"]
    assert report["coverage"]["month_gaps"]
    assert any(issue["code"] == "month_gap" for issue in report["issues"])


def test_month_gap_outside_a_one_sided_window_still_lowers_rating(tmp_path):
    import_bars(tmp_path, [*bars(3), bar(BASE + 59 * 86_400_000)])
    report = quality.build_quality_report(
        paths(tmp_path), verified_calendar(tmp_path), requested_to=BASE + 180_000,
    )
    assert report["status"] == "INCOMPLETE" and report["reason"] == "month_gap"
    assert report["bars"] == 3


def test_mismatched_calendar_does_not_project_implicit_window(tmp_path):
    import_bars(tmp_path, bars(3))
    calendar = verified_calendar(tmp_path, timezone="America/New_York", instrument="OTHER")
    # The first UTC millisecond cannot be projected into this timezone. This
    # calendar does not apply and should never have to project the filled range.
    report = quality.build_quality_report(paths(tmp_path), calendar, requested_from=-62_135_596_800_000)
    assert report["status"] == "INCOMPLETE"
    assert report["reason"] == "requested_range_starts_before_dataset"
    assert report["calendar"]["covers_effective_range"] is False
    assert [item["code"] for item in report["issues"]] == ["calendar_instrument_mismatch"]
