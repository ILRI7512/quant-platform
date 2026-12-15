"""Independent A1-D09 checks on temporary, committed Parquet stores."""

from __future__ import annotations

import hashlib
import json
import stat
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from quant_runtime.data import early_history, store
from quant_runtime.data.contract import Bar, bar_content_hex
from quant_runtime.data.early_history import build_early_history_diagnostic
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import import_staging_file
from quant_runtime.data.store_manifest import Manifest, build_manifest, write_manifest_atomic
from store_helpers import BASE, bar, bars, paths, stage
from test_data_quality_reports import _link_directory

TFS = ["M1", "M5", "M15", "H1", "H4"]
DAY = 86_400_000


def daily(tf: str, start: int = 0, count: int = 5) -> list[Bar]:
    # Different prices and volumes on different days. Only equal opens must agree.
    return [
        replace(bar(BASE + d * DAY, timeframe=tf, close=2001.0 + d), tick_volume=10 + d)
        for d in range(start, start + count)
    ]


def commit(root: Path, items: list[Bar]) -> None:
    tf = items[0].timeframe
    import_staging_file(stage(root, items, tf), root=root, timeframe=tf)


def snapshot(root: Path) -> dict[Path, tuple[int, str | None]]:
    return {
        path: (
            path.stat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None,
        )
        for path in (root, *root.rglob("*"))
    }


def diagnose(root: Path, **kwargs: Any) -> dict[str, Any]:
    before = snapshot(root)
    try:
        return build_early_history_diagnostic(paths(root), **kwargs)
    finally:
        assert snapshot(root) == before


def test_equal_ohlc_and_tick_at_five_daily_opens_marks_all_without_writing(tmp_path: Path) -> None:
    for tf in TFS:
        commit(tmp_path, daily(tf))
    before = snapshot(tmp_path)
    result = diagnose(tmp_path)
    assert result["read_only"] is True
    assert result["minute_completeness"] == "UNKNOWN"
    assert result["joint_result"] == "MATCH"
    assert result["timeframes"] == result["candidate_timeframes"] == TFS
    assert result["matched_timeframes"] == TFS
    assert result["early_history_daily_like"] and result["cooccurrence"]
    assert not result["partial_early_history_daily_like"]
    assert result["common_open_count"] == 5
    assert result["fields_match"] is True
    group, = result["groups"]
    assert group["timeframes"] == TFS
    assert group["sample_count"] == 5
    assert group["intervals_ms"] == [DAY] * 4
    assert group["first_open_time_ms"] == BASE
    assert group["last_open_time_ms"] == BASE + 4 * DAY
    assert group["fields_match"] and group["intersects_requested"]
    for tf in TFS:
        item = result["evidence"][tf]
        dataset = paths(tmp_path, tf)
        file, = dataset.dataset_dir.rglob("*.parquet")
        assert item["manifest_sha256"] == before[dataset.manifest_path][1]
        relative = file.relative_to(dataset.dataset_dir).as_posix()
        assert item["file_sha256"] == {relative: before[file][1]}
        assert item["revision_sha256"] == {}
        assert item["rows"] == 5
        assert item["first_open_time_ms"] == BASE
        assert item["last_open_time_ms"] == BASE + 4 * DAY
        assert item["early_history_daily_like"]


@pytest.mark.parametrize("count", [0, 1, 2, 3, 4])
def test_intraday_data_and_partial_daily_patterns(tmp_path: Path, count: int) -> None:
    for tf in TFS:
        commit(tmp_path, daily(tf) if tf in TFS[:count] else bars(5, timeframe=tf))
    result = diagnose(tmp_path)
    assert result["candidate_timeframes"] == TFS[:count]
    assert result["matched_timeframes"] == (TFS[:count] if count >= 2 else [])
    assert result["joint_result"] == ("UNKNOWN" if count else "NO_MATCH")
    assert result["minute_completeness"] == "UNKNOWN"
    assert not result["early_history_daily_like"]
    assert result["partial_early_history_daily_like"] is (count > 0)
    assert result["cooccurrence"] is (count >= 3)
    assert result["insufficient_timeframes"] == []
    marked = [tf for tf, item in result["evidence"].items() if item["early_history_daily_like"]]
    assert marked == (TFS[:count] if count >= 3 else [])


