"""MT5 adapter tests against a runtime fake module in a real child process.

The fake module is imported by the production child via PYTHONPATH, and records
every call. That is what verifies the allowlist at runtime; a source grep would
not notice a dynamically dispatched forbidden call.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from quant_runtime.broker.mt5 import ALLOWED_MT5_CALLS, Mt5Client, _oldest_bar, _runtime_env
from quant_runtime.data.errors import DataError, DataErrorCode

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASE = 1_704_067_200  # 2024-01-01T00:00:00Z


def rate(timestamp: int, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "time": timestamp,
        "open": 2000.0,
        "high": 2002.0,
        "low": 1998.0,
        "close": 2001.0,
        "tick_volume": 12,
        "real_volume": 3,
        "spread": 20,
    }
    payload.update(overrides)
    return payload


def fake_env(
    tmp_path: Path,
    scenario: dict[str, object] | None = None,
    *,
    module_dir: str = "fake_mt5",
) -> dict[str, str]:
    scenario_path = tmp_path / "scenario.json"
    scenario_path.write_text(json.dumps(scenario or {}), encoding="utf-8")
    return {
        "PYTHONPATH": str(FIXTURES / module_dir),
        "FAKE_MT5_SCENARIO_PATH": str(scenario_path),
        "FAKE_MT5_CALL_LOG": str(tmp_path / "calls.log"),
    }


def client(tmp_path: Path, scenario: dict[str, object] | None = None, *, module_dir: str = "fake_mt5") -> Mt5Client:
    return Mt5Client(timeout_s=10, env=fake_env(tmp_path, scenario, module_dir=module_dir))


def calls(tmp_path: Path) -> list[str]:
    path = tmp_path / "calls.log"
    if not path.exists():
        return []
    return [json.loads(line)["name"] for line in path.read_text(encoding="utf-8").splitlines()]


class _HistoryProbe:
    """A tiny read-only probe stub for the bounded oldest-bar search."""

    def __init__(self, responses: dict[int, object]) -> None:
        self.responses = responses
        self.calls: list[int] = []

    def copy_rates_from_pos(
        self, symbol: str, timeframe: int, position: int, count: int
    ) -> object:
        self.calls.append(position)
        response = self.responses.get(position, [])
        if isinstance(response, Exception):
            raise response
        return response

    def last_error(self) -> tuple[int, str]:
        return 0, "stub"


class TestChildEnvironment:
    def test_unrelated_parent_secrets_do_not_reach_the_child(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MT5_PASSWORD", "parent-only-secret")
        monkeypatch.setenv("BROKER_TOKEN", "parent-only-token")
        monkeypatch.setenv("PATH", os.environ.get("PATH", "C:\\Windows"))
        env = _runtime_env({"PYTHONPATH": str(FIXTURES / "fake_mt5")})
        assert "MT5_PASSWORD" not in env
        assert "BROKER_TOKEN" not in env
        assert env["PATH"]
        assert env["PYTHONPATH"].split(os.pathsep)[0] == str(
            Path(__file__).resolve().parents[1] / "src"
        )


class TestDoctor:
    def test_doctor_reports_terminal_symbol_and_version(self, tmp_path: Path) -> None:
        payload = client(tmp_path, {"maxbars": 123}).doctor()
        terminal = payload["terminal"]
        assert terminal["company"] == "Fake Broker"
        assert terminal["maxbars"] == 123
        assert terminal["connected"] is True
        assert "path" not in terminal and "data_path" not in terminal
        assert payload["symbol"]["name"] == "XAUUSDm"
        assert payload["version"] == [500, 6231, "01 Jan 2026"]

    def test_doctor_does_not_leak_the_terminal_path(self, tmp_path: Path) -> None:
        payload = client(tmp_path).doctor()
        text = json.dumps(payload)
        assert "C:" not in text and "secret" not in text

    def test_terminal_info_none_is_reported_as_none(self, tmp_path: Path) -> None:
        payload = client(tmp_path, {"terminal_info_none": True}).doctor()
        assert payload["terminal"] is None

    def test_initialize_false_is_terminal_unavailable(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"initialize": False, "error_code": -6, "error_message": "no IPC"}).doctor()
        assert exc.value.code is DataErrorCode.TERMINAL_UNAVAILABLE
        assert "no IPC" in exc.value.message

    def test_initialize_exception_is_terminal_unavailable(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"initialize_raises": True}).doctor()
        assert exc.value.code is DataErrorCode.TERMINAL_UNAVAILABLE

    def test_symbol_missing_is_reported_as_null(self, tmp_path: Path) -> None:
        payload = client(tmp_path, {"symbol_exists": False}).doctor()
        assert payload["symbol"] is None

    def test_symbol_missing_prevents_reading(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"symbol_exists": False}).fetch_range(
                "M1", BASE * 1000, (BASE + 60) * 1000
            )
        assert exc.value.code is DataErrorCode.SYMBOL_NOT_FOUND


class TestRates:
    def test_range_rows_are_returned_verbatim(self, tmp_path: Path) -> None:
        rows = [rate(BASE), rate(BASE + 60)]
        result = client(tmp_path, {"rates": rows}).fetch_range("M1", BASE * 1000, (BASE + 120) * 1000)
        assert result == rows

    def test_empty_range_is_empty_not_an_exception(self, tmp_path: Path) -> None:
        assert client(tmp_path, {"rates": []}).fetch_range("M1", BASE * 1000, (BASE + 60) * 1000) == []

    def test_none_is_classified_separately_from_empty(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"rates_mode": "none"}).fetch_range("M1", BASE * 1000, (BASE + 60) * 1000)
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE

    def test_api_exception_is_classified(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"rates_mode": "raise"}).fetch_range("M1", BASE * 1000, (BASE + 60) * 1000)
        assert exc.value.code is DataErrorCode.API_ERROR

    def test_symbol_select_false_is_classified(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"symbol_select": False}).fetch_range("M1", BASE * 1000, (BASE + 60) * 1000)
        assert exc.value.code is DataErrorCode.SYMBOL_NOT_SELECTABLE

    @pytest.mark.parametrize("timeframe", ["M1", "M5", "M15", "H1", "H4"])
    def test_all_five_timeframes_reach_the_child(self, tmp_path: Path, timeframe: str) -> None:
        result = client(tmp_path, {"rates": [rate(BASE)]}).fetch_range(
            timeframe, BASE * 1000, (BASE + 60) * 1000
        )
        assert len(result) == 1


class TestRanges:
    def test_ranges_returns_latest_and_oldest_per_timeframe(self, tmp_path: Path) -> None:
        payload = client(
            tmp_path, {"maxbars": 500, "rates": [rate(BASE), rate(BASE + 60)]}
        ).ranges()
        assert set(payload["timeframes"]) == {"M1", "M5", "M15", "H1", "H4"}
        entry = payload["timeframes"]["M1"]
        assert entry["latest"]["time"] == BASE + 60
        assert entry["oldest"]["time"] == BASE
        assert entry["oldest_status"] == "known"
        assert entry["oldest_method"] == "copy_rates_from_pos_bounded_search"

    def test_ranges_never_queries_a_pre_history_date(self, tmp_path: Path) -> None:
        client(tmp_path, {"maxbars": 500, "rates": [rate(BASE), rate(BASE + 60)]}).ranges()
        observed = calls(tmp_path)
        assert "copy_rates_from" not in observed
        assert observed.count("copy_rates_from_pos") >= 2

    def test_empty_history_is_not_silently_an_oldest_bar(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"rates": []}).ranges()
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE

    def test_an_empty_latest_list_is_no_history(self) -> None:
        oldest, status = _oldest_bar(object(), "XAUUSDm", 1, maxbars=1, latest=[])
        assert oldest is None
        assert status == "no_history"

    def test_an_unbracketable_search_is_unknown_not_a_guessed_date(self, tmp_path: Path) -> None:
        payload = client(
            tmp_path, {"maxbars": 1, "rates": [rate(BASE), rate(BASE + 60)]}
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["oldest"] is None
        assert entry["oldest_status"] == "unknown"

    def test_from_pos_none_is_not_silently_empty(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"from_pos_none": True}).ranges()
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE

    def test_a_nonzero_probe_none_after_a_good_latest_is_an_api_error(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(DataError) as exc:
            client(
                tmp_path,
                {
                    "rates": [rate(BASE), rate(BASE + 60)],
                    "from_pos_none_positions": [1],
                },
            ).ranges()
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE
        assert exc.value.retryable is True
        assert "position=1" in exc.value.message

    def test_a_nonzero_probe_exception_is_an_api_error_not_a_boundary(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(DataError) as exc:
            client(
                tmp_path,
                {
                    "rates": [rate(BASE), rate(BASE + 60)],
                    "from_pos_raises_positions": [1],
                },
            ).ranges()
        assert exc.value.code is DataErrorCode.API_ERROR
        assert "copy_rates_from_pos raised" in exc.value.message


class TestHistoryProbeBoundary:
    def test_nonzero_none_is_an_api_error_after_a_good_latest(self) -> None:
        probe = _HistoryProbe({1: None})
        with pytest.raises(DataError) as exc:
            _oldest_bar(
                probe,
                "XAUUSDm",
                1,
                maxbars=500,
                latest=[rate(BASE + 60)],
            )
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE
        assert exc.value.retryable is True
        assert "position=1" in exc.value.message
        assert probe.calls == [1]

    def test_empty_historical_probe_is_a_search_boundary(self) -> None:
        probe = _HistoryProbe({1: [rate(BASE)], 2: []})
        oldest, status = _oldest_bar(
            probe,
            "XAUUSDm",
            1,
            maxbars=500,
            latest=[rate(BASE + 60)],
        )
        assert status == "known"
        assert oldest is not None and oldest["time"] == BASE
        assert probe.calls == [1, 2, 1]

    def test_bar_historical_probe_continues_the_search(self) -> None:
        probe = _HistoryProbe({1: [rate(BASE + 60)], 2: [rate(BASE)], 4: []})
        oldest, status = _oldest_bar(
            probe,
            "XAUUSDm",
            1,
            maxbars=500,
            latest=[rate(BASE + 120)],
        )
        assert status == "known"
        assert oldest is not None and oldest["time"] == BASE
        assert probe.calls == [1, 2, 4, 3, 2]

    def test_probe_exception_is_an_api_error_not_a_boundary(self) -> None:
        probe = _HistoryProbe({1: RuntimeError("boom")})
        with pytest.raises(DataError) as exc:
            _oldest_bar(
                probe,
                "XAUUSDm",
                1,
                maxbars=500,
                latest=[rate(BASE + 60)],
            )
        assert exc.value.code is DataErrorCode.API_ERROR
        assert "copy_rates_from_pos raised" in exc.value.message
        assert probe.calls == [1]


def test_fake_copy_rates_from_uses_documented_open_time_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text(
        json.dumps({"rates": [rate(BASE), rate(BASE + 60)]}), encoding="utf-8"
    )
    monkeypatch.setenv("FAKE_MT5_SCENARIO_PATH", str(scenario))
    spec = importlib.util.spec_from_file_location(
        "fake_mt5_date_semantics", FIXTURES / "fake_mt5" / "MetaTrader5.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.copy_rates_from("XAUUSDm", 16385, datetime(1970, 1, 1, tzinfo=UTC), 1) == []
    rows = module.copy_rates_from(
        "XAUUSDm", 16385, datetime.fromtimestamp(BASE, tz=UTC), 5
    )
    assert [int(row["time"]) for row in rows] == [BASE]
    rows = module.copy_rates_from(
        "XAUUSDm", 16385, datetime.fromtimestamp(BASE + 120, tz=UTC), 5
    )
    assert [int(row["time"]) for row in rows] == [BASE, BASE + 60]


class TestCallBoundary:
    def test_only_allowlisted_mt5_calls_were_made(self, tmp_path: Path) -> None:
        client(tmp_path, {"rates": [rate(BASE)]}).doctor()
        observed = set(calls(tmp_path))
        assert observed
        assert observed <= ALLOWED_MT5_CALLS, observed - ALLOWED_MT5_CALLS
        assert not [name for name in observed if name.startswith("FORBIDDEN:")]

    def test_rates_path_also_stays_inside_the_allowlist(self, tmp_path: Path) -> None:
        client(tmp_path, {"rates": [rate(BASE)]}).fetch_range("M1", BASE * 1000, (BASE + 60) * 1000)
        observed = set(calls(tmp_path))
        assert observed <= ALLOWED_MT5_CALLS, observed - ALLOWED_MT5_CALLS
        assert "copy_rates_range" in observed
        assert "order_send" not in observed
        assert "account_info" not in observed

    def test_request_credentials_are_refused_before_the_adapter_runs(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path)._run({"action": "doctor", "password": "do-not-echo"})
        assert exc.value.code is DataErrorCode.INVALID_ARGUMENT
        assert "password" in exc.value.message
        assert "do-not-echo" not in exc.value.message

    def test_unknown_action_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path)._run({"action": "order_send"})
        assert exc.value.code is DataErrorCode.INVALID_ARGUMENT


class TestChildFailures:
    def test_missing_mt5_package_is_classified(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, module_dir="mt5_unavailable").doctor()
        assert exc.value.code is DataErrorCode.MT5_UNAVAILABLE

    def test_nonzero_child_exit_keeps_the_code(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, module_dir="mt5_crash").doctor()
        assert exc.value.code is DataErrorCode.CHILD_EXIT
        assert exc.value.details["returncode"] == 9

    def test_hung_initialize_is_killed_by_the_parent_deadline(self, tmp_path: Path) -> None:
        started = time.monotonic()
        with pytest.raises(DataError) as exc:
            Mt5Client(
                timeout_s=0.6,
                env=fake_env(tmp_path, {"initialize_sleep": 30}),
            ).doctor()
        assert exc.value.code is DataErrorCode.TIMEOUT
        assert time.monotonic() - started < 10
