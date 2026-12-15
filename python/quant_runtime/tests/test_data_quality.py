"""A2-3.1 read-only data-quality engine and cross-timeframe checks."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

import pytest

import quant_runtime.data.store as store_module
from quant_runtime.data.calendar import load_calendar
from quant_runtime.data.contract import (
    SOURCE,
    SUPPORTED_SYMBOL,
    Bar,
    parse_utc_ms,
)
from quant_runtime.data.quality import (
    STATUS_INCOMPLETE,
    STATUS_INVALID,
    STATUS_PASS,
    STATUS_UNKNOWN,
    STATUS_WARN,
    _IssueCollector,
    _check_bars,
    build_quality_report,
)
from quant_runtime.data.store import import_staging_file
from quant_runtime.data.timeframes import timeframe_ms

from calendar_helpers import write_calendar
from store_helpers import BASE, bar, bars, paths, stage

SRC = Path(__file__).resolve().parents[1] / "src"


def utc(text: str) -> int:
    return parse_utc_ms(text)


def import_bars(root: Path, items: Sequence[Bar], timeframe: str = "M1") -> None:
    import_staging_file(stage(root, items, timeframe), root=root, timeframe=timeframe)


def verified_calendar(tmp_path: Path):
    return load_calendar(write_calendar(tmp_path))


def m1_to_timeframe(items: Sequence[Bar], timeframe: str) -> list[Bar]:
    group_size = timeframe_ms(timeframe) // timeframe_ms("M1")
    output: list[Bar] = []
    for index in range(0, len(items), group_size):
        group = items[index : index + group_size]
        timestamp = group[0].timestamp
        output.append(
            Bar(
                schema_version=1,
                source=SOURCE,
                symbol=SUPPORTED_SYMBOL,
                timeframe=timeframe,
                timestamp=timestamp,
                close_time=timestamp + timeframe_ms(timeframe),
                open=group[0].open,
                high=max(item.high for item in group),
                low=min(item.low for item in group),
                close=group[-1].close,
                tick_volume=sum(item.tick_volume for item in group),
                real_volume=sum(item.real_volume for item in group),
                spread_points=20,
                synthetic=False,
                ingest_time=timestamp + 5_000,
            )
        )
    return output


def m1_to_m5(items: Sequence[Bar]) -> list[Bar]:
    return m1_to_timeframe(items, "M5")


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)).replace(os.sep, "/"): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def directory_snapshot(root: Path) -> set[str]:
    return {
        str(path.relative_to(root)).replace(os.sep, "/")
        for path in root.rglob("*")
        if path.is_dir()
    }


def test_verified_calendar_and_complete_minutes_is_pass(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(120))
    report = build_quality_report(
        paths(root),
        verified_calendar(tmp_path),
        requested_from=BASE,
        requested_to=BASE + 120 * 60_000,
    )
    assert report["status"] == STATUS_PASS
    assert report["status_semantic"] == "VALID"
    assert report["read_only"] is True
    assert report["bars"] == 120
    assert report["gaps"] == []
    assert report["checks"]["calendar_gap"]["expected_bars"] == 120
    assert report["checks"]["coverage"]["complete"] is True
    assert report["calendar"]["verification_status"] == "VERIFIED"
    assert report["counts"]["errors"] == 0


def test_weekend_closure_is_not_a_data_gap(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(
        root,
        [
            bar(utc("2026-01-02T23:59:00Z")),
            bar(utc("2026-01-05T00:00:00Z")),
        ],
    )
    report = build_quality_report(
        paths(root),
        verified_calendar(tmp_path),
        requested_from=utc("2026-01-03T00:00:00Z"),
        requested_to=utc("2026-01-05T00:00:00Z"),
    )
    assert report["status"] == STATUS_PASS
    assert report["bars"] == 0
    assert report["gaps"] == []
    assert report["checks"]["calendar_gap"]["expected_bars"] == 0


def test_requested_boundaries_are_left_closed_right_open(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(3))
    report = build_quality_report(
        paths(root),
        verified_calendar(tmp_path),
        requested_from=BASE + 60_000,
        requested_to=BASE + 120_000,
    )
    assert report["bars"] == 1
    assert report["status"] == STATUS_PASS
    assert report["requested"]["boundary"] == "[from,to)"


def test_missing_bars_inside_a_session_is_incomplete(tmp_path: Path) -> None:
    root = tmp_path / "data"
    items = bars(120)
    del items[60:70]
    import_bars(root, items)
    report = build_quality_report(
        paths(root),
        verified_calendar(tmp_path),
        requested_from=BASE,
        requested_to=BASE + 120 * 60_000,
    )
    assert report["status"] == STATUS_INCOMPLETE
    gap = report["checks"]["calendar_gap"]
    assert gap["definitive"] is True
    assert gap["expected_bars"] == 120
    assert gap["missing_bars"] == 10
    assert len(report["gaps"]) == 1
    assert report["gaps"][0]["bars"] == 10
    assert "10 expected trading-session bars are missing" in report["reason"]


def test_missing_calendar_never_becomes_pass(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(120))
    report = build_quality_report(paths(root))
    assert report["status"] == STATUS_UNKNOWN
    assert report["status_semantic"] == "UNKNOWN"
    assert report["calendar"]["verification_status"] == "UNAVAILABLE"
    assert report["checks"]["calendar_gap"]["performed"] is False
    assert report["gaps"] == []


@pytest.mark.parametrize(
    "overrides, field, code",
    [
        ({"instrument": "OTHER"}, "instrument_matches", "calendar_instrument_mismatch"),
        ({"effective_to": "2026-01-01"}, "covers_request", "calendar_range_not_covered"),
    ],
)
def test_verified_calendar_must_apply_to_the_whole_request(
    tmp_path: Path, overrides: dict[str, str], field: str, code: str
) -> None:
    root = tmp_path / "data"
    start = utc("2026-01-01T23:58:00Z")
    items = bars(4, start=start)
    import_bars(root, [items[0], items[2], items[3]])
    calendar = load_calendar(write_calendar(tmp_path, **overrides))
    report = build_quality_report(
        paths(root), calendar, requested_from=start, requested_to=items[-1].close_time
    )
    assert report["calendar"]["verified"] is True
    assert report["calendar"][field] is False
    assert report["status"] == STATUS_UNKNOWN
    assert report["checks"]["calendar_gap"]["definitive"] is False
    assert report["gaps"] == []
    assert code in {issue["code"] for issue in report["issues"]}


def test_provisional_calendar_reports_suspected_gap_without_calling_it_definitive(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    items = bars(120)
    del items[60:70]
    import_bars(root, items)
    calendar = load_calendar(
        write_calendar(tmp_path, verification_status="PROVISIONAL")
    )
    report = build_quality_report(
        paths(root),
        calendar,
        requested_from=BASE,
        requested_to=BASE + 120 * 60_000,
    )
    assert report["status"] == STATUS_UNKNOWN
    gap = report["checks"]["calendar_gap"]
    assert gap["definitive"] is False
    assert gap["provisional_missing_bars"] == 10
    assert "provisional_calendar_gap" in {item["code"] for item in report["issues"]}


def test_request_before_committed_history_is_incomplete(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(10))
    report = build_quality_report(
        paths(root),
        verified_calendar(tmp_path),
        requested_from=BASE - 60_000,
        requested_to=BASE + 10 * 60_000,
    )
    assert report["status"] == STATUS_INCOMPLETE
    assert report["coverage"]["reason"] == "requested_range_starts_before_dataset"
    assert report["coverage"]["complete"] is False


def test_request_after_committed_history_is_incomplete(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(10))
    report = build_quality_report(
        paths(root),
        verified_calendar(tmp_path),
        requested_from=BASE,
        requested_to=BASE + 20 * 60_000,
    )
    assert report["status"] == STATUS_INCOMPLETE
    assert report["coverage"]["reason"] == "requested_range_ends_after_dataset"


def test_month_gap_is_incomplete(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, [bar(BASE), bar(BASE + 60_000)])
    march = utc("2026-03-01T00:00:00Z")
    import_bars(root, [bar(march), bar(march + 60_000)])
    report = build_quality_report(paths(root))
    assert report["status"] == STATUS_INCOMPLETE
    assert report["coverage"]["reason"] == "month_gap"
    assert report["coverage"]["month_gaps"]


def test_missing_manifest_is_incomplete(tmp_path: Path) -> None:
    report = build_quality_report(paths(tmp_path / "data"))
    assert report["status"] == STATUS_INCOMPLETE
    assert report["checks"]["store_integrity"] == "missing"
    assert report["dataset"] is None
    assert report["inputs"]["manifest_sha256"] is None


@pytest.mark.parametrize("timeframe", ["M1", "M15"])
def test_empty_manifest_keeps_its_identity(tmp_path: Path, timeframe: str) -> None:
    from quant_runtime.data.store_manifest import build_manifest, write_manifest_atomic

    dataset = paths(tmp_path / "data")
    empty = build_manifest(
        source=dataset.source,
        symbol=dataset.symbol,
        timeframe=timeframe,
        months=(),
        revision_files=(),
        manifest_revision=1,
        created_at="2026-01-01T00:00:00.000Z",
        last_command="test",
        writer={},
    )
    manifest = write_manifest_atomic(dataset.dataset_dir, empty)
    report = build_quality_report(dataset)
    assert report["inputs"]["manifest_sha256"] == hashlib.sha256(
        manifest.read_bytes()
    ).hexdigest()
    if timeframe != dataset.timeframe:
        assert report["status"] == STATUS_INVALID
        assert report["checks"]["store_integrity"] == "failed"
        assert report["dataset"] is None
    else:
        assert report["status"] == STATUS_INCOMPLETE
        assert report["checks"]["store_integrity"] == "empty"
        assert report["dataset"]["generation"] == 0


@pytest.mark.parametrize("raw", [b"{broken", b"\xff"])
def test_unparseable_manifest_keeps_its_digest(tmp_path: Path, raw: bytes) -> None:
    dataset = paths(tmp_path / "data")
    dataset.dataset_dir.mkdir(parents=True)
    dataset.manifest_path.write_bytes(raw)
    report = build_quality_report(dataset)
    assert report["status"] == STATUS_INVALID
    assert report["inputs"]["manifest_sha256"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("field", ["months", "revision_files"])
def test_invalid_manifest_entry_keeps_its_digest(tmp_path: Path, field: str) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(3))
    target = paths(root).manifest_path
    manifest = json.loads(target.read_bytes())
    manifest[field] = [None]
    raw = json.dumps(manifest).encode("utf-8")
    target.write_bytes(raw)
    report = build_quality_report(paths(root))
    assert report["status"] == STATUS_INVALID
    assert report["inputs"]["manifest_sha256"] == hashlib.sha256(raw).hexdigest()


def test_corrupt_parquet_is_invalid(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(3))
    parquet = next(paths(root).dataset_dir.rglob("*.parquet"))
    raw = bytearray(parquet.read_bytes())
    raw[-1] ^= 0xFF
    parquet.write_bytes(bytes(raw))
    report = build_quality_report(paths(root))
    assert report["status"] == STATUS_INVALID
    assert report["checks"]["store_integrity"] == "failed"
    assert report["reason"]


def test_duplicate_unaligned_zero_volume_and_invalid_ohlc_are_detected() -> None:
    issues = _IssueCollector()
    duplicate = [bar(BASE), bar(BASE)]
    result = _check_bars(duplicate, "M1", issues)
    assert result["duplicate_keys"] is False
    assert "duplicate_bar" in {item["code"] for item in issues.issues}

    unaligned = bar(BASE + 30_000)
    unaligned_result = _check_bars([unaligned], "M1", _IssueCollector())
    assert unaligned_result["bar_contract"] is False

    zero = dataclasses.replace(bar(BASE), tick_volume=0)
    zero_result = _check_bars([zero], "M1", _IssueCollector())
    assert zero_result["zero_volume_bars"] == 1

    bad = dataclasses.replace(bar(BASE), high=1990.0, low=2010.0)
    bad_result = _check_bars([bad], "M1", _IssueCollector())
    assert bad_result["bar_contract"] is False


def test_quality_report_inputs_are_auditable_and_json_serializable(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(30))
    calendar_path = write_calendar(tmp_path)
    report = build_quality_report(
        paths(root),
        load_calendar(calendar_path),
        requested_from=BASE,
        requested_to=BASE + 30 * 60_000,
    )
    encoded = json.dumps(report, sort_keys=True)
    assert "manifest_sha256" in encoded
    assert report["inputs"]["manifest_sha256"] == hashlib.sha256(
        paths(root).manifest_path.read_bytes()
    ).hexdigest()
    assert report["inputs"]["calendar_sha256"] == hashlib.sha256(
        calendar_path.read_bytes()
    ).hexdigest()
    assert report["inputs"]["store_content_hash"] == report["dataset"]["store_content_hash"]
    assert report["requested"]["boundary"] == "[from,to)"


@pytest.mark.parametrize("updated", ["M1", "M5"])
def test_quality_manifest_snapshot_survives_concurrent_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, updated: str
) -> None:
    root = tmp_path / "data"
    items = bars(10)
    import_bars(root, items)
    import_bars(root, m1_to_m5(items), "M5")
    primary = paths(root)
    auxiliary = paths(root, "M5")
    before = primary.manifest_path.read_bytes()
    aux_before = auxiliary.manifest_path.read_bytes()
    changing = paths(root, updated)
    read = store_module.read_parquet_file
    committed = False

    def read_and_commit(path: Path, **kwargs):
        nonlocal committed
        result = read(path, **kwargs)
        if not committed and changing.dataset_dir in path.parents:
            committed = True
            # Publish a real next generation after this reader chose its file.
            import_bars(root, bars(1, timeframe=updated, start=BASE + 600_000), updated)
        return result

    monkeypatch.setattr(store_module, "read_parquet_file", read_and_commit)
    report = build_quality_report(primary, cross_timeframes=["M5", "M5"])
    assert committed
    assert json.loads(changing.manifest_path.read_bytes())["generation"] == 2
    assert report["dataset"]["generation"] == 1
    assert report["inputs"]["manifest_sha256"] == hashlib.sha256(before).hexdigest()
    assert report["inputs"]["store_content_hash"] == json.loads(before)["content_hash"]
    checks = report["cross_timeframe"]["reports"]
    assert len(checks) == 2
    for check in checks:
        assert check["status"] == STATUS_PASS
        assert check["auxiliary_input"] == {
            "timeframe": "M5",
            "generation": 1,
            "manifest_hash": hashlib.sha256(aux_before).hexdigest(),
            "store_content_hash": json.loads(aux_before)["content_hash"],
        }


def test_quality_report_does_not_write_or_lock(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(30))
    before = snapshot(root)
    directories_before = directory_snapshot(root)
    assert not paths(root).lock_path.exists()
    build_quality_report(
        paths(root),
        verified_calendar(tmp_path),
        requested_from=BASE,
        requested_to=BASE + 30 * 60_000,
    )
    assert snapshot(root) == before
    assert directory_snapshot(root) == directories_before
    assert not paths(root).lock_path.exists()
    assert not (paths(root).dataset_dir / "quarantine").exists()
    assert not (paths(root).dataset_dir / "audit").exists()
    assert not paths(root).revisions_dir.exists() or not any(paths(root).revisions_dir.iterdir())


def test_early_history_daily_like_prefix_is_reported_as_unknown(tmp_path: Path) -> None:
    root = tmp_path / "data"
    items = [bar(BASE + index * 86_400_000) for index in range(12)]
    import_bars(root, items)
    report = build_quality_report(paths(root))
    early = report["early_history"]
    assert early["daily_like_prefix"] is True
    assert early["prefix_bars"] == 12
    assert early["minute_completeness"] == "UNKNOWN"
    assert early["intersects_requested"] is True
    assert "early_history_daily_like" in {item["code"] for item in report["issues"]}


def test_m1_to_m5_cross_timeframe_consistency_passes(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m1 = bars(120)
    import_bars(root, m1, "M1")
    import_bars(root, m1_to_m5(m1), "M5")
    report = build_quality_report(paths(root, "M1"), cross_timeframes=["M5"])
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["status"] == STATUS_PASS
    assert cross["reports"][0]["compared"] == 24


@pytest.mark.parametrize(
    ("target", "count"),
    [("M5", 120), ("M15", 120), ("H1", 120), ("H4", 240)],
)
def test_m1_aggregates_to_higher_timeframes(
    tmp_path: Path, target: str, count: int
) -> None:
    root = tmp_path / "data"
    m1 = bars(count)
    import_bars(root, m1, "M1")
    import_bars(root, m1_to_timeframe(m1, target), target)
    report = build_quality_report(paths(root, "M1"), cross_timeframes=[target])
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["target_timeframe"] == target
    assert cross["reports"][0]["status"] == STATUS_PASS
    assert cross["reports"][0]["compared"] == count * 60_000 // timeframe_ms(target)


def test_m1_to_m5_cross_timeframe_detects_material_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m1 = bars(120)
    m5 = m1_to_m5(m1)
    m5[0] = dataclasses.replace(m5[0], close=9999.0, high=10001.0)
    import_bars(root, m1, "M1")
    import_bars(root, m5, "M5")
    report = build_quality_report(paths(root, "M1"), cross_timeframes=["M5"])
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["status"] == STATUS_INCOMPLETE
    assert cross["reports"][0]["mismatched"] == 1
    assert cross["reports"][0]["mismatch_ratio"] > 0.01


def test_m1_to_m5_volume_difference_is_only_a_warning(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m1 = bars(120)
    m5 = m1_to_m5(m1)
    m5[0] = dataclasses.replace(m5[0], tick_volume=m5[0].tick_volume + 1)
    import_bars(root, m1, "M1")
    import_bars(root, m5, "M5")
    report = build_quality_report(paths(root, "M1"), cross_timeframes=["M5"])
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["status"] == STATUS_WARN
    assert cross["reports"][0]["volume_mismatches"] == 1


def test_m1_to_m5_spread_difference_is_only_a_warning(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m1 = bars(120)
    m5 = m1_to_m5(m1)
    m5[0] = dataclasses.replace(m5[0], spread_points=25)
    import_bars(root, m1, "M1")
    import_bars(root, m5, "M5")
    report = build_quality_report(paths(root, "M1"), cross_timeframes=["M5"])
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["status"] == STATUS_WARN
    assert cross["reports"][0]["spread_warnings"] == 1


def test_cross_timeframe_is_unknown_when_m1_is_incomplete(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m1 = bars(120)
    del m1[60:70]
    import_bars(root, m1, "M1")
    import_bars(root, m1_to_m5(bars(120)), "M5")
    report = build_quality_report(paths(root, "M1"), cross_timeframes=["M5"])
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["status"] == STATUS_UNKNOWN
    assert cross["reports"][0]["insufficient"] >= 1


def test_cross_timeframe_is_unknown_when_target_store_is_missing(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(120), "M1")
    report = build_quality_report(paths(root, "M1"), cross_timeframes=["M5"])
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["status"] == STATUS_UNKNOWN
    assert "missing" in cross["reports"][0]["reason"]
    assert cross["reports"][0]["auxiliary_input"] == {
        "timeframe": "M5",
        "generation": None,
        "manifest_hash": None,
        "store_content_hash": None,
    }


@pytest.mark.parametrize("corrupt", ["manifest", "parquet"])
def test_invalid_auxiliary_retains_only_the_manifest_digest(
    tmp_path: Path, corrupt: str
) -> None:
    root = tmp_path / "data"
    items = bars(10)
    import_bars(root, items)
    import_bars(root, m1_to_m5(items), "M5")
    aux = paths(root)
    if corrupt == "manifest":
        aux.manifest_path.write_bytes(b"not JSON")
    else:
        next(aux.dataset_dir.rglob("*.parquet")).write_bytes(b"corrupt")
    report = build_quality_report(paths(root, "M5"))
    check = report["cross_timeframe"]["reports"][0]
    assert check["status"] == STATUS_UNKNOWN
    assert check["auxiliary_input"] == {
        "timeframe": "M1",
        "manifest_hash": hashlib.sha256(aux.manifest_path.read_bytes()).hexdigest(),
        "generation": None,
        "store_content_hash": None,
    }


def test_high_timeframe_auto_crosses_to_m1(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m1 = bars(120)
    import_bars(root, m1, "M1")
    import_bars(root, m1_to_m5(m1), "M5")
    report = build_quality_report(paths(root, "M5"))
    cross = report["cross_timeframe"]
    assert cross is not None
    assert cross["reports"][0]["target_timeframe"] == "M5"
    assert cross["reports"][0]["reference_timeframe"] == "M1"
    assert cross["reports"][0]["status"] == STATUS_PASS
    raw = paths(root).manifest_path.read_bytes()
    assert cross["reports"][0]["auxiliary_input"] == {
        "timeframe": "M1",
        "generation": 1,
        "manifest_hash": hashlib.sha256(raw).hexdigest(),
        "store_content_hash": json.loads(raw)["content_hash"],
    }


def test_m1_cannot_be_used_as_a_cross_timeframe_target(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(10), "M1")
    from quant_runtime.data.errors import DataError, DataErrorCode

    with pytest.raises(DataError) as excinfo:
        build_quality_report(paths(root, "M1"), cross_timeframes=["M1"])
    assert excinfo.value.code is DataErrorCode.INVALID_ARGUMENT


def test_quality_cli_is_read_only_and_reports_unknown_without_calendar(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(30))
    before = snapshot(root)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "quant_runtime.data.cli",
            "quality",
            "report",
            "--json",
            "--root",
            str(root),
            "--timeframe",
            "M1",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["status"] == STATUS_UNKNOWN
    assert body["read_only"] is True
    assert body["calendar"]["verification_status"] == "UNAVAILABLE"
    assert snapshot(root) == before


def test_quality_cli_accepts_a_verified_calendar_and_stays_read_only(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(120))
    calendar_path = write_calendar(tmp_path)
    before = snapshot(root)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "quant_runtime.data.cli",
            "quality",
            "report",
            "--json",
            "--root",
            str(root),
            "--timeframe",
            "M1",
            "--from",
            "2026-01-01T00:00:00Z",
            "--to",
            "2026-01-01T02:00:00Z",
            "--calendar",
            str(calendar_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["status"] == STATUS_PASS
    assert body["calendar"]["verification_status"] == "VERIFIED"
    assert body["calendar"]["covers_request"] is True
    assert snapshot(root) == before


def test_quality_cli_reports_pending_operator_as_unknown(tmp_path: Path) -> None:
    root = tmp_path / "data"
    import_bars(root, bars(30))
    calendar_path = write_calendar(
        tmp_path,
        verification_status="PENDING_OPERATOR",
        weekly_sessions=[],
        holidays=[],
        effective_from=None,
        effective_to=None,
        source_reference=None,
        retrieved_at=None,
        verification_notes=None,
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "quant_runtime.data.cli",
            "quality",
            "report",
            "--json",
            "--root",
            str(root),
            "--timeframe",
            "M1",
            "--calendar",
            str(calendar_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["status"] == STATUS_UNKNOWN
    assert body["calendar"]["verification_status"] == "PENDING_OPERATOR"
    assert body["checks"]["calendar_gap"]["performed"] is False
