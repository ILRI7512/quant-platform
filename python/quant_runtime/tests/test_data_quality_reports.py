"""A2-3.2 quality-report persistence, history, verification and comparison."""

from __future__ import annotations

import copy
import hashlib
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Sequence

import pytest

import quant_runtime.data.quality_reports as reports_module
from quant_runtime.data.calendar import load_calendar, unavailable_calendar
from quant_runtime.data.contract import iso_utc
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality import (
    QUALITY_RULE_VERSION,
    STATUS_INCOMPLETE,
    STATUS_PASS,
    STATUS_UNKNOWN,
    build_quality_report,
)
from quant_runtime.data.quality_reports import (
    REPORT_FIELDS,
    REPORT_SCHEMA_VERSION,
    QualityReportPaths,
    compare_quality_reports,
    compute_report_input_fingerprint,
    generate_and_persist_quality_report,
    get_quality_report,
    list_quality_reports,
    load_quality_report,
    persist_quality_report,
    verify_quality_reports,
)
from quant_runtime.data.store import StorePaths, import_staging_file
from quant_runtime.data.timeframes import timeframe_ms

from calendar_helpers import write_calendar
from store_helpers import BASE, bar, bars, paths, stage

SRC = Path(__file__).resolve().parents[1] / "src"


def import_bars(root: Path, items: Sequence[Any], timeframe: str = "M1") -> None:
    import_staging_file(stage(root, items, timeframe), root=root, timeframe=timeframe)


def verified_calendar(tmp_path: Path, *, name: str = "calendar.json", **overrides: Any):
    return load_calendar(write_calendar(tmp_path, name=name, **overrides))