def test_shifted_groups_have_only_four_common_opens(tmp_path: Path) -> None:
    for tf in TFS:
        commit(tmp_path, daily(tf, start=int(tf in TFS[3:])))
    result = diagnose(tmp_path)
    assert result["common_open_count"] == 4
    assert result["fields_match"] is True
    assert result["joint_result"] == "UNKNOWN"
    assert result["cooccurrence"] and result["partial_early_history_daily_like"]
    assert not result["early_history_daily_like"]
    assert result["candidate_timeframes"] == TFS
    assert [group["timeframes"] for group in result["groups"]] == [TFS[:3], TFS[3:]]
    assert all(len(item["candidates"]) == 1 for item in result["evidence"].values())


def test_adjacent_first_dates_cannot_chain_into_a_five_way_match(tmp_path: Path) -> None:
    for tf, offset in zip(TFS, [0, 0, 1, 2, 2], strict=True):
        commit(tmp_path, daily(tf, start=offset, count=7 - offset))
    result = diagnose(tmp_path)
    assert result["common_open_count"] == 5 and result["fields_match"]
    assert result["joint_result"] == "UNKNOWN" and result["cooccurrence"]
    assert not result["early_history_daily_like"]
    subgroups = [
        group["timeframes"] for group in result["groups"]
        if group["first_open_time_ms"] == BASE + 2 * DAY
    ]
    assert subgroups == [TFS[:3], TFS[2:]]


def test_disjoint_pairs_do_not_establish_cooccurrence(tmp_path: Path) -> None:
    for tf, volume in zip(TFS, [5, 5, 6, 6, 7], strict=True):
        items = daily(tf)
        items[-1] = replace(items[-1], tick_volume=volume)
        commit(tmp_path, items)
    result = diagnose(tmp_path)
    assert result["matched_timeframes"] == TFS[:4]
    assert result["partial_early_history_daily_like"] and not result["cooccurrence"]
    assert result["joint_result"] == "UNKNOWN"


@pytest.mark.parametrize("offset", [1, 2])
def test_shifted_groups_need_five_common_opens_and_first_bars_within_one_day(
    tmp_path: Path, offset: int,
) -> None:
    for tf in TFS:
        commit(tmp_path, daily(tf, count=5 + offset) if tf in TFS[:3] else daily(tf, start=offset))
    result = diagnose(tmp_path)
    assert result["common_open_count"] == 5 and result["fields_match"]
    assert result["joint_result"] == ("MATCH" if offset == 1 else "UNKNOWN")
    full = [group for group in result["groups"] if group["timeframes"] == TFS]
    if offset == 1:
        assert full[0]["first_open_time_ms"] == BASE + DAY
    else:
        assert not full


@pytest.mark.parametrize("field", ["open", "high", "low", "close", "tick_volume"])
def test_even_one_unequal_field_breaks_the_five_way_match(tmp_path: Path, field: str) -> None:
    for tf in TFS:
        items = daily(tf)
        if tf == "M15":
            items[2] = replace(items[2], **{field: getattr(items[2], field) + 1})
        commit(tmp_path, items)
    result = diagnose(tmp_path)
    assert result["candidate_timeframes"] == TFS
    assert result["fields_match"] is False
    assert result["matched_timeframes"] == ["M1", "M5", "H1", "H4"]
    assert result["joint_result"] == "UNKNOWN"
    assert result["partial_early_history_daily_like"] and result["cooccurrence"]


@pytest.mark.parametrize("prefix_size", [15, 16])
def test_last_allowed_five_bar_window_and_first_excluded_window(
    tmp_path: Path, prefix_size: int,
) -> None:
    for tf in TFS:
        commit(tmp_path, bars(prefix_size, timeframe=tf) + daily(tf, start=30))
    result = diagnose(tmp_path)
    assert result["joint_result"] == ("MATCH" if prefix_size == 15 else "NO_MATCH")
    for item in result["evidence"].values():
        assert item["rows"] == prefix_size + 5 and item["sample_count"] == 20
        assert item["last_open_time_ms"] == BASE + 34 * DAY
        assert len(item["file_sha256"]) == 2


