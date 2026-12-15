"""Exercise both quality-binding commands against an isolated Store tree."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from quant_runtime.data import cli, quality_reports, store, store_maintenance
from store_helpers import bars, paths
from test_data_quality_reports import base_store, import_bars, persist, verified_calendar


def _snapshot(directory: Path) -> dict[Path, tuple[int, str | None]]:
    return {
        item.relative_to(directory): (
            item.stat().st_mtime_ns,
            hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() else None,
        )
        for item in directory.rglob("*")
    }


@pytest.mark.parametrize(
    "case, expected",
    [
        ("relocated", "MATCH"),
        ("revised", "STALE"),
        ("missing_calendar", "UNVERIFIABLE"),
        ("broken_reference", "error"),
    ],
)
def test_binding_never_writes(
    tmp_path: Path, case: str, expected: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    report = persist(root, verified_calendar(tmp_path), items, cross_timeframes=["M5"])
    if case == "relocated":
        # A copy with the same evidence is valid. The original path is a decoy.
        copy = shutil.copytree(root, tmp_path / "restored")
        paths(root).manifest_path.write_bytes(b"{broken")
        root = copy
    elif case == "revised":
        import_bars(root, bars(6))
    elif case == "broken_reference":
        next(paths(root, "M5").dataset_dir.rglob("*.parquet")).write_bytes(b"broken")

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("read-only quality check attempted a write or a terminal connection")

    for module, name in (
        (cli, "_client"),
        (cli, "import_staging_file"),
        (cli, "recover_store"),
        (cli, "generate_and_persist_quality_report"),
        (store, "write_lock"),
        (store, "import_staging_file"),
        (store_maintenance, "recover_store"),
        (quality_reports, "_publish_record"),
    ):
        monkeypatch.setattr(module, name, forbidden)

    args = [
        "--root", str(root), "--timeframe", "M1", "--quality",
        "--report-id", report["report_id"], "--json",
    ]
    if case != "missing_calendar":
        args.extend(["--calendar", str(tmp_path / "calendar.json")])
    before = _snapshot(tmp_path)
    for command in ("status", "verify"):
        code = cli.main([command, *args])
        payload = json.loads(capsys.readouterr().out)
        assert _snapshot(tmp_path) == before
        if expected == "error":
            assert code == 6 and payload["ok"] is False
            assert "quality_binding" not in payload
        else:
            assert code == (6 if command == "verify" and expected != "MATCH" else 0)
            assert payload["quality_binding"]["state"] == expected
            assert payload["report_id"] == report["report_id"]


def test_interrupted_binding_leaves_no_files(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    report = persist(root, verified_calendar(tmp_path), items, cross_timeframes=["M5"])
    # Stop after reading both datasets, bypassing finally blocks and atexit.
    script = """
import os
from quant_runtime.data import cli, quality_binding

validate = quality_binding.validate_manifest_files
def interrupt(paths, manifest):
    result = validate(paths, manifest)
    if paths.timeframe == "M5":
        os._exit(93)
    return result

quality_binding.validate_manifest_files = interrupt
raise SystemExit(cli.main())
"""
    before = _snapshot(tmp_path)
    result = subprocess.run(
        [
            sys.executable, "-B", "-c", script, "verify", "--root", str(root),
            "--timeframe", "M1", "--quality", "--report-id", report["report_id"],
            "--calendar", str(tmp_path / "calendar.json"), "--json",
        ],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 93, (result.stdout, result.stderr)
    assert _snapshot(tmp_path) == before
