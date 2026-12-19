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
_UNSET = object()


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


def call_entries(tmp_path: Path) -> list[dict[str, object]]:
    path = tmp_path / "calls.log"
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]


def calls(tmp_path: Path) -> list[str]:
    return [str(entry["name"]) for entry in call_entries(tmp_path)]


class _HistoryProbe:
    """A tiny read-only probe stub for the bounded oldest-bar search."""

    def __init__(
        self, responses: dict[int, object], *, from_response: object = _UNSET
    ) -> None:
        self.responses = responses
        self.from_response = (
            [rate(BASE)] if from_response is _UNSET else from_response
        )
        self.calls: list[int] = []
        self.from_calls: list[tuple[datetime, int]] = []

    def copy_rates_from_pos(
        self, symbol: str, timeframe: int, position: int, count: int
    ) -> object:
        self.calls.append(position)
        response = self.responses.get(position, [])
        if isinstance(response, Exception):
            raise response
        return response

    def copy_rates_from(
        self, symbol: str, timeframe: int, date_from: datetime, count: int
    ) -> object:
        self.from_calls.append((date_from, count))
        response = self.from_response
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
    def test_capture_limit_accepts_64_kib_and_rejects_one_more_byte(self, tmp_path: Path) -> None:
        # Rehearsal fixture: 510 fixed-width rows (128 bytes each including
        # separator), 136 bytes of envelope and the platform line ending.
        rows = [
            rate(BASE + i * 60, open=2600.111, high=2600.114, low=2600.109,
                 close=2600.112, tick_volume=11, real_volume=0, spread=7)
            for i in range(510)
        ]
        extra = 65_536 - (510 * 128 + 136 + len(os.linesep))
        for row in rows[:extra]:
            row["tick_volume"] = 111
        start, end = BASE * 1000, (BASE + 510 * 60) * 1000 - 1
        assert client(tmp_path, {"rates": rows}).fetch_range("M1", start, end) == rows
        rows[extra]["tick_volume"] = 111
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"rates": rows}).fetch_range("M1", start, end)
        assert exc.value.code is DataErrorCode.CHILD_EXIT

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
        assert entry["oldest_method"] == "copy_rates_from_pos_date_verified"
        assert entry["oldest_reason"] == "verified_by_copy_rates_from"
        assert entry["oldest_error"] is None

    def test_ranges_verifies_with_a_bounded_date_window_not_1970(
        self, tmp_path: Path
    ) -> None:
        client(tmp_path, {"maxbars": 500, "rates": [rate(BASE), rate(BASE + 60)]}).ranges()
        observed = [
            entry for entry in call_entries(tmp_path) if entry["name"] == "copy_rates_from"
        ]
        assert observed
        assert all(entry["detail"]["count"] == 2 for entry in observed)
        assert all("1970" not in entry["detail"]["date"] for entry in observed)
        assert observed[0]["detail"]["date"] == "2023-12-31 23:59:59+00:00"

    def test_empty_history_is_not_silently_an_oldest_bar(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"rates": []}).ranges()
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE

    def test_an_empty_latest_list_is_no_history(self) -> None:
        boundary = _oldest_bar(object(), "XAUUSDm", 1, maxbars=1, latest=[])
        assert boundary.bar is None
        assert boundary.status == "no_history"
        assert boundary.reason == "no_latest_bar"

    def test_an_unbracketable_search_is_unknown_not_a_guessed_date(self, tmp_path: Path) -> None:
        payload = client(
            tmp_path, {"maxbars": 1, "rates": [rate(BASE), rate(BASE + 60)]}
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["oldest"] is None
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "search_limit"

    def test_from_pos_none_is_not_silently_empty(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            client(tmp_path, {"from_pos_none": True}).ranges()
        assert exc.value.code is DataErrorCode.API_RETURNED_NONE

    def test_a_nonzero_probe_none_after_a_good_latest_is_oldest_unknown(
        self, tmp_path: Path
    ) -> None:
        payload = client(
            tmp_path,
            {
                "rates": [rate(BASE), rate(BASE + 60)],
                "from_pos_none_positions": [1],
            },
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["latest"]["time"] == BASE + 60
        assert entry["oldest"] is None
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "verification_found_older_bar"
        assert entry["oldest_error"] is None

    def test_a_nonzero_probe_exception_is_oldest_unknown_not_a_boundary(
        self, tmp_path: Path
    ) -> None:
        payload = client(
            tmp_path,
            {
                "rates": [rate(BASE), rate(BASE + 60)],
                "from_pos_raises_positions": [1],
            },
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["latest"]["time"] == BASE + 60
        assert entry["oldest"] is None
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "probe_error"
        assert "copy_rates_from_pos raised" in entry["oldest_error"]

    def test_an_empty_list_boundary_is_still_verified_known(self, tmp_path: Path) -> None:
        payload = client(
            tmp_path,
            {
                "rates": [rate(BASE), rate(BASE + 60)],
                "from_pos_empty_beyond": True,
            },
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["oldest"]["time"] == BASE
        assert entry["oldest_status"] == "known"
        assert entry["oldest_reason"] == "verified_by_copy_rates_from"

    @pytest.mark.parametrize("code", [-1, 0, 10004])
    def test_last_error_does_not_decide_the_boundary(
        self, tmp_path: Path, code: int
    ) -> None:
        payload = client(
            tmp_path,
            {
                "rates": [rate(BASE), rate(BASE + 60)],
                "from_pos_none_positions": [1],
                "error_code": code,
                "error_message": f"injected-{code}",
            },
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "verification_found_older_bar"

    def test_verification_none_is_unknown_not_known(self, tmp_path: Path) -> None:
        payload = client(
            tmp_path,
            {
                "rates": [rate(BASE), rate(BASE + 60)],
                "from_date_none": True,
            },
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["latest"]["time"] == BASE + 60
        assert entry["oldest"] is None
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "verification_error"
        assert "copy_rates_from returned None" in entry["oldest_error"]

    def test_verification_exception_is_unknown_not_known(self, tmp_path: Path) -> None:
        payload = client(
            tmp_path,
            {
                "rates": [rate(BASE), rate(BASE + 60)],
                "from_date_raises": True,
            },
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "verification_error"
        assert "copy_rates_from raised" in entry["oldest_error"]

    def test_verification_empty_is_unknown_not_known(self, tmp_path: Path) -> None:
        payload = client(
            tmp_path,
            {
                "rates": [rate(BASE), rate(BASE + 60)],
                "from_date_empty": True,
            },
        ).ranges()
        entry = payload["timeframes"]["M1"]
        assert entry["oldest_status"] == "unknown"
        assert entry["oldest_reason"] == "verification_empty"


class TestHistoryProbeBoundary:
    def test_nonzero_none_is_unknown_after_a_good_latest(self) -> None:
        probe = _HistoryProbe({0: [rate(BASE + 60)], 1: None})
        result = _oldest_bar(
            probe,
            "XAUUSDm",
            1,
            maxbars=500,
            latest=[rate(BASE + 60)],
        )
        assert result.bar is None
        assert result.status == "unknown"
        assert result.reason == "verification_found_older_bar"
        assert probe.calls == [1, 0]
        assert probe.from_calls and probe.from_calls[0][1] == 2

    def test_empty_historical_probe_is_a_search_boundary(self) -> None:
        probe = _HistoryProbe({1: [rate(BASE)], 2: []})
        result = _oldest_bar(
            probe,
            "XAUUSDm",
            1,
            maxbars=500,
            latest=[rate(BASE + 60)],
        )
        assert result.status == "known"
        assert result.bar is not None and result.bar["time"] == BASE
        assert probe.calls == [1, 2, 1]
        assert probe.from_calls and probe.from_calls[0][1] == 2

    def test_bar_historical_probe_continues_the_search(self) -> None:
        probe = _HistoryProbe({1: [rate(BASE + 60)], 2: [rate(BASE)], 4: []})
        result = _oldest_bar(
            probe,
            "XAUUSDm",
            1,
            maxbars=500,
            latest=[rate(BASE + 120)],
        )
        assert result.status == "known"
        assert result.bar is not None and result.bar["time"] == BASE
        assert probe.calls == [1, 2, 4, 3, 2]

    def test_probe_exception_is_unknown_not_a_boundary(self) -> None:
        probe = _HistoryProbe({1: RuntimeError("boom")})
        result = _oldest_bar(
            probe,
            "XAUUSDm",
            1,
            maxbars=500,
            latest=[rate(BASE + 60)],
        )
        assert result.status == "unknown"
        assert result.reason == "probe_error"
        assert "copy_rates_from_pos raised" in (result.error or "")
        assert probe.calls == [1]
        assert probe.from_calls == []

    def test_verification_none_is_unknown(self) -> None:
        probe = _HistoryProbe({1: [rate(BASE)], 2: []}, from_response=None)
        result = _oldest_bar(
            probe, "XAUUSDm", 1, maxbars=500, latest=[rate(BASE + 60)]
        )
        assert result.status == "unknown"
        assert result.reason == "verification_error"
        assert "returned None" in (result.error or "")

    def test_verification_exception_is_unknown(self) -> None:
        probe = _HistoryProbe(
            {1: [rate(BASE)], 2: []}, from_response=RuntimeError("boom")
        )
        result = _oldest_bar(
            probe, "XAUUSDm", 1, maxbars=500, latest=[rate(BASE + 60)]
        )
        assert result.status == "unknown"
        assert result.reason == "verification_error"
        assert "raised: RuntimeError" in (result.error or "")

    def test_verification_empty_is_unknown(self) -> None:
        probe = _HistoryProbe({1: [rate(BASE)], 2: []}, from_response=[])
        result = _oldest_bar(
            probe, "XAUUSDm", 1, maxbars=500, latest=[rate(BASE + 60)]
        )
        assert result.status == "unknown"
        assert result.reason == "verification_empty"

    def test_verification_older_bar_is_unknown(self) -> None:
        probe = _HistoryProbe(
            {1: [rate(BASE)], 2: []}, from_response=[rate(BASE - 60)]
        )
        result = _oldest_bar(
            probe, "XAUUSDm", 1, maxbars=500, latest=[rate(BASE + 60)]
        )
        assert result.status == "unknown"
        assert result.reason == "verification_found_older_bar"

def test_fake_copy_rates_from_returns_the_oldest_bar_before_history(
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
    before = module.copy_rates_from(
        "XAUUSDm", 16385, datetime(1970, 1, 1, tzinfo=UTC), 100
    )
    assert [int(row["time"]) for row in before] == [BASE]
    rows = module.copy_rates_from(
        "XAUUSDm", 16385, datetime.fromtimestamp(BASE, tz=UTC), 5
    )
    assert [int(row["time"]) for row in rows] == [BASE]
    rows = module.copy_rates_from(
        "XAUUSDm", 16385, datetime.fromtimestamp(BASE + 120, tz=UTC), 5
    )
    assert [int(row["time"]) for row in rows] == [BASE, BASE + 60]


def test_fake_copy_rates_from_pos_truncates_a_batch_at_the_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text(
        json.dumps({"rates": [rate(BASE), rate(BASE + 60)]}), encoding="utf-8"
    )
    monkeypatch.setenv("FAKE_MT5_SCENARIO_PATH", str(scenario))
    spec = importlib.util.spec_from_file_location(
        "fake_mt5_position_semantics", FIXTURES / "fake_mt5" / "MetaTrader5.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = module.copy_rates_from_pos("XAUUSDm", 16385, 1, 10)
    assert [int(row["time"]) for row in rows] == [BASE]
    assert module.copy_rates_from_pos("XAUUSDm", 16385, 2, 10) is None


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
