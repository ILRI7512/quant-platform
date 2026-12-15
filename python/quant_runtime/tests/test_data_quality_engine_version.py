"""A v1 rule label alone must never make two different engines equivalent."""

import json
from pathlib import Path

import pytest

from quant_runtime.data import cli
from quant_runtime.data.errors import DataError
from quant_runtime.data.quality import QUALITY_RULE_VERSION, build_quality_report
from quant_runtime.data.quality_binding import check_quality_binding
from quant_runtime.data.quality_reports import (
    build_report_record,
    compare_quality_reports,
    get_quality_report,
    persist_quality_report,
    verify_quality_reports,
)
from store_helpers import BASE, bars, paths
from test_data_quality_reports import base_store, import_bars


@pytest.mark.parametrize(
    "label, previous_marker",
    [
        ("a2-3.1.0", None), ("a2-3.1.1", None), ("a2-3.1.1", "a2-3.1.0"),
        ("a2-3.1.1", "a2-3.1.1"), ("a2-3.1.2", "a2-3.1.1"), ("custom", "a2-3.1.1"),
    ],
)
def test_v1_caller_label_cannot_mask_a_different_engine(
    tmp_path: Path, label: str, previous_marker: str | None
) -> None:
    root, _ = base_store(tmp_path, count=5)
    targets = bars(2, timeframe="M5")
    import_bars(root, targets, "M5")
    store = paths(root, "M5")
    old = build_quality_report(store, rule_version=label, now_ms=BASE + 10**8)
    # Pre-alignment v1 had no independent engine marker and a zero placeholder.
    old.pop("engine_version", None)
    if previous_marker:
        old["engine_version"] = previous_marker
    old["cross_timeframe"]["reports"][0]["mismatch_ratio"] = 0.0
    previous = persist_quality_report(store, old)
    previous_id = previous["report_id"]
    path = Path(previous["path"])
    initial = (path.read_bytes(), path.stat().st_mtime_ns)

    current = build_quality_report(store, rule_version=label, now_ms=BASE + 10**8)
    assert current["rule_version"] == label
    assert current.get("engine_version") == "a2-3.1.2"
    assert current["cross_timeframe"]["reports"][0]["mismatch_ratio"] == 0.0
    # Same request, label and result. Only the real engine evidence differs.
    fresh = persist_quality_report(store, current)
    assert fresh["report_id"] != previous_id
    assert get_quality_report(root, previous_id) == previous["record"]
    assert verify_quality_reports(root)["ok"]
    comparison = compare_quality_reports(root, previous_id, fresh["report_id"])
    assert comparison["reasons"] == ["quality_engine_version_changed"]
    assert comparison["status"] == "NOT_COMPARABLE"
    assert comparison["dimensions"]["engine_version"]["changed"]
    assert comparison["change_summary"]["quality_engine_changed"]
    binding = check_quality_binding(store, previous_id)["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["quality_engine_version_changed"]
    assert binding["recorded"]["engine_version"] == previous_marker
    assert binding["observed"]["engine_version"] == QUALITY_RULE_VERSION
    new_binding = check_quality_binding(store, fresh["report_id"])["quality_binding"]
    assert new_binding["state"] == ("MATCH" if label == QUALITY_RULE_VERSION else "STALE")
    assert (path.read_bytes(), path.stat().st_mtime_ns) == initial


def test_cli_label_does_not_select_an_old_engine(tmp_path: Path, capsys) -> None:
    root, _ = base_store(tmp_path, count=5)
    args = ["quality", "report", "--root", str(root), "--timeframe", "M1", "--json"]
    assert cli.main(args + ["--rule-version", "a2-3.1.0"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["rule_version"] == "a2-3.1.0"
    assert report.get("engine_version") == "a2-3.1.2"


@pytest.mark.parametrize("extra", [[], ["--persist"]])
def test_empty_label_is_an_argument_error_before_publication(
    tmp_path: Path, capsys, extra: list[str]
) -> None:
    root, _ = base_store(tmp_path, count=5)
    assert cli.main([
        "quality", "report", "--root", str(root), "--timeframe", "M1",
        "--json", "--rule-version", "  ", *extra,
    ]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"
    assert not (root / "quality-reports").exists()


@pytest.mark.parametrize("invalid", ["", None, 1, False])
def test_malformed_engine_marker_is_not_legacy(tmp_path: Path, invalid: object) -> None:
    root, _ = base_store(tmp_path, count=5)
    report = build_quality_report(paths(root))
    report["engine_version"] = invalid
    with pytest.raises(DataError) as error:
        build_report_record(report)
    assert error.value.exit_code == 6
