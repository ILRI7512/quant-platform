"""Regression cases for quality identity, publication and CLI exit semantics."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from quant_runtime.data.contract import iso_utc
from quant_runtime.data.quality import build_quality_report
from quant_runtime.data.quality_reports import (
    build_report_record,
    compare_quality_reports,
    persist_quality_report,
)

from calendar_helpers import write_calendar
from store_helpers import BASE, bars, paths
from test_data_quality import m1_to_timeframe
from test_data_quality_reports import (
    base_store,
    canonical_sha,
    import_bars,
    persist,
    verified_calendar,
)
from test_data_store_cli import base_args, run
from test_data_store_verify import only_file


def test_independent_clocks_then_idempotent_publication(tmp_path: Path) -> None:
    root, rows = base_store(tmp_path)
    store = paths(root)
    calendar = verified_calendar(tmp_path)
    records = []
    for clock in (BASE + 100_000_000, BASE + 100_002_000):
        quality = build_quality_report(
            store, calendar, requested_from=BASE, requested_to=rows[-1].close_time,
            now_ms=clock,
        )
        record = build_report_record(quality)
        assert record["created_at"] == quality["generated_at"] == iso_utc(clock)
        assert record["fingerprint"]["quality_content_hash"] == canonical_sha(
            {key: value for key, value in quality.items() if key != "generated_at"}
        )
        assert record["report_hash"] == canonical_sha(
            {key: value for key, value in record.items() if key != "report_hash"}
        )
        records.append(record)

    first, later = records
    assert not (root / "quality-reports").exists()
    assert first["fingerprint"] == later["fingerprint"]
    assert first["report_id"] == later["report_id"]
    assert first["report_hash"] != later["report_hash"]

    # Only after both independent records are checked may publication reuse a file.
    published = persist_quality_report(store, first["quality_report"])
    repeated = persist_quality_report(store, later["quality_report"])
    assert published["written"] is True
    assert repeated["idempotent"] is True and repeated["written"] is False
    assert repeated["record"] == published["record"] == first


@pytest.mark.parametrize("change", ["relocate", "manifest-bytes"])
def test_new_id_despite_unchanged_quality(tmp_path: Path, change: str) -> None:
    root, rows = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)
    first = persist(root, calendar, rows)["record"]
    if change == "relocate":
        root = root.rename(tmp_path / "relocated")
    else:
        manifest = paths(root).manifest_path
        manifest.write_bytes(manifest.read_bytes() + b"\n")
    second = persist(root, calendar, rows)["record"]
    assert first["report_id"] != second["report_id"]
    before, after = first["fingerprint"], second["fingerprint"]
    assert before["quality_content_hash"] != after["quality_content_hash"]
    assert (before["input"] == after["input"]) is (change == "relocate")

    result = compare_quality_reports(root, first["report_id"], second["report_id"])
    assert result["status"] == "COMPARABLE"
    assert result["change_summary"]["data_changed"] is (change == "manifest-bytes")
    assert result["change_summary"]["quality_result_changed"] is False


def test_ordered_repeated_cross_options_change_identity_and_comparability(tmp_path: Path) -> None:
    root, rows = base_store(tmp_path, count=15)
    calendar = verified_calendar(tmp_path)
    for timeframe in ("M5", "M15"):
        import_bars(root, m1_to_timeframe(rows, timeframe), timeframe)

    ids = []
    for order in (["M5", "M15", "M5"], ["M5", "M5", "M15"]):
        record = persist(root, calendar, rows, cross_timeframes=order)["record"]
        inputs = record["fingerprint"]["input"]
        assert inputs["quality_options"]["cross_timeframes"] == order
        assert [pair["target_timeframe"] for pair in inputs["effective_cross_checks"]] == order
        assert [item["timeframe"] for item in inputs["auxiliary_inputs"]] == order
        ids.append(record["report_id"])
    assert ids[0] != ids[1]
    result = compare_quality_reports(root, *ids)
    assert result["status"] == "NOT_COMPARABLE"
    assert result["reasons"] == ["quality_options_changed"]
    assert result["change_summary"]["data_changed"] is False
    assert result["change_summary"]["quality_result_changed"] is None


@pytest.mark.parametrize(
    "case,expected",
    [
        ("complete", "PASS"),
        ("zero-volume", "PASS_WITH_WARNINGS"),
        ("no-calendar", "UNKNOWN"),
        ("gap", "INCOMPLETE"),
        ("bad-manifest", "INVALID"),
    ],
)
def test_successful_publication_and_history_verification_preserve_quality(
    tmp_path: Path, capsys, case: str, expected: str,
) -> None:
    rows = bars(120)
    if case == "zero-volume":
        rows[2] = replace(rows[2], tick_volume=0)
    elif case == "gap":
        del rows[2]
    import_bars(tmp_path, rows)
    if case == "bad-manifest":
        paths(tmp_path).manifest_path.write_bytes(b"{")
    args = [*base_args(tmp_path), "--from", iso_utc(BASE), "--to", iso_utc(rows[-1].close_time)]
    if case != "no-calendar":
        args.extend(["--calendar", str(write_calendar(tmp_path))])
    code, payload = run(capsys, "quality", "report", *args, "--persist")
    assert code == 0 and payload["ok"] is True
    report = payload["quality_report"]
    assert report["status"] == expected
    if case == "complete":
        assert report["checks"]["coverage"]["complete"] is True
        assert report["early_history"]["minute_completeness"] == "UNKNOWN"

    code, history = run(
        capsys, "quality", "verify", *base_args(tmp_path), "--report-id", payload["report_id"],
    )
    assert code == 0 and history["ok"] is True
    assert history["valid"][0]["quality_status"] == expected


@pytest.mark.parametrize(
    "damage,ordinary_exit,ordinary_error,binding_error",
    [
        ("manifest", 6, "manifest_invalid", "manifest_invalid"),
        ("row", 4, "invalid_bar", "file_integrity"),
    ],
)
def test_invalid_store_cli_exit_contract(
    tmp_path: Path, capsys, damage: str, ordinary_exit: int, ordinary_error: str,
    binding_error: str,
) -> None:
    root, rows = base_store(tmp_path, count=5)
    history = persist(root, None, rows)
    if damage == "manifest":
        paths(root).manifest_path.write_bytes(b"{")
    else:
        target = only_file(root)
        table = pq.read_table(target)
        index = table.schema.get_field_index("open")
        field = table.schema.field(index)
        invalid = pa.array([-1.0] * table.num_rows, type=field.type)
        pq.write_table(table.set_column(index, field, invalid), target)

    code, report = run(capsys, "quality", "report", *base_args(root))
    assert code == 0 and report["status"] == "INVALID"
    assert report["issues"][0]["details"]["code"] == ordinary_error
    code, ordinary = run(capsys, "verify", *base_args(root))
    assert code == ordinary_exit and ordinary["ok"] is False
    assert ordinary["error"]["code"] == ordinary_error
    code, bound = run(
        capsys, "verify", *base_args(root), "--quality", "--report-id", history["report_id"],
    )
    assert code == 6 and bound["ok"] is False
    assert bound["error"]["code"] == binding_error
    assert "quality_binding" not in bound


def test_history_verify_distinguishes_invalid_id_missing_and_corrupt_content(
    tmp_path: Path, capsys,
) -> None:
    root, rows = base_store(tmp_path, count=5)
    history = persist(root, None, rows)
    args = ["quality", "verify", *base_args(root), "--report-id"]
    code, payload = run(capsys, *args, "bad-id")
    assert code == 2 and payload["error"]["code"] == "invalid_argument"
    code, payload = run(capsys, *args, "0" * 64)
    assert code == 6 and payload["invalid"][0]["code"] == "quality_report_not_found"

    # Repair only the outer digest. The original content hash must still fail.
    record = history["record"]
    record["quality_report"]["reason"] = "changed"
    del record["report_hash"]
    record["report_hash"] = canonical_sha(record)
    Path(history["path"]).write_text(json.dumps(record), encoding="utf-8")
    code, payload = run(capsys, *args, history["report_id"])
    assert code == 6 and payload["invalid"][0]["code"] == "quality_report_invalid"
