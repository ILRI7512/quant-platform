"""Committed manifest errors must agree across Store and quality readers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from quant_runtime.data.contract import iso_utc
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality import build_quality_report
from quant_runtime.data.quality_binding import check_quality_binding
from quant_runtime.data.store import (
    StorePaths, import_staging_file, load_validated_store, scan_orphans, verify_dataset,
)
from quant_runtime.data.store_maintenance import inspect_recovery
from quant_runtime.data.store_manifest import build_manifest, parse_manifest_bytes

from store_helpers import BASE, bar, bars, paths, stage
from test_data_quality import m1_to_m5
from test_data_quality_binding_readonly import _snapshot
from test_data_quality_reports import base_store, import_bars, persist, verified_calendar
from test_data_store_cli import base_args, run


def _empty(store: StorePaths) -> dict:
    return build_manifest(
        source=store.source, symbol=store.symbol, timeframe=store.timeframe,
        months=(), revision_files=(), manifest_revision=1, created_at=iso_utc(BASE),
        last_command="test", writer={},
    ).to_dict()


def _damage(store: StorePaths, case: str) -> None:
    if case.startswith("empty-"):
        payload = _empty(store)
        if case in {"empty-present", "empty-absent"}:
            # Generate a genuine reference elsewhere. Only one variant has
            # the matching revision bytes under the manifest being tested.
            donor = paths(store.root.parent / "donor", store.timeframe)
            import_bars(donor.root, bars(5, timeframe=store.timeframe), store.timeframe)
            changed = bar(BASE, close=2010, timeframe=store.timeframe)
            import_bars(donor.root, [changed], store.timeframe)
            revised = json.loads(donor.manifest_path.read_bytes())
            payload["revision_files"] = revised["revision_files"]
            payload["revision_refs"] = revised["revision_refs"]
            relative = payload["revision_files"][0]["path"]
            target = store.file_path(relative)
            if case == "empty-present":
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(donor.file_path(relative).read_bytes())
            assert target.is_file() == (case == "empty-present")
        else:
            field = case.removeprefix("empty-")
            payload[field] = "M5" if field == "timeframe" else "other"
        raw = json.dumps(payload)
    else:
        payload = json.loads(store.manifest_path.read_bytes())
        raw = json.dumps(payload, separators=(",", ":"))
        if case.startswith("top-"):
            valid = f'"timeframe":"{store.timeframe}"'
            other = '"timeframe":"H1"'
        else:
            # An array element inside months, not another root key.
            valid = f'"rows":{payload["months"][0]["rows"]}'
            other = '"rows":999'
        pair = (valid, other) if case.endswith("-last") else (other, valid)
        assert valid in raw
        raw = raw.replace(valid, ",".join(pair), 1)
    store.manifest_path.write_bytes(raw.encode("utf-8"))


@pytest.mark.parametrize("case", [
    "top-first", "top-last", "nested-first", "nested-last",
    "empty-present", "empty-absent", "empty-source", "empty-symbol", "empty-timeframe",
])
def test_invalid_primary_manifest(tmp_path: Path, capsys, case: str) -> None:
    root, rows = base_store(tmp_path, count=10)
    store = paths(root)
    calendar = verified_calendar(tmp_path)
    initial = persist(root, calendar, rows)
    assert initial["quality_report"]["status"] == "PASS"
    _damage(store, case)
    digest = hashlib.sha256(store.manifest_path.read_bytes()).hexdigest()
    args = base_args(root)
    before = _snapshot(tmp_path)
    report = build_quality_report(store, calendar)
    code, cli = run(
        capsys, "quality", "report", *args, "--calendar", str(tmp_path / "calendar.json"),
    )
    assert code == 0
    for result in (report, cli):
        assert result["status"] == "INVALID"
        assert result["checks"]["store_integrity"] == "failed"
        assert result["issues"][0]["details"]["code"] == "manifest_invalid"
        assert result["inputs"]["manifest_sha256"] == digest
    with pytest.raises(DataError) as caught:
        verify_dataset(store)
    assert caught.value.code is DataErrorCode.MANIFEST_INVALID
    for command in (
        ["verify", *args], ["status", *args],
        ["quality", "early-history", "--root", str(root), "--all-timeframes", "--json"],
    ):
        code, error = run(capsys, *command)
        assert code == 6 and error["error"]["code"] == "manifest_invalid"
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("case", ["top-first", "nested-first", "empty-present", "empty-absent"])
def test_bad_manifest_never_binds_old_or_new_record(tmp_path: Path, capsys, case: str) -> None:
    root, rows = base_store(tmp_path, count=10)
    calendar = verified_calendar(tmp_path)
    original = persist(root, calendar, rows)
    store = paths(root)
    _damage(store, case)
    current = persist(root, calendar, rows)
    assert original["report_id"] != current["report_id"]
    before = _snapshot(tmp_path)
    for publication in (current, original):
        report_id = publication["report_id"]
        args = [*base_args(root), "--report-id", report_id]
        code, history = run(capsys, "quality", "verify", *args)
        assert code == 0
        assert history["valid"][0]["quality_status"] == publication["quality_report"]["status"]
        for command in ("verify", "status"):
            code, error = run(
                capsys, command, *args, "--quality", "--calendar", str(tmp_path / "calendar.json"),
            )
            assert "quality_binding" not in error
            assert code == 6 and error["error"]["code"] == "manifest_invalid"
        with pytest.raises(DataError) as caught:
            check_quality_binding(store, report_id, calendar=calendar)
        assert caught.value.code is DataErrorCode.MANIFEST_INVALID
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("state", ["empty", "missing"])
def test_no_data_is_distinct_from_corruption(tmp_path: Path, capsys, state: str) -> None:
    store = paths(tmp_path / "data")
    if state == "empty":
        store.dataset_dir.mkdir(parents=True)
        store.manifest_path.write_bytes(json.dumps(_empty(store)).encode("utf-8"))
    published = persist(store.root, None, bars(5))
    args = base_args(store.root)
    before = _snapshot(tmp_path)
    code, report = run(capsys, "quality", "report", *args)
    assert code == 0 and report["status"] == "INCOMPLETE"
    assert report["checks"]["store_integrity"] == state
    assert report["coverage"]["reason"] == f"dataset_{state}"
    code, error = run(capsys, "verify", *args)
    assert code == 6 and error["error"]["code"] == "manifest_invalid"
    code, bound = run(capsys, "verify", *args, "--quality", "--report-id", published["report_id"])
    assert code == 6 and bound["quality_binding"]["state"] == "UNVERIFIABLE"
    assert f"primary_{state}" in bound["quality_binding"]["reasons"]
    code, joint = run(
        capsys, "quality", "early-history", "--root", str(store.root),
        "--all-timeframes", "--json",
    )
    assert code == 0 and joint["joint_result"] == "UNKNOWN"
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("primary,auxiliary,explicit", [
    ("M5", "M1", False), ("M5", "M1", True), ("M1", "M5", True),
])
@pytest.mark.parametrize("case", ["nested-first", "empty-symbol", "empty-present"])
def test_auxiliary_manifest_failure_is_a_separate_finding(
    tmp_path: Path, capsys, primary: str, auxiliary: str, explicit: bool, case: str,
) -> None:
    root, rows = base_store(tmp_path, count=10)
    import_bars(root, m1_to_m5(rows), "M5")
    store = paths(root, primary)
    aux = paths(root, auxiliary)
    calendar = verified_calendar(tmp_path)
    _damage(aux, case)
    before = _snapshot(tmp_path)
    report = build_quality_report(
        store, calendar, cross_timeframes=[auxiliary] if explicit else [],
    )
    args = [*base_args(root, primary), "--calendar", str(tmp_path / "calendar.json")]
    if explicit:
        args.extend(["--cross-timeframe", auxiliary])
    code, cli = run(capsys, "quality", "report", *args)
    assert code == 0
    role = "reference" if auxiliary == "M1" else "target"
    for result in (report, cli):
        assert result["checks"]["store_integrity"] == "passed"
        assert result["status"] == "UNKNOWN"
        (pair,) = result["cross_timeframe"]["reports"]
        assert pair["status"] == "UNKNOWN" and pair["compared"] == 0
        assert pair["auxiliary_input"] == {
            "timeframe": auxiliary,
            "manifest_hash": hashlib.sha256(aux.manifest_path.read_bytes()).hexdigest(),
            "generation": None, "store_content_hash": None,
        }
        assert any(
            item["code"] == f"cross_timeframe_{role}_unreadable"
            and item["details"]["code"] == "manifest_invalid"
            for item in result["issues"]
        )
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("reader", [verify_dataset, load_validated_store, scan_orphans])
def test_duplicate_in_opaque_metadata_is_invalid_even_with_equal_values(
    tmp_path: Path, reader,
) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    manifest = json.loads(store.manifest_path.read_bytes())
    manifest["writer"] = {"extras": [{"note": "test"}]}
    raw = json.dumps(manifest).replace('"note": "test"', r'"note":"test","\u006eote":"test"')
    store.manifest_path.write_bytes(raw.encode("utf-8"))
    before = _snapshot(tmp_path)
    with pytest.raises(DataError) as caught:
        reader(store)
    assert caught.value.code is DataErrorCode.MANIFEST_INVALID
    assert _snapshot(tmp_path) == before


def test_strict_reader_accepts_v1_without_optional_aliases(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    manifest = json.loads(store.manifest_path.read_bytes())
    for alias in (
        "bar_schema_version", "generation", "files", "rows_total", "first_timestamp",
        "last_timestamp", "content_hash", "file_sha256", "file_bytes", "revision_refs",
        "quality_status", "updated_at",
    ):
        del manifest[alias]
    raw = json.dumps(manifest).encode("utf-8")
    store.manifest_path.write_bytes(raw)
    before = _snapshot(tmp_path)
    assert parse_manifest_bytes(raw).rows_total == 5
    assert verify_dataset(store)["status"] == "verified"
    assert build_quality_report(store)["checks"]["store_integrity"] == "passed"
    assert _snapshot(tmp_path) == before


def test_read_only_rejection_does_not_select_a_replacement_manifest(tmp_path: Path) -> None:
    root, rows = base_store(tmp_path, count=5)
    store = paths(root)
    staging = stage(root, rows)
    candidate = store.dataset_dir / "manifest.json.tmp.123"
    candidate.write_bytes(store.manifest_path.read_bytes())
    _damage(store, "top-first")
    before = _snapshot(tmp_path)
    # Preserve pre-existing transaction and maintenance behavior. In particular
    # a stricter quality read must not make this temp eligible for promotion.
    assert import_staging_file(staging, root=root, timeframe="M1", dry_run=True).status == "unchanged"
    assert inspect_recovery(store)["action"] == "quarantine_unreferenced"
    with pytest.raises(DataError) as caught:
        parse_manifest_bytes(store.manifest_path.read_bytes())
    assert caught.value.code is DataErrorCode.MANIFEST_INVALID
    assert _snapshot(tmp_path) == before
