"""A2-1 single-writer lock and Windows file-replacement behaviour."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import (
    import_staging_file,
    lock_state,
    verify_dataset,
    write_lock,
)

from store_helpers import BASE, bar, bars, paths, stage


def test_second_writer_on_same_dataset_fails(tmp_path: Path) -> None:
    staging = stage(tmp_path, bars(3))
    with write_lock(paths(tmp_path)):
        holder = lock_state(paths(tmp_path))
        assert holder is not None and holder["present"] is True
        with pytest.raises(DataError) as excinfo:
            import_staging_file(staging, root=tmp_path, timeframe="M1")
        assert excinfo.value.code is DataErrorCode.STORE_LOCKED
        assert excinfo.value.exit_code == 7
        assert excinfo.value.details["holder"]["pid"] == holder["pid"]
        assert paths(tmp_path).lock_path.exists()
    assert lock_state(paths(tmp_path)) is None
    result = import_staging_file(staging, root=tmp_path, timeframe="M1")
    assert result.inserted == 3


def test_different_timeframes_write_in_parallel(tmp_path: Path) -> None:
    with write_lock(paths(tmp_path, "M1")):
        result = import_staging_file(
            stage(tmp_path, bars(2, timeframe="M5"), "M5"), root=tmp_path, timeframe="M5"
        )
        assert result.inserted == 2
        assert paths(tmp_path, "M5").manifest_path.exists()
        assert paths(tmp_path, "M1").manifest_path.exists() is False


def test_lock_is_released_when_the_body_raises(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        with write_lock(paths(tmp_path)):
            raise RuntimeError("boom")
    assert not paths(tmp_path).lock_path.exists()


def test_stale_lock_is_reported_and_never_deleted_automatically(tmp_path: Path) -> None:
    dataset = paths(tmp_path).dataset_dir
    dataset.mkdir(parents=True)
    lock = paths(tmp_path).lock_path
    lock.write_text(
        json.dumps({"pid": 999_999, "started_at": "2020-01-01T00:00:00Z", "tool": "old", "token": "x"}),
        encoding="utf-8",
    )
    with pytest.raises(DataError) as excinfo:
        import_staging_file(stage(tmp_path, bars(2)), root=tmp_path, timeframe="M1")
    assert excinfo.value.code is DataErrorCode.STORE_LOCKED
    assert lock.exists()
    assert lock_state(paths(tmp_path))["pid"] == 999_999
    lock.unlink()
    assert import_staging_file(stage(tmp_path, bars(2)), root=tmp_path, timeframe="M1").inserted == 2


def test_windows_open_parquet_read_does_not_block_new_generation(tmp_path: Path) -> None:
    original = bars(3)
    import_staging_file(stage(tmp_path, original), root=tmp_path, timeframe="M1")
    old_file = tmp_path / "market/exness-mt5/XAUUSDm/M1/v1/2026/2026-01.g0001.parquet"
    changed = list(original)
    changed[0] = dataclasses.replace(changed[0], close=2009.0, high=2011.0)
    with old_file.open("rb") as handle:
        assert handle.read(4) == b"PAR1"
        result = import_staging_file(stage(tmp_path, changed), root=tmp_path, timeframe="M1")
    assert result.revisions == 1
    assert result.plans[0].generation == 2
    assert verify_dataset(paths(tmp_path))["status"] == "verified"


def test_exception_does_not_remove_a_foreign_lock(tmp_path: Path) -> None:
    foreign = {
        "pid": 424242,
        "started_at": "2020-01-01T00:00:00Z",
        "tool": "someone-else",
        "token": "not-ours",
    }
    with pytest.raises(RuntimeError):
        with write_lock(paths(tmp_path)) as lock:
            lock.path.unlink()
            lock.path.write_text(json.dumps(foreign), encoding="utf-8")
            raise RuntimeError("body failed after a new holder appeared")
    assert json.loads(paths(tmp_path).lock_path.read_text(encoding="utf-8")) == foreign


def test_lock_holder_payload_has_process_identity(tmp_path: Path) -> None:
    with write_lock(paths(tmp_path)) as lock:
        payload = json.loads(lock.path.read_text(encoding="utf-8"))
        assert payload["token"] == lock.token
        assert isinstance(payload["pid"], int)
        assert payload["started_at"]
        assert payload["tool"]
