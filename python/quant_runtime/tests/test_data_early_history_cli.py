"""Only the explicit, non-persistent command may inspect all five histories."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from quant_runtime.data import cli
from quant_runtime.data.contract import iso_utc
from store_helpers import BASE, bar, paths
from test_data_quality_binding_readonly import _snapshot
from test_data_quality_reports import import_bars, persist

FRAMES = ("M1", "M5", "M15", "H1", "H4")
DAY = 86_400_000


def sample(root: Path) -> None:
    for timeframe in FRAMES:
        rows = [bar(BASE + i * DAY, timeframe=timeframe) for i in range(5)]
        import_bars(root, rows, timeframe)
        if timeframe == "M1":
            persist(root, None, rows)


def command(root: Path) -> list[str]:
    return ["quality", "early-history", "--root", str(root), "--json"]


@pytest.mark.parametrize("extra", [
    [], ["--all"], ["--all-timeframes", "--persist"],
    ["--all-timeframes", "--timeframe", "M1"],
    ["--all-timeframes", "--symbol", "../wrong"],
    ["--all-timeframes", "--from", "not-utc"],
    ["--all-timeframes", "--from", "2004-06-01T00:00:00.001"],
    ["--all-timeframes", "--from", "2004-06-01T00:00:00.000001Z"],
    ["--all-timeframes", "--to", "2004-06-01T08:00:00,0001+08:00"],
    ["--all-timeframes", "--to", "2004-06-01T00:00:00.000000001Z"],
    ["--all-timeframes", "--from", "2004-06-01T00:00:00.001+00:00:00.001"],
    ["--all-timeframes", "--to", "2004-06-01T00:00:00-00:00:00.001"],
    ["--all-timeframes", "--from", "2004-06-01T03:05:00+02:65"],
    ["--all-timeframes", "--to", "2004-06-01T00:00:00-00:60"],
    ["--all-timeframes", "--from", iso_utc(BASE), "--to", iso_utc(BASE)],
])
def test_diagnostic_requires_explicit_selection_and_valid_options(
    tmp_path: Path, capsys, extra: list[str]
) -> None:
    root = tmp_path / "absent"
    assert cli.main(command(root) + extra) == 2
    error = json.loads(capsys.readouterr().out)
    assert error["error"]["code"] == "invalid_argument"
    assert not root.exists()


@pytest.mark.parametrize("value", ["", "  "])
def test_empty_root_cannot_select_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, value: str
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["quality", "early-history", "--root", value, "--all-timeframes", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"


@pytest.mark.parametrize("extra", [
    ["--from", "PRIVATE_SENTINEL"], ["--PRIVATE_SENTINEL"], ["--symbol", "PRIVATE_SENTINEL"],
])
@pytest.mark.parametrize("as_json", [True, False])
def test_diagnostic_argument_errors_do_not_echo_user_data(
    tmp_path: Path, capsys, extra: list[str], as_json: bool
) -> None:
    args = ["quality", "early-history", "--root", str(tmp_path), "--all-timeframes", *extra]
    if as_json:
        args.append("--json")
    assert cli.main(args) == 2
    out, err = capsys.readouterr()
    assert "PRIVATE_SENTINEL" not in out + err
    if as_json:
        assert json.loads(out)["error"]["code"] == "invalid_argument"
    else:
        assert "early-history" in err


def test_diagnostic_is_read_only_and_distinct_from_quality(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample(tmp_path)
    before = _snapshot(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected terminal access or publication")

    for name in ("_client", "generate_and_persist_quality_report", "import_staging_file"):
        monkeypatch.setattr(cli, name, forbidden)
    args = command(tmp_path) + [
        "--all-timeframes", "--from", iso_utc(BASE), "--to", iso_utc(BASE + DAY)
    ]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["joint_result"] == "MATCH"
    assert result["requested"]["to_ms"] == BASE + DAY
    assert result["groups"][0]["intersects_requested"]
    assert result["minute_completeness"] == "UNKNOWN"
    assert "quality_status" not in result and "report_id" not in result
    assert _snapshot(tmp_path) == before

    paths(tmp_path, "H4").manifest_path.write_bytes(b"broken")
    before = _snapshot(tmp_path)
    assert cli.main(args) == 6
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(("start", "end", "offset", "limit", "intersects"), [
    ("00:00:00.000Z", "00:00:00.001Z", 0, 1, True),
    ("00:00:00.001Z", "00:00:01.000Z", 1, 1000, False),
    ("08:00:00.001+08:00", "08:00:01.000+08:00", 1, 1000, False),
    ("05:45:00.001+05:45", "05:45:01+05:45", 1, 1000, False),
    ("00:00:00.000-00:00", "00:00:00.001Z", 0, 1, True),
    ("00:00:00.001000000Z", "00:00:01.000000Z", 1, 1000, False),
])
def test_diagnostic_preserves_millisecond_bounds(
    tmp_path: Path, capsys, start: str, end: str, offset: int, limit: int, intersects: bool
) -> None:
    first = 1_086_048_000_000  # 2004-06-01T00:00:00Z
    for tf in FRAMES:
        import_bars(tmp_path, [bar(first + i * DAY, timeframe=tf) for i in range(5)], tf)
    before = _snapshot(tmp_path)
    assert cli.main(command(tmp_path) + [
        "--all-timeframes", "--from", f"2004-06-01T{start}", "--to", f"2004-06-01T{end}",
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["requested"]["from_ms"] == first + offset
    assert result["requested"]["to_ms"] == first + limit
    assert result["groups"][0]["intersects_requested"] is intersects
    assert _snapshot(tmp_path) == before


def test_absent_root_is_not_created(tmp_path: Path, capsys) -> None:
    root = tmp_path / "absent"
    assert cli.main(command(root) + ["--all-timeframes"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["joint_result"] == "UNKNOWN"
    assert result["insufficient_timeframes"] == list(FRAMES)
    assert not root.exists()


def test_single_timeframe_report_does_not_read_other_histories(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample(tmp_path)
    seen = []
    original = Path.read_bytes

    def read(path):
        if path.name == "manifest.json":
            seen.append(path.parent.name)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    assert cli.main([
        "quality", "report", "--root", str(tmp_path), "--timeframe", "M1", "--json",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert seen == ["M1"]
    assert not payload["early_history"]["daily_like_prefix"]
    assert "joint_result" not in payload


def test_interruption_at_third_manifest_leaves_store_unchanged(tmp_path: Path) -> None:
    sample(tmp_path)
    before = _snapshot(tmp_path)
    script = """
import os, sys
from pathlib import Path
from quant_runtime.data import cli

def interrupt(event, args):
    if event == "open" and isinstance(args[0], str):
        p = Path(args[0])
        if p.name == "manifest.json" and p.parent.name == "M15":
            os._exit(93)

sys.addaudithook(interrupt)
raise SystemExit(cli.main())
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", script, *command(tmp_path), "--all-timeframes"],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        capture_output=True, timeout=30,
    )
    assert run.returncode == 93, (run.stdout, run.stderr)
    assert _snapshot(tmp_path) == before
