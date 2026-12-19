"""quant-data CLI: exit codes, read-only commands and staging-only writes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fake_mt5"
SRC = Path(__file__).resolve().parents[1] / "src"
BASE = 1_704_499_200  # 2024-01-06T00:00:00Z


def rows(count: int, *, last_close: float | None = None) -> list[dict[str, object]]:
    payload: list[dict[str, object]] = [
        {
            "time": BASE + index * 3600,
            "open": 2000.0,
            "high": 2002.0,
            "low": 1998.0,
            "close": 2001.0,
            "tick_volume": 5,
            "real_volume": 1,
            "spread": 20,
        }
        for index in range(count)
    ]
    if last_close is not None and payload:
        payload[-1]["close"] = last_close
        payload[-1]["high"] = max(float(payload[-1]["high"]), last_close)
    return payload


def run(tmp_path: Path, args: list[str], scenario: dict[str, object] | None = None) -> subprocess.CompletedProcess[str]:
    scenario_path = tmp_path / "scenario.json"
    scenario_path.write_text(json.dumps(scenario or {}), encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(SRC), str(FIXTURES)])
    env["FAKE_MT5_SCENARIO_PATH"] = str(scenario_path)
    env["FAKE_MT5_CALL_LOG"] = str(tmp_path / "calls.log")
    return subprocess.run(
        [sys.executable, "-m", "quant_runtime.data.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )


def payload(result: subprocess.CompletedProcess[str]) -> dict[str, object]:
    return json.loads(result.stdout)


class TestHelpAndArguments:
    def test_top_level_help_lists_only_read_only_commands(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "quant_runtime.data.cli", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONPATH": str(SRC)},
            timeout=30,
        )
        assert result.returncode == 0
        for command in ("doctor", "ranges", "backfill", "update"):
            assert command in result.stdout
        for forbidden in ("order_send", "account_info", "positions_get", "trade_"):
            assert forbidden not in result.stdout.lower()

    def test_missing_required_argument_uses_argparse_exit(self, tmp_path: Path) -> None:
        assert run(tmp_path, ["backfill", "--json"]).returncode == 2

    def test_invalid_timeout_is_exit_2(self, tmp_path: Path) -> None:
        result = run(tmp_path, ["doctor", "--json", "--timeout", "0"])
        assert result.returncode == 2
        assert "timeout" in (result.stdout + result.stderr)


class TestReadOnlyCommands:
    def test_doctor_writes_nothing(self, tmp_path: Path) -> None:
        root = tmp_path / "data"
        result = run(tmp_path, ["doctor", "--json", "--root", str(root)])
        assert result.returncode == 0
        doctor = payload(result)
        assert doctor["terminal"]["company"] == "Fake Broker"
        assert doctor["symbol"]["name"] == "XAUUSDm"
        assert not root.exists()

    def test_ranges_writes_nothing(self, tmp_path: Path) -> None:
        root = tmp_path / "data"
        result = run(tmp_path, ["ranges", "--json", "--root", str(root)], {"rates": rows(3)})
        assert result.returncode == 0
        ranges = payload(result)
        assert set(ranges["timeframes"]) == {"M1", "M5", "M15", "H1", "H4"}
        entry = ranges["timeframes"]["M1"]
        assert entry["latest"]["time"] == BASE + 7200
        assert entry["oldest"]["time"] == BASE
        assert entry["oldest_status"] == "known"
        assert entry["oldest_method"] == "copy_rates_from_pos_date_verified"
        assert not root.exists()

    def test_ranges_oldest_unknown_still_outputs_latest_and_exits_zero(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "data"
        result = run(
            tmp_path,
            ["ranges", "--json", "--root", str(root)],
            {"rates": rows(3), "from_pos_none_positions": [1]},
        )
        assert result.returncode == 0
        entry = payload(result)["timeframes"]["M1"]
        assert entry["latest"]["time"] == BASE + 7200
        assert entry["oldest"] is None
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "verification_found_older_bar"
        assert not root.exists()

    def test_ranges_oldest_probe_exception_is_unknown_not_a_failure(
        self, tmp_path: Path
    ) -> None:
        result = run(
            tmp_path,
            ["ranges", "--json"],
            {"rates": rows(3), "from_pos_raises_positions": [1]},
        )
        assert result.returncode == 0
        entry = payload(result)["timeframes"]["M1"]
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "probe_error"

    def test_ranges_verification_none_is_unknown_not_a_failure(
        self, tmp_path: Path
    ) -> None:
        result = run(
            tmp_path,
            ["ranges", "--json"],
            {"rates": rows(3), "from_date_none": True},
        )
        assert result.returncode == 0
        entry = payload(result)["timeframes"]["M1"]
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "verification_error"
        assert "copy_rates_from returned None" in entry["oldest_error"]

    def test_ranges_latest_none_is_still_exit_three(self, tmp_path: Path) -> None:
        result = run(tmp_path, ["ranges", "--json"], {"from_pos_none": True})
        assert result.returncode == 3
        error = payload(result)["error"]
        assert error["code"] == "api_returned_none"
        assert "copy_rates_from_pos" in error["message"]

    def test_doctor_missing_symbol_is_a_classified_failure(self, tmp_path: Path) -> None:
        result = run(tmp_path, ["doctor", "--json", "--root", str(tmp_path / "data")], {"symbol_exists": False})
        assert result.returncode == 3
        assert payload(result)["error"]["code"] == "symbol_not_found"

    def test_missing_mt5_extra_is_exit_3(self, tmp_path: Path) -> None:
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                [str(SRC), str(Path(__file__).resolve().parent / "fixtures" / "mt5_unavailable")]
            ),
        }
        result = subprocess.run(
            [sys.executable, "-m", "quant_runtime.data.cli", "doctor", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=60,
        )
        assert result.returncode == 3
        assert payload(result)["error"]["code"] == "mt5_unavailable"


class TestBackfill:
    def test_backfill_writes_complete_staging_only(self, tmp_path: Path) -> None:
        root = tmp_path / "data"
        result = run(
            tmp_path,
            [
                "backfill",
                "--json",
                "--root",
                str(root),
                "--timeframe",
                "H1",
                "--from",
                "2024-01-06T00:00:00Z",
                "--to",
                "2024-01-06T05:00:00Z",
                "--page-span-days",
                "1",
            ],
            {"rates": rows(6)},
        )
        assert result.returncode == 0, result.stderr
        body = payload(result)
        assert body["status"] == "ok"
        assert body["bars"] == 6
        assert body["store_import"] is None
        staged = Path(body["staging"])
        assert staged.is_file()
        lines = staged.read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[-1])["type"] == "complete"
        assert not list(root.glob("**/*.parquet"))
        assert not list(root.glob("**/manifest*"))

    def test_empty_weekend_backfill_exits_4_and_still_records_complete_empty_file(self, tmp_path: Path) -> None:
        root = tmp_path / "data"
        result = run(
            tmp_path,
            [
                "backfill",
                "--json",
                "--root",
                str(root),
                "--timeframe",
                "M5",
                "--from",
                "2024-01-06T00:00:00Z",
                "--to",
                "2024-01-06T01:00:00Z",
            ],
            {"rates": []},
        )
        assert result.returncode == 4
        body = payload(result)
        assert body["status"] == "empty_result"
        assert body["classification"] == "weekend_closure_heuristic"
        staged = Path(body["staging"])
        assert json.loads(staged.read_text(encoding="utf-8").splitlines()[-1])["bars"] == 0

    def test_repeated_backfill_is_stable(self, tmp_path: Path) -> None:
        root = tmp_path / "data"
        args = [
            "backfill",
            "--json",
            "--root",
            str(root),
            "--timeframe",
            "H1",
            "--from",
            "2024-01-06T00:00:00Z",
            "--to",
            "2024-01-06T03:00:00Z",
        ]
        first = run(tmp_path, args, {"rates": rows(4)})
        second = run(tmp_path, args, {"rates": rows(4)})
        assert first.returncode == second.returncode == 0
        one, two = payload(first), payload(second)
        assert one["bars"] == two["bars"]
        assert Path(one["staging"]) == Path(two["staging"])
        header = json.loads(Path(one["staging"]).read_text(encoding="utf-8").splitlines()[0])
        assert header["content_hash"] == json.loads(
            Path(two["staging"]).read_text(encoding="utf-8").splitlines()[0]
        )["content_hash"]

    def test_update_without_staging_is_a_clear_argument_error(self, tmp_path: Path) -> None:
        result = run(
            tmp_path,
            ["update", "--json", "--root", str(tmp_path / "data"), "--timeframe", "H1"],
        )
        assert result.returncode == 2
        assert "no staged file" in payload(result)["error"]["message"]


class TestUpdate:
    ROOT = "data"

    def _backfill(self, tmp_path: Path, scenario: dict[str, object]) -> dict[str, object]:
        result = run(
            tmp_path,
            [
                "backfill",
                "--json",
                "--root",
                str(tmp_path / self.ROOT),
                "--timeframe",
                "H1",
                "--from",
                "2024-01-06T00:00:00Z",
                "--to",
                "2024-01-06T03:00:00Z",
            ],
            scenario,
        )
        assert result.returncode == 0, result.stderr
        return payload(result)

    def _update(self, tmp_path: Path, scenario: dict[str, object]) -> dict[str, object]:
        result = run(
            tmp_path,
            [
                "update",
                "--json",
                "--root",
                str(tmp_path / self.ROOT),
                "--timeframe",
                "H1",
                "--to",
                "2024-01-06T03:00:00Z",
            ],
            scenario,
        )
        assert result.returncode == 0, result.stderr
        return payload(result)

    def test_second_update_with_identical_overlap_reports_no_revision(
        self, tmp_path: Path
    ) -> None:
        self._backfill(tmp_path, {"rates": rows(4)})
        body = self._update(tmp_path, {"rates": rows(4)})
        assert body["authoritative"] is False
        assert body["store_import"] is None
        assert not (tmp_path / self.ROOT / "market").exists()
        assert body["fetched_bars"] == 2
        assert body["bars"] == 4
        assert body["unchanged"] == 2
        assert body["inserted"] == 0
        assert body["revisions"] == 0
        assert body["revision_details"] == []
        assert body["staging_selection"]["path"]

    def test_cross_run_close_change_is_an_observable_revision(self, tmp_path: Path) -> None:
        self._backfill(tmp_path, {"rates": rows(4)})
        body = self._update(tmp_path, {"rates": rows(4, last_close=2002.5)})
        assert body["revisions"] == 1
        detail = body["revision_details"][0]
        assert detail["fields"] == ["high", "close"]
        assert detail["previous_hash"] != detail["new_hash"]
        assert detail["previous"]["close"] == 2001.0
        assert detail["new"]["close"] == 2002.5
        assert detail["previous"]["ingest_time"] != detail["new"]["ingest_time"]

    def test_unsafe_staging_root_is_exit_2(self, tmp_path: Path) -> None:
        repo = Path(__file__).resolve().parents[3]
        root = repo / "a1-cli-unsafe-test"
        try:
            result = run(
                tmp_path,
                [
                    "backfill",
                    "--json",
                    "--root",
                    str(root),
                    "--timeframe",
                    "H1",
                    "--from",
                    "2024-01-06T00:00:00Z",
                    "--to",
                    "2024-01-06T03:00:00Z",
                ],
                {"rates": rows(2)},
            )
            assert result.returncode == 2
            assert payload(result)["error"]["code"] == "staging_unsafe_root"
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)


class TestStoreCli:
    ROOT = "data"
    TF = "H1"

    def _backfill_store(self, tmp_path: Path, scenario: dict[str, object]) -> dict[str, object]:
        result = run(
            tmp_path,
            [
                "backfill",
                "--json",
                "--root",
                str(tmp_path / self.ROOT),
                "--timeframe",
                self.TF,
                "--from",
                "2024-01-06T00:00:00Z",
                "--to",
                "2024-01-06T03:00:00Z",
                "--store",
            ],
            scenario,
        )
        assert result.returncode == 0, result.stderr
        return payload(result)

    def _update(
        self,
        tmp_path: Path,
        scenario: dict[str, object],
        *extra: str,
    ) -> subprocess.CompletedProcess[str]:
        return run(
            tmp_path,
            [
                "update",
                "--json",
                "--root",
                str(tmp_path / self.ROOT),
                "--timeframe",
                self.TF,
                "--to",
                "2024-01-06T03:00:00Z",
                *extra,
            ],
            scenario,
        )

    def _dataset(self, tmp_path: Path) -> Path:
        return tmp_path / self.ROOT / "market/exness-mt5/XAUUSDm" / self.TF

    def _generations(self, tmp_path: Path) -> list[Path]:
        return sorted((self._dataset(tmp_path) / "v1/2024").glob("*.g*.parquet"))

    def test_backfill_store_then_identical_update_is_unchanged(self, tmp_path: Path) -> None:
        first = self._backfill_store(tmp_path, {"rates": rows(4)})
        assert first["store_import"]["status"] == "ok"
        assert len(self._generations(tmp_path)) == 1
        second = self._update(tmp_path, {"rates": rows(4)})
        assert second.returncode == 0, second.stderr
        body = payload(second)
        assert body["authoritative"] is True
        assert body["fetched_bars"] == 2
        assert body["inserted"] == 0
        assert body["revisions"] == 0
        assert body["store_import"]["status"] == "unchanged"
        assert len(self._generations(tmp_path)) == 1

    def test_update_with_changed_latest_bar_writes_a_revision(self, tmp_path: Path) -> None:
        self._backfill_store(tmp_path, {"rates": rows(4)})
        result = self._update(tmp_path, {"rates": rows(4, last_close=2003.5)})
        assert result.returncode == 0, result.stderr
        body = payload(result)
        assert body["revisions"] == 1
        assert body["store_import"]["status"] == "ok"
        assert body["store_import"]["revisions"] == 1
        assert len(self._generations(tmp_path)) == 2
        manifest = json.loads((self._dataset(tmp_path) / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["rows_total"] == 4
        assert manifest["generation"] == 2

    def test_increment_then_repeat_writes_only_staging(self, tmp_path: Path) -> None:
        self._backfill_store(tmp_path, {"rates": rows(3, last_close=2003.5)})
        scenario = {"rates": rows(4)}
        first = self._update(tmp_path, scenario)
        assert first.returncode == 0, first.stderr
        committed = payload(first)["store_import"]
        assert committed["inserted"] == 1
        assert committed["revisions"] == 1

        def snapshot():
            return {
                p: (p.stat().st_mtime_ns, p.read_bytes())
                for p in self._dataset(tmp_path).rglob("*") if p.is_file()
            }

        before = snapshot()
        second = self._update(tmp_path, scenario)
        assert second.returncode == 0, second.stderr
        body = payload(second)
        assert body["authoritative"] is True
        assert body["fetched_bars"] == 2
        assert body["wrote"] is True
        assert Path(body["staging"]).is_file()
        unchanged = body["store_import"]
        assert unchanged["status"] == "unchanged"
        assert unchanged["inserted"] == unchanged["revisions"] == 0
        assert unchanged["affected_months"] == []
        assert unchanged["manifest_revision_before"] == committed["manifest_revision_after"]
        assert unchanged["manifest_revision_after"] == committed["manifest_revision_after"]
        assert snapshot() == before

    def test_update_dry_run_does_not_write_staging_or_generation(self, tmp_path: Path) -> None:
        self._backfill_store(tmp_path, {"rates": rows(4)})
        before = {p for p in (tmp_path / self.ROOT).rglob("*") if p.is_file()}
        result = self._update(tmp_path, {"rates": rows(4)}, "--dry-run")
        assert result.returncode == 0, result.stderr
        body = payload(result)
        assert body["wrote"] is False
        assert body["authoritative"] is True
        assert body["fetched_bars"] == 2
        assert body["store_import"] is None
        assert body["staging"] is None
        after = {p for p in (tmp_path / self.ROOT).rglob("*") if p.is_file()}
        assert before == after

    @pytest.mark.parametrize("command", [["backfill", "--store"], ["update"], ["update", "--dry-run"]],
                             ids=["backfill-store", "update", "update-dry-run"])
    @pytest.mark.parametrize("probe", [True, False], ids=["default", "no-range-probe"])
    def test_empty_m1_range_probe(self, tmp_path: Path, command: list[str], probe: bool) -> None:
        root = tmp_path / self.ROOT
        common = ["--json", "--root", str(root), "--timeframe", "M1"]
        scenario = {"rates": rows(3)}  # All bars are on Jan 6, after the requested weekday.
        log = tmp_path / "calls.log"
        if command[0] == "update":
            seed = run(
                tmp_path,
                ["backfill", "--store", *common, "--from", "2024-01-06T00:00:00Z",
                 "--to", "2024-01-06T03:00:00Z"],
                scenario,
            )
            assert seed.returncode == 0, seed.stderr
            log.rename(tmp_path / "seed-calls.log")

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}

        before = snapshot()
        args = [*command, *common, "--from", "2024-01-05T00:00:00Z", "--to", "2024-01-05T00:01:00Z"]
        if not probe:
            args.append("--no-range-probe")
        result = run(tmp_path, args, scenario)
        assert result.returncode == 4, result.stderr
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        rates = [c for c in calls if c["name"].startswith("copy_rates_")]
        assert [c["detail"] for c in rates if c["name"] == "copy_rates_range"] == [{
            "symbol": "XAUUSDm", "timeframe": 1,
            "from": "2024-01-05 00:00:00+00:00", "to": "2024-01-05 00:01:00+00:00",
        }]
        if probe:
            for name in ("copy_rates_from_pos", "copy_rates_from"):
                assert {c["detail"]["timeframe"] for c in rates if c["name"] == name} == {
                    1, 5, 15, 16_385, 16_388,
                }
        else:
            assert [c["name"] for c in rates] == ["copy_rates_range"]

        body = payload(result)
        assert body["status"] == "empty_result"
        assert body["classification"] == ("history_exhausted" if probe else "empty_result")
        assert body["store_import"] is None
        if command[0] == "update":
            assert body["authoritative"] is True and body["fetched_bars"] == 0
            assert body["wrote"] is False and body["staging"] is None
            assert snapshot() == before
        else:
            staged = Path(body["staging"])
            assert set(snapshot()) == {staged}
            footer = json.loads(staged.read_text(encoding="utf-8").splitlines()[-1])
            assert footer["type"] == "complete" and footer["bars"] == body["bars"] == 0

    def test_repeated_store_backfill_is_idempotent(self, tmp_path: Path) -> None:
        self._backfill_store(tmp_path, {"rates": rows(4)})
        again = self._backfill_store(tmp_path, {"rates": rows(4)})
        assert again["store_import"]["status"] == "unchanged"
        assert len(self._generations(tmp_path)) == 1

    def test_empty_store_backfill_does_not_create_a_manifest(self, tmp_path: Path) -> None:
        result = run(
            tmp_path,
            [
                "backfill",
                "--json",
                "--root",
                str(tmp_path / self.ROOT),
                "--timeframe", "M5",
                "--from", "2024-01-06T00:00:00Z",
                "--to", "2024-01-06T01:00:00Z",
                "--store",
            ],
            {"rates": []},
        )
        assert result.returncode == 4
        assert not list((tmp_path / self.ROOT).rglob("manifest.json"))

    def test_cleanup_and_lock_and_recover_commands(self, tmp_path: Path) -> None:
        self._backfill_store(tmp_path, {"rates": rows(4)})
        dataset = self._dataset(tmp_path)
        orphan = dataset / "v1/2024/2024-01.g0099.parquet"
        orphan.write_bytes((dataset / "v1/2024/2024-01.g0001.parquet").read_bytes())
        dry = run(
            tmp_path,
            [
                "cleanup",
                "--json",
                "--root",
                str(tmp_path / self.ROOT),
                "--timeframe",
                self.TF,
                "--dry-run",
            ],
        )
        assert dry.returncode == 0, dry.stderr
        assert payload(dry)["cleanup"]["status"] == "dry_run"
        assert orphan.exists()
        applied = run(
            tmp_path,
            ["cleanup", "--json", "--root", str(tmp_path / self.ROOT), "--timeframe", self.TF, "--apply"],
        )
        assert applied.returncode == 0, applied.stderr
        assert not orphan.exists()
        assert payload(applied)["cleanup"]["audit"]

        inspected = run(
            tmp_path,
            ["lock", "inspect", "--json", "--root", str(tmp_path / self.ROOT), "--timeframe", self.TF],
        )
        assert inspected.returncode == 0
        assert payload(inspected)["lock"]["classification"] == "absent"
        missing = run(
            tmp_path,
            ["lock", "recover", "--json", "--root", str(tmp_path / self.ROOT), "--timeframe", self.TF,
             "--confirm-token", "x"],
        )
        assert missing.returncode == 7

        clean = run(
            tmp_path,
            ["recover", "--dry-run", "--json", "--root", str(tmp_path / self.ROOT), "--timeframe", self.TF],
        )
        assert clean.returncode == 0
        assert payload(clean)["recover"]["status"] == "clean"

        unconfirmed = run(
            tmp_path,
            ["recover", "--apply", "--json", "--root", str(tmp_path / self.ROOT), "--timeframe", self.TF],
        )
        assert unconfirmed.returncode == 2
        confirmed = run(
            tmp_path,
            ["recover", "--apply", "--confirm", "--json", "--root", str(tmp_path / self.ROOT),
             "--timeframe", self.TF],
        )
        assert confirmed.returncode == 0, confirmed.stderr
        assert payload(confirmed)["recover"]["applied"] is False