def persist(
    root: Path,
    calendar: Any,
    items: Sequence[Any],
    *,
    requested_to: int | None = None,
    now_ms: int = BASE + 10**8,
    rule_version: str = QUALITY_RULE_VERSION,
    timeframe: str = "M1",
    auto_cross: bool = True,
    cross_timeframes: Sequence[str] = (),
):
    return generate_and_persist_quality_report(
        paths(root, timeframe),
        calendar,
        requested_from=items[0].timestamp,
        requested_to=(
            requested_to
            if requested_to is not None
            else items[-1].timestamp + timeframe_ms(timeframe)
        ),
        rule_version=rule_version,
        now_ms=now_ms,
        auto_cross=auto_cross,
        cross_timeframes=cross_timeframes,
    )


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_sha(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)).replace(os.sep, "/"): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def canonical_sha(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def base_store(tmp_path: Path, count: int = 120) -> tuple[Path, list[Any]]:
    root = tmp_path / "data"
    items = bars(count)
    import_bars(root, items)
    return root, items


def test_persist_and_read_round_trip(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    result = persist(root, calendar, items)

    record = result["record"]
    assert result["written"] is True
    assert result["idempotent"] is False
    assert record["report_schema_version"] == REPORT_SCHEMA_VERSION
    assert record["store"] == "quant-platform"
    assert set(REPORT_FIELDS) <= set(record)
    assert record["report_id"] == canonical_sha(record["fingerprint"])
    assert record["findings"] == record["quality_report"]["issues"]
    assert record["quality_status"] == STATUS_PASS
    assert record["generation"] == 1
    assert record["calendar_status"] == "VERIFIED"

    loaded = load_quality_report(Path(result["path"]))
    assert loaded == record
    assert get_quality_report(root, record["report_id"]) == record


def test_persist_rejects_identity_mismatch(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    result = persist(root, calendar, items)

    wrong = QualityReportPaths(root=root, timeframe="M5")
    with pytest.raises(DataError) as exc:
        persist_quality_report(wrong, result["quality_report"])

    assert exc.value.code is DataErrorCode.INVALID_ARGUMENT
    assert "identity does not match" in str(exc.value)
    assert list_quality_reports(root)["total"] == 1


def _link_directory(link: Path, destination: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(destination), str(link))
    else:
        link.symlink_to(destination, target_is_directory=True)


@pytest.mark.parametrize(
    "depth,linked_timeframe",
    [(0, "M1"), (1, "M1"), (2, "M1"), (3, "M1"), (3, "M5")],
    ids=["market", "source", "symbol", "same-timeframe", "other-timeframe"],
)
def test_market_link_cannot_overlap_report_tree(
    tmp_path: Path, depth: int, linked_timeframe: str
) -> None:
    root = tmp_path / "data"
    store = paths(root)
    identity = (store.source, store.symbol, store.timeframe)
    linked = (store.source, store.symbol, linked_timeframe)
    destination = (root / "quality-reports").joinpath(*identity[:depth])
    link = (root / "market").joinpath(*linked[:depth])
    destination.mkdir(parents=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    _link_directory(link, destination)
    items = bars(120)
    import_bars(root, items)
    before = tree_sha(destination), set(destination.rglob("*"))

    with pytest.raises(DataError) as raised:
        persist(root, verified_calendar(tmp_path), items)
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT
    assert (tree_sha(destination), set(destination.rglob("*"))) == before
    with pytest.raises(DataError) as raised:
        verify_quality_reports(root)
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT


def test_dangling_market_link_cannot_become_report_root(tmp_path: Path) -> None:
    root = tmp_path / "data"
    reports = root / "quality-reports"
    reports.mkdir(parents=True)
    _link_directory(root / "market", reports)
    reports.rmdir()

    with pytest.raises(DataError) as raised:
        generate_and_persist_quality_report(paths(root))
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT
    assert not reports.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows short directory names")
def test_dangling_market_link_cannot_bind_to_new_short_name(tmp_path: Path) -> None:
    import ctypes

    root, items = base_store(tmp_path, count=5)
    reports = root / "quality-reports"
    reports.mkdir()
    buffer = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(reports), buffer, len(buffer)):
        raise ctypes.WinError()
    alias = Path(buffer.value).name
    if alias.casefold() == reports.name.casefold():
        pytest.skip("8.3 names disabled on this volume")
    sibling = paths(root, "M5").dataset_dir
    _link_directory(sibling, root / alias)
    reports.rmdir()
    assert not sibling.exists()
    primary = paths(root).dataset_dir
    before = tree_sha(primary), set(sibling.parent.iterdir())
    with pytest.raises(DataError) as raised:
        persist(root, verified_calendar(tmp_path), items)
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT
    assert not reports.exists() and not sibling.exists()
    assert (tree_sha(primary), set(sibling.parent.iterdir())) == before


def test_market_link_to_independent_storage_is_allowed(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    external = tmp_path / "separate-market"
    external.mkdir()
    _link_directory(root / "market", external)
    items = bars(120)
    import_bars(root, items)
    before = tree_sha(external), set(external.rglob("*"))

    result = persist(root, verified_calendar(tmp_path), items)
    assert result["written"]
    assert verify_quality_reports(root)["ok"]
    assert (tree_sha(external), set(external.rglob("*"))) == before


def test_report_root_link_cannot_redirect_writes_into_market(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    market = root / "market"
    before = tree_sha(market), set(market.rglob("*"))
    _link_directory(root / "quality-reports", market)

    with pytest.raises(DataError) as raised:
        persist(root, verified_calendar(tmp_path), items, timeframe="M5")

    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT
    assert (tree_sha(market), set(market.rglob("*"))) == before


def test_history_rejects_redirected_report_root(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    report_id = result["report_id"]
    assert verify_quality_reports(root)["checked"] == 1
    reports = root / "quality-reports"
    outside = tmp_path / "other-reports"
    reports.rename(outside)
    _link_directory(reports, outside)

    for operation in (
        lambda: list_quality_reports(root),
        lambda: verify_quality_reports(root),
        lambda: get_quality_report(root, report_id),
        lambda: compare_quality_reports(root, report_id, report_id),
    ):
        with pytest.raises(DataError) as raised:
            operation()
        assert raised.value.code is DataErrorCode.INVALID_ARGUMENT


def test_publish_rejects_directory_alias_inside_report_root(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    reports = root / "quality-reports"
    other = reports / "different-source"
    other.mkdir(parents=True)
    _link_directory(reports / "exness-mt5", other)

    with pytest.raises(DataError) as raised:
        persist(root, verified_calendar(tmp_path), items)

    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT
    assert not list(other.iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path aliases")
@pytest.mark.parametrize("component", ["C:", "C:folder", "source.", "source ", ".. ", "NUL"])
def test_windows_rejects_ambiguous_report_component(tmp_path: Path, component: str) -> None:
    with pytest.raises(DataError) as raised:
        QualityReportPaths(tmp_path, source=component)
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path aliases")
@pytest.mark.parametrize("identity", [{"source": "EXNESS-MT5"}, {"symbol": "xauusdm"}])
def test_windows_case_alias_cannot_claim_first_report_directory(
    tmp_path: Path, identity: dict[str, str]
) -> None:
    root, items = base_store(tmp_path, count=5)
    with pytest.raises(DataError) as raised:
        generate_and_persist_quality_report(StorePaths(root, **identity))
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT
    assert not (root / "quality-reports").exists()
    assert persist(root, verified_calendar(tmp_path), items)["written"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path aliases")
@pytest.mark.parametrize("identity", [{"source": "EXNESS-MT5"}, {"symbol": "xauusdm"}])
def test_windows_rejects_case_alias_before_publication(
    tmp_path: Path, identity: dict[str, str]
) -> None:
    root, items = base_store(tmp_path)
    first = persist(root, verified_calendar(tmp_path), items)
    alias = StorePaths(root, **identity)
    if not (root / "quality-reports" / alias.source / alias.symbol).is_dir():
        pytest.skip("case-sensitive volume")
    before = tree_sha(root)

    with pytest.raises(DataError) as raised:
        generate_and_persist_quality_report(alias)

    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT
    assert tree_sha(root) == before
    assert verify_quality_reports(root)["ok"] is True
    assert get_quality_report(root, first["report_id"]) == first["record"]


def test_repeat_is_idempotent_and_does_not_overwrite(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    first = persist(root, calendar, items)
    path = Path(first["path"])
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    again = persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)
    assert again["written"] is False
    assert again["idempotent"] is True
    assert again["report_id"] == first["report_id"]
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert list_quality_reports(root)["total"] == 1


def test_generation_change_produces_a_new_report(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    first = persist(root, calendar, items)

    import_bars(root, bars(150))
    second = persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)

    assert second["report_id"] != first["report_id"]
    assert first["record"]["generation"] == 1
    assert second["record"]["generation"] == 2
    assert list_quality_reports(root)["total"] == 2


def test_manifest_and_store_hash_are_fingerprinted(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    record = persist(root, calendar, items)["record"]
    quality = copy.deepcopy(record["quality_report"])

    original = compute_report_input_fingerprint(quality)
    quality["dataset"]["generation"] = quality["dataset"]["generation"] + 1
    assert compute_report_input_fingerprint(quality) != original

    quality = copy.deepcopy(record["quality_report"])
    quality["inputs"]["manifest_sha256"] = "a" * 64
    assert compute_report_input_fingerprint(quality) != original

    quality = copy.deepcopy(record["quality_report"])
    quality["inputs"]["store_content_hash"] = "sha256:" + "b" * 64
    assert compute_report_input_fingerprint(quality) != original


def test_calendar_version_and_status_change_report_identity(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    v1 = verified_calendar(tmp_path, name="v1.json", calendar_version="2026.1")
    v2 = verified_calendar(tmp_path, name="v2.json", calendar_version="2026.2")
    provisional = verified_calendar(
        tmp_path,
        name="provisional.json",
        calendar_version="2026.1",
        verification_status="PROVISIONAL",
    )

    a = persist(root, v1, items)
    b = persist(root, v2, items, now_ms=BASE + 10**8 + 60_000)
    c = persist(root, provisional, items, now_ms=BASE + 10**8 + 120_000)

    assert a["report_id"] != b["report_id"]
    assert a["record"]["calendar_version"] != b["record"]["calendar_version"]
    assert c["report_id"] != a["report_id"]
    assert c["record"]["calendar_status"] == "PROVISIONAL"
    assert c["record"]["quality_status"] == STATUS_UNKNOWN


def test_engine_and_schema_versions_participate_in_fingerprint(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    a = persist(root, calendar, items, rule_version="engine-a")
    b = persist(root, calendar, items, rule_version="engine-b", now_ms=BASE + 10**8 + 60_000)
    assert a["report_id"] != b["report_id"]
    assert a["record"]["quality_engine_version"] == "engine-a"

    quality = copy.deepcopy(a["record"]["quality_report"])
    assert compute_report_input_fingerprint(
        quality, report_schema_version=REPORT_SCHEMA_VERSION
    ) != compute_report_input_fingerprint(
        quality, report_schema_version=REPORT_SCHEMA_VERSION + 1
    )


def test_inaccessible_report_is_not_reported_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "denied.json"
    original = Path.stat

    def restricted(item: Path, **kwargs: Any) -> os.stat_result:
        if item == path:
            raise PermissionError("denied")
        return original(item, **kwargs)

    monkeypatch.setattr(Path, "stat", restricted)
    with pytest.raises(DataError) as failure:
        load_quality_report(path)
    assert failure.value.code == DataErrorCode.STORE_IO


def test_duplicate_count_key_cannot_hide_a_contradiction(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    report = persist(root, verified_calendar(tmp_path), items)
    path = Path(report["path"])
    raw = path.read_bytes()
    # An ordinary JSON decoder discards the first total before hash validation.
    path.write_bytes(raw.replace(b'"total":', b'"total":-1,"total":', 1))
    result = verify_quality_reports(root)
    assert result["ok"] is False
    assert result["invalid"][0]["code"] == DataErrorCode.QUALITY_REPORT_INVALID.value


def test_persisted_report_hash_detects_tampering(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["quality_status"] = "INVALID"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DataError) as raised:
        load_quality_report(path)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


def test_corrupt_and_duplicate_reports_are_reported(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])

    bad = path.parent / (path.stem.replace(path.stem, "0" * 64) + ".json")
    bad.write_text("{not json", encoding="utf-8")
    listing = list_quality_reports(root)
    assert listing["ok"] is False
    assert any(item["code"] == "quality_report_invalid" for item in listing["invalid_reports"])

    bad.unlink()
    duplicate = root / "quality-reports" / "exness-mt5" / "XAUUSDm" / "M5" / path.name
    duplicate.parent.mkdir(parents=True)
    shutil.copyfile(path, duplicate)
    listing = list_quality_reports(root)
    assert listing["ok"] is False
    assert listing["total"] == 0
    assert [item["code"] for item in listing["invalid_reports"]] == [
        "duplicate_report_id",
        "duplicate_report_id",
    ]
    with pytest.raises(DataError):
        get_quality_report(root, result["report_id"])


def test_rehashed_summary_counts_must_match_report(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])
    record = result["record"]
    record["counts"]["errors"] = 333
    del record["report_hash"]
    record["report_hash"] = canonical_sha(record)
    path.write_text(json.dumps(record), encoding="utf-8")

    check = verify_quality_reports(root)
    assert not check["ok"]
    assert check["invalid"][0]["code"] == "quality_report_invalid"
    assert list_quality_reports(root)["reports"] == []
    with pytest.raises(DataError) as raised:
        get_quality_report(root, result["report_id"])
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize(
    ("field", "value"),
    [("errors", False), ("info", 0.0), ("issues_omitted", -1), ("total", 1), ("warnings", 1)],
)
def test_invalid_counts_even_when_copies_match(
    tmp_path: Path, field: str, value: object
) -> None:
    root, items = base_store(tmp_path)
    report = persist(root, verified_calendar(tmp_path), items)["quality_report"]
    report["counts"][field] = value
    with pytest.raises(DataError) as raised:
        persist_quality_report(paths(root), report)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


def test_counts_include_omissions_only_in_total(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    report = persist(root, verified_calendar(tmp_path), items)["quality_report"]
    report["counts"].update(issues_omitted=3, total=3)
    result = persist_quality_report(paths(root), report)
    assert get_quality_report(root, result["report_id"])["counts"] == report["counts"]


@pytest.mark.parametrize("location", ["root", "missing-timeframe", "extra-level"])
def test_report_at_wrong_depth_is_invalid(tmp_path: Path, location: str) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    good = persist(root, calendar, items)
    bad = persist(root, calendar, items, requested_to=items[60].timestamp)
    path = Path(bad["path"])
    base = root / "quality-reports"
    destination = {
        "root": base,
        "missing-timeframe": path.parent.parent,
        "extra-level": path.parent / "extra",
    }[location]
    destination.mkdir(exist_ok=True)
    moved = path.rename(destination / path.name)

    listing = list_quality_reports(root)
    assert [item["report_id"] for item in listing["reports"]] == [good["report_id"]]
    assert listing["invalid_reports"][0]["path"] == moved.relative_to(base).as_posix()
    for identifier in (None, bad["report_id"]):
        check = verify_quality_reports(root, report_id=identifier)
        assert check["checked"] == (2 if identifier is None else 1)
        assert check["invalid"][0]["code"] == "quality_report_invalid"
        assert not check["ok"]
    with pytest.raises(DataError) as raised:
        get_quality_report(root, bad["report_id"])
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize("failure", ["root-file", "root-scan", "iterdir", "lstat", "stat"])
def test_incomplete_history_scan_fails_closed(
    tmp_path: Path,
    failure: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from quant_runtime.data.cli import main

    root = tmp_path / "data"
    root.mkdir()
    assert verify_quality_reports(root)["ok"]
    if failure == "root-file":
        (root / "quality-reports").write_text("not a directory", encoding="utf-8")
        identifier = "a" * 64
    else:
        generate_and_persist_quality_report(paths(root))
        bad = generate_and_persist_quality_report(paths(root, "M5"))
        identifier = bad["report_id"]
        path = Path(bad["path"])
        path.write_text("{broken", encoding="utf-8")
        inaccessible = path.parent if failure == "iterdir" else path
        method = "iterdir" if failure == "root-scan" else failure
        original = getattr(Path, method)

        def deny_access(current: Path, *args: Any, **kwargs: Any) -> Any:
            if failure == "root-scan" and current == root / "quality-reports":
                raise FileNotFoundError("directory disappeared during scan")
            if current == inaccessible and kwargs.get("follow_symlinks", True):
                raise PermissionError("cannot inspect history")
            return original(current, *args, **kwargs)

        monkeypatch.setattr(Path, method, deny_access)

    for command in (
        ["list"],
        ["verify"],
        ["verify", "--report-id", identifier],
        ["show", "--report-id", identifier],
    ):
        assert main(["quality", *command, "--root", str(root), "--json"]) == 6
        result = json.loads(capsys.readouterr().out)
        assert not result["ok"]
        assert result["error"]["code"] == "store_io"


@pytest.mark.parametrize("command", ["list", "verify"])
def test_history_scan_fails_when_report_cannot_be_read(
    tmp_path: Path,
    command: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from quant_runtime.data.cli import main

    root = tmp_path / "data"
    generate_and_persist_quality_report(paths(root))
    denied = Path(generate_and_persist_quality_report(paths(root, "M5"))["path"])
    original = Path.read_bytes

    def restricted(path: Path) -> bytes:
        if path == denied:
            raise PermissionError("cannot read report")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", restricted)
    assert main(["quality", command, "--root", str(root), "--json"]) == 6
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"]
    assert result["error"]["code"] == "store_io"
    relative_path = denied.relative_to(root / "quality-reports").as_posix()
    assert result["error"]["details"]["path"] == relative_path


def test_history_allows_disappearing_publish_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = generate_and_persist_quality_report(paths(tmp_path))
    temporary = Path(result["path"]).parent / ".active.tmp"
    temporary.touch()
    original = Path.lstat

    def finish_write(path: Path) -> os.stat_result:
        if path == temporary:
            path.unlink(missing_ok=True)
        return original(path)

    monkeypatch.setattr(Path, "lstat", finish_write)
    check = verify_quality_reports(tmp_path)
    assert check["ok"] and check["checked"] == 1
    assert not check["orphaned_temp_files"]


@pytest.mark.parametrize("option", ["--source", "--symbol"])
def test_verify_rejects_unsafe_history_filter(
    tmp_path: Path, option: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from quant_runtime.data.cli import main

    args = ["quality", "verify", "--root", str(tmp_path), "--json", option, ".."]
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows filename matching folds case")
@pytest.mark.parametrize("part", ["stem", "suffix"])
def test_history_requires_exact_report_filename(tmp_path: Path, part: str) -> None:
    result = generate_and_persist_quality_report(paths(tmp_path))
    identifier = result["report_id"]
    path = Path(result["path"])
    name = f"{identifier.upper()}.json" if part == "stem" else f"{identifier}.JSON"
    path.rename(path.with_name(name))
    for report_id in (None, identifier):
        check = verify_quality_reports(tmp_path, report_id=report_id)
        assert not check["ok"]
        assert check["invalid"][0]["code"] == "quality_report_invalid"
    with pytest.raises(DataError) as raised:
        get_quality_report(tmp_path, identifier)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


def test_orphan_scan_ignores_external_links(tmp_path: Path) -> None:
    root = tmp_path / "data"
    directory = QualityReportPaths(root).dataset_dir
    directory.mkdir(parents=True)
    inside = directory / ".inside.tmp"
    inside.write_text("partial", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    external = outside / ".external.tmp"
    external.write_text("not a report", encoding="utf-8")
    _link_directory(directory / "linked", outside)
    if sys.platform != "win32":
        (directory / ".external.tmp").symlink_to(external)

    expected = [inside.relative_to(root / "quality-reports").as_posix()]
    assert list_quality_reports(root)["orphaned_temp_files"] == expected
    assert verify_quality_reports(root)["orphaned_temp_files"] == expected


@pytest.mark.parametrize(
    "filters", [{"source": "other"}, {"symbol": "OTHER"}, {"timeframe": "M5"}]
)
def test_misplaced_report_is_invalid(tmp_path: Path, filters: dict[str, str]) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    report_id = result["report_id"]
    moved = QualityReportPaths(root=root, **filters).report_path(report_id)
    moved.parent.mkdir(parents=True)
    Path(result["path"]).rename(moved)

    listing = list_quality_reports(root, **filters)
    assert listing["total"] == 0
    assert listing["invalid_reports"][0]["code"] == "quality_report_invalid"
    for identifier in (None, report_id):
        check = verify_quality_reports(root, report_id=identifier, **filters)
        assert check["checked"] == 1
        assert check["valid"] == []
        assert check["invalid"][0]["code"] == "quality_report_invalid"
    with pytest.raises(DataError) as raised:
        get_quality_report(root, report_id)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID
    with pytest.raises(DataError) as raised:
        compare_quality_reports(root, report_id, report_id, **filters)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


def test_report_lookup_ignores_links_outside_root(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])
    outside = tmp_path / "outside"
    if sys.platform == "win32":
        # Junctions can be traversed by rglob without symlink privileges.
        import _winapi

        path.parent.rename(outside)
        _winapi.CreateJunction(str(outside), str(path.parent))
    else:
        path.rename(outside)
        path.symlink_to(outside)

    assert list_quality_reports(root)["total"] == 0
    with pytest.raises(DataError) as raised:
        get_quality_report(root, result["report_id"])
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_NOT_FOUND
    check = verify_quality_reports(root, report_id=result["report_id"])
    assert check["invalid"][0]["code"] == "quality_report_not_found"
    with pytest.raises(DataError) as raised:
        QualityReportPaths(root).report_path(result["report_id"])
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT


def test_missing_report_and_orphan_temp_files(tmp_path: Path) -> None:
    root, _items = base_store(tmp_path)
    with pytest.raises(DataError) as raised:
        get_quality_report(root, "f" * 64)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_NOT_FOUND

    orphan_dir = root / "quality-reports" / "exness-mt5" / "XAUUSDm" / "M1"
    orphan_dir.mkdir(parents=True)
    orphan = orphan_dir / ".deadbeef.tmp"
    orphan.write_text("partial", encoding="utf-8")
    listing = list_quality_reports(root)
    assert listing["orphaned_temp_files"] == ["exness-mt5/XAUUSDm/M1/.deadbeef.tmp"]
    assert listing["total"] == 0


def test_publish_failure_leaves_no_target_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)

    def fail_link(src: object, dst: object) -> None:
        raise OSError("link refused")

    monkeypatch.setattr(reports_module.os, "link", fail_link)
    with pytest.raises(DataError) as raised:
        persist(root, calendar, items)
    assert raised.value.code is DataErrorCode.STORE_IO
    dataset_dir = root / "quality-reports" / "exness-mt5" / "XAUUSDm" / "M1"
    assert not list(dataset_dir.glob("*.json"))
    assert not list(dataset_dir.glob("*.tmp"))


def test_fsync_failure_does_not_publish_and_keeps_old_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    first = persist(root, calendar, items)
    old_sha = sha256_file(Path(first["path"]))

    original_fsync = os.fsync

    def fail_fsync(descriptor: int) -> None:
        raise OSError("disk full")

    import_bars(root, bars(150))
    monkeypatch.setattr(reports_module.os, "fsync", fail_fsync)
    with pytest.raises(DataError) as raised:
        persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)
    assert raised.value.code is DataErrorCode.STORE_IO
    assert sha256_file(Path(first["path"])) == old_sha
    monkeypatch.setattr(reports_module.os, "fsync", original_fsync)
    assert load_quality_report(Path(first["path"]))["report_id"] == first["report_id"]


def test_directory_fsync_failure_keeps_published_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    directory = QualityReportPaths(root).dataset_dir
    real_open, real_fsync = os.open, os.fsync
    directory_fd = None
    failed = False

    def open_for_sync(path: Path, *args: Any, **kwargs: Any) -> int:
        nonlocal directory_fd
        if path == directory:
            # Windows cannot open a directory via os.open. Supply a closable fd.
            directory_fd = real_open(os.devnull, os.O_RDONLY)
            return directory_fd
        return real_open(path, *args, **kwargs)

    def fail_directory_sync(fd: int) -> None:
        nonlocal failed
        if fd == directory_fd:
            failed = True
            raise OSError("directory fsync unsupported")
        real_fsync(fd)

    monkeypatch.setattr(reports_module.os, "open", open_for_sync)
    monkeypatch.setattr(reports_module.os, "fsync", fail_directory_sync)
    result = persist(root, verified_calendar(tmp_path), items)
    assert failed
    assert result["written"] is True
    assert load_quality_report(Path(result["path"])) == result["record"]
    assert not list(directory.glob("*.tmp"))


def test_list_filters_sorting_and_pagination(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    mid = items[60].timestamp
    older = persist(
        root,
        calendar,
        items,
        requested_to=mid,
        now_ms=BASE + 10**8,
    )
    newer = persist(
        root,
        calendar,
        items,
        now_ms=BASE + 10**8 + 60_000,
    )
    unknown = persist(
        root,
        unavailable_calendar(),
        items,
        now_ms=BASE + 10**8 + 120_000,
    )

    listing = list_quality_reports(root)
    assert listing["total"] == 3
    assert [item["report_id"] for item in listing["reports"]] == [
        unknown["report_id"],
        newer["report_id"],
        older["report_id"],
    ]

    assert list_quality_reports(root, quality_status=STATUS_PASS)["total"] == 2
    assert list_quality_reports(root, quality_status=STATUS_UNKNOWN)["total"] == 1
    assert list_quality_reports(root, timeframe="M1")["total"] == 3
    assert list_quality_reports(root, timeframe="M5")["total"] == 0
    assert list_quality_reports(root, source="exness-mt5")["total"] == 3
    assert list_quality_reports(root, source="other")["total"] == 0
    assert list_quality_reports(root, symbol="XAUUSDm")["total"] == 3
    assert list_quality_reports(root, symbol="OTHER")["total"] == 0
    assert list_quality_reports(root, requested_from=mid)["total"] == 2
    assert list_quality_reports(root, requested_to=items[0].timestamp)["total"] == 0
    assert list_quality_reports(root, created_from=BASE + 10**8 + 60_000)["total"] == 2
    page = list_quality_reports(root, limit=1, offset=1)
    assert page["total"] == 3
    assert page["reports"][0]["report_id"] == newer["report_id"]


def test_timeframe_filter_and_cli_history(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    persist(root, calendar, items)
    m5_items = bars(60, timeframe="M5")
    import_bars(root, m5_items, timeframe="M5")
    m5 = persist(root, calendar, m5_items, timeframe="M5")
    assert list_quality_reports(root, timeframe="M5")["total"] == 1

    env = {**os.environ, "PYTHONPATH": str(SRC)}
    common = [sys.executable, "-m", "quant_runtime.data.cli"]
    get = subprocess.run(
        common + ["quality", "show", "--root", str(root), "--report-id", m5["report_id"], "--json"],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert get.returncode == 0, get.stderr
    assert json.loads(get.stdout)["report"]["report_id"] == m5["report_id"]

    listed = subprocess.run(
        common + ["quality", "list", "--root", str(root), "--timeframe", "M5", "--json"],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert listed.returncode == 0, listed.stderr
    assert json.loads(listed.stdout)["total"] == 1


def test_compare_same_report_and_data_change(tmp_path: Path) -> None:
    root = tmp_path / "data"
    calendar = verified_calendar(tmp_path)
    items = bars(120)
    missing = list(items)
    del missing[50]
    import_bars(root, missing)
    base = persist(root, calendar, items)

    same = compare_quality_reports(root, base["report_id"], base["report_id"])
    assert same["status"] == "COMPARABLE"
    assert same["change_summary"]["quality_options_changed"] is False
    assert same["quality_status_change"]["changed"] is False
    assert same["findings"]["counts"]["added"] == 0
    assert same["findings"]["counts"]["resolved"] == 0

    import_bars(root, items)
    target = persist(root, calendar, items, now_ms=BASE + 10**8 + 60_000)
    changed = compare_quality_reports(root, base["report_id"], target["report_id"])
    assert changed["status"] == "COMPARABLE"
    assert changed["change_summary"]["data_changed"] is True
    assert changed["change_summary"]["quality_result_changed"] is True
    assert changed["quality_status_change"]["from"] == STATUS_INCOMPLETE
    assert changed["quality_status_change"]["to"] == STATUS_PASS
    assert changed["findings"]["counts"]["resolved"] > 0


@pytest.mark.parametrize(
    ("auto_cross", "cross_timeframes", "expected_status"),
    [(False, ["M5"], STATUS_INCOMPLETE), (True, [], STATUS_PASS)],
)
def test_compare_different_quality_options_is_not_comparable(
    tmp_path: Path, auto_cross: bool, cross_timeframes: list[str], expected_status: str
) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, [bar(BASE, timeframe="M5", close=2100.0)], timeframe="M5")
    calendar = verified_calendar(tmp_path)

    base = persist(root, calendar, items, auto_cross=False)
    target = persist(
        root, calendar, items, auto_cross=auto_cross, cross_timeframes=cross_timeframes
    )
    assert base["record"]["quality_status"] == STATUS_PASS
    assert target["record"]["quality_status"] == expected_status

    result = compare_quality_reports(root, base["report_id"], target["report_id"])
    assert result["status"] == "NOT_COMPARABLE"
    assert result["comparable"] is False
    assert result["reasons"] == ["quality_options_changed"]
    assert result["base"]["quality_options"] == {"auto_cross": False, "cross_timeframes": []}
    assert result["target"]["quality_options"] == {
        "auto_cross": auto_cross,
        "cross_timeframes": cross_timeframes,
    }
    assert result["dimensions"]["quality_options"] == {
        "base": result["base"]["quality_options"],
        "target": result["target"]["quality_options"],
        "changed": True,
    }
    assert result["change_summary"]["quality_options_changed"] is True
    assert result["change_summary"]["data_changed"] is False
    assert result["findings"] is None
    assert result["change_summary"]["findings_changed"] is None
    assert result["change_summary"]["quality_result_changed"] is None


def test_auto_cross_tracks_actual_checks_and_auxiliary_revisions(tmp_path: Path) -> None:
    root = tmp_path / "data"
    calendar = verified_calendar(tmp_path)
    m5 = bars(2, timeframe="M5")
    import_bars(root, m5, timeframe="M5")
    before = persist(root, calendar, m5, timeframe="M5")
    assert before["record"]["quality_status"] == STATUS_PASS

    m1 = bars(10)
    m1[4] = bar(m1[4].timestamp, close=2011.0)
    import_bars(root, m1)
    first = persist(root, calendar, m5, timeframe="M5")
    assert first["record"]["quality_status"] == STATUS_INCOMPLETE
    changed = compare_quality_reports(root, before["report_id"], first["report_id"])
    assert changed["status"] == "NOT_COMPARABLE"
    assert changed["reasons"] == ["effective_cross_checks_changed"]
    assert changed["findings"] is None
    assert changed["change_summary"]["quality_result_changed"] is None
    assert changed["change_summary"]["quality_options_changed"] is False
    assert changed["change_summary"]["auxiliary_data_changed"] is True
    assert changed["change_summary"]["data_changed"] is True
    assert changed["dimensions"]["effective_cross_checks"]["target"] == [
        {"target_timeframe": "M5", "reference_timeframe": "M1"}
    ]

    manifest = paths(root).manifest_path
    inputs = first["record"]["fingerprint"]["input"]
    assert inputs["input_schema_version"] == 2
    assert inputs["auxiliary_inputs"] == [{
        "timeframe": "M1",
        "generation": 1,
        "manifest_hash": sha256_file(manifest),
        "store_content_hash": json.loads(manifest.read_bytes())["content_hash"],
    }]
    # An intermediate close does not affect the M5 aggregate or its findings.
    m1[1] = bar(m1[1].timestamp, close=2000.5)
    import_bars(root, m1)
    second = persist(root, calendar, m5, timeframe="M5")
    assert second["report_id"] != first["report_id"]
    assert second["written"] is True
    assert persist(root, calendar, m5, timeframe="M5")["idempotent"] is True
    diff = compare_quality_reports(root, first["report_id"], second["report_id"])
    assert diff["status"] == "COMPARABLE"
    assert diff["dimensions"]["auxiliary_inputs"]["target"][0]["generation"] == 2
    assert diff["change_summary"]["data_changed"] is True
    assert diff["change_summary"]["auxiliary_data_changed"] is True
    assert diff["change_summary"]["quality_result_changed"] is False


def test_explicit_cross_tracks_missing_and_available_target(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)
    missing = persist(root, calendar, items, cross_timeframes=["M5"])
    import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    available = persist(root, calendar, items, cross_timeframes=["M5"])
    result = compare_quality_reports(root, missing["report_id"], available["report_id"])
    assert result["dimensions"]["effective_cross_checks"]["changed"] is False
    assert result["dimensions"]["auxiliary_inputs"]["base"][0]["generation"] is None
    assert result["dimensions"]["auxiliary_inputs"]["target"][0]["timeframe"] == "M5"
    assert result["change_summary"]["data_changed"] is True


@pytest.mark.parametrize("state", ["missing", "failed", "empty"])
def test_skipped_cross_cannot_establish_auxiliary_change(tmp_path: Path, state: str) -> None:
    from quant_runtime.data.store_manifest import build_manifest, write_manifest_atomic

    root, items = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)
    import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    checked = persist(root, calendar, items, cross_timeframes=["M5"])
    primary = paths(root)
    if state == "missing":
        primary.manifest_path.unlink()
    elif state == "failed":
        primary.manifest_path.write_bytes(b"{broken")
    else:
        empty = build_manifest(
            source=primary.source, symbol=primary.symbol, timeframe=primary.timeframe,
            months=(), revision_files=(), manifest_revision=2,
            created_at=iso_utc(BASE), last_command="test", writer={},
        )
        write_manifest_atomic(primary.dataset_dir, empty)
    skipped = persist(root, calendar, items, cross_timeframes=["M5"])
    assert skipped["quality_report"]["checks"]["store_integrity"] == state
    for a, b in [(checked, skipped), (skipped, checked)]:
        result = compare_quality_reports(root, a["report_id"], b["report_id"])
        assert result["reasons"] == ["effective_cross_checks_changed"]
        summary = result["change_summary"]
        assert summary["auxiliary_data_changed"] is None
        assert summary["data_changed"] is True
        assert summary["quality_result_changed"] is None


def test_changed_options_do_not_hide_a_shared_auxiliary_revision(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=10)
    calendar = verified_calendar(tmp_path)
    import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    first = persist(root, calendar, items, cross_timeframes=["M5"])
    import_bars(root, bars(2, timeframe="M5"), timeframe="M5")
    second = persist(root, calendar, items, cross_timeframes=["M5", "H1"])
    result = compare_quality_reports(root, first["report_id"], second["report_id"])
    assert result["status"] == "NOT_COMPARABLE"
    assert result["change_summary"]["auxiliary_data_changed"] is True
    assert result["change_summary"]["data_changed"] is True
    assert result["change_summary"]["quality_result_changed"] is None


def test_cross_input_fingerprint_must_match_snapshot(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    result = persist(root, verified_calendar(tmp_path), items, cross_timeframes=["M5"])
    record = result["record"]
    record["fingerprint"]["input"]["auxiliary_inputs"][0]["generation"] += 1
    record["report_id"] = canonical_sha(record["fingerprint"])
    record.pop("report_hash")
    record["report_hash"] = canonical_sha(record)
    path = Path(result["path"]).with_name(record["report_id"] + ".json")
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(DataError) as raised:
        get_quality_report(root, record["report_id"])
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID


@pytest.mark.parametrize(
    ("change", "legacy_details"),
    [({"close": 2002.0}, False), ({"tick_volume": 8}, False), ({"close": 2002.0}, True)],
)
def test_compare_cross_failures_moving_between_pairs(
    tmp_path: Path, change: dict[str, Any], legacy_details: bool
) -> None:
    from dataclasses import replace

    root, items = base_store(tmp_path, count=15)
    calendar = verified_calendar(tmp_path)
    targets = ["M5", "M15"]

    def evaluate(failing: str) -> str:
        for timeframe, size in zip(targets, (5, 15)):
            rows = [
                replace(row, tick_volume=10 * size)
                for row in bars(15 // size, timeframe=timeframe)
            ]
            if timeframe == failing:
                rows[0] = replace(rows[0], **change)
            import_bars(root, rows, timeframe)
        # Both checks evaluate exactly one target bar with a full reference.
        report = build_quality_report(
            paths(root), calendar, requested_from=BASE, requested_to=BASE + 5 * 60_000,
            cross_timeframes=targets,
        )
        assert len(report["issues"]) == 1
        if legacy_details:
            # Earlier v2 snapshots have complete checks but unlabelled findings.
            details = report["issues"][0]["details"]
            details.pop("target", None)
            details.pop("reference", None)
        return persist_quality_report(paths(root), report, cross_timeframes=targets)["report_id"]

    before = evaluate("M5")
    after = evaluate("M15")
    result = compare_quality_reports(root, before, after)
    summary = result["change_summary"]
    assert result["status"] == "COMPARABLE"
    assert summary["quality_status_changed"] is False
    assert summary["quality_result_changed"] is True
    assert summary["cross_timeframe_result_changed"] is True
    assert summary["findings_changed"] is (not legacy_details)
    if not legacy_details:
        assert result["findings"]["persistent"] == []
        for key, timeframe in (("resolved", "M5"), ("added", "M15")):
            details = result["findings"][key][0]["details"]
            assert (details["target"], details["reference"]) == (timeframe, "M1")


def test_cross_result_distinguishes_evidence_from_auxiliary_identity(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    calendar = verified_calendar(tmp_path)

    def evaluate(close: float, *, auto_cross: bool = True) -> str:
        import_bars(root, [bar(BASE, timeframe="M5", close=close)], "M5")
        return persist(
            root, calendar, items, cross_timeframes=["M5"], auto_cross=auto_cross
        )["report_id"]

    first = evaluate(2010.0)
    second = evaluate(2020.0)
    changed = compare_quality_reports(root, first, second)["change_summary"]
    assert changed["findings_changed"] is False
    assert changed["cross_timeframe_result_changed"] is True  # Different OHLC example.
    assert changed["quality_result_changed"] is True

    restored = evaluate(2010.0)
    same = compare_quality_reports(root, first, restored)["change_summary"]
    assert same["auxiliary_data_changed"] is True
    assert same["cross_timeframe_result_changed"] is False
    assert same["quality_result_changed"] is False

    other = evaluate(2020.0, auto_cross=False)
    incomparable = compare_quality_reports(root, first, other)["change_summary"]
    assert incomparable["cross_timeframe_result_changed"] is None
    assert incomparable["quality_result_changed"] is None


def test_legacy_cross_report_remains_verifiable_without_inventing_inputs(tmp_path: Path) -> None:
    root, items = base_store(tmp_path, count=5)
    import_bars(root, bars(1, timeframe="M5"), timeframe="M5")
    new = persist(root, verified_calendar(tmp_path), items, cross_timeframes=["M5"])
    old = copy.deepcopy(new["record"])
    quality = old["quality_report"]
    quality["cross_timeframe"]["reports"][0].pop("auxiliary_input", None)
    fingerprint = old["fingerprint"]
    inputs = fingerprint["input"]
    inputs["input_schema_version"] = 1
    inputs.pop("effective_cross_checks", None)
    inputs.pop("auxiliary_inputs", None)
    fingerprint["quality_content_hash"] = canonical_sha(
        {k: v for k, v in quality.items() if k != "generated_at"}
    )
    old["report_id"] = canonical_sha(fingerprint)
    old.pop("report_hash")
    old["report_hash"] = canonical_sha(old)
    legacy_path = Path(new["path"]).with_name(old["report_id"] + ".json")
    legacy_path.write_text(json.dumps(old), encoding="utf-8")
    assert get_quality_report(root, old["report_id"]) == old
    result = compare_quality_reports(root, old["report_id"], new["report_id"])
    assert "auxiliary_inputs_unavailable" in result["reasons"]
    assert result["change_summary"]["quality_result_changed"] is None
    assert result["change_summary"]["data_changed"] is None
    assert verify_quality_reports(root)["checked"] == 2


def test_comparison_never_infers_unchanged_from_truncated_findings(tmp_path: Path) -> None:
    root = tmp_path / "data"
    calendar = verified_calendar(tmp_path)
    items = bars(1003)
    import_bars(root, items[::2])
    before = persist(root, calendar, items)
    assert before["record"]["counts"]["issues_omitted"] == 1
    import_bars(root, [items[-2]])
    after = persist(root, calendar, items)
    assert before["record"]["findings"] == after["record"]["findings"]
    for a, b in [(before, after), (after, before), (before, before)]:
        result = compare_quality_reports(root, a["report_id"], b["report_id"])
        assert result["status"] == "NOT_COMPARABLE"
        assert "findings_truncated" in result["reasons"]
        assert result["findings"] is None
        assert result["change_summary"]["findings_changed"] is None
        assert result["change_summary"]["quality_result_changed"] is None
        assert result["change_summary"]["findings_total_changed"] is (a is not b)
    assert result["dimensions"]["findings_total"]["base"] == 501
    assert after["record"]["counts"]["total"] == 500


def test_compare_calendar_and_engine_changes(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    v1 = verified_calendar(tmp_path, name="v1.json", calendar_version="2026.1")
    v2 = verified_calendar(tmp_path, name="v2.json", calendar_version="2026.2")
    a = persist(root, v1, items)
    b = persist(root, v2, items, now_ms=BASE + 10**8 + 60_000)
    calendar_diff = compare_quality_reports(root, a["report_id"], b["report_id"])
    assert calendar_diff["status"] == "COMPARABLE"
    assert calendar_diff["change_summary"]["calendar_changed"] is True
    assert calendar_diff["change_summary"]["quality_result_changed"] is False

    engine = persist(
        root, v1, items, rule_version="other-engine", now_ms=BASE + 10**8 + 120_000
    )
    engine_diff = compare_quality_reports(root, a["report_id"], engine["report_id"])
    assert engine_diff["status"] == "NOT_COMPARABLE"
    assert engine_diff["comparable"] is False
    assert "quality_engine_version_changed" in engine_diff["reasons"]
    assert engine_diff["findings"] is None


def test_compare_added_findings_across_stores(tmp_path: Path) -> None:
    calendar = verified_calendar(tmp_path)
    items = bars(120)
    full_root = tmp_path / "full"
    missing_root = tmp_path / "missing"
    import_bars(full_root, items)
    missing = list(items)
    del missing[50]
    import_bars(missing_root, missing)
    clean = persist(full_root, calendar, items)
    degraded = persist(missing_root, calendar, items)

    copied = (
        full_root
        / "quality-reports"
        / "exness-mt5"
        / "XAUUSDm"
        / "M1"
        / f"{degraded['report_id']}.json"
    )
    shutil.copyfile(degraded["path"], copied)

    result = compare_quality_reports(full_root, clean["report_id"], degraded["report_id"])
    assert result["status"] == "COMPARABLE"
    assert result["quality_status_change"]["from"] == STATUS_PASS
    assert result["quality_status_change"]["to"] == STATUS_INCOMPLETE
    assert result["findings"]["counts"]["added"] > 0


def test_compare_persistent_findings(tmp_path: Path) -> None:
    root = tmp_path / "data"
    calendar = verified_calendar(tmp_path)
    items = bars(120)
    missing = list(items)
    del missing[50]
    import_bars(root, missing)
    first = persist(root, calendar, items)

    extra = bars(121)[-1]
    import_bars(root, list(missing) + [extra])
    second = persist(
        root,
        calendar,
        items,
        now_ms=BASE + 10**8 + 60_000,
    )
    result = compare_quality_reports(root, first["report_id"], second["report_id"])
    assert result["status"] == "COMPARABLE"
    assert result["quality_status_change"]["changed"] is False
    assert result["findings"]["counts"]["persistent"] > 0
    assert result["findings"]["counts"]["added"] == 0
    assert result["findings"]["counts"]["resolved"] == 0


def test_compare_different_requested_range_is_not_comparable(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    full = persist(root, calendar, items)
    partial = persist(
        root,
        calendar,
        items,
        requested_to=items[60].timestamp,
        now_ms=BASE + 10**8 + 60_000,
    )
    result = compare_quality_reports(root, full["report_id"], partial["report_id"])
    assert result["status"] == "NOT_COMPARABLE"
    assert "requested_range_changed" in result["reasons"]
    assert result["change_summary"]["quality_result_changed"] is None


def test_concurrent_publish_race_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)

    def racing_link(source: object, target: object) -> None:
        shutil.copyfile(str(source), str(target))
        raise FileExistsError

    monkeypatch.setattr(reports_module.os, "link", racing_link)
    first = persist(root, calendar, items)
    assert first["written"] is False
    assert first["idempotent"] is True
    assert len(list((root / "quality-reports").rglob("*.json"))) == 1


def _synchronize_publishers(barrier: Any) -> None:
    """Make both workers finish their temp files before either can publish."""
    real_link = os.link

    def synchronized_link(source: Path, target: Path) -> None:
        barrier.wait(timeout=30)
        real_link(source, target)

    reports_module.os.link = synchronized_link


def _publish_in_worker(root: Path, report: dict[str, Any]) -> dict[str, Any]:
    try:
        return persist_quality_report(paths(root), report)
    except DataError as exc:
        # DataError cannot round-trip through the process pool's pickle protocol.
        raise RuntimeError(str(exc)) from exc


def test_two_processes_publish_one_report(tmp_path: Path) -> None:
    root, _ = base_store(tmp_path)
    store = paths(root)
    report = build_quality_report(store, verified_calendar(tmp_path), now_ms=BASE + 10**8)
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(
        max_workers=2,
        mp_context=context,
        initializer=_synchronize_publishers,
        initargs=(context.Barrier(2),),
    ) as pool:
        futures = [pool.submit(_publish_in_worker, root, report) for _ in range(2)]
        results = [future.result() for future in futures]

    assert sorted((r["written"], r["idempotent"]) for r in results) == [
        (False, True),
        (True, False),
    ]
    target = Path(results[0]["path"])
    assert results[0]["record"] == results[1]["record"] == load_quality_report(target)
    assert list(target.parent.iterdir()) == [target]


def test_temp_creation_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)

    def fail_mkstemp(*args: object, **kwargs: object):
        raise OSError("no space")

    monkeypatch.setattr(reports_module.tempfile, "mkstemp", fail_mkstemp)
    with pytest.raises(DataError) as raised:
        persist(root, calendar, items)
    assert raised.value.code is DataErrorCode.STORE_IO
    assert not list((root / "quality-reports").rglob("*.json"))


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e9999"])
def test_nonfinite_number_invalidates_only_its_report(tmp_path: Path, token: str) -> None:
    root, items = base_store(tmp_path)
    calendar = verified_calendar(tmp_path)
    good = persist(root, calendar, items)
    bad = persist(root, calendar, items, requested_to=items[60].timestamp)
    path = Path(bad["path"])
    bad["record"]["quality_report"]["counts"]["errors"] = "bad-number"
    path.write_text(
        json.dumps(bad["record"]).replace('"bad-number"', token), encoding="utf-8"
    )

    with pytest.raises(DataError) as raised:
        load_quality_report(path)
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID
    assert raised.value.details["path"] == path.name
    with pytest.raises(DataError) as raised:
        get_quality_report(root, bad["report_id"])
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID

    listing = list_quality_reports(root)
    assert listing["ok"] is False
    assert [entry["report_id"] for entry in listing["reports"]] == [good["report_id"]]
    assert listing["invalid_reports"][0]["code"] == "quality_report_invalid"
    verification = verify_quality_reports(root)
    assert verification["checked"] == 2
    assert [entry["report_id"] for entry in verification["valid"]] == [good["report_id"]]
    assert verification["invalid"] == listing["invalid_reports"]


def test_cli_verify_nonfinite_report_returns_structured_error(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    bad = persist(root, verified_calendar(tmp_path), items)
    bad["record"]["quality_report"]["counts"]["errors"] = float("nan")
    Path(bad["path"]).write_text(json.dumps(bad["record"]), encoding="utf-8")

    common = [sys.executable, "-m", "quant_runtime.data.cli"]
    verified = subprocess.run(
        common + ["quality", "verify", "--root", str(root), "--json"],
        cwd=SRC.parent,
        env={**os.environ, "PYTHONPATH": str(SRC)},
        capture_output=True,
        text=True,
    )
    assert verified.returncode == 6, verified.stderr
    payload = json.loads(verified.stdout)
    assert payload["ok"] is False
    assert payload["invalid"][0]["code"] == "quality_report_invalid"
    assert "Traceback" not in verified.stderr


@pytest.mark.parametrize(
    ("field", "value"),
    [("report_id", "BAD"), ("created_at", "0001-01-01T00:00:00+14:00")],
)
def test_corrupt_metadata_is_a_report_error(tmp_path: Path, field: str, value: str) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    result["record"][field] = value
    Path(result["path"]).write_text(json.dumps(result["record"]), encoding="utf-8")

    with pytest.raises(DataError) as raised:
        get_quality_report(root, result["report_id"])
    assert raised.value.code is DataErrorCode.QUALITY_REPORT_INVALID
    with pytest.raises(DataError) as raised:
        get_quality_report(root, "BAD")
    assert raised.value.code is DataErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize(
    "content", ["{broken", "[" * 10000 + "]" * 10000], ids=["malformed", "too-deep"]
)
def test_verify_all_marks_invalid_reports(tmp_path: Path, content: str) -> None:
    root, items = base_store(tmp_path)
    result = persist(root, verified_calendar(tmp_path), items)
    path = Path(result["path"])
    path.write_text(content, encoding="utf-8")
    verification = verify_quality_reports(root)
    assert verification["ok"] is False
    assert verification["checked"] == 1
    assert verification["valid"] == []
    assert verification["invalid"][0]["code"] == "quality_report_invalid"

    missing = verify_quality_reports(root, report_id="0" * 64)
    assert missing["ok"] is False
    assert missing["invalid"][0]["code"] == "quality_report_not_found"


def test_persistence_is_read_only_for_store_and_calendar(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar_path = write_calendar(tmp_path)
    calendar = load_calendar(calendar_path)
    before_root = tree_sha(root / "market")
    before_calendar = sha256_file(calendar_path)
    before_dirs = {
        str(path.relative_to(root)).replace(os.sep, "/")
        for path in (root / "market").rglob("*")
        if path.is_dir()
    }

    persist(root, calendar, items)

    assert tree_sha(root / "market") == before_root
    assert sha256_file(calendar_path) == before_calendar
    assert {
        str(path.relative_to(root)).replace(os.sep, "/")
        for path in (root / "market").rglob("*")
        if path.is_dir()
    } == before_dirs
    assert not list((root / "data").rglob("lock*")) if (root / "data").exists() else True


def test_cli_persist_and_verify(tmp_path: Path) -> None:
    root, items = base_store(tmp_path)
    calendar_path = write_calendar(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    common = [sys.executable, "-m", "quant_runtime.data.cli"]

    created = subprocess.run(
        common
        + [
            "quality",
            "report",
            "--root",
            str(root),
            "--timeframe",
            "M1",
            "--calendar",
            str(calendar_path),
            "--from",
            iso_utc(items[0].timestamp),
            "--to",
            iso_utc(items[-1].timestamp + 60_000),
            "--persist",
            "--json",
        ],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert created.returncode == 0, created.stderr
    payload = json.loads(created.stdout)
    assert payload["written"] is True
    report_id = payload["report_id"]

    verified = subprocess.run(
        common + ["quality", "verify", "--root", str(root), "--json"],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["ok"] is True
    assert json.loads(verified.stdout)["checked"] == 1

    compared = subprocess.run(
        common
        + [
            "quality",
            "compare",
            "--root",
            str(root),
            "--base",
            report_id,
            "--target",
            report_id,
            "--json",
        ],
        cwd=str(SRC.parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert compared.returncode == 0, compared.stderr
    assert json.loads(compared.stdout)["status"] == "COMPARABLE"
