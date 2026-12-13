"""A2-1 CLI: import/status/verify, dry-run and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

from quant_runtime.data import cli
from quant_runtime.data.store import write_lock

from store_helpers import bars, paths, stage


def run(capsys, *argv: str) -> tuple[int, dict]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else {}
    return code, payload


def base_args(root: Path, timeframe: str = "M1") -> list[str]:
    return ["--root", str(root), "--timeframe", timeframe, "--json"]


def test_import_then_status_then_verify(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(3))
    code, payload = run(
        capsys,
        "import",
        *base_args(tmp_path),
        "--staging",
        str(staging),
    )
    assert code == 0
    assert payload["ok"] is True
    imported = payload["import"]
    assert imported["status"] == "ok"
    assert imported["inserted"] == 3
    assert imported["affected_months"][0]["generation"] == 1

    code, payload = run(capsys, "status", *base_args(tmp_path))
    assert code == 0
    assert payload["status"] == "ok"
    assert payload["manifest_revision"] == 1
    assert payload["totals"]["rows"] == 3
    assert payload["months"][0]["path"] == "v1/2026/2026-01.g0001.parquet"
    assert payload["provenance"]["status"] == "unverified"

    code, payload = run(capsys, "verify", *base_args(tmp_path))
    assert code == 0
    assert payload["status"] == "verified"
    assert payload["rows"] == 3


def test_repeat_import_via_cli_is_unchanged(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(3))
    assert cli.main(["import", *base_args(tmp_path), "--staging", str(staging)]) == 0
    capsys.readouterr()
    code, payload = run(
        capsys, "import", *base_args(tmp_path), "--staging", str(staging)
    )
    assert code == 0
    assert payload["import"]["status"] == "unchanged"
    assert payload["import"]["inserted"] == 0
    assert payload["import"]["manifest_revision_after"] == 1


def test_verify_single_file(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(2))
    cli.main(["import", *base_args(tmp_path), "--staging", str(staging)])
    capsys.readouterr()
    target = tmp_path / "market/exness-mt5/XAUUSDm/M1/v1/2026/2026-01.g0001.parquet"
    code, payload = run(
        capsys, "verify", "--root", str(tmp_path), "--json", "--file", str(target)
    )
    assert code == 0
    assert payload["status"] == "verified"
    assert payload["rows"] == 2
    assert payload["month"] == "2026-01"


def test_import_dry_run_writes_nothing(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(3))
    code, payload = run(
        capsys,
        "import",
        *base_args(tmp_path),
        "--staging",
        str(staging),
        "--dry-run",
    )
    assert code == 0
    assert payload["import"]["status"] == "dry_run"
    assert payload["import"]["inserted"] == 3
    assert not paths(tmp_path).dataset_dir.exists()
    assert not paths(tmp_path).lock_path.exists()
    assert not paths(tmp_path).manifest_path.exists()


def test_lock_conflict_returns_7(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(2))
    with write_lock(paths(tmp_path)):
        code, payload = run(
            capsys, "import", *base_args(tmp_path), "--staging", str(staging)
        )
    assert code == 7
    assert payload["ok"] is False
    assert payload["error"]["code"] == "store_locked"


def test_verify_dataset_requires_timeframe(tmp_path: Path, capsys) -> None:
    code, payload = run(capsys, "verify", "--root", str(tmp_path), "--json")
    assert code == 2
    assert payload["error"]["code"] == "invalid_argument"


def test_verify_missing_file_returns_6(tmp_path: Path, capsys) -> None:
    code, payload = run(
        capsys,
        "verify",
        "--root",
        str(tmp_path),
        "--json",
        "--file",
        str(tmp_path / "missing.parquet"),
    )
    assert code == 6
    assert payload["error"]["code"] in {"file_integrity", "manifest_invalid"}


def test_corrupt_store_returns_6(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(2))
    cli.main(["import", *base_args(tmp_path), "--staging", str(staging)])
    capsys.readouterr()
    target = next(paths(tmp_path).dataset_dir.rglob("*.parquet"))
    target.write_bytes(target.read_bytes() + b"junk")
    code, payload = run(capsys, "verify", *base_args(tmp_path))
    assert code == 6
    assert payload["ok"] is False


def test_status_absent_is_not_an_error(tmp_path: Path, capsys) -> None:
    code, payload = run(capsys, "status", *base_args(tmp_path))
    assert code == 0
    assert payload["status"] == "absent"
    assert payload["manifest_revision"] == 0
