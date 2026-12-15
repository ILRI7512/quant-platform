"""Raw JSON types and binary encoding limits on synthetic staging and Store inputs."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from quant_runtime.data.contract import (
    Bar, bar_content_hex, bar_from_json_dict, dataset_content_hash, validate_bar,
)
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality import build_quality_report
from quant_runtime.data.store import verify_dataset
from quant_runtime.data.store_maintenance import inspect_recovery, inspect_store

from store_helpers import BASE, bar, bars, paths, raw_staging
from test_data_early_history import snapshot
from test_data_quality_reports import import_bars, persist, verified_calendar
from test_data_store_cli import base_args, run

SRC = Path(__file__).resolve().parents[1] / "src"
NON_BOOLEANS = [None, 0, "", [], {}, 1, "false"]
OUT_OF_RANGE = [
    ("tick_volume", 2**63),
    ("real_volume", 2**63),
    ("spread_points", 2**31),
    pytest.param("open", 10**500, id="open-overflow"),
]
ALIASES = (
    "previous", "new", "previous_hash", "new_hash", "timestamp", "fields",
    "previous_ingest_time", "new_ingest_time",
)


def _dry_run(root: Path, capsys, field: str, value: object, *, header: bool = False):
    # Match the former coercion so a bad digest cannot explain a rejection.
    item = replace(bar(BASE), synthetic=field == "synthetic" and bool(value))
    staging = raw_staging(root, [item])
    lines = [json.loads(line) for line in staging.read_bytes().splitlines()]
    lines[0 if header else 1][field] = value
    staging.write_bytes(b"".join(json.dumps(line).encode() + b"\n" for line in lines))
    before = snapshot(root)
    result = run(capsys, "import", *base_args(root), "--staging", str(staging), "--dry-run")
    assert snapshot(root) == before
    assert not paths(root).dataset_dir.exists()
    return result


@pytest.mark.parametrize("value", NON_BOOLEANS)
def test_staging_rejects_non_boolean_before_coercion(tmp_path: Path, capsys, value) -> None:
    code, result = _dry_run(tmp_path, capsys, "synthetic", value)
    assert code == 6 and result["error"]["code"] == "staging_incomplete"
    assert "synthetic" in result["error"]["message"]


@pytest.mark.parametrize("index", [0, 1, 2], ids=["header", "bar", "footer"])
@pytest.mark.parametrize("damage", ["integer-limit", "null", "nesting-limit"])
def test_staging_json_failure_is_structured_and_read_only(tmp_path, capsys, index, damage):
    staging = raw_staging(tmp_path, [bar(BASE)])
    lines = staging.read_bytes().splitlines()
    if damage == "null":
        lines[index] = b"null"
    else:
        if damage == "integer-limit":
            limit = sys.get_int_max_str_digits()
            if not limit:
                pytest.skip("Python JSON integer conversion limit disabled")
            invalid = b"1" + b"0" * limit
        else:
            # The JSON accelerator can have a different limit from Python frames.
            depth = 4096
            invalid = b"[" * depth + b"]" * depth
        marker = b'"open":2000.0' if index == 1 else b'"bars":1'
        assert marker in lines[index]
        lines[index] = lines[index].replace(marker, marker.split(b":")[0] + b":" + invalid)
    staging.write_bytes(b"\n".join(lines) + b"\n")
    before = snapshot(tmp_path)
    code, result = run(capsys, "import", *base_args(tmp_path), "--staging", str(staging), "--dry-run")
    assert code == 6 and result["error"]["code"] == "staging_incomplete"
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(("index", "field"), [
    (1, b'"synthetic":null,'), (1, b'"synthe\\u0074ic":true,'),
    (1, b'"schema_version":true,'), (0, b'"schema_version":true,'), (1, b'\xff'),
])
def test_staging_does_not_lose_invalid_values_before_validation(tmp_path, capsys, index, field):
    staging = raw_staging(tmp_path, [bar(BASE)])
    lines = staging.read_bytes().splitlines()
    lines[index] = lines[index].replace(b"{", b"{" + field, 1)
    staging.write_bytes(b"\n".join(lines) + b"\n")
    before = snapshot(tmp_path)
    code, result = run(capsys, "import", *base_args(tmp_path), "--staging", str(staging), "--dry-run")
    assert code == 6 and result["error"]["code"] == "staging_incomplete"
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("value", [False, True])
def test_boolean_round_trip_and_authoritative_admission(tmp_path: Path, capsys, value) -> None:
    item = replace(bar(BASE), synthetic=value)
    assert bar_from_json_dict(item.to_json_dict()).synthetic is value
    code, result = _dry_run(tmp_path, capsys, "synthetic", value)
    if value:
        assert code == 4 and result["error"]["code"] == "invalid_bar"
    else:
        assert code == 0 and result["import"]["status"] == "dry_run"


@pytest.mark.parametrize("version", [True, 1.0])
def test_staging_version_must_be_integer(tmp_path: Path, capsys, version) -> None:
    code, result = _dry_run(tmp_path, capsys, "schema_version", version, header=True)
    assert code == 4 and result["error"]["code"] == "schema_mismatch"
    code, result = _dry_run(tmp_path, capsys, "schema_version", version)
    assert code == 6 and result["error"]["code"] == "staging_incomplete"
    with pytest.raises(DataError) as error:
        validate_bar(replace(bar(BASE), schema_version=version))
    assert error.value.code is DataErrorCode.SCHEMA_MISMATCH


@pytest.mark.parametrize(("field", "value"), OUT_OF_RANGE)
def test_staging_rejects_overflow_before_hashing(tmp_path: Path, capsys, field, value) -> None:
    code, result = _dry_run(tmp_path, capsys, field, value)
    assert code == 6 and result["error"]["code"] == "staging_incomplete"
    assert field in result["error"]["message"]
    with pytest.raises(DataError) as error:
        bar_from_json_dict({**bar(BASE).to_json_dict(), field: value})
    assert error.value.code is DataErrorCode.INVALID_BAR


@contextmanager
def _revision(root: Path, *, original: Bar | None = None) -> Iterator[dict]:
    """Only mutate a fresh fixture. Refresh the SHA so validation reaches the rows."""
    items = bars(5)
    if original is not None:
        items[0] = original
    import_bars(root, items)
    import_bars(root, [replace(bar(BASE), tick_volume=123)])
    store = paths(root)
    manifest = json.loads(store.manifest_path.read_bytes())
    ref, = manifest["revision_files"]
    path = store.file_path(ref["path"])
    payload = json.loads(path.read_bytes())
    yield payload
    path.write_bytes(json.dumps(payload).encode())
    ref["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    store.manifest_path.write_bytes(json.dumps(manifest).encode())


def _edit_row(payload: dict, side: str, field: str, value: object) -> None:
    entry, = payload["entries"]
    alias = "previous" if side == "old" else "new"
    key = f"{side}_bar"
    entry[key][field] = value
    entry[alias] = entry[key]
    # Out-of-width numbers have no valid hash. For synthetic flags, reproduce
    # the old logical hash exactly, including both copies of the changed fields.
    if field == "synthetic":
        decoded = bar_from_json_dict({**entry[key], field: bool(value)})
        entry[f"{side}_logical_hash"] = entry[f"{alias}_hash"] = bar_content_hex(decoded)
        entry["fields"] = entry["changed_fields"] = ["tick_volume", "synthetic"]


def _assert_integrity_failure(root: Path) -> None:
    store = paths(root)
    calendar = verified_calendar(root)
    before = snapshot(root)
    with pytest.raises(DataError) as error:
        verify_dataset(store)
    assert error.value.code is DataErrorCode.FILE_INTEGRITY
    report = build_quality_report(store, calendar)
    assert report["status"] == "INVALID"
    assert report["issues"][0]["details"]["code"] == "file_integrity"
    assert snapshot(root) == before


@pytest.mark.parametrize("version", [True, 1.0, "1", 0, 2])
def test_revision_version_requires_supported_integer(tmp_path: Path, version) -> None:
    with _revision(tmp_path) as payload:
        payload["revision_schema_version"] = version
    _assert_integrity_failure(tmp_path)


@pytest.mark.parametrize("side", ["old", "new"])
@pytest.mark.parametrize(("field", "value"), [
    *(("synthetic", value) for value in [True, *NON_BOOLEANS]),
    ("schema_version", True), ("schema_version", 1.0), *OUT_OF_RANGE,
])
def test_revision_checks_both_rows_with_matching_aliases(tmp_path, side, field, value) -> None:
    with _revision(tmp_path) as payload:
        _edit_row(payload, side, field, value)
    _assert_integrity_failure(tmp_path)


@pytest.mark.parametrize(("spread", "expected_hash"), [
    (2**31 - 1, "sha256:d67f78b2c6ee64fbcba5abd3e9c549552f95fe107dc5589fe9a994cf8733a63d"),
    (None, "sha256:0fcec1ff4d322235271e1636444abe019583b51ea0843cc51d469c297dc586d0"),
])
def test_legacy_v1_without_aliases_preserves_hash_and_limits(tmp_path, spread, expected_hash):
    item = replace(bar(BASE), tick_volume=2**63 - 1, real_volume=2**63 - 1, spread_points=spread)
    assert bar_content_hex(bar_from_json_dict(item.to_json_dict())) == expected_hash
    with _revision(tmp_path, original=item) as payload:
        entry, = payload["entries"]
        assert entry["old_logical_hash"] == expected_hash
        for name in ALIASES:
            del entry[name]
    calendar = verified_calendar(tmp_path)
    before = snapshot(tmp_path)
    assert verify_dataset(paths(tmp_path))["status"] == "verified"
    assert build_quality_report(paths(tmp_path), calendar)["status"] == "PASS"
    assert snapshot(tmp_path) == before


def _cli(root: Path, *args: str) -> tuple[int, dict]:
    before = snapshot(root)
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "quant_runtime.data.cli", *args, "--root", str(root), "--json"],
        cwd=root, env={**os.environ, "PYTHONPATH": str(SRC)},
        capture_output=True, text=True, timeout=30,
    )
    assert snapshot(root) == before
    assert "Traceback" not in proc.stderr and proc.stdout.strip(), proc.stderr
    return proc.returncode, json.loads(proc.stdout)


@pytest.mark.parametrize("value", [
    "9999-12-31T23:00:00-01:00", "0001-01-01T00:00:00+01:00",
])
def test_raw_ingest_offset_must_stay_in_utc_calendar(tmp_path, capsys, value):
    code, result = _dry_run(tmp_path, capsys, "ingest_time", value)
    assert code == 6 and result["error"]["code"] == "staging_incomplete"
    with _revision(tmp_path) as payload:
        _edit_row(payload, "old", "ingest_time", value)
        entry, = payload["entries"]
        entry["previous_ingest_time"] = value
    _assert_integrity_failure(tmp_path)


@pytest.mark.parametrize("value", [
    "0001-01-01T00:00:00Z", "4000-01-01T00:00:00Z", "9999-12-31T23:59:59.999Z",
])
def test_ingest_boundaries_do_not_require_a_store_partition(tmp_path, capsys, value):
    code, result = _dry_run(tmp_path, capsys, "ingest_time", value)
    assert code == 0 and result["import"]["status"] == "dry_run"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT date limit")
def test_parquet_month_projection_error_is_structured_only_when_requested(tmp_path):
    from quant_runtime.data.store import _footer_metadata, _table_from_bars, verify_parquet_file

    item = bar(64060588800000)
    metadata = _footer_metadata(
        source=item.source, symbol=item.symbol, timeframe=item.timeframe,
        month="4000-01", generation=1, rows=1, content_hash=dataset_content_hash([item]),
    )
    file = tmp_path / "future.parquet"
    pq.write_table(_table_from_bars([item]).replace_schema_metadata(metadata), file)
    assert verify_parquet_file(file)["status"] == "verified"
    with pytest.raises(DataError) as error:
        verify_parquet_file(file, expected_month="4000-01")
    assert error.value.code == DataErrorCode.FILE_INTEGRITY


def _overflow_column(path, column, value):
    table = pq.read_table(path)
    index = table.schema.get_field_index(column)
    field = table.schema.field(index)
    table = table.set_column(index, field, pa.array([value], type=field.type))
    pq.write_table(table, path)


@pytest.mark.parametrize(("column", "value"), [
    ("timestamp", 2**63 - 1), ("close_time", -(2**63)), ("ingest_time", 2**63 - 1),
])
def test_parquet_timestamp_overflow_is_structured(tmp_path, column, value):
    import_bars(tmp_path, bars(1))
    import_bars(tmp_path, bars(1, timeframe="M5"), "M5")
    store = paths(tmp_path)
    manifest = json.loads(store.manifest_path.read_bytes())
    entry, = manifest["months"]
    file = store.file_path(entry["path"])
    _overflow_column(file, column, value)
    entry["sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
    manifest["file_sha256"] = {entry["path"]: entry["sha256"]}
    manifest["totals"]["bytes"] = manifest["file_bytes"] = entry["bytes"] = file.stat().st_size
    store.manifest_path.write_bytes(json.dumps(manifest).encode())
    code, data = _cli(tmp_path, "verify", "--timeframe", "M1")
    assert code == 6 and data["error"]["code"] == "file_integrity"
    code, report = _cli(tmp_path, "quality", "report", "--timeframe", "M1")
    assert code == 0 and report["status"] == "INVALID"
    code, report = _cli(tmp_path, "quality", "report", "--timeframe", "M5")
    assert code == 0 and report["cross_timeframe"]["reports"][0]["status"] == "UNKNOWN"
    (store.dataset_dir / "manifest.json.tmp.bad").write_bytes(store.manifest_path.read_bytes())
    store.manifest_path.write_bytes(b"{")
    before = snapshot(tmp_path)
    with pytest.raises(DataError) as error:
        inspect_recovery(store)
    assert error.value.code == DataErrorCode.FILE_INTEGRITY and snapshot(tmp_path) == before


def test_parquet_overflow_does_not_grant_orphan_cleanup(tmp_path):
    import_bars(tmp_path, bars(1))
    store = paths(tmp_path)
    source, = store.dataset_dir.rglob("*.parquet")
    orphan = source.with_name("2026-01.g0099.parquet")
    orphan.write_bytes(source.read_bytes())
    _overflow_column(orphan, "timestamp", 2**63 - 1)
    before = snapshot(tmp_path)
    with pytest.raises(DataError) as error:
        inspect_store(store)
    assert error.value.code == DataErrorCode.FILE_INTEGRITY and snapshot(tmp_path) == before


@pytest.mark.parametrize(("start", "end", "ms"), [
    ("9999-12-31T23:00:00-01:00", "9999-12-31T23:01:00-01:00", 253402300800000),
    pytest.param("4000-01-01T00:00:00Z", "4000-01-01T00:01:00Z", 64060588800000,
                 marks=pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT date limit")),
])
def test_unrepresentable_store_month_is_structured(tmp_path, start, end, ms):
    with _revision(tmp_path) as payload:
        entry, = payload["entries"]
        entry["key"][3] = entry["timestamp"] = ms
        for side, alias in (("old", "previous"), ("new", "new")):
            row = entry[side + "_bar"]
            item = replace(bar_from_json_dict(row), timestamp=ms, close_time=ms + 60_000)
            row.update(timestamp=start, close_time=end)
            entry[alias] = row
            entry[side + "_logical_hash"] = entry[alias + "_hash"] = bar_content_hex(item)
    import_bars(tmp_path, bars(1, timeframe="M5"), "M5")
    code, data = _cli(tmp_path, "verify", "--timeframe", "M1")
    assert code == 6 and data["error"]["code"] == "file_integrity"
    code, report = _cli(tmp_path, "quality", "report", "--timeframe", "M1")
    assert code == 0 and report["status"] == "INVALID"
    code, report = _cli(tmp_path, "quality", "report", "--timeframe", "M5")
    assert code == 0 and report["cross_timeframe"]["reports"][0]["status"] == "UNKNOWN"

    root = tmp_path / "incoming"
    staging = raw_staging(root, [bar(BASE)])
    header, row, footer = map(json.loads, staging.read_bytes().splitlines())
    row.update(timestamp=start, close_time=end)
    digest = dataset_content_hash([replace(bar(BASE), timestamp=ms, close_time=ms + 60_000)])
    header["content_hash"] = footer["content_hash"] = digest
    staging.write_text("".join(json.dumps(part) + "\n" for part in (header, row, footer)))
    code, data = _cli(root, "import", "--timeframe", "M1", "--staging", str(staging), "--dry-run")
    assert code == 6 and data["error"]["code"] == "staging_incomplete"


@pytest.mark.parametrize(("field", "value"), [
    ("synthetic", True), ("tick_volume", 2**65), ("spread_points", 2**32),
    pytest.param("open", 10**500, id="open-overflow"),
])
@pytest.mark.parametrize("command", ["verify", "report"])
def test_real_cli_primary_revision_error_is_json(tmp_path, field, value, command) -> None:
    with _revision(tmp_path) as payload:
        _edit_row(payload, "old", field, value)
    if command == "verify":
        code, result = _cli(tmp_path, "verify", "--timeframe", "M1")
        assert code == 6 and result["error"]["code"] == "file_integrity"
    else:
        code, result = _cli(tmp_path, "quality", "report", "--timeframe", "M1")
        assert code == 0 and result["status"] == "INVALID"
        assert result["issues"][0]["details"]["code"] == "file_integrity"


def test_revision_failure_blocks_binding_and_diagnostic(tmp_path: Path) -> None:
    with _revision(tmp_path) as payload:
        report = persist(tmp_path, None, bars(5))
        _edit_row(payload, "new", "synthetic", True)
    for command in (
        ("verify", "--timeframe", "M1", "--quality", "--report-id", report["report_id"]),
        ("quality", "early-history", "--all-timeframes"),
    ):
        code, result = _cli(tmp_path, *command)
        assert code == 6 and result["error"]["code"] == "file_integrity"


@pytest.mark.parametrize("extra", [(), ("--cross-timeframe", "M1"), ("--no-auto-cross",)])
def test_bad_auxiliary_revision_only_affects_selected_pair(tmp_path: Path, extra) -> None:
    with _revision(tmp_path) as payload:
        _edit_row(payload, "new", "real_volume", 2**63)
    import_bars(tmp_path, bars(1, timeframe="M5"), "M5")
    verified_calendar(tmp_path)
    code, report = _cli(
        tmp_path, "quality", "report", "--timeframe", "M5", "--calendar", "calendar.json", *extra,
    )
    assert code == 0 and report["checks"]["store_integrity"] == "passed"
    if extra == ("--no-auto-cross",):
        assert report["status"] == "PASS" and report["cross_timeframe"] is None
        return
    pair, = report["cross_timeframe"]["reports"]
    assert report["status"] == pair["status"] == "UNKNOWN"
    assert pair["compared"] == 0 and pair["reason"]
    issue = next(i for i in report["issues"] if i["code"] == "cross_timeframe_reference_unreadable")
    assert issue["details"] == {"code": "file_integrity", "reference": "M1"}
