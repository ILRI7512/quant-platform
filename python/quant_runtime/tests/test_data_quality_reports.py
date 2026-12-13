"""A2-3.2 quality-report persistence, history, verification and comparison."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

import pytest

import quant_runtime.data.quality_reports as reports_module
from quant_runtime.data.calendar import load_calendar, unavailable_calendar
from quant_runtime.data.contract import iso_utc
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality import STATUS_INCOMPLETE, STATUS_PASS, STATUS_UNKNOWN
from quant_runtime.data.quality_reports import (
    REPORT_FIELDS,
    REPORT_SCHEMA_VERSION,
    QualityReportPaths,
    compare_quality_reports,
    compute_report_input_fingerprint,
    generate_and_persist_quality_report,
    get_quality_report,
    list_quality_reports,
    load_quality_report,
    persist_quality_report,
    verify_quality_reports,
)
from quant_runtime.data.store import import_staging_file
from quant_runtime.data.timeframes import timeframe_ms

from calendar_helpers import write_calendar
from store_helpers import BASE, bars, paths, stage

SRC = Path(__file__).resolve().parents[1] / "src"


def import_bars(root: Path, items: Sequence[Any], timeframe: str = "M1") -> None:
    import_staging_file(stage(root, items, timeframe), root=root, timeframe=timeframe)


def verified_calendar(tmp_path: Path, *, name: str = "calendar.json", **overrides: Any):
    return load_calendar(write_calendar(tmp_path, name=name, **overrides))


def persist(
    root: Path,
    calendar: Any,
    items: Sequence[Any],
    *,
    requested_to: int | None = None,
    now_ms: int = BASE + 10**8,
    rule_version: str = "a2-3.1.0",
    timeframe: str = "M1",
):
    return generate_and_persist_quality_report(
        paths(root, timeframe),
        calendar,
        requested_from=items[0].timestamp,
        requested_to=(
            requested_to
            if requested_to is not None
            else items[-1].timestamp + timeframe_ms(timeframe)
        ),
        rule_version=rule_version,
        now_ms=now_ms,
    )


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_sha(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)).replace(os.sep, "/"): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def canonical_sha(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def base_store(tmp_path: Path, count: int = 120) -> tuple[Path, list[Any]]:
    root = tmp_path / "data"
    items = bars(count)
    import_bars(root, items)
    return root, items


def test_persist_and_read_round_trip(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    result = persist(root, calendar, items)

    record = result["record"]
    assert result["written"] is True
    assert result["idempotent"] is False
    assert record["report_schema_version"] == REPORT_SCHEMA_VERSION
    assert record["store"] == "quant-platform"
    assert set(REPORT_FIELDS) <= set(record)
    assert record["report_id"] == canonical_sha(record["fingerprint"])
    assert record["findings"] == record["quality_report"]["issues"]
    assert record["quality_status"] == STATUS_PASS
    assert record["generation"] == 1
    assert record["calendar_status"] == "VERIFIED"

    loaded = load_quality_report(Path(result["path"]))
    assert loaded == record
    assert get_quality_report(root, record["report_id"]) == record


def test_persist_rejects_identity_mismatch(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    result = persist(root, calendar, items)

    wrong = QualityReportPaths(root=root, timeframe="M5")
    with pytest.raises(DataError) as exc:
        persist_quality_report(wrong, result["quality_report"])

    assert exc.value.code is DataErrorCode.INVALID_ARGUMENT
    assert "identity does not match" in str(exc.value)
    assert list_quality_reports(root)["total"] == 1


def test_repeat_is_idempotent_and_does_not_overwrite(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    first = persist(root, calendar, items)
    path = Path(first["path"])
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    again = persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)
    assert again["written"] is False
    assert again["idempotent"] is True
    assert again["report_id"] == first["report_id"]
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert list_quality_reports(root)["total"] == 1


def test_generation_change_produces_a_new_report(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    first = persist(root, calendar, items)

    import_bars(root, bars(150))
    second = persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)

    assert second["report_id"] != first["report_id"]
    assert first["record"]["generation"] == 1
    assert second["record"]["generation"] == 2
    assert list_quality_reports(root)["total"] == 2


def test_manifest_and_store_hash_are_fingerprinted(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    record = persist(root, calendar, items)["record"]
    quality = copy.deepcopy(record["quality_report"])

    original = compute_report_input_fingerprint(quality)
    quality["dataset"]["generation"] = quality["dataset"]["generation"] + 1
    assert compute_report_input_fingerprint(quality) != original

    quality = copy.deepcopy(record["quality_report"])
    quality["inputs"]["manifest_sha256"] = "a" * 64
    assert compute_report_input_fingerprint(quality) != original

    quality = copy.deepcopy(record["quality_report"])
    quality["inputs"]["store_content_hash"] = "sha256:" + "b" * 64
    assert compute_report_input_fingerprint(quality) != original


def test_calendar_version_and_status_change_report_identity(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    v1 = verified_calendar(tmp_path, name="v1.json", calendar_version="2026.1")
    v2 = verified_calendar(tmp_path, name="v2.json", calendar_version="2026.2")
    provisional = verified_calendar(
        tmp_path,
        name="provisional.json",
        calendar_version="2026.1",
        verification_status="PROVISIONAL",
    )

    a = persist(root, v1, items)
    b = persist(root, v2, items, now_ms=BASE + 10**8 + 60_000)
    c = persist(root, provisional, items, now_ms=BASE + 10**8 + 120_000)

    assert a["report_id"] != b["report_id"]
    assert a["record"]["calendar_version"] != b["record"]["calendar_version"]
    assert c["report_id"] != a["report_id"]
    assert c["record"]["calendar_status"] == "PROVISIONAL"
    assert c["record"]["quality_status"] == STATUS_UNKNOWN


def test_engine_and_schema_versions_participate_in_fingerprint(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    a = persist(root, calendar, items, rule_version="engine-a")
    b = persist(root, calendar, items, rule_version="engine-b", now_ms=BASE + 10**8 + 60_000)
    assert a["report_id"] != b["report_id"]
    assert a["record"]["quality_engine_version"] == "engine-a"

    quality = copy.deepcopy(a["record"]["quality_report"])
    assert compute_report_input_fingerprint(
        quality, report_schema_version=REPORT_SCHEMA_VERSION
    ) != compute_report_input_fingerprint(
        quality, report_schema_version=REPORT_SCHEMA_VERSION + 1
    )


def test_persisted_report_hash_detects_tampering(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["quality_status"] = "INVALID"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DataError) as raised:
        load_quality_report(path)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


def test_corrupt_and_duplicate_reports_are_reported(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])

    bad = path.parent / (path.stem.replace(path.stem, "0" * 64) + ".json")
    bad.write_text("{not json", encoding="utf-8")
    listing = list_quality_reports(root)
    assert listing["ok"] is False
    assert any(item["code"] == "quality_report_invalid" for item in listing["invalid_reports"])

    bad.unlink()
    duplicate = root / "quality-reports" / "exness-mt5" / "XAUUSDm" / "M5" / path.name
    duplicate.parent.mkdir(parents=True)
    shutil.copyfile(path, duplicate)
    listing = list_quality_reports(root)
    assert listing["ok"] is False
    assert any(
        item["code"] == "duplicate_report_id" for item in listing["invalid_reports"]
    )
    with pytest.raises(DataError):
        get_quality_report(root, result["report_id"])


def test_missing_report_and_orphan_temp_files(tmp_path: Path) -> None:
    root, _items = base_store(tmp_path)
    with pytest.raises(DataError) as raised:
        get_quality_report(root, "f" * 64)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_NOT_FOUND

    orphan_dir = root / "quality-reports" / "exness-mt5" / "XAUUSDm" / "M1"
    orphan_dir.mkdir(parents=True)
    orphan = orphan_dir / ".deadbeef.tmp"
    orphan.write_text("partial", encoding="utf-8")
    listing = list_quality_reports(root)
    assert listing["orphaned_temp_files"] == ["exness-mt5/XAUUSDm/M1/.deadbeef.tmp"]
    assert listing["total"] == 0


def test_publish_failure_leaves_no_target_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)

    def fail_link(src: object, dst: object) -> None:
        raise OSError("link refused")

    monkeypatch.setattr(reports_module.os, "link", fail_link)
    with pytest.raises(DataError) as raised:
        persist(root, calendar, items)
    assert raised.value.code is DataErrorCode.STORE_IO
    dataset_dir = root / "quality-reports" / "exness-mt5" / "XAUUSDm" / "M1"
    assert not list(dataset_dir.glob("*.json"))
    assert not list(dataset_dir.glob("*.tmp"))


def test_fsync_failure_does_not_publish_and_keeps_old_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    first = persist(root, calendar, items)
    old_sha = sha256_file(Path(first["path"]))

    original_fsync = os.fsync

    def fail_fsync(descriptor: int) -> None:
        raise OSError("disk full")

    import_bars(root, bars(150))
    monkeypatch.setattr(reports_module.os, "fsync", fail_fsync)
    with pytest.raises(DataError) as raised:
        persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)
    assert raised.value.code is DataErrorCode.STORE_IO
    assert sha256_file(Path(first["path"])) == old_sha
    monkeypatch.setattr(reports_module.os, "fsync", original_fsync)
    assert load_quality_report(Path(first["path"]))["report_id"] == first["report_id"]


def test_list_filters_sorting_and_pagination(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    mid = items[60].timestamp
    older = persist(
        root,
        calendar,
        items,
        requested_to=mid,
        now_ms=BASE + 10**8,
    )
    newer = persist(
        root,
        calendar,
        items,
        now_ms=BASE + 10**8 + 60_000,
    )
    unknown = persist(
        root,
        unavailable_calendar(),
        items,
        now_ms=BASE + 10**8 + 120_000,
    )

    listing = list_quality_reports(root)
    assert listing["total"] == 3
    assert [item["report_id"] for item in listing["reports"]] == [
        unknown["report_id"],
        newer["report_id"],
        older["report_id"],
    ]

    assert list_quality_reports(root, quality_status=STATUS_PASS)["total"] == 2
    assert list_quality_reports(root, quality_status=STATUS_UNKNOWN)["total"] == 1
    assert list_quality_reports(root, timeframe="M1")["total"] == 3
    assert list_quality_reports(root, timeframe="M5")["total"] == 0
    assert list_quality_reports(root, source="exness-mt5")["total"] == 3
    assert list_quality_reports(root, source="other")["total"] == 0
    assert list_quality_reports(root, symbol="XAUUSDm")["total"] == 3
    assert list_quality_reports(root, symbol="OTHER")["total"] == 0
    assert list_quality_reports(root, requested_from=mid)["total"] == 2
    assert list_quality_reports(root, requested_to=items[0].timestamp)["total"] == 0
    assert list_quality_reports(root, created_from=BASE + 10**8 + 60_000)["total"] == 2
    page = list_quality_reports(root, limit=1, offset=1)
    assert page["total"] == 3
    assert page["reports"][0]["report_id"] == newer["report_id"]


def test_timeframe_filter_and_cli_history(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    persist(root, calendar, items)
    m5_items = bars(60, timeframe="M5")
    import_bars(root, m5_items, timeframe="M5")
    m5 = persist(root, calendar, m5_items, timeframe="M5")
    assert list_quality_reports(root, timeframe="M5")["total"] == 1

    env = {**os.environ, "PYTHONPATH": str(SRC)}
    common = [sys.executable, "-m", "quant_runtime.data.cli"]
    get = subprocess.run(
        common + ["quality", "show", "--root", str(root), "--report-id", m5["report_id"], "--json"],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert get.returncode == 0, get.stderr
    assert json.loads(get.stdout)["report"]["report_id"] == m5["report_id"]

    listed = subprocess.run(
        common + ["quality", "list", "--root", str(root), "--timeframe", "M5", "--json"],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert listed.returncode == 0, listed.stderr
    assert json.loads(listed.stdout)["total"] == 1


def test_compare_same_report_and_data_change(tmp_path: Path) -> None:
    root = tmp_path / "data"
    calendar = verified_calendar(tmp_path)
    items = bars(120)
    missing = list(items)
    del missing[50]
    import_bars(root, missing)
    base = persist(root, calendar, items)

    same = compare_quality_reports(root, base["report_id"], base["report_id"])
    assert same["status"] == "COMPARABLE"
    assert same["quality_status_change"]["changed"] is False
    assert same["findings"]["counts"]["added"] == 0
    assert same["findings"]["counts"]["resolved"] == 0

    import_bars(root, items)
    target = persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)
    changed = compare_quality_reports(root, base["report_id"], target["report_id"])
    assert changed["status"] == "COMPARABLE"
    assert changed["change_summary"]["data_changed"] is True
    assert changed["change_summary"]["quality_result_changed"] is True
    assert changed["quality_status_change"]["from"] == STATUS_INCOMPLETE
    assert changed["quality_status_change"]["to"] == STATUS_PASS
    assert changed["findings"]["counts"]["resolved"] > 0


def test_compare_calendar_and_engine_changes(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    v1 = verified_calendar(tmp_path, name="v1.json", calendar_version="2026.1")
    v2 = verified_calendar(tmp_path, name="v2.json", calendar_version="2026.2")
    a = persist(root, v1, items)
    b = persist(root, v2, items, now_ms=BASE + 10**8 + 60_000)
    calendar_diff = compare_quality_reports(root, a["report_id"], b["report_id"])
    assert calendar_diff["status"] == "COMPARABLE"
    assert calendar_diff["change_summary"]["calendar_changed"] is True
    assert calendar_diff["change_summary"]["quality_result_changed"] is False

    engine = persist(
        root, v1, items, rule_version="other-engine", now_ms=BASE + 10**8 + 120_000
    )
    engine_diff = compare_quality_reports(root, a["report_id"], engine["report_id"])
    assert engine_diff["status"] == "NOT_COMPARABLE"
    assert engine_diff["comparable"] is False
    assert "quality_engine_version_changed" in engine_diff["reasons"]
    assert engine_diff["findings"] is None


def test_compare_added_findings_across_stores(tmp_path: Path) -> None:
    calendar = verified_calendar(tmp_path)
    items = bars(120)
    full_root = tmp_path / "full"
    missing_root = tmp_path / "missing"
    import_bars(full_root, items)
    missing = list(items)
    del missing[50]
    import_bars(missing_root, missing)
    clean = persist(full_root, calendar, items)
    degraded = persist(missing_root, calendar, items)

    copied = (
        full_root
        / "quality-reports"
        / "exness-mt5"
        / "XAUUSDm"
        / "M1"
        / f"{degraded['report_id']}.json"
    )
    shutil.copyfile(degraded["path"], copied)

    result = compare_quality_reports(full_root, clean["report_id"], degraded["report_id"])
    assert result["status"] == "COMPARABLE"
    assert result["quality_status_change"]["from"] == STATUS_PASS
    assert result["quality_status_change"]["to"] == STATUS_INCOMPLETE
    assert result["findings"]["counts"]["added"] > 0


def test_compare_persistent_findings(tmp_path: Path) -> None:
    root = tmp_path / "data"
    calendar = verified_calendar(tmp_path)
    items = bars(120)
    missing = list(items)
    del missing[50]
    import_bars(root, missing)
    first = persist(root, calendar, items)

    extra = bars(121)[-1]
    import_bars(root, list(missing) + [extra])
    second = persist(
        root,
        calendar,
        items,
        now_ms=BASE + 10**8 + 60_000,
    )
    result = compare_quality_reports(root, first["report_id"], second["report_id"])
    assert result["status"] == "COMPARABLE"
    assert result["quality_status_change"]["changed"] is False
    assert result["findings"]["counts"]["persistent"] > 0
    assert result["findings"]["counts"]["added"] == 0
    assert result["findings"]["counts"]["resolved"] == 0


def test_compare_different_requested_range_is_not_comparable(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    full = persist(root, calendar, items)
    partial = persist(
        root,
        calendar,
        items,
        requested_to=items[60].timestamp,
        now_ms=BASE + 10**8 + 60_000,
    )
    result = compare_quality_reports(root, full["report_id"], partial["report_id"])
    assert result["status"] == "NOT_COMPARABLE"
    assert "requested_range_changed" in result["reasons"]
    assert result["change_summary"]["quality_result_changed"] is None


def test_concurrent_publish_race_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)

    def racing_link(source: object, target: object) -> None:
        shutil.copyfile(str(source), str(target))
        raise FileExistsError

    monkeypatch.setattr(reports_module.os, "link", racing_link)
    first = persist(root, calendar, items)
    assert first["written"] is False
    assert first["idempotent"] is True
    assert len(list((root / "quality-reports").rglob("*.json"))) == 1


def test_temp_creation_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)

    def fail_mkstemp(*args: object, **kwargs: object):
        raise OSError("no space")

    monkeypatch.setattr(reports_module.tempfile, "mkstemp", fail_mkstemp)
    with pytest.raises(DataError) as raised:
        persist(root, calendar, items)
    assert raised.value.code is DataErrorCode.STORE_IO
    assert not list((root / "quality-reports").rglob("*.json"))


def test_verify_all_marks_invalid_reports(
    tmp_path: Path,
) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])
    path.write_text("{broken", encoding="utf-8")
    verification = verify_quality_reports(root)
    assert verification["ok"] is False
    assert verification["checked"] == 1
    assert verification["valid"] == []
    assert verification["invalid"][0]["code"] == "quality_report_invalid"

    missing = verify_quality_reports(root, report_id="0" * 64)
    assert missing["ok"] is False
    assert missing["invalid"][0]["code"] == "quality_report_not_found"


def test_persistence_is_read_only_for_store_and_calendar(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar_path = write_calendar(tmp_path)
    calendar = load_calendar(calendar_path)
    before_root = tree_sha(root / "market")
    before_calendar = sha256_file(calendar_path)
    before_dirs = {
        str(path.relative_to(root)).replace(os.sep, "/")
        for path in (root / "market").rglob("*")
        if path.is_dir()
    }

    persist(root, calendar, items)

    assert tree_sha(root / "market") == before_root
    assert sha256_file(calendar_path) == before_calendar
    assert {
        str(path.relative_to(root)).replace(os.sep, "/")
        for path in (root / "market").rglob("*")
        if path.is_dir()
    } == before_dirs
    assert not list((root / "data").rglob("lock*")) if (root / "data").exists() else True


def test_cli_persist_and_verify(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar_path = write_calendar(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    common = [sys.executable, "-m", "quant_runtime.data.cli"]

    created = subprocess.run(
        common
        + [
            "quality",
            "report",
            "--root",
            str(root),
            "--timeframe",
            "M1",
            "--calendar",
            str(calendar_path),
            "--from",
            iso_utc(items[0].timestamp),
            "--to",
            iso_utc(items[-1].timestamp + 60_000),
            "--persist",
            "--json",
        ],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert created.returncode == 0, created.stderr
    payload = json.loads(created.stdout)
    assert payload["written"] is True
    report_id = payload["report_id"]

    verified = subprocess.run(
        common + ["quality", "verify", "--root", str(root), "--json"],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["ok"] is True
    assert json.loads(verified.stdout)["checked"] == 1

    compared = subprocess.run(
        common
        + [
            "quality",
            "compare",
            "--root",
            str(root),
            "--base",
            report_id,
            "--target",
            report_id,
            "--json",
        ],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert compared.returncode == 0, compared.stderr
    assert json.loads(compared.stdout)["status"] == "COMPARABLE"
