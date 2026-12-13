"""A fake MetaTrader5 module used only by the A1 subprocess tests.

It is placed on PYTHONPATH, so the production child imports it exactly as it
would import the real package. Every method is recorded, and trading/account
methods fail loudly if the adapter ever calls one. This proves the call boundary
at runtime, not by grepping source text.
"""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

_STATE = {"initialized": False}


def _scenario() -> dict:
    path = os.environ.get("FAKE_MT5_SCENARIO_PATH")
    if not path:
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _log(name: str, detail: object = None) -> None:
    path = os.environ.get("FAKE_MT5_CALL_LOG")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"name": name, "detail": detail}, default=str) + "\n")


def initialize(path: str | None = None) -> bool:
    _log("initialize", {"path": path})
    scenario = _scenario()
    if scenario.get("initialize_sleep"):
        time.sleep(float(scenario["initialize_sleep"]))
    if scenario.get("initialize_raises"):
        raise RuntimeError("initialize exploded")
    _STATE["initialized"] = bool(scenario.get("initialize", True))
    return _STATE["initialized"]


def shutdown() -> None:
    _log("shutdown")
    _STATE["initialized"] = False


def last_error() -> tuple[int, str]:
    scenario = _scenario()
    return int(scenario.get("error_code", 0)), str(scenario.get("error_message", ""))


def version() -> tuple[int, int, str]:
    _log("version")
    return (500, 6231, "01 Jan 2026")


def terminal_info() -> SimpleNamespace:
    _log("terminal_info")
    scenario = _scenario()
    if scenario.get("terminal_info_none"):
        return None  # type: ignore[return-value]
    return SimpleNamespace(
        company="Fake Broker",
        name="Fake Terminal",
        build=6231,
        maxbars=int(scenario.get("maxbars", 100_000)),
        connected=bool(scenario.get("connected", True)),
        path="C:\\secret\\terminal64.exe",
        data_path="C:\\secret\\data",
    )


def symbol_info(symbol: str) -> SimpleNamespace | None:
    _log("symbol_info", symbol)
    scenario = _scenario()
    if not scenario.get("symbol_exists", True):
        return None
    return SimpleNamespace(
        name=symbol,
        visible=bool(scenario.get("symbol_visible", True)),
        digits=3,
        point=0.001,
        trade_mode=4,
    )


def symbol_select(symbol: str, enable: bool = True) -> bool:
    _log("symbol_select", {"symbol": symbol, "enable": enable})
    scenario = _scenario()
    return bool(scenario.get("symbol_select", True))


def symbols_get(*args: object) -> tuple[object, ...]:
    _log("symbols_get", args)
    return ()


def _rows() -> list[dict]:
    return list(_scenario().get("rates", []))


def copy_rates_range(symbol: str, timeframe: int, date_from: object, date_to: object) -> object:
    _log(
        "copy_rates_range",
        {"symbol": symbol, "timeframe": timeframe, "from": str(date_from), "to": str(date_to)},
    )
    scenario = _scenario()
    mode = scenario.get("rates_mode", "rows")
    if mode == "raise":
        raise RuntimeError("copy_rates_range exploded")
    if mode == "none":
        return None
    start = int(date_from.timestamp())  # type: ignore[attr-defined]
    end = int(date_to.timestamp())  # type: ignore[attr-defined]
    return [row for row in _rows() if start <= int(row["time"]) <= end]


def copy_rates_from_pos(symbol: str, timeframe: int, start_pos: int, count: int) -> object:
    _log(
        "copy_rates_from_pos",
        {"symbol": symbol, "timeframe": timeframe, "start_pos": start_pos, "count": count},
    )
    scenario = _scenario()
    if scenario.get("from_pos_none") or start_pos in scenario.get(
        "from_pos_none_positions", []
    ):
        return None
    if start_pos in scenario.get("from_pos_raises_positions", []):
        raise RuntimeError("copy_rates_from_pos exploded")
    rows = _rows()
    if start_pos < 0 or count <= 0:
        return None
    # Position 0 is the newest bar; the window ends at that position and is
    # returned oldest-first. A position beyond the array has no bar; the real
    # terminal returns None there and can also truncate a batch at the boundary.
    # from_pos_empty_beyond keeps the legacy empty-list boundary available for
    # tests that explicitly exercise that contract.
    end = len(rows) - start_pos
    if end <= 0:
        if not rows:
            return None
        return [] if scenario.get("from_pos_empty_beyond") else None
    return rows[max(0, end - count) : end]


def copy_rates_from(symbol: str, timeframe: int, date_from: object, count: int) -> object:
    _log(
        "copy_rates_from",
        {"symbol": symbol, "timeframe": timeframe, "date": str(date_from), "count": count},
    )
    scenario = _scenario()
    if scenario.get("from_date_none"):
        return None
    if scenario.get("from_date_raises"):
        raise RuntimeError("copy_rates_from exploded")
    if count <= 0:
        return []
    # Documented semantics: only bars whose open time is <= date_from, oldest
    # first, at most count. The real terminal returns the oldest available bar
    # when date_from is before history, not an empty array; that is what makes
    # candidate verification possible. None is reserved for injected failures.
    cutoff = int(date_from.timestamp())  # type: ignore[attr-defined]
    all_rows = _rows()
    eligible = [row for row in all_rows if int(row["time"]) <= cutoff]
    if scenario.get("from_date_empty"):
        return []
    if not eligible:
        return all_rows[:1]
    return eligible[-count:]


def _forbidden(name: str):
    def fail(*args: object, **kwargs: object) -> None:
        _log("FORBIDDEN:" + name, {"args": args, "kwargs": kwargs})
        raise AssertionError(f"forbidden MT5 API called: {name}")

    return fail


order_check = _forbidden("order_check")
order_send = _forbidden("order_send")
positions_get = _forbidden("positions_get")
positions_total = _forbidden("positions_total")
history_orders_get = _forbidden("history_orders_get")
history_deals_get = _forbidden("history_deals_get")
account_info = _forbidden("account_info")
login = _forbidden("login")
