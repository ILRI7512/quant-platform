"""A2-1 idempotency, revision and manifest tests."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from quant_runtime.data.contract import bar_content_hex
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import (
    dataset_status,
    import_staging_file,
    read_parquet_file,
    verify_dataset,
)
from quant_runtime.data.store_manifest import read_manifest, write_revision_atomic

from store_helpers import BASE, MONTH_MS, bar, bars, paths, raw_staging, stage

FEB = BASE + MONTH_MS


def do_import(root: Path, items: list, timeframe: str = "M1"):
    return import_staging_file(stage(root, items, timeframe), root=root, timeframe=timeframe)


def parquet_files(root: Path, timeframe: str = "M1") -> list[Path]:
    return sorted(paths(root, timeframe).dataset_dir.rglob("*.parquet"))


def test_first_import_creates_generation_and_manifest(tmp_path: Path) -> None:
    result = do_import(tmp_path, bars(3))
    assert result.status == "ok"
    assert result.inserted == 3
    assert result.unchanged == 0
    assert result.revisions == 0
    assert result.manifest_revision_before == 0
    assert result.manifest_revision_after == 1
    assert len(result.plans) == 1
    plan = result.plans[0]
    assert plan.month == "2026-01"
    assert plan.generation == 1
    assert plan.path == "v1/2026/2026-01.g0001.parquet"
    manifest = read_manifest(paths(tmp_path).dataset_dir)
    assert manifest is not None
    assert manifest.manifest_revision == 1
    assert len(manifest.months) == 1
    assert manifest.months[0].generation == 1
    assert manifest.months[0].rows == 3
    assert len(parquet_files(tmp_path)) == 1


def test_repeat_import_is_a_noop(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    manifest_before = paths(tmp_path).manifest_path.read_bytes()
    files_before = parquet_files(tmp_path)
    result = do_import(tmp_path, bars(3))
    assert result.status == "unchanged"
    assert result.inserted == 0
    assert result.unchanged == 3
    assert result.revisions == 0
    assert result.transaction_id is None
    assert result.plans == ()
    assert result.manifest_revision_before == result.manifest_revision_after == 1
    assert paths(tmp_path).manifest_path.read_bytes() == manifest_before
    assert parquet_files(tmp_path) == files_before


def test_ingest_time_change_does_not_revision(tmp_path: Path) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    changed = [
        dataclasses.replace(item, ingest_time=item.ingest_time + 10_000) for item in original
    ]
    result = do_import(tmp_path, changed)
    assert result.status == "unchanged"
    assert result.revisions == 0
    assert result.unchanged == 3
    assert len(parquet_files(tmp_path)) == 1
    manifest = read_manifest(paths(tmp_path).dataset_dir)
    assert manifest is not None
    assert manifest.revision_files == ()


def test_business_change_creates_revision_and_keeps_old_generation(tmp_path: Path) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    changed = list(original)
    changed[1] = dataclasses.replace(changed[1], close=2010.0, high=2012.0)
    result = do_import(tmp_path, changed)
    assert result.status == "ok"
    assert result.inserted == 0
    assert result.revisions == 1
    assert result.manifest_revision_after == 2
    assert len(result.plans) == 1
    assert result.plans[0].generation == 2
    assert result.transaction_id

    files = parquet_files(tmp_path)
    assert [item.name for item in files] == [
        "2026-01.g0001.parquet",
        "2026-01.g0002.parquet",
    ]
    manifest = read_manifest(paths(tmp_path).dataset_dir)
    assert manifest is not None
    assert manifest.months[0].generation == 2
    assert manifest.months[0].rows == 3
    assert len(manifest.revision_files) == 1
    revision_ref = manifest.revision_files[0]
    assert revision_ref.entries == 1
    revision_path = paths(tmp_path).dataset_dir / revision_ref.path
    payload = json.loads(revision_path.read_text(encoding="utf-8"))
    entry = payload["entries"][0]
    assert entry["timestamp"] == original[1].timestamp
    assert "close" in entry["changed_fields"]
    assert entry["old_bar"]["close"] == 2001.0
    assert entry["new_bar"]["close"] == 2010.0
    assert entry["old_logical_hash"] == bar_content_hex(original[1])
    assert entry["new_logical_hash"] == bar_content_hex(changed[1])
    assert entry["old_logical_hash"] != entry["new_logical_hash"]

    historic = read_parquet_file(files[0])
    assert historic.bars[1].close == 2001.0
    latest = read_parquet_file(files[1])
    assert latest.bars[1].close == 2010.0


def test_same_key_conflict_in_one_batch_is_rejected(tmp_path: Path) -> None:
    first = bar(BASE)
    second = dataclasses.replace(first, close=2005.0, high=2007.0)
    staging = raw_staging(tmp_path, [first, second])
    with pytest.raises(DataError) as excinfo:
        import_staging_file(staging, root=tmp_path, timeframe="M1")
    assert excinfo.value.code is DataErrorCode.REVISION_CONFLICT_IN_BATCH
    assert not paths(tmp_path).dataset_dir.exists()


def test_multiple_months_are_partitioned(tmp_path: Path) -> None:
    items = [bar(BASE), bar(BASE + 60_000), bar(FEB), bar(FEB + 60_000)]
    result = do_import(tmp_path, items)
    assert result.inserted == 4
    assert [plan.month for plan in result.plans] == ["2026-01", "2026-02"]
    assert [plan.path for plan in result.plans] == [
        "v1/2026/2026-01.g0001.parquet",
        "v1/2026/2026-02.g0001.parquet",
    ]
    manifest = read_manifest(paths(tmp_path).dataset_dir)
    assert manifest is not None
    assert [entry.month for entry in manifest.months] == ["2026-01", "2026-02"]
    assert manifest.totals["rows"] == 4
    assert manifest.totals["first_open_time_ms"] == BASE
    assert manifest.totals["last_open_time_ms"] == FEB + 60_000
    assert len(parquet_files(tmp_path)) == 2
    verified = verify_dataset(paths(tmp_path))
    assert verified["rows"] == 4
    assert verified["months"] == 2


def test_timeframes_are_isolated(tmp_path: Path) -> None:
    do_import(tmp_path, bars(2, timeframe="M1"), "M1")
    m1_manifest = paths(tmp_path, "M1").manifest_path.read_bytes()
    do_import(tmp_path, bars(2, timeframe="M5"), "M5")
    assert paths(tmp_path, "M5").manifest_path.exists()
    assert paths(tmp_path, "M1").manifest_path.read_bytes() == m1_manifest
    assert len(parquet_files(tmp_path, "M1")) == 1
    assert len(parquet_files(tmp_path, "M5")) == 1
    assert dataset_status(paths(tmp_path, "M1"))["totals"]["rows"] == 2


def test_dry_run_does_not_create_anything(tmp_path: Path) -> None:
    staging = stage(tmp_path, bars(3))
    result = import_staging_file(staging, root=tmp_path, timeframe="M1", dry_run=True)
    assert result.status == "dry_run"
    assert result.dry_run
    assert result.inserted == 3
    assert result.manifest_revision_after == 1
    assert not paths(tmp_path).dataset_dir.exists()
    assert not paths(tmp_path).manifest_path.exists()
    assert not paths(tmp_path).lock_path.exists()


def test_dry_run_against_existing_store_is_read_only(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    before = paths(tmp_path).manifest_path.read_bytes()
    files = parquet_files(tmp_path)
    result = import_staging_file(
        stage(tmp_path, bars(4)), root=tmp_path, timeframe="M1", dry_run=True
    )
    assert result.status == "dry_run"
    assert result.inserted == 1
    assert result.plans[0].generation == 2
    assert paths(tmp_path).manifest_path.read_bytes() == before
    assert parquet_files(tmp_path) == files


def test_missing_tail_bar_is_inserted_without_revision(tmp_path: Path) -> None:
    do_import(tmp_path, bars(2))
    result = do_import(tmp_path, bars(4))
    assert result.inserted == 2
    assert result.revisions == 0
    assert result.unchanged == 2
    assert result.plans[0].generation == 2
    assert result.plans[0].rows == 4


def test_wrong_staging_header_is_rejected(tmp_path: Path) -> None:
    staging = raw_staging(tmp_path, bars(2), header_timeframe="M5")
    with pytest.raises(DataError) as excinfo:
        import_staging_file(staging, root=tmp_path, timeframe="M1")
    assert excinfo.value.code is DataErrorCode.INVALID_ARGUMENT
    assert not paths(tmp_path).dataset_dir.exists()


def test_revision_files_are_immutable(tmp_path: Path) -> None:
    do_import(tmp_path, bars(2))
    revision_dir = paths(tmp_path).revisions_dir
    write_revision_atomic(revision_dir, "fixed-id", {"revision_schema_version": 1})
    with pytest.raises(DataError) as excinfo:
        write_revision_atomic(revision_dir, "fixed-id", {"revision_schema_version": 1})
    assert excinfo.value.code is DataErrorCode.STORE_IO


def test_corrupt_manifest_fails_safely(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    manifest_path = paths(tmp_path).manifest_path
    manifest_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(DataError) as excinfo:
        dataset_status(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.MANIFEST_INVALID
    with pytest.raises(DataError):
        do_import(tmp_path, bars(4))
    assert len(parquet_files(tmp_path)) == 1


def test_manifest_points_only_at_complete_files(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    verified = verify_dataset(paths(tmp_path))
    assert verified["status"] == "verified"
    assert verified["orphans"] == []
    manifest = read_manifest(paths(tmp_path).dataset_dir)
    assert manifest is not None
    for entry in manifest.months:
        assert (paths(tmp_path).dataset_dir / entry.path).exists()