def test_strict_daily_spacing_and_consecutive_rows_are_both_required(tmp_path: Path) -> None:
    for tf in TFS:
        items = daily(tf)
        if tf == "H1":
            items[2] = bar(BASE + 2 * DAY + 3_600_000, timeframe=tf)
        if tf == "M1":
            items.insert(1, bar(BASE + 60_000))
        commit(tmp_path, items)
    result = diagnose(tmp_path)
    assert result["candidate_timeframes"] == ["M5", "M15", "H4"]
    assert result["joint_result"] == "UNKNOWN"
    assert result["evidence"]["H1"]["intervals_ms"] == [DAY, 90_000_000, 82_800_000, DAY]


def test_later_eligible_match_and_request_containing_no_sample(tmp_path: Path) -> None:
    for tf in TFS:
        items = daily(tf, count=6)
        if tf == "M5":
            items[0] = replace(items[0], tick_volume=999)
        commit(tmp_path, items)
    result = diagnose(tmp_path, requested_from=BASE + 1, requested_to=BASE + DAY)
    assert result["joint_result"] == "MATCH"
    assert not any(group["intersects_requested"] for group in result["groups"])
    assert not any(c["intersects_requested"] for c in result["evidence"]["M5"]["candidates"])
    result = diagnose(tmp_path, requested_from=BASE + DAY, requested_to=BASE + DAY + 1)
    full, = [g for g in result["groups"] if g["timeframes"] == TFS]
    assert full["intersects_requested"] and full["first_open_time_ms"] == BASE + DAY


def test_missing_empty_and_short_are_distinct_from_negative(tmp_path: Path) -> None:
    for tf in ("M5", "M15"):
        commit(tmp_path, bars(5, timeframe=tf))
    commit(tmp_path, daily("H1", count=4))
    dataset = paths(tmp_path, "H4")
    empty = build_manifest(
        source=dataset.source, symbol=dataset.symbol, timeframe="H4", months=(),
        revision_files=(), manifest_revision=1, created_at="2026-01-01T00:00:00.000Z",
        last_command="test", writer={},
    )
    write_manifest_atomic(dataset.dataset_dir, empty)
    result = diagnose(tmp_path)
    assert result["joint_result"] == "UNKNOWN"
    assert not result["partial_early_history_daily_like"]
    assert result["insufficient_timeframes"] == ["M1", "H1", "H4"]
    assert result["evidence"]["M1"]["availability"] == "missing_manifest"
    assert result["evidence"]["M1"]["rows"] is None
    assert result["evidence"]["M1"]["revision_sha256"] == {}
    assert result["evidence"]["H1"]["availability"] == "insufficient_bars"
    assert result["evidence"]["H4"]["rows"] == 0
    assert result["fields_match"] is None


@pytest.mark.parametrize("case", ["manifest", "directory", "missing_file", "illegal_row"])
def test_structure_failures_are_not_missing_evidence(tmp_path: Path, case: str) -> None:
    commit(tmp_path, daily("H4"))
    dataset = paths(tmp_path, "H4")
    file, = dataset.dataset_dir.rglob("*.parquet")
    if case == "manifest":
        dataset.manifest_path.write_bytes(b"not JSON")
    elif case == "directory":
        dataset.manifest_path.unlink()
        dataset.manifest_path.mkdir()
    elif case == "missing_file":
        file.unlink()
    else:
        table = pq.read_table(file)
        field = table.schema.field("open")
        array = pa.array([-1.0] * table.num_rows, type=field.type)
        pq.write_table(table.set_column(table.schema.get_field_index("open"), field, array), file)
    with pytest.raises(DataError) as error:
        diagnose(tmp_path)
    assert error.value.exit_code == 6
    assert str(tmp_path) not in str(error.value.as_dict())


