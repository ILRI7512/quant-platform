"""Bind a verified history record to a validated read-only Store snapshot."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import quant_runtime.data.store as store_module
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality import build_quality_report
from quant_runtime.data.quality_binding import check_quality_binding, read_evidence
from quant_runtime.data.quality_reports import persist_quality_report, quality_content_hash
from quant_runtime.data.store_manifest import build_manifest, write_manifest_atomic

from store_helpers import BASE, MONTH_MS, bar, bars, paths
from test_data_quality import directory_snapshot, snapshot
from test_data_quality_reports import (
    base_store,
    canonical_sha,
    import_bars,
    persist,
    verified_calendar,
)


def test_same_generation_new_manifest(tmp_path: Path) -> None:
    root, rows = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)
    report = persist(root, calendar, rows)
    store = paths(root)
    before = store.manifest_path.read_bytes()
    store.manifest_path.write_bytes(before + b"\n")
    result = check_quality_binding(store, report["report_id"], calendar=calendar)
    binding = result["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["manifest_hash_changed"]
    assert binding["recorded"]["manifest_hash"] == hashlib.sha256(before).hexdigest()
    for key in ("generation", "manifest_revision", "store_content_hash", "months"):
        assert binding["recorded"][key] == binding["observed"][key]


@pytest.mark.parametrize("broken", ["parquet", "row", "revision"])
def test_broken_reference(tmp_path: Path, broken: str) -> None:
    root, rows = base_store(tmp_path, count=5)
    import_bars(root, [bar(BASE, close=2010)])
    store = paths(root)
    report = persist(root, None, rows)
    manifest = json.loads(store.manifest_path.read_bytes())
    if broken == "revision":
        target = store.file_path(manifest["revision_files"][0]["path"])
        target.write_bytes(target.read_bytes() + b"\n")
    else:
        target = store.file_path(manifest["months"][0]["path"])
        if broken == "row":
            table = pq.read_table(target)
            field = table.schema.field("open")
            invalid = pa.array([-1.0] * table.num_rows, type=field.type)
            index = table.schema.get_field_index("open")
            pq.write_table(table.set_column(index, field, invalid), target)
        else:
            target.write_bytes(b"broken")
    before = snapshot(tmp_path), directory_snapshot(tmp_path)
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.exit_code == 6
    assert (snapshot(tmp_path), directory_snapshot(tmp_path)) == before


def test_revision_with_out_of_range_volume_is_a_file_error(tmp_path: Path) -> None:
    root, rows = base_store(tmp_path, count=5)
    import_bars(root, [bar(BASE, close=2010)])
    store = paths(root)
    report = persist(root, None, rows)
    manifest = json.loads(store.manifest_path.read_bytes())
    reference = manifest["revision_files"][0]
    path = store.file_path(reference["path"])
    revision = json.loads(path.read_bytes())
    revision["entries"][0]["old_bar"]["tick_volume"] = 1 << 65
    path.write_bytes(json.dumps(revision).encode())
    reference["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    store.manifest_path.write_bytes(json.dumps(manifest).encode())
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.code is DataErrorCode.FILE_INTEGRITY
    assert error.value.exit_code == 6


def test_binding_during_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, rows = base_store(tmp_path, count=5)
    store = paths(root)
    report = persist(root, None, rows)
    before = store.manifest_path.read_bytes()
    read = store_module.read_parquet_file
    committed = False
    after_write = None

    def read_and_commit(path: Path, **kwargs):
        nonlocal committed, after_write
        result = read(path, **kwargs)
        if not committed:
            committed = True
            import_bars(root, [bar(BASE, close=2010)])
            after_write = snapshot(tmp_path), directory_snapshot(tmp_path)
        return result

    monkeypatch.setattr(store_module, "read_parquet_file", read_and_commit)
    first = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert first["state"] == "MATCH"
    assert first["observed"]["generation"] == 1
    assert first["observed"]["manifest_hash"] == hashlib.sha256(before).hexdigest()
    assert first["observed"]["months"] == report["quality_report"]["inputs"]["months"]
    assert first["observed"]["revision_files"] == []

    second = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert second["state"] == "STALE"
    assert second["observed"]["generation"] == 2
    assert second["observed"]["revision_files"][0]["entries"] == 1
    assert second["reasons"] == [
        "generation_changed",
        "manifest_revision_changed",
        "manifest_hash_changed",
        "store_content_hash_changed",
        "months_changed",
        "revision_files_changed",
    ]
    assert (snapshot(tmp_path), directory_snapshot(tmp_path)) == after_write


def test_relocated_store_preserves_report_scope(tmp_path: Path) -> None:
    root, rows = base_store(tmp_path, count=5)
    report = persist(root, None, rows[1:4])
    relocated = root.rename(tmp_path / "relocated")
    before = snapshot(tmp_path), directory_snapshot(tmp_path)
    result = check_quality_binding(paths(relocated), report["report_id"])
    assert "ok" not in result
    assert result["report_id"] == report["report_id"]
    assert result["report_valid"] is True
    assert result["reported_quality_status"] == "UNKNOWN"
    assert result["requested_range"] == report["record"]["requested_range"]
    binding = result["quality_binding"]
    assert binding["state"] == "MATCH"
    assert binding["reasons"] == []
    assert (snapshot(tmp_path), directory_snapshot(tmp_path)) == before


@pytest.mark.parametrize("empty", [False, True])
def test_missing_or_empty_store_is_unverifiable(tmp_path: Path, empty: bool) -> None:
    store = paths(tmp_path / "data")
    if empty:
        manifest = build_manifest(
            source=store.source, symbol=store.symbol, timeframe=store.timeframe,
            months=(), revision_files=(), manifest_revision=1,
            created_at="2026-01-01T00:00:00.000Z", last_command="test", writer={},
        )
        write_manifest_atomic(store.dataset_dir, manifest)
        assert read_evidence(store)["generation"] == 0
    else:
        assert read_evidence(store) is None
    report = persist(store.root, None, bars(5))
    before = snapshot(tmp_path), directory_snapshot(tmp_path)
    result = check_quality_binding(store, report["report_id"])
    assert result["reported_quality_status"] == "INCOMPLETE"
    binding = result["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert ("primary_empty" if empty else "primary_missing") in binding["reasons"]
    assert binding["observed"]["generation"] == (0 if empty else None)
    assert (snapshot(tmp_path), directory_snapshot(tmp_path)) == before


@pytest.mark.parametrize("timeframe", ["M5", "../M1"])
def test_wrong_caller_identity_is_an_argument_error(tmp_path: Path, timeframe: str) -> None:
    root, rows = base_store(tmp_path, count=5)
    report = persist(root, None, rows)
    with pytest.raises(DataError) as error:
        check_quality_binding(paths(root, timeframe), report["report_id"])
    assert error.value.code is DataErrorCode.INVALID_ARGUMENT


def test_misplaced_empty_manifest_is_an_error(tmp_path: Path) -> None:
    root, rows = base_store(tmp_path, count=5)
    store = paths(root)
    report = persist(root, None, rows)
    manifest = build_manifest(
        source=store.source, symbol=store.symbol, timeframe="M5",
        months=(), revision_files=(), manifest_revision=1,
        created_at="2026-01-01T00:00:00.000Z", last_command="test", writer={},
    )
    write_manifest_atomic(store.dataset_dir, manifest)
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.code is DataErrorCode.MANIFEST_INVALID


def test_manifest_read_error_is_not_an_absent_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, rows = base_store(tmp_path, count=5)
    report = persist(root, None, rows)
    store = paths(root)
    read = Path.read_bytes

    def deny_manifest(path: Path) -> bytes:
        if path == store.manifest_path:
            raise PermissionError
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", deny_manifest)
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.exit_code == 6


@pytest.mark.parametrize(
    ("section", "key"),
    [
        ("dataset", "manifest_revision"),
        ("dataset", "files"),
        ("inputs", "months"),
        ("inputs", "revision_files"),
        ("inputs", "store_content_hash"),
    ],
)
def test_missing_historical_evidence_is_not_backfilled(
    tmp_path: Path, section: str, key: str,
) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    del quality[section][key]
    report = persist_quality_report(store, quality)
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["reasons"] == ["primary_evidence_missing"]


def test_incomplete_month_evidence_does_not_imply_a_file_change(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    del quality["inputs"]["months"][0]["sha256"]
    report = persist_quality_report(store, quality)
    store.manifest_path.write_bytes(store.manifest_path.read_bytes() + b"\n")
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["reasons"] == ["manifest_hash_changed", "primary_evidence_missing"]
    assert "sha256" not in binding["recorded"]["months"][0]


def test_dataset_months_retain_change_without_file_details(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    del quality["inputs"]["months"]
    del quality["dataset"]["files"]
    report = persist_quality_report(store, quality)
    first = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert first["reasons"] == ["primary_evidence_missing"]
    import_bars(root, [bar(BASE + MONTH_MS)])
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert "primary_evidence_missing" in binding["reasons"]
    assert "months_changed" in binding["reasons"]
    assert binding["recorded"]["months"] is None
    assert binding["recorded"]["files"] is None


@pytest.mark.parametrize(
    ("remaining", "names"),
    [
        ("files", ["2026-02"]), ("inputs", ["2026-02"]),
        ("files", "2026-01"), ("neither", ["2026-13"]), ("neither", [False]),
        ("neither", ["2026-01", "2026-01"]),
    ],
)
def test_month_names_are_checked_independently(
    tmp_path: Path, remaining: str, names: object,
) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    if remaining != "files":
        del quality["dataset"]["files"]
    if remaining != "inputs":
        del quality["inputs"]["months"]
    quality["dataset"]["months"] = names
    report = persist_quality_report(store, quality)
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize("conflict", ["path", "generation", "rows_total", "length"])
def test_partial_file_evidence_cannot_hide_conflicts(tmp_path: Path, conflict: str) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    dataset = quality["dataset"]
    del dataset["months"], dataset["files"][0]["sha256"]
    del quality["inputs"]["months"][0]["bytes"]
    if conflict == "length":
        dataset["files"].append(dict(dataset["files"][0], month="2026-02"))
    elif conflict == "rows_total":
        dataset["rows_total"] += 1
    elif conflict == "generation":
        dataset["files"][0]["generation"] += 1
    else:
        dataset["files"][0]["path"] = "other.parquet"
    report = persist_quality_report(store, quality)
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize("partial", [False, True])
def test_missing_dataset_keeps_nonempty_file_evidence(tmp_path: Path, partial: bool) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    import_bars(root, [bar(BASE, close=2010)])
    quality = build_quality_report(store)
    del quality["dataset"]
    if partial:
        del quality["inputs"]["months"][0]["sha256"]
        del quality["inputs"]["revision_files"][0]["sha256"]
    report = persist_quality_report(store, quality)
    before = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert before["reasons"] == ["primary_evidence_missing"]
    import_bars(root, [bar(BASE, close=2011), bar(BASE + MONTH_MS)])
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert {"months_changed", "revision_files_changed"} <= set(binding["reasons"])


@pytest.mark.parametrize(
    ("field", "value", "possible"),
    [("rows", 1, False), ("rows", 5, False), ("rows", 6, True),
     ("generation", 9, False), ("generation", 1, True)],
)
def test_partial_months_constrain_totals(
    tmp_path: Path, field: str, value: int, possible: bool,
) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    import_bars(root, [bar(BASE + MONTH_MS)])
    quality = build_quality_report(store)
    dataset = quality["dataset"]
    del dataset["files"][1][field]
    if field == "rows":
        del quality["inputs"]["months"][1]["rows"]
        dataset["rows_total"] = value
    else:
        dataset["files"][0]["generation"] = value
    report = persist_quality_report(store, quality)
    if possible:
        binding = check_quality_binding(store, report["report_id"])["quality_binding"]
        assert binding["state"] == "UNVERIFIABLE"
        assert "primary_evidence_missing" in binding["reasons"]
    else:
        with pytest.raises(DataError) as error:
            check_quality_binding(store, report["report_id"])
        assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID
        assert error.value.exit_code == 6


def test_missing_primary_generation_retains_auxiliary_change(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    import_bars(root, bars(1, timeframe="M5"), "M5")
    quality = build_quality_report(store, cross_timeframes=["M5"])
    del quality["dataset"]["generation"]
    report = persist_quality_report(store, quality, cross_timeframes=["M5"])
    import_bars(root, bars(2, timeframe="M5"), "M5")
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert {"auxiliary_inputs_changed", "primary_evidence_missing"} <= set(binding["reasons"])
    observed = binding["observed"]["auxiliary_inputs"]
    assert [(item["timeframe"], item["generation"]) for item in observed] == [("M5", 2)]


def test_previously_missing_store_does_not_imply_a_file_change(tmp_path: Path) -> None:
    store = paths(tmp_path / "data")
    report = persist(store.root, None, bars(5))
    import_bars(store.root, bars(5))
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert binding["reasons"] == ["primary_evidence_missing"]
    assert binding["recorded"]["generation"] is None


@pytest.mark.parametrize("change", ["additional_revision", "known_field"])
def test_incomplete_revision_keeps_known_differences(tmp_path: Path, change: str) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    import_bars(root, [bar(BASE, close=2010)])
    quality = build_quality_report(store)
    reference = quality["inputs"]["revision_files"][0]
    del reference["sha256"]
    if change == "known_field":
        reference["entries"] += 1
    report = persist_quality_report(store, quality)
    if change == "additional_revision":
        import_bars(root, [bar(BASE, close=2011)])
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert "primary_evidence_missing" in binding["reasons"]
    assert "revision_files_changed" in binding["reasons"]


def test_canonical_millisecond_range_round_trips(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    # In this range a float timestamp multiplied by 1000 can round down by 1 ms.
    start = 1_073_741_824_001
    quality = build_quality_report(store, requested_from=start, requested_to=BASE)
    report = persist_quality_report(store, quality)
    result = check_quality_binding(store, report["report_id"])
    assert result["requested_range"]["from"] == "2004-01-10T13:37:04.001Z"
    assert result["requested_range"]["from_ms"] == start
    assert result["quality_binding"]["state"] == "MATCH"


@pytest.mark.parametrize("side", ["from", "to"])
def test_requested_ms_must_be_representable_without_iso(tmp_path: Path, side: str) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    del quality["requested"]["from"], quality["requested"]["to"]
    del quality["coverage"]["requested_from"], quality["coverage"]["requested_to"]
    quality["requested"][side + "_ms"] = BASE * 1_000_000
    with pytest.raises(DataError) as error:
        persist_quality_report(store, quality)
    assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize("side", ["from", "to"])
def test_explicit_coverage_request_agrees_when_iso_omitted(tmp_path: Path, side: str) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store, requested_from=BASE, requested_to=BASE + 60_000)
    del quality["requested"][side]
    quality["coverage"]["requested_" + side] = "2026-01-01T00:02:00.000Z"
    with pytest.raises(DataError) as error:
        persist_quality_report(store, quality)
    assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID


def test_implicit_coverage_does_not_require_an_explicit_request(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store, requested_from=BASE)
    del quality["requested"]["from"], quality["requested"]["to"]
    report = persist_quality_report(store, quality)
    result = check_quality_binding(store, report["report_id"])
    assert result["quality_binding"]["state"] == "MATCH"
    assert result["requested_range"]["to_ms"] is None


@pytest.mark.parametrize("missing", ["dataset", "inputs"])
def test_partial_content_hash_keeps_known_change(tmp_path: Path, missing: str) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    del quality[missing]["store_content_hash"]
    report = persist_quality_report(store, quality)
    import_bars(root, [bar(BASE, close=2010)])
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "UNVERIFIABLE"
    assert "primary_evidence_missing" in binding["reasons"]
    assert "store_content_hash_changed" in binding["reasons"]
    if missing == "inputs":
        assert binding["recorded"]["store_content_hash"] is None


def test_mismatched_revision_order_is_visible(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    import_bars(root, [bar(BASE, close=2010)])
    import_bars(root, [bar(BASE, close=2011)])
    quality = build_quality_report(store)
    quality["inputs"]["revision_files"].reverse()
    report = persist_quality_report(store, quality)
    binding = check_quality_binding(store, report["report_id"])["quality_binding"]
    assert binding["state"] == "STALE"
    assert binding["reasons"] == ["revision_files_changed"]
    assert binding["recorded"]["manifest_hash"] == binding["observed"]["manifest_hash"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timeframe", "M5"), ("manifest_revision", True),
        ("store_content_hash", "sha256:" + "0" * 64),
        ("rows_total", 0), ("rows_total", 5.0),
        ("first_timestamp", "2026-01-01T00:01:00.000Z"),
        ("last_timestamp", "2026-01-01T00:01:00.000Z"),
    ],
)
def test_contradictory_report_dataset_is_invalid(
    tmp_path: Path, field: str, value: object,
) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    quality["dataset"][field] = value
    report = persist_quality_report(store, quality)
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize("invalid", ["b" * 64, 123])
def test_invalid_historical_store_hash_is_a_report_error(tmp_path: Path, invalid: object) -> None:
    root, _ = base_store(tmp_path, count=5)
    store = paths(root)
    quality = build_quality_report(store)
    quality["dataset"]["store_content_hash"] = invalid
    quality["inputs"]["store_content_hash"] = invalid
    report = persist_quality_report(store, quality)
    with pytest.raises(DataError) as error:
        check_quality_binding(store, report["report_id"])
    assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize("invalid", [True, 1.0])
@pytest.mark.parametrize("field", [
    "generation", "aux_generation", "input_schema_version", "fingerprint_schema_version",
    "report_schema_version", "nested_schema_version",
])
def test_report_requires_integer_evidence(
    tmp_path: Path, invalid: object, field: str,
) -> None:
    root, rows = base_store(tmp_path, count=5)
    cross = field == "aux_generation"
    if cross:
        import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    original = persist(root, None, rows, cross_timeframes=["M5"] if cross else [])
    record = original["record"]
    fingerprint = record["fingerprint"]
    if cross:
        fingerprint["input"]["auxiliary_inputs"][0]["generation"] = invalid
    elif field == "fingerprint_schema_version":
        fingerprint[field] = invalid
    elif field == "report_schema_version":
        record[field] = invalid
    elif field == "nested_schema_version":
        record["quality_report"]["report_schema_version"] = invalid
        fingerprint["quality_content_hash"] = quality_content_hash(record["quality_report"])
    else:
        fingerprint["input"][field] = invalid
    record["report_id"] = canonical_sha(record["fingerprint"])
    del record["report_hash"]
    record["report_hash"] = canonical_sha(record)
    path = Path(original["path"]).with_name(record["report_id"] + ".json")
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(DataError) as error:
        check_quality_binding(paths(root), record["report_id"])
    assert error.value.code is DataErrorCode.QUALITY_REPORT_INVALID
