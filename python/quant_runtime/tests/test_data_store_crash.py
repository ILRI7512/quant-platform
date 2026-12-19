"""A2-1 crash safety: the manifest is the last commit point."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import quant_runtime.data.store as store
import quant_runtime.data.store_manifest as manifest_module
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import dataset_status, import_staging_file, verify_dataset
from quant_runtime.data.store_maintenance import inspect_lock, recover_lock, recover_store

from store_helpers import BASE, MONTH_MS, bar, bars, paths, stage


def do_import(root: Path, items):
    return import_staging_file(stage(root, items), root=root, timeframe="M1")


def changed(items):
    result = list(items)
    result[1] = dataclasses.replace(result[1], close=2010.0, high=2012.0)
    return result


def old_manifest(root: Path) -> bytes:
    return paths(root).manifest_path.read_bytes()


def test_failure_before_parquet_leaves_no_manifest(tmp_path: Path, monkeypatch) -> None:
    staging = stage(tmp_path, bars(3))

    def fail(*args, **kwargs):
        raise DataError(DataErrorCode.STORE_IO, "injected before parquet write")

    monkeypatch.setattr(store, "write_parquet_atomic", fail)
    with pytest.raises(DataError) as excinfo:
        import_staging_file(staging, root=tmp_path, timeframe="M1")
    assert excinfo.value.code is DataErrorCode.STORE_IO
    assert not paths(tmp_path).manifest_path.exists()
    assert not paths(tmp_path).lock_path.exists()
    assert not list(paths(tmp_path).dataset_dir.rglob("*.parquet"))


def test_failure_during_parquet_leaves_only_temp_orphan(tmp_path: Path, monkeypatch) -> None:
    staging = stage(tmp_path, bars(3))

    def partial(paths_arg, relative_path, bars, month, generation):
        target = paths_arg.file_path(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp.inject")
        temp.write_bytes(b"partial parquet")
        raise DataError(DataErrorCode.STORE_IO, "injected during parquet write")

    monkeypatch.setattr(store, "write_parquet_atomic", partial)
    with pytest.raises(DataError):
        import_staging_file(staging, root=tmp_path, timeframe="M1")
    status = dataset_status(paths(tmp_path))
    assert status["status"] == "absent"
    kinds = {item["kind"] for item in status["orphans"]}
    assert "temp" in kinds
    assert not paths(tmp_path).manifest_path.exists()


def test_failure_before_revision_keeps_old_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    before = old_manifest(tmp_path)

    def fail(*args, **kwargs):
        raise DataError(DataErrorCode.STORE_IO, "injected revision failure")

    monkeypatch.setattr(store, "write_revision_atomic", fail)
    with pytest.raises(DataError):
        do_import(tmp_path, changed(original))
    assert old_manifest(tmp_path) == before
    verified = verify_dataset(paths(tmp_path))
    assert verified["rows"] == 3
    assert any(item["kind"] == "generation" for item in verified["orphans"])


def test_failure_before_manifest_keeps_old_manifest_and_revision_orphan(
    tmp_path: Path, monkeypatch
) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    before = old_manifest(tmp_path)
    real_revision = store.write_revision_atomic

    def write_revision_then_fail(*args, **kwargs):
        real_revision(*args, **kwargs)
        raise DataError(DataErrorCode.STORE_IO, "injected manifest failure")

    monkeypatch.setattr(store, "write_revision_atomic", write_revision_then_fail)
    with pytest.raises(DataError):
        do_import(tmp_path, changed(original))
    assert old_manifest(tmp_path) == before
    verified = verify_dataset(paths(tmp_path))
    assert verified["rows"] == 3
    kinds = {item["kind"] for item in verified["orphans"]}
    assert "generation" in kinds
    assert "revision" in kinds


def test_import_skips_an_orphan_generation(tmp_path: Path, monkeypatch) -> None:
    real_write_manifest = store.write_manifest_atomic

    def fail_manifest(dataset_dir, manifest):
        raise DataError(DataErrorCode.STORE_IO, "injected manifest failure")

    monkeypatch.setattr(store, "write_manifest_atomic", fail_manifest)
    with pytest.raises(DataError):
        do_import(tmp_path, bars(3))
    orphans = list(paths(tmp_path).dataset_dir.rglob("*.parquet"))
    assert [item.name for item in orphans] == ["2026-01.g0001.parquet"]
    assert not paths(tmp_path).manifest_path.exists()

    monkeypatch.setattr(store, "write_manifest_atomic", real_write_manifest)
    result = do_import(tmp_path, bars(3))
    assert result.status == "ok"
    assert result.plans[0].generation == 2
    status = dataset_status(paths(tmp_path))
    assert status["generation"] == 2
    assert status["latest_file"]["path"] == "v1/2026/2026-01.g0002.parquet"
    assert any(
        item["kind"] == "generation" and item["path"].endswith("g0001.parquet")
        for item in status["orphans"]
    )
    verify_dataset(paths(tmp_path))


def test_manifest_temp_failure_keeps_old_manifest(tmp_path: Path, monkeypatch) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    before = old_manifest(tmp_path)

    def fail(dataset_dir, manifest):
        (dataset_dir / "manifest.json.tmp.inject").write_text("{}", encoding="utf-8")
        raise DataError(DataErrorCode.STORE_IO, "injected manifest temp failure")

    monkeypatch.setattr(store, "write_manifest_atomic", fail)
    with pytest.raises(DataError):
        do_import(tmp_path, changed(original))
    assert old_manifest(tmp_path) == before
    status = dataset_status(paths(tmp_path))
    assert status["status"] == "ok"
    kinds = {item["kind"] for item in status["orphans"]}
    assert "temp" in kinds


def test_manifest_replace_failure_keeps_old_manifest(tmp_path: Path, monkeypatch) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    before = old_manifest(tmp_path)
    real_replace = manifest_module.os.replace

    def refuse_manifest_replace(source, destination):
        if Path(destination).name == "manifest.json":
            raise OSError("injected manifest replace failure")
        return real_replace(source, destination)

    monkeypatch.setattr(manifest_module.os, "replace", refuse_manifest_replace)
    with pytest.raises(DataError):
        do_import(tmp_path, changed(original))
    assert old_manifest(tmp_path) == before
    verified = verify_dataset(paths(tmp_path))
    assert verified["rows"] == 3
    assert any(item["kind"] == "generation" for item in verified["orphans"])


def test_manifest_is_valid_json_after_every_success(tmp_path: Path) -> None:
    original = bars(3)
    do_import(tmp_path, original)
    payload = json.loads(paths(tmp_path).manifest_path.read_text(encoding="utf-8"))
    assert payload["manifest_revision"] == 1
    do_import(tmp_path, changed(original))
    payload = json.loads(paths(tmp_path).manifest_path.read_text(encoding="utf-8"))
    assert payload["manifest_revision"] == 2
    assert payload["generation"] == 2
    assert payload["revision_refs"]
    verify_dataset(paths(tmp_path))


# Stop a real writer without running finally blocks. For interrupted temporary
# files, model a short write just before the file would have been published.
_CRASH_WRITER = """
import os, sys
from pathlib import Path
from quant_runtime.data.store import import_staging_file

