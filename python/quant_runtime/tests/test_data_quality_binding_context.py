"""Binding to ordered auxiliary inputs, calendar evidence and the quality rules."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from quant_runtime.data import quality, quality_binding
from quant_runtime.data.calendar import load_calendar
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality_binding import check_quality_binding
from quant_runtime.data.quality_reports import (
    QualityReportPaths,
    build_report_record,
    compute_report_fingerprint,
    persist_quality_report,
    verify_quality_reports,
)
from quant_runtime.data.store import StorePaths

from calendar_helpers import write_calendar
from store_helpers import bar, bars, paths
from test_data_quality_reports import (
    base_store,
    canonical_sha,
    import_bars,
    persist,
    verified_calendar,
)


def test_auto_m1_appears(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m5 = bars(1, timeframe="M5")
    import_bars(root, m5, "M5")
    auto = persist(root, None, m5, timeframe="M5")
    manual = persist(root, None, m5, timeframe="M5", auto_cross=False)
    import_bars(root, bars(5))
    store = paths(root, "M5")
    binding = check_quality_binding(store, auto["report_id"])["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["effective_cross_checks_changed"]
    assert binding["recorded"]["effective_cross_checks"] == []
    assert binding["observed"]["effective_cross_checks"] == [
        {"target_timeframe": "M5", "reference_timeframe": "M1"}
    ]
    assert check_quality_binding(store, manual["report_id"])["quality_binding"]["state"] == "MATCH"


def test_auto_m1_disappears(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    m5 = bars(1, timeframe="M5")
    import_bars(root, m5, "M5")
    report = persist(root, None, m5, timeframe="M5")
    paths(root).manifest_path.unlink()
    binding = check_quality_binding(paths(root, "M5"), report["report_id"])["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["effective_cross_checks_changed"]
    assert binding["observed"]["auxiliary_inputs"] == []


@pytest.mark.parametrize("manifest_only", [False, True])
def test_auxiliary_only_revision(tmp_path: Path, manifest_only: bool) -> None:
    root, m1 = base_store(tmp_path, count=5)
    m5 = bars(1, timeframe="M5")
    import_bars(root, m5, "M5")
    report = persist(root, None, m5, timeframe="M5")
    if manifest_only:
        manifest = paths(root).manifest_path
        manifest.write_bytes(manifest.read_bytes() + b"\n")
    else:
        m1[1] = bar(m1[1].timestamp, close=2000.5)
        import_bars(root, m1)
    binding = check_quality_binding(paths(root, "M5"), report["report_id"])["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["auxiliary_inputs_changed"]
    assert binding["observed"]["auxiliary_inputs"][0]["generation"] == (1 if manifest_only else 2)


def test_duplicate_checks_share_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, items = base_store(tmp_path, count=15)
    import_bars(root, bars(3, timeframe="M5"), "M5")
    import_bars(root, bars(1, timeframe="M15"), "M15")
    report = persist(root, None, items, cross_timeframes=["m5 ", "M15", "M5"])
    reads = []
    original = quality_binding.read_evidence

    def read(store: StorePaths):
        reads.append(store.timeframe)
        return original(store)

    monkeypatch.setattr(quality_binding, "read_evidence", read)
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "MATCH"
    assert reads == ["M1", "M5", "M15"]
    auxiliary = binding["observed"]["auxiliary_inputs"]
    assert [item["timeframe"] for item in auxiliary] == ["M5", "M15", "M5"]
    assert auxiliary == report["record"]["fingerprint"]["input"]["auxiliary_inputs"]


def test_legacy_cross_has_no_evidence(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), "M5")
    new = persist(root, None, items, cross_timeframes=["M5"])
    old = new["record"]
    report = old["quality_report"]
    del report["cross_timeframe"]["reports"][0]["auxiliary_input"]
    old["fingerprint"] = compute_report_fingerprint(report, cross_timeframes=["M5"])
    assert old["fingerprint"]["input"]["input_schema_version"] == 1
    old["report_id"] = canonical_sha(old["fingerprint"])
    del old["report_hash"]
    old["report_hash"] = canonical_sha(old)
    legacy_path = Path(new["path"]).with_name(old["report_id"] + ".json")
    legacy_path.write_text(json.dumps(old), encoding="utf-8")
    binding = check_quality_binding(paths(root), old["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["reasons"] == ["auxiliary_inputs_unavailable"]
    assert binding["recorded"]["auxiliary_inputs"] is None
    assert binding["observed"]["auxiliary_inputs"][0]["generation"] == 1


@pytest.mark.parametrize("missing", ["before", "after", "both"])
def test_required_auxiliary_missing(tmp_path: Path, missing: str) -> None:
    root, items = base_store(tmp_path, count=5)
    if missing == "after":
        import_bars(root, bars(1, timeframe="M5"), "M5")
    report = persist(root, None, items, cross_timeframes=["M5"])
    if missing == "before":
        import_bars(root, bars(1, timeframe="M5"), "M5")
    elif missing == "after":
        paths(root, "M5").manifest_path.unlink()
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert "auxiliary_inputs_unavailable" in binding["reasons"]


def test_missing_auxiliary_keeps_other_revisions(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), "M5")
    report = persist(root, None, items, cross_timeframes=["M15", "M5"])
    import_bars(root, bars(2, timeframe="M5"), "M5")
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["reasons"] == ["auxiliary_inputs_changed", "auxiliary_inputs_unavailable"]


def test_partial_auxiliary_retains_known_manifest_change(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), "M5")
    manifest = paths(root, "M5").manifest_path
    valid = manifest.read_bytes()
    manifest.write_bytes(b"{broken")
    report = persist(root, None, items, cross_timeframes=["M5"])
    manifest.write_bytes(valid)
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["recorded"]["auxiliary_inputs"][0]["generation"] is None
    assert binding["reasons"] == ["auxiliary_inputs_changed", "auxiliary_inputs_unavailable"]


def test_missing_primary_skips_auxiliary(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), "M5")
    report = persist(root, None, items, cross_timeframes=["M5"])
    paths(root).manifest_path.unlink()
    paths(root, "M5").manifest_path.write_bytes(b"{broken")
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["observed"]["effective_cross_checks"] is None
    assert not any("auxiliary" in reason or "cross" in reason for reason in binding["reasons"])


def test_broken_auto_m1_is_an_error(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    m5 = bars(1, timeframe="M5")
    import_bars(root, m5, "M5")
    report = persist(root, None, m5, timeframe="M5")
    paths(root).manifest_path.write_bytes(b"{broken")
    with pytest.raises(DataError) as error:
        check_quality_binding(paths(root, "M5"), report["report_id"])
    assert error.value.exit_code == 6


def _legacy_pair_record(store, report, requested):
    # Old writers could publish unusable options. Materialize their v1 record
    # without asking today's writer to accept the same request.
    report["engine_version"] = "a2-3.1.2"
    report["calendar"].pop("covers_effective_range", None)
    record = build_report_record(report, cross_timeframes=requested)
    path = QualityReportPaths.from_store(store).report_path(record["report_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    assert verify_quality_reports(store.root, report_id=record["report_id"])["ok"]
    return record


@pytest.mark.parametrize("bad_option", [True, False])
def test_invalid_report_timeframe_precedes_store_reads(
    tmp_path: Path, bad_option: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    report = quality.build_quality_report(store, cross_timeframes=["M5"])
    if not bad_option:
        check = report["cross_timeframe"]["reports"][0]
        check["target_timeframe"] = check["auxiliary_input"]["timeframe"] = "../M5"
    requested = ["../M5" if bad_option else "M5"]
    result = _legacy_pair_record(store, report, requested)
    monkeypatch.setattr(quality_binding, "read_evidence", lambda _: pytest.fail("unexpected read"))
    with pytest.raises(DataError) as error:
        check_quality_binding(store, result["report_id"])
    assert error.value.code == DataErrorCode.QUALITY_REPORT_INVALID


def test_self_reference_rejected_before_store_reads(tmp_path: Path, monkeypatch) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    result = _legacy_pair_record(store, quality.build_quality_report(store), ["M1"])
    monkeypatch.setattr(quality_binding, "read_evidence", lambda _: pytest.fail("unexpected read"))
    with pytest.raises(DataError) as error:
        check_quality_binding(store, result["report_id"])
    assert error.value.code == DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize("absent", [True, False])
def test_shared_pair_still_compared_when_selection_changes(tmp_path: Path, absent: bool) -> None:
    root, _ = base_store(tmp_path, count=15)
    m5 = bars(3, timeframe="M5")
    if not absent:
        import_bars(root, m5, "M5")
    import_bars(root, bars(1, timeframe="M15"), "M15")
    store = paths(root)
    old = quality.build_quality_report(
        store, cross_timeframes=["M15", "M5"], rule_version="previous",
    )
    report = persist_quality_report(store, old, cross_timeframes=["M5"])
    if absent:
        import_bars(root, m5, "M5")
    else:
        path = paths(root, "M5").manifest_path
        path.write_bytes(path.read_bytes() + b"\n")
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == ("UNVERIFIABLE" if absent else "STALE")
    reason = "auxiliary_inputs_unavailable" if absent else "auxiliary_inputs_changed"
    assert binding["reasons"] == [
        "effective_cross_checks_changed", reason, "quality_engine_version_changed",
    ]


@pytest.mark.parametrize("nested", [True, False])
def test_mismatched_display_range_is_invalid(tmp_path: Path, nested: bool) -> None:
    root, items = base_store(tmp_path, count=5)
    original = persist(root, None, items)
    record = original["record"]
    if nested:
        record["quality_report"]["requested"]["from"] = "2040-01-01T00:00:00.000Z"
        record["fingerprint"] = compute_report_fingerprint(record["quality_report"])
        record["report_id"] = canonical_sha(record["fingerprint"])
    else:
        record["requested_range"]["from"] = "2040-01-01T00:00:00.000Z"
    del record["report_hash"]
    record["report_hash"] = canonical_sha(record)
    path = Path(original["path"]).with_name(record["report_id"] + ".json")
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(DataError) as error:
        check_quality_binding(paths(root), record["report_id"])
    assert error.value.code == DataErrorCode.QUALITY_REPORT_INVALID


def test_calendar_bytes_change(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    file = write_calendar(tmp_path)
    report = persist(root, load_calendar(file), items)
    file.write_bytes(file.read_bytes() + b"\n")
    result = check_quality_binding(paths(root), report["report_id"], calendar=load_calendar(file))
    binding = result["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["calendar_changed"]
    old = binding["recorded"]["calendar"]
    new = binding["observed"]["calendar"]
    assert old["calendar_version"] == new["calendar_version"]
    assert old["file_sha256"] != new["file_sha256"]


@pytest.mark.parametrize(
    "edit",
    [
        {"calendar_version": "v2"},
        {"verification_status": "PROVISIONAL"},
        {"instrument": "other"},
        {"effective_from": date(2026, 1, 2)},
        {"effective_to": date(2026, 12, 30)},
    ],
)
def test_calendar_fields_compared_independently_of_hash(tmp_path: Path, edit: dict) -> None:
    root, items = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)
    report = persist(root, calendar, items)
    current = replace(calendar, **edit)
    result = check_quality_binding(paths(root), report["report_id"], calendar=current)
    assert result["quality_binding"]["state"] == "STALE"


@pytest.mark.parametrize("file_status", ["VERIFIED", "UNAVAILABLE"])
def test_calendar_evidence_missing(tmp_path: Path, file_status: str) -> None:
    root, items = base_store(tmp_path, count=5)
    extra = {"weekly_sessions": []} if file_status == "UNAVAILABLE" else {}
    calendar = verified_calendar(tmp_path, verification_status=file_status, **extra)
    report = persist(root, calendar, items)
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["reasons"] == ["calendar_evidence_missing"]


@pytest.mark.parametrize("field", ["instrument", "effective_to", "file_sha256"])
def test_historical_calendar_missing_fields(tmp_path: Path, field: str) -> None:
    root, _ = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)
    report = quality.build_quality_report(paths(root), calendar)
    del report["calendar"][field]
    result = persist_quality_report(paths(root), report)
    checked = check_quality_binding(paths(root), result["report_id"], calendar=calendar)
    assert checked["quality_binding"]["state"] == "UNVERIFIABLE"
    assert checked["quality_binding"]["reasons"] == ["calendar_evidence_missing"]


@pytest.mark.parametrize("missing", ["instrument", "file_sha256"])
def test_partial_calendar_retains_known_file_change(tmp_path: Path, missing: str) -> None:
    root, _ = base_store(tmp_path, count=5)
    report = quality.build_quality_report(paths(root), verified_calendar(tmp_path))
    del report["calendar"][missing]
    result = persist_quality_report(paths(root), report)
    current = verified_calendar(
        tmp_path, name="other.json", holidays=[{"date": "2026-01-01", "closed": True}],
    )
    checked = check_quality_binding(paths(root), result["report_id"], calendar=current)
    assert checked["quality_binding"]["state"] == "UNVERIFIABLE"
    assert checked["quality_binding"]["reasons"] == ["calendar_changed", "calendar_evidence_missing"]


def test_contradictory_calendar_hash_is_invalid(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)
    report = quality.build_quality_report(paths(root), calendar)
    report["calendar"]["file_sha256"] = "0" * 64
    result = persist_quality_report(paths(root), report)
    with pytest.raises(DataError) as error:
        check_quality_binding(paths(root), result["report_id"], calendar=calendar)
    assert error.value.code == DataErrorCode.QUALITY_REPORT_INVALID


def test_rule_version_change(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    report = persist(root, None, items, rule_version="old")
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["quality_engine_version_changed"]
    assert binding["observed"]["quality_engine_version"] == quality.QUALITY_RULE_VERSION


def test_incomplete_can_match(tmp_path: Path) -> None:
    root = tmp_path / "data"
    items = bars(3)[::2]
    import_bars(root, items)
    calendar = verified_calendar(tmp_path)
    report = persist(root, calendar, items)
    result = check_quality_binding(paths(root), report["report_id"], calendar=calendar)
    assert result["reported_quality_status"] == "INCOMPLETE"
    binding = result["quality_binding"]
    assert binding["state"] == "MATCH"
    assert binding["recorded"]["calendar"] == binding["observed"]["calendar"]


def test_multiple_reasons(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    report = persist(root, verified_calendar(tmp_path), items, rule_version="old")
    manifest = paths(root).manifest_path
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    binding = check_quality_binding(paths(root), report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["reasons"] == [
        "manifest_hash_changed", "calendar_evidence_missing", "quality_engine_version_changed",
    ]
