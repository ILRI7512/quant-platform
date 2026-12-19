"""A2-1 CLI: import/status/verify, dry-run and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from quant_runtime.data import cli
from quant_runtime.data.calendar import load_calendar
from quant_runtime.data.quality_reports import generate_and_persist_quality_report
from quant_runtime.data.store import import_staging_file, write_lock

from calendar_helpers import calendar_payload, write_calendar
from store_helpers import BASE, bars, paths, stage


def run(capsys, *argv: str) -> tuple[int, dict]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else {}
    return code, payload


def base_args(root: Path, timeframe: str = "M1") -> list[str]:
    return ["--root", str(root), "--timeframe", timeframe, "--json"]


def test_import_then_status_then_verify(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(3))
    code, payload = run(
        capsys,
        "import",
        *base_args(tmp_path),
        "--staging",
        str(staging),
    )
    assert code == 0
    assert payload["ok"] is True
    imported = payload["import"]
    assert imported["status"] == "ok"
    assert imported["inserted"] == 3
    assert imported["affected_months"][0]["generation"] == 1

    code, payload = run(capsys, "status", *base_args(tmp_path))
    assert code == 0
    assert payload["status"] == "ok"
    assert payload["manifest_revision"] == 1
    assert payload["totals"]["rows"] == 3
    assert payload["months"][0]["path"] == "v1/2026/2026-01.g0001.parquet"
    assert payload["provenance"]["status"] == "unverified"

    code, payload = run(capsys, "verify", *base_args(tmp_path))
    assert code == 0
    assert payload["status"] == "verified"
    assert payload["rows"] == 3


def test_repeat_import_via_cli_is_unchanged(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(3))
    code, first = run(capsys, "import", *base_args(tmp_path), "--staging", str(staging))
    assert code == 0
    before = paths(tmp_path).manifest_path.read_bytes()
    code, payload = run(
        capsys, "import", *base_args(tmp_path), "--staging", str(staging)
    )
    assert code == 0
    assert payload["import"]["status"] == "unchanged"
    assert payload["import"]["inserted"] == 0
    assert payload["import"]["revisions"] == 0
    assert payload["import"]["manifest_revision_after"] == 1
    assert paths(tmp_path).manifest_path.read_bytes() == before
    code, verified = run(capsys, "verify", *base_args(tmp_path))
    assert code == 0
    assert verified["orphans"] == []
    expected_hash = first["import"]["affected_months"][0]["content_hash"]
    assert verified["files"][0]["content_hash"] == expected_hash


def test_verify_single_file(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(2))
    cli.main(["import", *base_args(tmp_path), "--staging", str(staging)])
    capsys.readouterr()
    target = tmp_path / "market/exness-mt5/XAUUSDm/M1/v1/2026/2026-01.g0001.parquet"
    standalone = tmp_path / "standalone"
    standalone.mkdir()
    copy = standalone / target.name
    copy.write_bytes(target.read_bytes())
    args = ("verify", "--root", str(standalone), "--json", "--file", str(copy))
    code, payload = run(capsys, *args)
    assert code == 0
    assert payload["status"] == "verified"
    assert payload["rows"] == 2
    assert payload["month"] == "2026-01"

    table = pq.read_table(copy)
    index = table.schema.get_field_index("logical_hash")
    hashes = table.column(index).to_pylist()
    hashes[0] = bytes(32)
    field = table.schema.field(index)
    pq.write_table(table.set_column(index, field, pa.array(hashes, type=field.type)), copy)
    code, payload = run(capsys, *args)
    assert code == 6
    assert payload["error"]["code"] == "file_integrity"
    assert "logical_hash" in payload["error"]["message"]


def test_import_dry_run_writes_nothing(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(3))
    code, payload = run(
        capsys,
        "import",
        *base_args(tmp_path),
        "--staging",
        str(staging),
        "--dry-run",
    )
    assert code == 0
    assert payload["import"]["status"] == "dry_run"
    assert payload["import"]["inserted"] == 3
    assert not paths(tmp_path).dataset_dir.exists()
    assert not paths(tmp_path).lock_path.exists()
    assert not paths(tmp_path).manifest_path.exists()


def test_lock_conflict_returns_7(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(2))
    with write_lock(paths(tmp_path)):
        code, payload = run(
            capsys, "import", *base_args(tmp_path), "--staging", str(staging)
        )
    assert code == 7
    assert payload["ok"] is False
    assert payload["error"]["code"] == "store_locked"


def test_verify_dataset_requires_timeframe(tmp_path: Path, capsys) -> None:
    code, payload = run(capsys, "verify", "--root", str(tmp_path), "--json")
    assert code == 2
    assert payload["error"]["code"] == "invalid_argument"


def test_verify_missing_file_returns_6(tmp_path: Path, capsys) -> None:
    code, payload = run(
        capsys,
        "verify",
        "--root",
        str(tmp_path),
        "--json",
        "--file",
        str(tmp_path / "missing.parquet"),
    )
    assert code == 6
    assert payload["error"]["code"] in {"file_integrity", "manifest_invalid"}


def test_corrupt_store_returns_6(tmp_path: Path, capsys) -> None:
    staging = stage(tmp_path, bars(2))
    cli.main(["import", *base_args(tmp_path), "--staging", str(staging)])
    capsys.readouterr()
    target = next(paths(tmp_path).dataset_dir.rglob("*.parquet"))
    target.write_bytes(target.read_bytes() + b"junk")
    code, payload = run(capsys, "verify", *base_args(tmp_path))
    assert code == 6
    assert payload["ok"] is False


def test_status_absent_is_not_an_error(tmp_path: Path, capsys) -> None:
    code, payload = run(capsys, "status", *base_args(tmp_path))
    assert code == 0
    assert payload["status"] == "absent"
    assert payload["manifest_revision"] == 0


def binding_report(root: Path, *, calendar: Path | None = None, gap: bool = False) -> dict:
    rows = bars(5)
    if gap:
        del rows[2]
    import_staging_file(stage(root, rows), root=root, timeframe="M1")
    return generate_and_persist_quality_report(
        paths(root),
        load_calendar(calendar) if calendar else None,
        requested_from=BASE,
        requested_to=BASE + 300_000,
    )


@pytest.mark.parametrize(
    "case,quality,state,verify_exit",
    [
        ("no-calendar", "UNKNOWN", "MATCH", 0),
        ("gap", "INCOMPLETE", "MATCH", 0),
        ("changed", "PASS", "STALE", 6),
        ("missing-calendar", "PASS", "UNVERIFIABLE", 6),
    ],
)
def test_binding_cli_matrix(tmp_path: Path, capsys, case, quality, state, verify_exit) -> None:
    calendar = None if case == "no-calendar" else write_calendar(tmp_path)
    report = binding_report(tmp_path, calendar=calendar, gap=case == "gap")
    args = [*base_args(tmp_path), "--quality", "--report-id", report["report_id"]]
    if calendar and case != "missing-calendar":
        args.extend(["--calendar", str(calendar)])
    if case == "changed":
        manifest = paths(tmp_path).manifest_path
        manifest.write_bytes(manifest.read_bytes() + b"\n")

    for command, expected in (("status", 0), ("verify", verify_exit)):
        code, payload = run(capsys, command, *args)
        assert code == expected
        assert set(payload) == {
            "ok", "report_id", "report_valid", "reported_quality_status",
            "requested_range", "quality_binding",
        }
        assert payload["ok"] is (expected == 0)
        assert payload["report_valid"] is True
        assert payload["report_id"] == report["report_id"]
        assert payload["reported_quality_status"] == quality
        assert payload["requested_range"] == report["record"]["requested_range"]
        binding = payload["quality_binding"]
        assert binding["state"] == state
        assert binding["recorded"]["generation"] == binding["observed"]["generation"] == 1
        if case == "changed":
            assert "manifest_hash_changed" in binding["reasons"]
        elif case == "missing-calendar":
            assert "calendar_evidence_missing" in binding["reasons"]
        else:
            assert binding["reasons"] == []


@pytest.mark.parametrize(
    "args",
    [
        ["--timeframe", "M1", "--quality"],
        ["--timeframe", "M2", "--quality", "--report-id", "a" * 64],
        ["--timeframe", "M1", "--quality", "--report-id"],
        ["--timeframe", "M1", "--quality", "--report-id", "a" * 64, "--calendar"],
        ["--timeframe", "M1", "--quality", "--report-id", "bad-id"],
        ["--quality", "--report-id", "a" * 64],
        ["--timeframe", "M1", "--report-id", "a" * 64],
        ["--timeframe", "M1", "--calendar", "calendar.json"],
    ],
)
def test_binding_rejects_invalid_options(tmp_path: Path, capsys, args) -> None:
    for command in ("status", "verify"):
        code, payload = run(capsys, command, "--root", str(tmp_path), "--json", *args)
        assert code == 2
        assert payload["ok"] is False
        assert payload["error"]["code"] == "invalid_argument"


def test_ordinary_status_still_requires_timeframe_at_parse_time(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(["status", "--root", str(tmp_path), "--json"])
    assert error.value.code == 2


@pytest.mark.parametrize("command,status", [("status", "ok"), ("verify", "verified")])
def test_store_root_abbreviation(tmp_path: Path, capsys, command: str, status: str) -> None:
    import_staging_file(stage(tmp_path, bars(3)), root=tmp_path, timeframe="M1")
    code, payload = run(capsys, command, "--r", str(tmp_path), "--timeframe", "M1", "--json")
    assert code == 0
    assert payload["status"] == status


@pytest.mark.parametrize("flag,value", [("--file", "unused.parquet"), ("--month", "2026-01")])
def test_binding_rejects_single_file_options(tmp_path: Path, capsys, flag, value) -> None:
    code, payload = run(
        capsys, "verify", *base_args(tmp_path), "--quality", "--report-id", "a" * 64,
        flag, value,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_argument"


@pytest.mark.parametrize(
    "case,expected,error",
    [
        ("wrong-timeframe", 2, "invalid_argument"),
        ("calendar-unreadable", 2, "calendar_invalid"),
        ("not-found", 4, "quality_report_not_found"),
        ("corrupt", 6, "quality_report_invalid"),
        ("duplicate", 6, "quality_report_invalid"),
        ("misplaced", 6, "quality_report_invalid"),
        ("manifest", 6, "manifest_invalid"),
        ("parquet", 6, "file_integrity"),
    ],
)
def test_binding_cli_errors(tmp_path: Path, capsys, case, expected, error) -> None:
    report = binding_report(tmp_path)
    path = Path(report["path"])
    timeframe = "M5" if case == "wrong-timeframe" else "M1"
    identifier = "a" * 64 if case == "not-found" else report["report_id"]
    args = [*base_args(tmp_path, timeframe), "--quality", "--report-id", identifier]
    if case == "calendar-unreadable":
        args.extend(["--calendar", str(tmp_path / "missing.json")])
    elif case == "corrupt":
        path.write_bytes(b"{")
    elif case in ("duplicate", "misplaced"):
        other = path.parent.parent / "M5" / path.name
        other.parent.mkdir()
        if case == "duplicate":
            other.write_bytes(path.read_bytes())
        else:
            path.rename(other)
    elif case == "manifest":
        manifest = paths(tmp_path).manifest_path
        data = json.loads(manifest.read_bytes())
        data["timeframe"] = "M5"
        manifest.write_text(json.dumps(data), encoding="utf-8")
    elif case == "parquet":
        next(paths(tmp_path).dataset_dir.rglob("*.parquet")).write_bytes(b"broken")

    for command in ("status", "verify"):
        code, payload = run(capsys, command, *args)
        assert code == expected
        assert payload["ok"] is False
        assert payload["error"]["code"] == error
        assert "quality_binding" not in payload


@pytest.mark.parametrize(
    "document",
    [
        pytest.param("{", id="invalid-json"),
        pytest.param("[" * 10_000 + "]" * 10_000, id="deep-json"),
        pytest.param('{"value":' + "1" * 10_000 + "}", id="large-integer"),
        pytest.param(
            '{"timezone":"UTC",' + json.dumps(calendar_payload())[1:], id="duplicate-key",
        ),
        pytest.param(json.dumps(calendar_payload(calendar_schema_version=True)), id="bool-schema"),
        pytest.param(json.dumps(calendar_payload(calendar_schema_version=1.0)), id="float-schema"),
        pytest.param(json.dumps(calendar_payload(timezone="../bad")), id="invalid-zone"),
        pytest.param(json.dumps(calendar_payload(timezone=r"America\New_York")), id="backslash"),
        pytest.param(json.dumps(calendar_payload(timezone="x/y/" * 1000 + "x")), id="deep-zone"),
        *[
            pytest.param(
                json.dumps(calendar_payload(holidays=[{
                    "date": "2026-01-01", "closed": False, "sessions": special,
                }])),
                id=name,
            )
            for name, special in (
                ("duplicate", [{"start": "10:00", "end": "12:00"}] * 2),
                ("overlap", [
                    {"start": "10:00", "end": "12:00"}, {"start": "11:00", "end": "13:00"},
                ]),
                ("overnight-overlap", [{"start": "22:00", "end": "01:00"}]),
            )
        ],
        pytest.param(
            json.dumps(calendar_payload(
                weekly_sessions=[{"weekday": 1, "start": "00:00", "end": "18:00bad"}]
            )),
            id="invalid-session-end",
        ),
        *[
            pytest.param(json.dumps(calendar_payload())[:-1] + ',"extra":' + token + "}", id=token)
            for token in ("NaN", "Infinity", "-Infinity", "1e999")
        ],
    ],
)
def test_binding_rejects_malformed_calendar(tmp_path: Path, capsys, document: str) -> None:
    report = binding_report(tmp_path)
    calendar = tmp_path / "calendar.json"
    calendar.write_text(document, encoding="utf-8")
    for command in ("status", "verify"):
        code, payload = run(
            capsys, command, *base_args(tmp_path), "--quality",
            "--report-id", report["report_id"], "--calendar", str(calendar),
        )
        assert code == 2
        assert payload["error"]["code"] == "calendar_invalid"


@pytest.mark.parametrize("command", ["status", "verify"])
@pytest.mark.parametrize("closed_day", [None, "2026-03-09", "2026-03-10"])
def test_binding_rejects_weekly_dst_overlap(
    tmp_path: Path, capsys, command: str, closed_day: str | None,
) -> None:
    report = binding_report(tmp_path)
    # On March 8 the missing 02:30 shifts to 03:30, so the sessions overlap
    # from 07:00 to 07:30 UTC regardless of an unrelated closure.
    calendar = write_calendar(
        tmp_path,
        timezone="America/New_York",
        weekly_sessions=[
            {"weekday": 7, "start": "01:00", "end": "02:30"},
            {"weekday": 7, "start": "03:00", "end": "04:00"},
        ],
        holidays=[{"date": closed_day, "closed": True}] if closed_day else [],
    )
    code, payload = run(
        capsys, command, *base_args(tmp_path), "--quality",
        "--report-id", report["report_id"], "--calendar", str(calendar),
    )
    assert code == 2
    assert payload["ok"] is False
    assert payload["error"]["code"] == "calendar_invalid"
    assert "quality_binding" not in payload


@pytest.mark.parametrize("method", ["read_bytes", "iterdir"])
def test_binding_requires_readable_history(tmp_path: Path, capsys, monkeypatch, method) -> None:
    report = binding_report(tmp_path)
    path = Path(report["path"])
    denied = path if method == "read_bytes" else path.parent
    original = getattr(Path, method)

    def restricted(item: Path):
        if item == denied:
            raise PermissionError("exclusive access to history")
        return original(item)

    monkeypatch.setattr(Path, method, restricted)
    for command, status in (("status", "ok"), ("verify", "verified")):
        code, payload = run(capsys, command, *base_args(tmp_path))
        assert code == 0
        assert payload["status"] == status
        assert "quality_binding" not in payload
        code, payload = run(
            capsys, command, *base_args(tmp_path), "--quality", "--report-id", report["report_id"],
        )
        assert code == 6
        assert payload["error"]["code"] == "store_io"


def test_history_verify_only_checks_report(tmp_path: Path, capsys) -> None:
    report = binding_report(tmp_path)
    paths(tmp_path).manifest_path.write_bytes(b"{")
    code, payload = run(
        capsys, "quality", "verify", *base_args(tmp_path), "--report-id", report["report_id"],
    )
    assert code == 0
    assert payload["checked"] == 1
    assert "quality_binding" not in payload
