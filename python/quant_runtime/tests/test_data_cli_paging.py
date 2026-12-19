"""Exercise hour-sized pages through the CLI and the fake MT5 child."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quant_runtime.data.contract import bar_content_hash, normalize_rates, parse_utc_ms
from quant_runtime.data.store import StorePaths, load_validated_store

from test_data_cli import BASE, payload, rows, run

MINUTE = 60_000


def _minutes(count: int) -> list[dict[str, object]]:
    return [dict(row, time=BASE + i * 60, tick_volume=i + 1) for i, row in enumerate(rows(count))]


def _args(root: Path, command: str, end: str) -> list[str]:
    args = [command, "--json", "--root", str(root), "--timeframe", "M1"]
    args.extend(["--to", f"2024-01-06T{end}:00Z"])
    if command == "backfill":
        args.extend(["--store", "--from", "2024-01-06T00:00:00Z"])
    return args


def _windows(tmp_path: Path) -> list[tuple[int, int]]:
    """Inclusive MT5 request bounds in milliseconds relative to midnight."""
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    ranges = (call["detail"] for call in map(json.loads, calls) if call["name"] == "copy_rates_range")
    return [
        (parse_utc_ms(page["from"]) - BASE * 1000, parse_utc_ms(page["to"]) - BASE * 1000)
        for page in ranges
    ]


def _assert_committed(root: Path, rates: list[dict[str, object]]) -> None:
    store = load_validated_store(StorePaths(root))
    assert store is not None
    expected = normalize_rates(rates, symbol="XAUUSDm", timeframe="M1", ingest_time=BASE * 1000)
    assert list(map(bar_content_hash, store.bars)) == list(map(bar_content_hash, expected))


def _snapshot(root: Path) -> dict[Path, tuple[int, bytes]]:
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("command", ["backfill", "update"])
@pytest.mark.parametrize("options", [
    ["--page-span-hours", "0"],
    ["--page-span-hours", "-1"],
    ["--page-span-hours", "1.5"],
    ["--page-span-hours", "1", "--page-span-days", "7"],
    ["--p", "7", "--page-span-hours", "1"],
])
def test_invalid_spans_fail_before_terminal_or_writes(
    tmp_path: Path, command: str, options: list[str],
) -> None:
    root = tmp_path / "data"
    args = _args(root, command, "01:00")
    if command == "update":
        args.extend(["--from", "2024-01-06T00:00:00Z", "--dry-run"])
    result = run(tmp_path, args + options, {"rates": rows(2)})
    assert result.returncode == 2
    assert not (tmp_path / "calls.log").exists()
    assert not root.exists()


@pytest.mark.parametrize("command, options, days", [
    ("backfill", [], 7),
    ("backfill", ["--page-span-days", "1", "--p", "2"], 2),
    ("update", ["--page-span=1", "--page-span-days", "2"], 2),
    ("update", ["--page-span-", "3"], 3),
])
def test_default_and_existing_day_abbreviations(
    tmp_path: Path, command: str, options: list[str], days: int,
) -> None:
    args = [
        command, "--json", "--root", str(tmp_path / "data"), "--timeframe", "M1",
        "--from", "2024-01-06T00:00:00Z", "--to", "2024-01-13T00:01:00Z",
    ]
    result = run(tmp_path, [*args, *options], {"rates": rows(1)})
    assert result.returncode == 0, result.stderr
    assert _windows(tmp_path)[0] == (0, days * 1440 * MINUTE - 1)


def test_hour_pages_reach_last_h4_open_after_empty_pages(tmp_path: Path) -> None:
    args = [
        "backfill", "--json", "--root", str(tmp_path / "data"), "--timeframe", "H4",
        "--from", "2024-01-06T01:00:00Z", "--to", "2024-01-06T04:00:00Z",
        "--page-span-hours", "1", "--no-range-probe",
    ]
    result = run(tmp_path, args, {"rates": rows(5)[::4]})
    assert result.returncode == 0, result.stdout
    body = payload(result)
    assert body["bars"] == 1
    assert body["empty_pages"] == 3
    assert body["first"] == body["last"] == "2024-01-06T04:00:00.000Z"
    assert all(3_600_000 <= a < b <= 14_400_000 for a, b in _windows(tmp_path))


def test_dense_m1_backfill_needs_smaller_pages(tmp_path: Path) -> None:
    root = tmp_path / "data"
    rates = _minutes(720)
    args = _args(root, "backfill", "11:59")
    for options in ([], ["--page-span-days", "1"]):
        result = run(tmp_path, args + options, {"rates": rates})
        assert result.returncode == 6
        assert payload(result)["error"]["code"] == "child_exit"
        assert "capture limit" in payload(result)["error"]["message"]
        assert not _snapshot(root)

    result = run(tmp_path, args + ["--page-span-hours", "5"], {"rates": rates})
    assert result.returncode == 0, result.stderr
    body = payload(result)
    assert body["pages"] == 3
    assert body["unchanged"] == 2
    assert body["revisions"] == 0
    assert body["bars"] == body["inserted"] == body["store_import"]["inserted"] == 720
    assert _windows(tmp_path) == [
        (0, 719 * MINUTE),  # default
        (0, 719 * MINUTE),  # one day
        (0, 300 * MINUTE - 1),
        (299 * MINUTE, 599 * MINUTE - 1),
        (598 * MINUTE, 719 * MINUTE),
    ]
    _assert_committed(root, rates)


@pytest.mark.parametrize("dry_run", [True, False])
def test_hourly_update_merges_store_overlap_once(tmp_path: Path, dry_run: bool) -> None:
    root = tmp_path / "data"
    rates = _minutes(720)
    seed = run(tmp_path, _args(root, "backfill", "00:02"), {"rates": rates[:3]})
    assert seed.returncode == 0, seed.stderr
    before = _snapshot(root)
    rates[2]["close"] = 2001.5
    args = _args(root, "update", "11:59") + ["--page-span-hours", "6"]
    result = run(tmp_path, args + (["--dry-run"] if dry_run else []), {"rates": rates})
    assert result.returncode == 0, result.stderr
    body = payload(result)
    assert body["authoritative"] is True
    assert body["pages"] == 2
    assert _windows(tmp_path)[1:] == [(MINUTE, 361 * MINUTE - 1), (360 * MINUTE, 719 * MINUTE)]
    assert body["fetched_bars"] == 719
    assert body["inserted"] == 717
    assert body["unchanged"] == body["revisions"] == 1
    assert body["fetch_revisions"] == 0
    if dry_run:
        assert body["wrote"] is False
        assert body["store_import"] is body["staging"] is None
        assert _snapshot(root) == before
    else:
        assert body["store_import"]["revisions"] == 1
        _assert_committed(root, rates)


@pytest.mark.parametrize("command", ["backfill", "update"])
def test_oversized_second_page_never_publishes_first_page(tmp_path: Path, command: str) -> None:
    root = tmp_path / "data"
    rates = _minutes(1440)
    if command == "update":
        seed = run(tmp_path, _args(root, "backfill", "00:02"), {"rates": rates[:3]})
        assert seed.returncode == 0, seed.stderr
    before = _snapshot(root)
    # The first 12 hours fit, but the dense afternoon exceeds the 64 KiB capture.
    args = _args(root, command, "23:59") + ["--page-span-hours", "12"]
    result = run(tmp_path, args, {"rates": rates[:10] + rates[722:]})
    assert result.returncode == 6, result.stderr
    assert payload(result)["error"]["code"] == "child_exit"
    assert "capture limit" in payload(result)["error"]["message"]
    assert len(_windows(tmp_path)) == (3 if command == "update" else 2)
    assert _snapshot(root) == before
