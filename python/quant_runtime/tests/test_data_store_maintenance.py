"""A2-2 orphan cleanup, stale-lock recovery and crash recovery."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import import_staging_file, validate_manifest_files, write_lock
from quant_runtime.data.store_maintenance import (
    cleanup_store,
    inspect_lock,
    inspect_recovery,
    inspect_store,
    recover_lock,
    recover_store,
)
from quant_runtime.data.store_manifest import Manifest

from store_helpers import bars, paths, stage


def committed(root: Path):
    result = import_staging_file(stage(root, bars(3)), root=root, timeframe="M1")
    assert result.inserted == 3
    return result


def dataset(root: Path) -> Path:
    return paths(root).dataset_dir


def orphan_generation(root: Path, generation: int = 99) -> Path:
    source = dataset(root) / "v1/2026/2026-01.g0001.parquet"
    target = dataset(root) / f"v1/2026/2026-01.g{generation:04d}.parquet"
    target.write_bytes(source.read_bytes())
    return target


def temp_file(root: Path) -> Path:
    target = dataset(root) / "v1/2026/2026-01.g0098.parquet.tmp.dead"
    target.write_bytes(b"partial")
    return target


def revisioned(root: Path) -> None:
    committed(root)
    changed = list(bars(3))
    changed[0] = dataclasses.replace(changed[0], close=2009.0, high=2011.0)
    result = import_staging_file(stage(root, changed), root=root, timeframe="M1")
    assert result.revisions == 1


def orphan_revision(root: Path) -> Path:
    source = next((dataset(root) / "revisions").glob("*.json"))
    target = dataset(root) / "revisions/orphan.json"
    target.write_bytes(source.read_bytes())
    return target


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_existing_month_conversion_rejection_keeps_temp_ineligible(tmp_path, monkeypatch, error):
    from quant_runtime.data import store

    committed(tmp_path)
    target = paths(tmp_path)
    temp = target.dataset_dir / "manifest.json.tmp.bad"
    temp.write_bytes(target.manifest_path.read_bytes())
    target.manifest_path.write_bytes(b"{")

    def unavailable(timestamp):
        raise error("unsupported host date")

    monkeypatch.setattr(store, "month_of", unavailable)
    result = inspect_recovery(target)
    assert result["status"] == "unrecoverable" and result["action"] is None
    assert temp.exists() and target.manifest_path.read_bytes() == b"{"


def test_revision_validation_must_not_make_a_competing_temp_promotable(tmp_path: Path) -> None:
    revisioned(tmp_path)
    store = paths(tmp_path)
    original = store.manifest_path.read_bytes()
    second = json.loads(original)
    ref, = second["revision_files"]
    bad_path = store.file_path(ref["path"])
    revision = json.loads(bad_path.read_bytes())
    revision["revision_schema_version"] = True
    bad_path.write_bytes(json.dumps(revision).encode())
    ref["sha256"] = hashlib.sha256(bad_path.read_bytes()).hexdigest()
    # Two competing candidates. The earlier reader accepted both, so a
    # stricter value check must not allow promotion by process of elimination.
    first = json.loads(original)
    first["revision_files"] = []
    first["revision_refs"] = []
    validate_manifest_files(store, Manifest.from_dict(first))
    for i, candidate in enumerate((first, second)):
        (store.dataset_dir / f"manifest.json.tmp.{i}").write_text(json.dumps(candidate), encoding="utf-8")
    store.manifest_path.write_bytes(b"{")
    with pytest.raises(DataError) as error:
        inspect_recovery(store)
    assert error.value.code == DataErrorCode.FILE_INTEGRITY
    assert store.manifest_path.read_bytes() == b"{"


def test_overflowing_unreferenced_revision_is_not_a_new_cleanup_candidate(tmp_path: Path) -> None:
    revisioned(tmp_path)
    bad_path = orphan_revision(tmp_path)
    revision = json.loads(bad_path.read_bytes())
    for key in ("old_bar", "previous"):
        revision["entries"][0][key]["tick_volume"] = 2**63
    bad_path.write_bytes(json.dumps(revision).encode())
    before = bad_path.read_bytes()
    with pytest.raises(DataError) as error:
        inspect_store(paths(tmp_path))
    assert error.value.code == DataErrorCode.FILE_INTEGRITY
    assert bad_path.read_bytes() == before


class TestInspectAndCleanup:
    def test_committed_file_is_protected(self, tmp_path: Path) -> None:
        committed(tmp_path)
        scan = inspect_store(paths(tmp_path))
        kinds = {item["kind"] for item in scan["artifacts"]}
        assert "committed" in kinds
        assert scan["manifest"]["state"] == "valid"

    def test_dry_run_finds_orphans_without_touching_disk(self, tmp_path: Path) -> None:
        committed(tmp_path)
        orphan = orphan_generation(tmp_path)
        temp = temp_file(tmp_path)
        before = {str(p) for p in dataset(tmp_path).rglob("*") if p.is_file()}
        result = cleanup_store(paths(tmp_path))
        assert result["status"] == "dry_run"
        assert {item["kind"] for item in result["candidates"]} >= {"orphan_generation", "temp"}
        after = {str(p) for p in dataset(tmp_path).rglob("*") if p.is_file()}
        assert before == after
        assert orphan.exists() and temp.exists()

    def test_apply_deletes_only_unreferenced_and_writes_audit(self, tmp_path: Path) -> None:
        revisioned(tmp_path)
        orphan = orphan_generation(tmp_path)
        temp = temp_file(tmp_path)
        revision = orphan_revision(tmp_path)
        result = cleanup_store(paths(tmp_path), apply=True)
        assert result["status"] == "applied"
        assert not orphan.exists() and not temp.exists() and not revision.exists()
        assert paths(tmp_path).manifest_path.exists()
        assert result["audit"]
        audit = json.loads((dataset(tmp_path) / result["audit"]).read_text(encoding="utf-8"))
        assert audit["operation"] == "cleanup"
        assert len(audit["deleted"]) == 3

    def test_previous_generation_is_historical_not_orphan(self, tmp_path: Path) -> None:
        original = bars(3)
        committed(tmp_path)
        changed = list(original)
        changed[0] = dataclasses.replace(changed[0], close=2009.0, high=2011.0)
        result = import_staging_file(stage(tmp_path, changed), root=tmp_path, timeframe="M1")
        assert result.revisions == 1
        assert paths(tmp_path).manifest_path.is_file()
        scan = inspect_store(paths(tmp_path))
        kinds = {item["kind"] for item in scan["artifacts"]}
        assert "historical_reference" in kinds
        cleanup = cleanup_store(paths(tmp_path), apply=True)
        assert cleanup["deleted"] == []

    def test_cleanup_requires_a_manifest(self, tmp_path: Path) -> None:
        dataset(tmp_path).mkdir(parents=True)
        leftover = dataset(tmp_path) / "v1/2026/2026-01.g0001.parquet.tmp.dead"
        leftover.parent.mkdir(parents=True)
        leftover.write_bytes(b"x")
        with pytest.raises(DataError) as excinfo:
            cleanup_store(paths(tmp_path), apply=True)
        assert excinfo.value.code is DataErrorCode.CLEANUP_UNSAFE

    def test_cleanup_refuses_when_a_referenced_file_is_missing(self, tmp_path: Path) -> None:
        committed(tmp_path)
        (dataset(tmp_path) / "v1/2026/2026-01.g0001.parquet").unlink()
        with pytest.raises(DataError) as excinfo:
            cleanup_store(paths(tmp_path), apply=True)
        assert excinfo.value.code is DataErrorCode.CLEANUP_UNSAFE

    def test_cleanup_never_deletes_a_current_generation(self, tmp_path: Path) -> None:
        committed(tmp_path)
        current = dataset(tmp_path) / "v1/2026/2026-01.g0001.parquet"
        result = cleanup_store(paths(tmp_path), apply=True)
        assert current.exists()
        assert result["deleted"] == []


class TestLock:
    def test_current_process_lock_is_never_recovered(self, tmp_path: Path) -> None:
        with write_lock(paths(tmp_path)):
            info = inspect_lock(paths(tmp_path))
            assert info["classification"] == "current_process"
            assert info["can_recover"] is False
            with pytest.raises(DataError) as excinfo:
                recover_lock(paths(tmp_path), confirm_token="x")
            assert excinfo.value.code is DataErrorCode.LOCK_RECOVERY_UNSAFE

    def test_stale_lock_requires_the_exact_token(self, tmp_path: Path) -> None:
        committed(tmp_path)
        lock = paths(tmp_path).lock_path
        lock.write_text(
            json.dumps(
                {
                    "pid": 999_999,
                    "host": socket.gethostname(),
                    "started_at": "2020-01-01T00:00:00Z",
                    "tool": "dead",
                    "token": "stale-token",
                }
            ),
            encoding="utf-8",
        )
        info = inspect_lock(paths(tmp_path))
        assert info["classification"] == "stale_pid_missing"
        assert info["can_recover"] is True
        with pytest.raises(DataError):
            recover_lock(paths(tmp_path), confirm_token="wrong")
        assert lock.exists()
        result = recover_lock(paths(tmp_path), confirm_token="stale-token")
        assert result["status"] == "recovered"
        assert not lock.exists()
        assert (dataset(tmp_path) / result["audit"]).is_file()

    def test_two_recoveries_race_and_only_one_wins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        committed(tmp_path)
        lock = paths(tmp_path).lock_path
        lock.write_text(
            json.dumps(
                {
                    "pid": 999_999,
                    "host": socket.gethostname(),
                    "started_at": "2020-01-01T00:00:00Z",
                    "tool": "dead",
                    "token": "stale-token",
                }
            ),
            encoding="utf-8",
        )
        import quant_runtime.data.store_maintenance as maintenance

        barrier = threading.Barrier(2)
        real_rename = os.rename

        def raced_rename(source: object, destination: object) -> None:
            barrier.wait(timeout=5)
            real_rename(source, destination)  # type: ignore[arg-type]

        monkeypatch.setattr(maintenance.os, "rename", raced_rename)

        def attempt() -> object:
            try:
                recover_lock(paths(tmp_path), confirm_token="stale-token")
                return "recovered"
            except DataError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            outcomes = [future.result() for future in futures]

        assert outcomes.count("recovered") == 1
        assert outcomes.count(DataErrorCode.LOCK_RECOVERY_UNSAFE) == 1
        assert not lock.exists()
        assert len(list((dataset(tmp_path) / "audit").glob("lock-recover-*.json"))) == 1

    def test_audit_failure_restores_the_lock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        committed(tmp_path)
        lock = paths(tmp_path).lock_path
        lock.write_text(
            json.dumps(
                {
                    "pid": 999_999,
                    "host": socket.gethostname(),
                    "started_at": "2020-01-01T00:00:00Z",
                    "tool": "dead",
                    "token": "stale-token",
                }
            ),
            encoding="utf-8",
        )
        import quant_runtime.data.store_maintenance as maintenance

        def fail_audit(*args: object, **kwargs: object) -> str:
            raise DataError(DataErrorCode.STORE_IO, "audit write failed")

        monkeypatch.setattr(maintenance, "_write_audit", fail_audit)
        with pytest.raises(DataError) as excinfo:
            recover_lock(paths(tmp_path), confirm_token="stale-token")
        assert excinfo.value.code is DataErrorCode.STORE_IO
        assert lock.is_file()
        assert "stale-token" in lock.read_text(encoding="utf-8")

    def test_other_host_lock_is_never_recovered(self, tmp_path: Path) -> None:
        committed(tmp_path)
        paths(tmp_path).lock_path.write_text(
            json.dumps(
                {
                    "pid": 999_999,
                    "host": "another-host",
                    "started_at": "2020-01-01T00:00:00Z",
                    "tool": "dead",
                    "token": "t",
                }
            ),
            encoding="utf-8",
        )
        info = inspect_lock(paths(tmp_path))
        assert info["classification"] == "other_host"
        with pytest.raises(DataError):
            recover_lock(paths(tmp_path), confirm_token="t")

    def test_missing_host_is_reported_as_unknown(self, tmp_path: Path) -> None:
        committed(tmp_path)
        paths(tmp_path).lock_path.write_text(
            json.dumps(
                {"pid": 999_999, "started_at": "2020-01-01T00:00:00Z", "token": "t"}
            ),
            encoding="utf-8",
        )
        info = inspect_lock(paths(tmp_path))
        assert info["classification"] == "missing_host"
        assert info["can_recover"] is False


class TestRecovery:
    def test_present_lock_blocks_recovery_until_recovered(self, tmp_path: Path) -> None:
        committed(tmp_path)
        orphan = orphan_generation(tmp_path)
        lock = paths(tmp_path).lock_path
        lock.write_text(
            json.dumps(
                {
                    "pid": 999_999,
                    "host": socket.gethostname(),
                    "started_at": "2020-01-01T00:00:00Z",
                    "tool": "dead",
                    "token": "stale-token",
                }
            ),
            encoding="utf-8",
        )
        report = inspect_recovery(paths(tmp_path))
        assert report["status"] == "blocked_by_lock"
        with pytest.raises(DataError) as excinfo:
            recover_store(paths(tmp_path), apply=True)
        assert excinfo.value.code is DataErrorCode.RECOVERY_UNSAFE
        assert orphan.exists()
        recover_lock(paths(tmp_path), confirm_token="stale-token")
        result = recover_store(paths(tmp_path), apply=True)
        assert result["status"] == "recovered"
        assert not orphan.exists()

    def test_clean_store_needs_no_recovery(self, tmp_path: Path) -> None:
        committed(tmp_path)
        report = inspect_recovery(paths(tmp_path))
        assert report["status"] == "clean"
        result = recover_store(paths(tmp_path), apply=True)
        assert result["applied"] is False

    def test_interrupted_write_is_quarantined_not_deleted(self, tmp_path: Path) -> None:
        committed(tmp_path)
        orphan = orphan_generation(tmp_path)
        temp = temp_file(tmp_path)
        report = inspect_recovery(paths(tmp_path))
        assert report["status"] == "recoverable"
        result = recover_store(paths(tmp_path), apply=True)
        assert result["status"] == "recovered"
        assert not orphan.exists() and not temp.exists()
        assert (dataset(tmp_path) / result["audit"]).is_file()
        assert inspect_recovery(paths(tmp_path))["status"] == "clean"

    def test_valid_manifest_temp_is_promoted_after_corruption(self, tmp_path: Path) -> None:
        committed(tmp_path)
        manifest_path = paths(tmp_path).manifest_path
        backup = manifest_path.read_bytes()
        temp = dataset(tmp_path) / "manifest.json.tmp.999"
        temp.write_bytes(backup)
        manifest_path.write_text("{broken", encoding="utf-8")
        report = inspect_recovery(paths(tmp_path))
        assert report["status"] == "recoverable"
        assert report["action"] == "promote_manifest_temp"
        result = recover_store(paths(tmp_path), apply=True)
        assert result["status"] == "recovered"
        assert json.loads(manifest_path.read_text(encoding="utf-8"))["manifest_revision"] >= 1
        assert not temp.exists()

    def test_promotion_also_quarantines_orphan_generations(self, tmp_path: Path) -> None:
        committed(tmp_path)
        orphan = orphan_generation(tmp_path)
        manifest_path = paths(tmp_path).manifest_path
        backup = manifest_path.read_bytes()
        temp = dataset(tmp_path) / "manifest.json.tmp.999"
        temp.write_bytes(backup)
        manifest_path.write_text("{broken", encoding="utf-8")
        result = recover_store(paths(tmp_path), apply=True)
        assert result["status"] == "recovered"
        assert not orphan.exists()
        assert inspect_recovery(paths(tmp_path))["status"] == "clean"

    def test_ambiguous_manifest_temp_is_refused(self, tmp_path: Path) -> None:
        committed(tmp_path)
        manifest_path = paths(tmp_path).manifest_path
        backup = manifest_path.read_bytes()
        (dataset(tmp_path) / "manifest.json.tmp.1").write_bytes(backup)
        (dataset(tmp_path) / "manifest.json.tmp.2").write_bytes(backup)
        manifest_path.write_text("{broken", encoding="utf-8")
        report = inspect_recovery(paths(tmp_path))
        assert report["status"] == "unrecoverable"
        with pytest.raises(DataError) as excinfo:
            recover_store(paths(tmp_path), apply=True)
        assert excinfo.value.code is DataErrorCode.RECOVERY_UNSAFE

    def test_corrupt_referenced_file_is_unrecoverable(self, tmp_path: Path) -> None:
        committed(tmp_path)
        manifest_before = paths(tmp_path).manifest_path.read_bytes()
        target = dataset(tmp_path) / "v1/2026/2026-01.g0001.parquet"
        target.write_bytes(b"not parquet")
        report = inspect_recovery(paths(tmp_path))
        assert report["status"] == "unrecoverable"
        with pytest.raises(DataError):
            recover_store(paths(tmp_path), apply=True)
        assert paths(tmp_path).manifest_path.read_bytes() == manifest_before

    def test_failed_promotion_restores_the_previous_manifest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import quant_runtime.data.store_maintenance as maintenance

        committed(tmp_path)
        manifest_path = paths(tmp_path).manifest_path
        temp = dataset(tmp_path) / "manifest.json.tmp.999"
        temp.write_bytes(manifest_path.read_bytes())
        manifest_path.write_text("{broken", encoding="utf-8")
        original = maintenance.validate_manifest_files
        calls = 0

        def flaky(store_paths, manifest):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise DataError(DataErrorCode.MANIFEST_INVALID, "injected post-promotion failure")
            return original(store_paths, manifest)

        monkeypatch.setattr(maintenance, "validate_manifest_files", flaky)
        with pytest.raises(DataError):
            recover_store(paths(tmp_path), apply=True)
        assert manifest_path.read_text(encoding="utf-8") == "{broken"
        assert temp.is_file()

    def test_lock_move_failure_leaves_the_holder_untouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import quant_runtime.data.store_maintenance as maintenance

        committed(tmp_path)
        lock = paths(tmp_path).lock_path
        lock.write_text(
            json.dumps(
                {
                    "pid": 999_999,
                    "host": socket.gethostname(),
                    "started_at": "2020-01-01T00:00:00Z",
                    "tool": "dead",
                    "token": "stale-token",
                }
            ),
            encoding="utf-8",
        )

        def deny_rename(*args: object, **kwargs: object) -> None:
            raise PermissionError(13, "injected rename denial")

        monkeypatch.setattr(maintenance.os, "rename", deny_rename)
        with pytest.raises(DataError) as excinfo:
            recover_lock(paths(tmp_path), confirm_token="stale-token")
        assert excinfo.value.code is DataErrorCode.LOCK_RECOVERY_UNSAFE
        assert lock.is_file()
        assert "stale-token" in lock.read_text(encoding="utf-8")

class TestIncrementalUpdate:
    def test_update_timeout_does_not_touch_the_authoritative_store(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        committed(tmp_path)
        manifest = dataset(tmp_path) / "manifest.json"
        before_manifest = manifest.read_bytes()
        before_files = sorted(
            path.relative_to(tmp_path).as_posix()
            for path in tmp_path.rglob("*")
        )
        import quant_runtime.data.cli as cli

        monkeypatch.setattr(cli, "_client", lambda args: object())

        def fail_fetch(*args: object, **kwargs: object) -> object:
            raise DataError(DataErrorCode.TIMEOUT, "MT5 request timed out")

        monkeypatch.setattr(cli, "collect_range", fail_fetch)
        args = SimpleNamespace(
            root=tmp_path,
            timeframe="M1",
            to_text=None,
            from_text=None,
            page_span_days=7,
            dry_run=False,
            json=True,
        )
        with pytest.raises(DataError) as excinfo:
            cli._update(args)  # type: ignore[arg-type]

        assert excinfo.value.code is DataErrorCode.TIMEOUT
        assert manifest.read_bytes() == before_manifest
        after_files = sorted(
            path.relative_to(tmp_path).as_posix()
            for path in tmp_path.rglob("*")
        )
        assert after_files == before_files
