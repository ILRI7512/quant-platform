"""Read-only inspection of a single committed timeframe, using synthetic Parquet files."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from quant_runtime.data import cli, store
from quant_runtime.data.store_manifest import build_manifest, write_manifest_atomic
from store_helpers import BASE, MONTH_MS, bar, bars, paths, stage

FEB = BASE + MONTH_MS


def commit(root: Path, items: list, timeframe: str = "M1") -> None:
    store.import_staging_file(stage(root, items, timeframe), root=root, timeframe=timeframe)


def inspect(root: Path, capsys, *args: str, code: int = 0) -> dict:
    result = cli.main(["inspect", "--json", "--root", str(root), *args])
    out, err = capsys.readouterr()
    assert result == code, (out, err)
    assert not err
    payload = json.loads(out)
    assert payload["ok"] is (code == 0)
    if code:
        assert "rows" not in payload
    return payload


def snapshot(root: Path) -> dict:
    return {
        p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
        for p in root.rglob("*")
    }


def test_cli_locates_revised_rows_across_months_in_open_time_order(tmp_path: Path) -> None:
    commit(tmp_path, bars(5, start=FEB - 120_000))
    commit(tmp_path, [bar(FEB - 60_000, close=2012.0)])
    # Neither an old generation nor an uncommitted higher generation is authoritative.
    directory = paths(tmp_path).dataset_dir / "v1/2026"
    (directory / "2026-01.g0001.parquet").write_bytes(b"old")
    (directory / "2026-02.g9999.parquet").write_bytes(b"orphan")
    before = snapshot(tmp_path)
    run = subprocess.run(
        [sys.executable, "-B", "-m", "quant_runtime.data.cli", "inspect",
         "--timeframe", "M1", "--from", "2026-02-01T07:59:00+08:00",
         "--to", "2026-02-01T00:02:00Z", "--limit", "3", "--json"],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
             "QUANT_DATA_ROOT": str(tmp_path)},
        capture_output=True, timeout=30,
    )
    assert run.returncode == 0, (run.stdout, run.stderr)
    assert snapshot(tmp_path) == before
    payload = json.loads(run.stdout)
    assert payload["manifest_revision"] == 2
    assert payload["count"] == 3 and not payload["truncated"]
    assert payload["requested_range"] == {
        "from_ms": FEB - 60_000, "to_ms": FEB + 120_000, "boundary": "[from,to)",
        "from": "2026-01-31T23:59:00.000Z", "to": "2026-02-01T00:02:00.000Z",
    }
    rows = payload["rows"]
    assert [row["locator"] for row in rows] == [
        {"path": "v1/2026/2026-01.g0002.parquet", "row_index": 1, "generation": 2},
        {"path": "v1/2026/2026-02.g0001.parquet", "row_index": 0, "generation": 1},
        {"path": "v1/2026/2026-02.g0001.parquet", "row_index": 1, "generation": 1},
    ]
    assert [row["bar"]["timestamp"] for row in rows] == [
        "2026-01-31T23:59:00.000Z", "2026-02-01T00:00:00.000Z", "2026-02-01T00:01:00.000Z",
    ]
    assert rows[0]["bar"] == bar(FEB - 60_000, close=2012.0).to_json_dict()


@pytest.mark.parametrize("tf", ["M1", "M5", "M15", "H1", "H4"])
def test_inspect_reads_only_one_manifest_once_without_a_lock(
    tmp_path: Path, capsys, monkeypatch, tf: str,
) -> None:
    commit(tmp_path, bars(3, timeframe=tf), tf)
    other = paths(tmp_path, "M1" if tf != "M1" else "H4")
    other.dataset_dir.mkdir(parents=True)
    other.manifest_path.write_bytes(b"broken")
    before = snapshot(tmp_path)
    seen = []
    read = Path.read_bytes

    def read_once(path):
        if path.name == "manifest.json":
            seen.append(path)
        return read(path)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected write, lock or terminal access")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", read_once)
        patch.setattr(cli, "_client", forbidden)
        patch.setattr(store, "write_lock", forbidden)
        result = inspect(tmp_path, capsys, "--timeframe", tf, "--limit", "1")
    assert seen == [paths(tmp_path, tf).manifest_path]
    assert result["dataset"] == {"source": "exness-mt5", "symbol": "XAUUSDm", "timeframe": tf}
    assert result["count"] == 1 and result["truncated"]
    assert [item["bar"]["timeframe"] for item in result["rows"]] == [tf]
    assert snapshot(tmp_path) == before


def test_default_limit_and_one_sided_range_apply_after_filtering(tmp_path: Path, capsys) -> None:
    commit(tmp_path, bars(102))
    result = inspect(tmp_path, capsys, "--timeframe", "M1", "--from", "2026-01-01T00:00:00.001Z")
    assert result["limit"] == result["count"] == 100 and result["truncated"]
    assert [row["locator"]["row_index"] for row in result["rows"]] == list(range(1, 101))
    result = inspect(tmp_path, capsys, "--timeframe", "M1", "--to", "2026-01-01T00:00:00Z")
    assert result["count"] == 0 and not result["truncated"] and result["rows"] == []


def test_millisecond_bound_does_not_round_down(tmp_path: Path, capsys) -> None:
    first = 1_086_048_000_000  # 2004-06-01T00:00:00Z
    commit(tmp_path, bars(2, start=first))
    result = inspect(
        tmp_path, capsys, "--timeframe", "M1", "--to", "2004-06-01T08:00:00.001+08:00",
    )
    assert result["requested_range"]["to_ms"] == first + 1
    assert [row["locator"]["row_index"] for row in result["rows"]] == [0]


def test_ingest_time_outside_host_datetime_fromtimestamp_range(tmp_path: Path, capsys) -> None:
    # Ingest time does not affect the logical hash or the market month.
    staged = stage(tmp_path, bars(1))
    lines = staged.read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[1])
    row["ingest_time"] = "1600-01-01T00:00:00.000Z"
    lines[1] = json.dumps(row)
    staged.write_text("\n".join(lines) + "\n", encoding="utf-8")
    store.import_staging_file(staged, root=tmp_path, timeframe="M1")
    result = inspect(tmp_path, capsys, "--timeframe", "M1")
    assert result["rows"][0]["bar"]["ingest_time"] == row["ingest_time"]


@pytest.mark.parametrize("options", [
    [], ["--timeframe"], ["--timeframe", "M2"], ["--timeframe", "M1", "--timeframe", "M5"],
    *[["--timeframe", "M1", "--limit", n] for n in ["0", "-1", "1.5", "abc"]],
    ["--timeframe", "M1", "--from"], ["--timeframe", "M1", "--to", "invalid"],
    ["--timeframe", "M1", "--to", "2026-01-01T00:00:00"],
    ["--timeframe", "M1", "--from", "2026-01-01T00:00:00.0001Z"],
    ["--timeframe", "M1", "--from", "2026-01-01T00:00:00+08:99"],
    ["--timeframe", "M1", "--from", "2026-01-01T08:00:00+08:00", "--to", "2026-01-01T00:00:00Z"],
    ["--timeframe", "M1", "--from", "2026-02-01T00:00:00Z", "--to", "2026-01-01T00:00:00Z"],
    ["--timeframe", "M1", "--source", ".."], ["--timeframe", "H1", "--symbol", "../invalid"],
    ["--timeframe", "M1", "--root", " "],
    ["--timeframe", "M1", "--persist"],
])
def test_invalid_arguments_fail_before_reading(tmp_path: Path, capsys, options: list[str]) -> None:
    root = tmp_path / "absent"
    assert inspect(root, capsys, *options, code=2)["error"]["code"] == "invalid_argument"
    assert not root.exists()


@pytest.mark.parametrize("as_json", [False, True])
def test_syntax_errors_do_not_echo_untrusted_values(tmp_path: Path, capsys, as_json: bool) -> None:
    args = ["inspect", "--root", str(tmp_path), "--timeframe", "M1", "--symbol", "PRIVATE_VALUE"]
    assert cli.main(args + (["--json"] if as_json else [])) == 2
    out, err = capsys.readouterr()
    assert "PRIVATE_VALUE" not in out + err
    if as_json:
        assert not err and json.loads(out)["error"]["code"] == "invalid_argument"
    else:
        assert not out and "invalid_argument" in err


def test_missing_store_does_not_fall_back_to_staging_or_create_directories(
    tmp_path: Path, capsys,
) -> None:
    root = tmp_path / "absent"
    assert inspect(root, capsys, "--timeframe", "M1", code=6)["error"]["code"] == "manifest_invalid"
    assert not root.exists()
    stage(root, bars(1))
    before = snapshot(root)
    assert inspect(root, capsys, "--timeframe", "M1", code=6)["error"]["code"] == "manifest_invalid"
    assert snapshot(root) == before


@pytest.mark.parametrize("case,error", [
    ("empty", "manifest_invalid"), ("duplicate_key", "manifest_invalid"),
    ("outside_window", "file_integrity"), ("revision", "file_integrity"),
    ("malformed_revision_path", "file_integrity"),
])
def test_corrupt_snapshot_never_returns_partial_rows(
    tmp_path: Path, capsys, case: str, error: str,
) -> None:
    commit(tmp_path, [bar(BASE), bar(FEB)])
    dataset = paths(tmp_path)
    if case == "empty":
        empty = build_manifest(
            source=dataset.source, symbol=dataset.symbol, timeframe="M1", months=[],
            revision_files=[], manifest_revision=2, created_at="2026-02-01T00:00:00Z",
            last_command="import", writer={},
        )
        write_manifest_atomic(dataset.dataset_dir, empty)
    elif case == "duplicate_key":
        raw = dataset.manifest_path.read_bytes()
        dataset.manifest_path.write_bytes(b'{"manifest_revision":2,' + raw[1:])
    elif case == "outside_window":
        (dataset.dataset_dir / "v1/2026/2026-02.g0001.parquet").write_bytes(b"broken")
    else:
        commit(tmp_path, [bar(FEB, close=2010.0)])
        if case == "revision":
            next(dataset.revisions_dir.glob("*.json")).write_bytes(b"broken")
        else:
            manifest = json.loads(dataset.manifest_path.read_bytes())
            manifest["revision_files"][0]["path"] = "revisions/bad\0name.json"
            dataset.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    before = snapshot(tmp_path)
    result = inspect(
        tmp_path, capsys, "--timeframe", "M1", "--limit", "1", "--to", "2026-02-01T00:00:00Z",
        code=6,
    )
    assert result["error"]["code"] == error
    assert snapshot(tmp_path) == before


def test_invalid_bar_keeps_exit_four(tmp_path: Path, capsys) -> None:
    commit(tmp_path, bars(1))
    path = next(paths(tmp_path).dataset_dir.rglob("*.parquet"))
    table = pq.read_table(path)
    index = table.schema.get_field_index("close")
    pq.write_table(table.set_column(index, table.field(index), pa.array([-1.0])), path)
    result = inspect(tmp_path, capsys, "--timeframe", "M1", code=4)
    assert result["error"]["code"] == "invalid_bar"


def test_loss_of_file_access_during_validation_is_a_store_failure(
    tmp_path: Path, capsys, monkeypatch,
) -> None:
    commit(tmp_path, bars(1))

    def lost_access(path):
        raise PermissionError(str(path))

    monkeypatch.setattr(store, "sha256_file", lost_access)
    result = inspect(tmp_path, capsys, "--timeframe", "M1", code=6)
    assert result["error"]["code"] == "store_io"
    assert tmp_path.name not in str(result["error"])