root, staging, point = sys.argv[1:]
replace = os.replace

def interrupt(src, dst):
    path = Path(dst)
    if path.suffix == ".parquet":
        kind = "generation"
    elif path.parent.name == "revisions":
        kind = "revision"
    elif path.name == "manifest.json":
        kind = "manifest"
    else:
        return replace(src, dst)
    if point == "manifest_ready" and kind == "manifest":
        os._exit(93)  # A complete temp is still uncommitted.
    if point == kind + "_tmp":
        with open(src, "r+b") as temp:
            temp.truncate(7)
        os._exit(93)
    replace(src, dst)
    if point == kind:
        os._exit(93)

os.replace = interrupt
import_staging_file(Path(staging), root=Path(root), timeframe="M1")
"""


@pytest.mark.parametrize(
    ("point", "uncommitted"),
    [
        ("generation_tmp", ["temp"]),
        ("generation", ["orphan_generation"]),
        ("revision_tmp", ["orphan_generation", "orphan_generation", "temp"]),
        ("revision", ["orphan_generation", "orphan_generation", "orphan_revision"]),
        ("manifest_tmp", ["orphan_generation", "orphan_generation", "orphan_revision", "temp"]),
        ("manifest_ready", ["orphan_generation", "orphan_generation", "orphan_revision", "temp"]),
        ("manifest", []),
    ],
)
def test_writer_process_exit_at_commit_boundaries(
    tmp_path: Path, point: str, uncommitted: list[str]
) -> None:
    dataset = paths(tmp_path)
    original = [bar(BASE + MONTH_MS - 60_000), bar(BASE + MONTH_MS)]
    do_import(tmp_path, original)
    before = old_manifest(tmp_path)
    updated = [
        dataclasses.replace(original[0], close=2002.0),
        dataclasses.replace(original[1], tick_volume=11),
    ]
    incoming = stage(tmp_path, updated)
    result = subprocess.run(
        [sys.executable, "-c", _CRASH_WRITER, str(tmp_path), str(incoming), point],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        timeout=60,
    )
    assert result.returncode == 93
    committed = point == "manifest"
    snapshot = old_manifest(tmp_path)
    assert (snapshot != before) == committed
    assert json.loads(snapshot)["manifest_revision"] == (2 if committed else 1)
    assert verify_dataset(dataset)["rows"] == 2
    lock = inspect_lock(dataset, min_age_seconds=0)
    assert lock["classification"] == "stale_pid_missing"
    with pytest.raises(DataError) as exc:
        import_staging_file(incoming, root=tmp_path, timeframe="M1")
    assert exc.value.code is DataErrorCode.STORE_LOCKED
    recover_lock(dataset, confirm_token=lock["token"], min_age_seconds=0)

    plan = recover_store(dataset)
    assert sorted(item["kind"] for item in plan["anomalies"]) == uncommitted
    recovered = recover_store(dataset, apply=True)
    assert recovered["applied"] == (not committed)
    moved = recovered.get("moved", [])
    assert {item["source"] for item in moved} == {item["path"] for item in plan["anomalies"]}
    for item in moved:
        assert (dataset.dataset_dir / item["quarantine"]).is_file()
    assert recover_store(dataset)["status"] == "clean"
    assert old_manifest(tmp_path) == snapshot
    loaded = store.load_validated_store(dataset)
    assert list(loaded.bars) == (updated if committed else original)
    if committed:
        (ref,) = loaded.manifest.revision_files
        entries = json.loads(dataset.file_path(ref.path).read_bytes())["entries"]
        assert [entry["old_bar"] for entry in entries] == [b.to_json_dict() for b in original]
        assert [entry["new_bar"] for entry in entries] == [b.to_json_dict() for b in updated]
