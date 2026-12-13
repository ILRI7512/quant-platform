"""A2-1 verify command semantics and integrity failures."""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import (
    dataset_status,
    import_staging_file,
    verify_dataset,
    verify_parquet_file,
    write_lock,
)

from store_helpers import BASE, bar, bars, paths, stage


def do_import(root: Path, items):
    return import_staging_file(stage(root, items), root=root, timeframe="M1")


def only_file(root: Path) -> Path:
    return next(paths(root).dataset_dir.rglob("*.parquet"))


def test_verify_requires_a_manifest(tmp_path: Path) -> None:
    with pytest.raises(DataError) as excinfo:
        verify_dataset(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.MANIFEST_INVALID


def test_verify_accepts_a_complete_store(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    result = verify_dataset(paths(tmp_path))
    assert result["status"] == "verified"
    assert result["rows"] == 3
    assert result["months"] == 1
    assert result["first_open_time_ms"] == BASE
    assert result["last_open_time_ms"] == BASE + 120_000
    assert len(result["files"]) == 1
    assert result["orphans"] == []
    assert result["files"][0]["path"] == "v1/2026/2026-01.g0001.parquet"


def test_status_reports_the_latest_committed_file(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    result = dataset_status(paths(tmp_path))
    assert result["status"] == "ok"
    assert result["latest_month"] == "2026-01"
    assert result["latest_file"] == {
        "month": "2026-01",
        "generation": 1,
        "path": "v1/2026/2026-01.g0001.parquet",
        "rows": 3,
        "last_open_time_ms": BASE + 120_000,
    }


def test_status_absent_has_no_latest_file(tmp_path: Path) -> None:
    result = dataset_status(paths(tmp_path))
    assert result["status"] == "absent"
    assert result["latest_month"] is None
    assert result["latest_file"] is None


def test_verify_rejects_a_manifest_path_outside_the_month_rule(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    from quant_runtime.data.store_manifest import read_manifest, write_manifest_atomic

    manifest = read_manifest(paths(tmp_path).dataset_dir)
    assert manifest is not None
    broken = dataclasses.replace(
        manifest,
        months=(
            dataclasses.replace(
                manifest.months[0], path="v1/2026/2026-01.g0002.parquet"
            ),
        ),
    )
    write_manifest_atomic(paths(tmp_path).dataset_dir, broken)
    with pytest.raises(DataError) as excinfo:
        verify_dataset(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.MANIFEST_INVALID


def test_verify_rejects_a_manifest_with_no_months(tmp_path: Path) -> None:
    from quant_runtime.data.store_manifest import build_manifest, write_manifest_atomic

    dataset = paths(tmp_path).dataset_dir
    dataset.mkdir(parents=True)
    empty = build_manifest(
        source="exness-mt5",
        symbol="XAUUSDm",
        timeframe="M1",
        months=(),
        revision_files=(),
        manifest_revision=1,
        created_at="2026-01-01T00:00:00.000Z",
        last_command="test",
        writer={"quant_runtime_version": "0.1.0"},
    )
    write_manifest_atomic(dataset, empty)
    with pytest.raises(DataError) as excinfo:
        verify_dataset(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.MANIFEST_INVALID


def test_verify_detects_manifest_sha_mismatch(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    target = only_file(tmp_path)
    table = pq.read_table(target)
    pq.write_table(table, target, compression="snappy")
    with pytest.raises(DataError) as excinfo:
        verify_dataset(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.FILE_INTEGRITY


def test_verify_detects_file_content_hash_mismatch(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    target = only_file(tmp_path)
    table = pq.read_table(target)
    metadata = dict(table.schema.metadata)
    metadata[b"quant.content_hash"] = b"sha256:" + b"0" * 64
    pq.write_table(table.replace_schema_metadata(metadata), target)
    with pytest.raises(DataError) as excinfo:
        verify_dataset(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.FILE_INTEGRITY


def test_verify_detects_manifest_row_count_mismatch(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    target = only_file(tmp_path)
    table = pq.read_table(target)
    metadata = dict(table.schema.metadata)
    metadata[b"quant.rows"] = b"2"
    pq.write_table(table.replace_schema_metadata(metadata), target)
    with pytest.raises(DataError) as excinfo:
        verify_dataset(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.FILE_INTEGRITY


def test_verify_detects_revision_file_tampering(tmp_path: Path) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    changed = list(original)
    changed[1] = dataclasses.replace(changed[1], close=2010.0, high=2012.0)
    do_import(tmp_path, changed)
    manifest = json.loads(paths(tmp_path).manifest_path.read_text(encoding="utf-8"))
    revision_path = paths(tmp_path).dataset_dir / manifest["revision_files"][0]["path"]
    with revision_path.open("a", encoding="utf-8") as handle:
        handle.write("\n")
    with pytest.raises(DataError) as excinfo:
        verify_dataset(paths(tmp_path))
    assert excinfo.value.code is DataErrorCode.FILE_INTEGRITY


def test_orphan_generation_is_reported_not_adopted(tmp_path: Path) -> None:
    do_import(tmp_path, bars(3))
    target = only_file(tmp_path)
    orphan = target.with_name("2026-01.g0002.parquet")
    shutil.copyfile(target, orphan)
    status = dataset_status(paths(tmp_path))
    assert status["status"] == "ok"
    assert status["generation"] == 1
    assert [item["kind"] for item in status["orphans"]] == ["generation"]
    verified = verify_dataset(paths(tmp_path))
    assert verified["rows"] == 3
    assert len(verified["files"]) == 1


def test_verify_single_file_rejects_wrong_month(tmp_path: Path) -> None:
    do_import(tmp_path, [bar(BASE)])
    with pytest.raises(DataError) as excinfo:
        verify_parquet_file(only_file(tmp_path), expected_month="2026-02")
    assert excinfo.value.code is DataErrorCode.FILE_INTEGRITY


def test_status_reports_lock_holder(tmp_path: Path) -> None:
    with write_lock(paths(tmp_path)):
        status = dataset_status(paths(tmp_path))
        assert status["status"] == "absent"
        assert status["lock"]["present"] is True
        assert status["lock"]["readable"] is True
        assert isinstance(status["lock"]["pid"], int)