@pytest.mark.parametrize(
    "kwargs",
    [{"requested_from": True}, {"requested_to": "yesterday"},
     {"requested_from": BASE, "requested_to": BASE}],
)
def test_invalid_requested_range_is_rejected(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    with pytest.raises(DataError) as error:
        diagnose(tmp_path, **kwargs)
    assert error.value.code == DataErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize("invalid", [{"source": "other"}, {"symbol": "other"}, {"timeframe": "M5"}])
def test_rejects_wrong_dataset_before_any_read(tmp_path: Path, invalid: dict[str, str]) -> None:
    dataset = replace(paths(tmp_path), **invalid)
    dataset.dataset_dir.mkdir(parents=True)
    dataset.manifest_path.write_bytes(b"broken")
    with pytest.raises(DataError) as error:
        build_early_history_diagnostic(dataset)
    assert error.value.code == DataErrorCode.INVALID_ARGUMENT


def test_concurrent_writer_cannot_create_a_match_that_never_existed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def changed(tf: str) -> list[Bar]:
        items = daily(tf)
        items[0] = replace(items[0], tick_volume=999)
        return items

    for tf in TFS:
        commit(tmp_path, changed(tf) if tf == "M5" else daily(tf))
    assert diagnose(tmp_path)["joint_result"] == "UNKNOWN"
    before = snapshot(tmp_path)
    after_write = {}
    parse = early_history._parse_manifest
    loaded = []

    def replace_after_read(raw: bytes) -> Manifest:
        manifest = parse(raw)
        loaded.append(manifest.timeframe)
        if manifest.timeframe == "M1":
            assert snapshot(tmp_path) == before
            # M1 and M5 move from A/B through B/B to B/A. The others stay at A.
            commit(tmp_path, changed("M1"))
            commit(tmp_path, daily("M5"))
            after_write.update(snapshot(tmp_path))
        return manifest

    with monkeypatch.context() as patch:
        patch.setattr(early_history, "_parse_manifest", replace_after_read)
        with pytest.raises(DataError) as error:
            build_early_history_diagnostic(paths(tmp_path))
    assert error.value.code == DataErrorCode.STORE_IO
    assert error.value.retryable and error.value.exit_code == 6
    assert loaded == TFS
    assert snapshot(tmp_path) == after_write
    for tf in ("M1", "M5"):
        manifest = paths(tmp_path, tf).manifest_path
        assert before[manifest][1] != after_write[manifest][1]
    assert diagnose(tmp_path)["joint_result"] == "UNKNOWN"


@pytest.mark.parametrize("change", ["appeared", "disappeared", "whitespace"])
def test_recheck_includes_absences_and_exact_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    if change != "appeared":
        commit(tmp_path, daily("M1"))
    commit(tmp_path, daily("H4"))
    parse = early_history._parse_manifest
    after_write = {}

    def replace_after_read(raw: bytes) -> Manifest:
        manifest = parse(raw)
        if manifest.timeframe == "H4":
            target = paths(tmp_path).manifest_path
            if change == "appeared":
                commit(tmp_path, daily("M1"))
            elif change == "disappeared":
                target.rename(tmp_path / "withdrawn")
            else:
                target.write_bytes(target.read_bytes() + b"\n")
            after_write.update(snapshot(tmp_path))
        return manifest

    monkeypatch.setattr(early_history, "_parse_manifest", replace_after_read)
    with pytest.raises(DataError) as error:
        build_early_history_diagnostic(paths(tmp_path))
    assert error.value.code == DataErrorCode.STORE_IO and error.value.retryable
    assert snapshot(tmp_path) == after_write


@pytest.mark.parametrize("level", range(6))
def test_a_regular_file_at_any_store_directory_is_an_error(tmp_path: Path, level: int) -> None:
    root = tmp_path / "container" / "store"
    directory = paths(root).dataset_dir
    target = (directory, *directory.parents)[level]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"file")
    before = snapshot(tmp_path)
    with pytest.raises(DataError) as error:
        build_early_history_diagnostic(paths(root))
    assert error.value.exit_code == 6
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "level", ["root", "market", "source", "symbol", "timeframe", "dangling", "month", "revision"],
)
def test_redirected_directories_rejected_before_following_them(
    tmp_path: Path, level: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "store"
    commit(root, daily("M1"))
    commit(root, [replace(daily("M1")[0], tick_volume=123)])
    dataset = paths(root)
    directory = dataset.dataset_dir
    node = {
        "root": root, "market": root / "market", "source": directory.parent.parent,
        "symbol": directory.parent, "timeframe": directory, "dangling": directory,
        "month": directory / "v1" / "2026", "revision": dataset.revisions_dir,
    }[level]
    outside = tmp_path / "redirected"
    node.rename(outside)
    _link_directory(node, outside)
    if level == "dangling":
        outside = outside.rename(tmp_path / "moved")
    before = snapshot(outside)
    resolve, read = Path.resolve, Path.read_bytes

    def guarded_resolve(path: Path, *args: Any, **kwargs: Any) -> Path:
        assert path != node and node not in path.parents
        return resolve(path, *args, **kwargs)

    def guarded_read(path: Path) -> bytes:
        assert node not in path.parents
        return read(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", guarded_resolve)
        patch.setattr(Path, "read_bytes", guarded_read)
        with pytest.raises(DataError) as error:
            build_early_history_diagnostic(dataset)
    assert error.value.exit_code == 6
    assert snapshot(outside) == before


@pytest.mark.parametrize("name", ["manifest", "parquet", "revision"])
def test_linked_files_are_not_diagnostic_inputs(tmp_path: Path, name: str) -> None:
    root = tmp_path / "data"
    commit(root, daily("M1"))
    commit(root, [replace(daily("M1")[0], tick_volume=123)])
    dataset = paths(root)
    manifest = json.loads(dataset.manifest_path.read_bytes())
    file = {
        "manifest": dataset.manifest_path,
        "parquet": dataset.dataset_dir / manifest["months"][0]["path"],
        "revision": dataset.dataset_dir / manifest["revision_files"][0]["path"],
    }[name]
    (tmp_path / "linked").hardlink_to(file)
    with pytest.raises(DataError) as error:
        diagnose(root)
    assert error.value.exit_code == 6


def test_manifest_symlink_is_rejected_before_trying_to_read_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = paths(tmp_path)
    dataset.dataset_dir.mkdir(parents=True)
    try:
        dataset.manifest_path.symlink_to(tmp_path / "absent")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Some Windows hosts lack symlink privileges. Supply only the link's
        # lstat metadata there. Junctions and hardlinks above are always real.
        original = Path.lstat

        def inspect(path: Path) -> Any:
            if path == dataset.manifest_path:
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            return original(path)

        monkeypatch.setattr(Path, "lstat", inspect)
    with pytest.raises(DataError) as error:
        build_early_history_diagnostic(dataset)
    assert error.value.exit_code == 6


@contextmanager
def _edited_revision(tmp_path: Path) -> Iterator[Path]:
    """Keep the file digest correct so the reader checks the embedded evidence."""
    commit(tmp_path, daily("M1"))
    commit(tmp_path, [replace(daily("M1")[0], tick_volume=123)])
    dataset = paths(tmp_path)
    manifest = json.loads(dataset.manifest_path.read_bytes())
    ref, = manifest["revision_files"]
    revision = dataset.file_path(ref["path"])
    yield revision
    ref["sha256"] = hashlib.sha256(revision.read_bytes()).hexdigest()
    dataset.manifest_path.write_bytes(json.dumps(manifest).encode())


def _assert_revision_rejected(tmp_path: Path) -> None:
    before = snapshot(tmp_path)
    with pytest.raises(DataError) as error:
        diagnose(tmp_path)
    assert error.value.code == DataErrorCode.FILE_INTEGRITY
    with pytest.raises(DataError) as error:
        store.verify_dataset(paths(tmp_path))
    assert error.value.code == DataErrorCode.FILE_INTEGRITY
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("field", [0, 1, 2, 3, None])
def test_diagnostic_rejects_contradictory_revision_key(tmp_path: Path, field: int | None) -> None:
    with _edited_revision(tmp_path) as revision:
        data = json.loads(revision.read_bytes())
        entry = data["entries"][0]
        if field is None:
            # The entire entry is internally consistent but belongs to H4, not M1.
            old = daily("H4")[0]
            new = replace(old, tick_volume=123)
            entry.update(
                key=list(old.key), old_bar=old.to_json_dict(), new_bar=new.to_json_dict(),
                old_logical_hash=bar_content_hex(old), new_logical_hash=bar_content_hex(new),
                previous=old.to_json_dict(), new=new.to_json_dict(),
                previous_hash=bar_content_hex(old), new_hash=bar_content_hex(new),
            )
        else:
            key = entry["key"]
            key[field] = ("another-source", "EURUSD", "H4", float(key[3]))[field]
        revision.write_bytes(json.dumps(data).encode())
    _assert_revision_rejected(tmp_path)


@pytest.mark.parametrize("name", ["revision_id", "key", "tick_volume"])
def test_duplicate_revision_fields_are_rejected_at_every_level(tmp_path: Path, name: str) -> None:
    with _edited_revision(tmp_path) as revision:
        raw = json.dumps(json.loads(revision.read_bytes()))
        marker = f'"{name}":'
        assert marker in raw
        revision.write_bytes(raw.replace(marker, f"{marker} null, {marker}", 1).encode())
    _assert_revision_rejected(tmp_path)


@pytest.mark.parametrize(("name", "value"), [
    ("changed_fields", [None]), ("timestamp", BASE + 1), ("previous", {}),
    ("fields", ["close"]), ("new_hash", "wrong"), ("new_ingest_time", "wrong"),
])
def test_inconsistent_revision_fields_are_rejected(tmp_path: Path, name: str, value: Any) -> None:
    with _edited_revision(tmp_path) as revision:
        data = json.loads(revision.read_bytes())
        entry = data["entries"][0]
        entry[name] = value
        if name == "changed_fields":
            entry["fields"] = value
        revision.write_bytes(json.dumps(data).encode())
    _assert_revision_rejected(tmp_path)


@pytest.mark.parametrize(("alias", "name", "value"), [
    ("previous", "schema_version", True), ("new", "synthetic", 0),
])
def test_revision_bar_copies_preserve_json_types(
    tmp_path: Path, alias: str, name: str, value: Any,
) -> None:
    with _edited_revision(tmp_path) as revision:
        data = json.loads(revision.read_bytes())
        copy = data["entries"][0][alias]
        assert copy[name] == value and type(copy[name]) is not type(value)
        copy[name] = value
        revision.write_bytes(json.dumps(data).encode())
    _assert_revision_rejected(tmp_path)


def test_revision_compatibility_fields_remain_optional(tmp_path: Path) -> None:
    with _edited_revision(tmp_path) as revision:
        data = json.loads(revision.read_bytes())
        for name in (
            "timestamp", "previous", "new", "fields", "new_hash", "previous_hash",
            "new_ingest_time", "previous_ingest_time",
        ):
            del data["entries"][0][name]
        revision.write_bytes(json.dumps(data).encode())
    assert store.verify_dataset(paths(tmp_path))["status"] == "verified"
    assert diagnose(tmp_path)["evidence"]["M1"]["revision_sha256"]


def test_recheck_only_rereads_manifests_and_reports_validated_revision_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for tf in TFS:
        commit(tmp_path, daily(tf))
    commit(tmp_path, [replace(daily("M1")[0], tick_volume=123)])
    revision, = paths(tmp_path).revisions_dir.glob("*.json")
    reads: Counter[Path] = Counter()
    before = snapshot(tmp_path)

    def count_reads(reader):
        def read(path: Path, *args: Any, **kwargs: Any):
            reads[path] += 1
            return reader(path, *args, **kwargs)
        return read

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", count_reads(Path.read_bytes))
        patch.setattr(store, "read_parquet_file", count_reads(store.read_parquet_file))
        patch.setattr(store, "read_revision_file", count_reads(store.read_revision_file))
        result = build_early_history_diagnostic(paths(tmp_path))
    assert snapshot(tmp_path) == before
    for tf in TFS:
        dataset = paths(tmp_path, tf)
        assert reads[dataset.manifest_path] == 2
        assert sum(count for path, count in reads.items()
                   if path.suffix == ".parquet" and dataset.dataset_dir in path.parents) == 1
    assert reads[revision] == 1
    assert result["evidence"]["M1"]["revision_sha256"] == {
        f"revisions/{revision.name}": hashlib.sha256(revision.read_bytes()).hexdigest(),
    }


@pytest.mark.parametrize("case", ["message", "details", "duplicate", "nested_duplicate", "nan"])
def test_ambiguous_or_invalid_manifest_never_echoes_input(tmp_path: Path, case: str) -> None:
    commit(tmp_path, daily("M1"))
    target = paths(tmp_path).manifest_path
    raw = target.read_text(encoding="utf-8")
    secret = "private-fixture-value"
    if case == "duplicate":
        raw = raw.replace("{", '{"months":null,', 1)
    elif case == "nested_duplicate":
        raw = raw.replace('"month":', '"month":null,"month":', 1)
    elif case == "nan":
        raw = raw.replace("{", '{"extra":NaN,', 1)
    else:
        payload = json.loads(raw)
        if case == "message":
            payload["months"][0]["quality"]["status"] = secret
        else:
            payload["months"][0]["month"] = secret
        raw = json.dumps(payload)
    target.write_text(raw, encoding="utf-8")
    with pytest.raises(DataError) as error:
        diagnose(tmp_path)
    assert error.value.exit_code == 6
    assert secret not in str(error.value.as_dict())
