"""Offline replay uses a temporary Store and never consults a default root."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from quant_runtime.data import replay
from quant_runtime.data.contract import parse_utc_ms
from quant_runtime.data.store import import_staging_file
from quant_runtime.data.timeframes import DAY_MS, MINUTE_MS, TIMEFRAME_ORDER, timeframe_ms
from store_helpers import BASE, MONTH_MS, bars, paths, stage


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "quant_runtime.data.replay", *args],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            "QUANT_DATA_ROOT": str(tmp_path / "unexpected"),
            "TMPDIR": str(tmp_path),
            "PYTHONIOENCODING": "utf-16",
        },
        cwd=tmp_path, capture_output=True, timeout=60,
    )


def _payload(result: subprocess.CompletedProcess[bytes]) -> dict:
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert b"\r" not in result.stdout
    envelope = json.loads(result.stdout.decode("utf-8"))
    assert set(envelope) == {"sha256", "payload"}
    assert envelope["sha256"] == hashlib.sha256(envelope["payload"].encode("utf-8")).hexdigest()
    payload = json.loads(envelope["payload"])
    assert set(payload) == {"version", "symbol", "kind", "from", "to", "series"}
    assert payload["version"] == 1 and payload["symbol"] == "XAUUSDm"
    assert set(payload["series"]) == set(TIMEFRAME_ORDER)
    return payload


def test_demo_is_repeatable_and_aggregates_only_complete_buckets(tmp_path: Path) -> None:
    result = _run(tmp_path, "--demo")
    payload = _payload(result)
    assert result.stdout == _run(tmp_path, "--demo").stdout
    assert not list(tmp_path.iterdir())
    start = parse_utc_ms("2026-11-29T00:00:00Z")
    gap = parse_utc_ms("2026-11-30T19:17:00Z")
    end = start + 4 * DAY_MS
    assert (payload["kind"], payload["from"], payload["to"]) == ("demo", start, end)
    minutes = {row[0]: row for row in payload["series"]["M1"]["rows"]}
    for tf in TIMEFRAME_ORDER:
        interval = timeframe_ms(tf)
        series = payload["series"][tf]
        assert set(series) == {"rows", "revision"} and series["revision"] == 1
        rows = series["rows"]
        assert [row[0] for row in rows] == [
            t for t in range(start, end, interval)
            if t + interval <= gap or t >= gap + 3 * MINUTE_MS
        ]
        indices = {"11": 0, "12": 0}
        for t, o, h, low, c, volume, path, index in rows:
            month = "11" if t < start + 2 * DAY_MS else "12"
            assert path == f"v1/2026/2026-{month}.g0001.parquet"
            assert index == indices[month]
            indices[month] += 1
            bucket = [minutes[m] for m in range(t, t + interval, MINUTE_MS)]
            assert (o, h, low, c, volume) == (
                bucket[0][1], max(b[2] for b in bucket), min(b[3] for b in bucket),
                bucket[-1][4], sum(b[5] for b in bucket),
            )
            assert all(price == round(price, 2) for price in (o, h, low, c))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "fixture"
    for tf in TIMEFRAME_ORDER:
        start = BASE + MONTH_MS - 3 * timeframe_ms(tf)
        staged = stage(root, bars(6, timeframe=tf, start=start), tf)
        import_staging_file(staged, root=root, timeframe=tf)
    return root


def _files(root: Path) -> dict:
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def test_window_retains_partition_indices_and_excludes_unclosed_bars(root: Path) -> None:
    before = _files(root)
    result = _run(
        root.parent, "--root", str(root), "--from", "2026-01-31T23:58:00Z",
        "--to", "2026-02-01T08:09:00+08:00",
    )
    payload = _payload(result)
    assert payload["kind"] == "snapshot"
    assert str(root) not in str(payload)
    assert _files(root) == before
    rows = payload["series"]["M1"]["rows"]
    assert [row[7] for row in rows] == [1, 2, 0, 1, 2]
    assert rows[0][6] == "v1/2026/2026-01.g0001.parquet"
    assert rows[2][6] == "v1/2026/2026-02.g0001.parquet"
    assert [row[0] for row in payload["series"]["M5"]["rows"]] == [BASE + MONTH_MS]
    assert all(payload["series"][tf]["rows"] == [] for tf in ("M15", "H1", "H4"))


def test_corrupt_last_timeframe_never_yields_partial_json(root: Path) -> None:
    h4 = paths(root, "H4").file_path("v1/2026/2026-02.g0001.parquet")
    h4.write_bytes(h4.read_bytes()[:-1])
    before = _files(root)
    result = _run(
        root.parent, "--root", str(root), "--from", str(BASE + MONTH_MS),
        "--to", str(BASE + MONTH_MS + DAY_MS),
    )
    assert result.returncode and not result.stdout and result.stderr
    assert _files(root) == before


def _window(root: Path) -> list[str]:
    return ["--root", str(root), "--from", str(BASE), "--to", str(BASE + MONTH_MS)]


def test_accepts_exactly_31_days_and_uses_the_committed_generation(root: Path) -> None:
    first = bars(1, start=BASE + MONTH_MS - 3 * MINUTE_MS)[0]
    revised = replace(first, tick_volume=first.tick_volume + 1)
    import_staging_file(stage(root, [revised]), root=root, timeframe="M1")
    before = _files(root)
    series = _payload(_run(root.parent, *_window(root)))["series"]["M1"]
    assert series["revision"] == 2
    assert series["rows"][0][5:] == [revised.tick_volume, "v1/2026/2026-01.g0002.parquet", 0]
    assert len(series["rows"]) == 3
    assert _files(root) == before


def test_fails_closed_on_concurrent_manifest_change(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    original = Path.read_bytes
    target = paths(root, "M1").manifest_path
    reads = 0

    def read_bytes(path: Path) -> bytes:
        nonlocal reads
        data = original(path)
        if path == target:
            reads += 1
            if reads == 2:
                return data + b"\n"
        return data

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    assert replay.main(_window(root)) == 6
    out, err = capsys.readouterr()
    assert not out and "changed" in err


def test_no_closed_minutes_is_an_error(root: Path, capsys: pytest.CaptureFixture) -> None:
    assert replay.main(["--root", str(root), "--from", str(BASE), "--to", str(BASE + DAY_MS)]) == 4
    out, err = capsys.readouterr()
    assert not out and "M1" in err


def test_tick_volume_must_be_lossless_in_the_browser(root: Path, capsys: pytest.CaptureFixture) -> None:
    first = bars(1, start=BASE + MONTH_MS - 3 * MINUTE_MS)[0]
    staged = stage(root, [replace(first, tick_volume=2**53)])
    import_staging_file(staged, root=root, timeframe="M1")
    assert replay.main(_window(root)) == 4
    out, err = capsys.readouterr()
    assert not out and "volume" in err


@pytest.mark.parametrize("args", [
    [], ["--root", "missing"], ["--demo", "--root", "missing"],
    ["--demo", "--from", "0"], ["--from", "0", "--to", "60000"],
    ["--root", "", "--from", "0", "--to", "60000"],
    ["--root", "https://invalid.example", "--from", "0", "--to", "60000"],
    ["--root", r"\\host\share", "--from", "0", "--to", "60000"],
    ["--root", "missing", "--from", "0", "--to", str(31 * DAY_MS + MINUTE_MS)],
    ["--root", "missing", "--from", "60000", "--to", "60000"],
    ["--root", "missing", "--from", "1", "--to", "60000"],
    ["--root", "missing", "--from", "2026-01-01T00:00", "--to", "60000"],
])
def test_rejects_implicit_or_invalid_window_before_read(
    args: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setattr(Path, "read_bytes", lambda _: pytest.fail("unexpected read"))
    try:
        status = replay.main(args)
    except SystemExit as exc:
        status = exc.code
    assert status == 2
    out, err = capsys.readouterr()
    assert not out and err
