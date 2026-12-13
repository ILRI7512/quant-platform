"""Read-only MetaTrader5 adapter, split across a parent and a one-shot child.

Importing this module does not import MetaTrader5. The child is the only place
the optional extra is loaded, and the parent protocol deliberately has no field
for a login, password, server or account. The terminal may still be signed in
with a remembered account; this adapter neither asks about it nor claims the
terminal is anonymous.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Mapping, Sequence

from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.proc import ProcessResult, run_one_shot
from quant_runtime.data.timeframes import TIMEFRAME_ORDER, mt5_value

ALLOWED_ACTIONS = frozenset({"doctor", "ranges", "rates"})
ALLOWED_MT5_CALLS = frozenset(
    {
        "initialize",
        "shutdown",
        "last_error",
        "version",
        "terminal_info",
        "symbol_select",
        "symbol_info",
        "symbols_get",
        "copy_rates_from",
        "copy_rates_from_pos",
        "copy_rates_range",
    }
)
FORBIDDEN_MT5_CALLS = frozenset(
    {
        "order_check",
        "order_send",
        "order_calc_margin",
        "order_calc_profit",
        "positions_get",
        "positions_total",
        "history_orders_get",
        "history_deals_get",
        "account_info",
        "account_info_double",
        "account_info_integer",
        "account_info_string",
        "login",
    }
)
_TF_NAMES = {mt5_value(name): name for name in TIMEFRAME_ORDER}
_CREDENTIAL_KEYS = frozenset({"login", "password", "server", "account", "token"})
_DEFAULT_CAPTURE = 64 * 1024


def _now_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)


def _json_line(payload: Mapping[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def _error_payload(code: DataErrorCode, message: str, *, retryable: bool = False) -> dict[str, object]:
    return {
        "ok": False,
        "error": {"code": code.value, "message": message, "retryable": retryable},
    }


def _last_error(mt5: object) -> tuple[int, str]:
    try:
        code, message = mt5.last_error()  # type: ignore[attr-defined]
        return int(code), str(message)
    except Exception:
        return 0, "last_error unavailable"


def _plain_value(value: object) -> object:
    if hasattr(value, "item"):
        try:
            return value.item()  # type: ignore[no-any-return]
        except (ValueError, AttributeError):
            pass
    return value


def _row_to_dict(row: object) -> dict[str, object]:
    return {
        "time": int(_plain_value(row["time"])),  # type: ignore[index]
        "open": float(_plain_value(row["open"])),  # type: ignore[index]
        "high": float(_plain_value(row["high"])),  # type: ignore[index]
        "low": float(_plain_value(row["low"])),  # type: ignore[index]
        "close": float(_plain_value(row["close"])),  # type: ignore[index]
        "tick_volume": int(_plain_value(row["tick_volume"])),  # type: ignore[index]
        "real_volume": int(_plain_value(row["real_volume"])),  # type: ignore[index]
        "spread": None
        if row["spread"] is None  # type: ignore[index]
        else int(_plain_value(row["spread"])),  # type: ignore[index]
    }


def _symbol_summary(mt5: object, symbol: str) -> dict[str, object] | None:
    info = mt5.symbol_info(symbol)  # type: ignore[attr-defined]
    if info is None:
        return None
    return {
        "name": str(getattr(info, "name", symbol)),
        "visible": bool(getattr(info, "visible", False)),
        "digits": int(getattr(info, "digits", 0) or 0),
        "point": float(getattr(info, "point", 0.0) or 0.0),
        "trade_mode": int(getattr(info, "trade_mode", 0) or 0),
    }


def _terminal_summary(mt5: object) -> dict[str, object] | None:
    info = mt5.terminal_info()  # type: ignore[attr-defined]
    if info is None:
        return None
    # Never return path, data_path, community account, or an account identity.
    return {
        "company": str(getattr(info, "company", "") or ""),
        "name": str(getattr(info, "name", "") or ""),
        "build": int(getattr(info, "build", 0) or 0),
        "maxbars": int(getattr(info, "maxbars", 0) or 0),
        "connected": bool(getattr(info, "connected", False)),
    }


def _initialize(mt5: object, terminal_path: str | None) -> None:
    try:
        if terminal_path:
            ok = bool(mt5.initialize(terminal_path))  # type: ignore[attr-defined]
        else:
            ok = bool(mt5.initialize())  # type: ignore[attr-defined]
    except Exception as exc:
        raise DataError(
            DataErrorCode.TERMINAL_UNAVAILABLE, f"MT5 initialize raised: {type(exc).__name__}"
        ) from exc
    if not ok:
        code, message = _last_error(mt5)
        raise DataError(
            DataErrorCode.TERMINAL_UNAVAILABLE,
            f"MT5 initialize failed (last_error={code}: {message})",
            retryable=True,
        )


def _doctor(mt5: object, terminal_path: str | None, symbol: str) -> dict[str, object]:
    _initialize(mt5, terminal_path)
    try:
        raw_version = mt5.version()  # type: ignore[attr-defined]
        version = list(raw_version) if isinstance(raw_version, (tuple, list)) else [raw_version]
        return {
            "terminal": _terminal_summary(mt5),
            "symbol": _symbol_summary(mt5, symbol),
            "version": [value if isinstance(value, str) else int(value) for value in version],
            "server_time_utc": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        }
    finally:
        try:
            mt5.shutdown()  # type: ignore[attr-defined]
        except Exception:
            pass


def _ensure_selected(mt5: object, symbol: str) -> None:
    try:
        selected = bool(mt5.symbol_select(symbol, True))  # type: ignore[attr-defined]
    except Exception as exc:
        raise DataError(
            DataErrorCode.API_ERROR, f"symbol_select raised: {type(exc).__name__}"
        ) from exc
    if not selected:
        code, message = _last_error(mt5)
        raise DataError(
            DataErrorCode.SYMBOL_NOT_SELECTABLE,
            f"symbol_select({symbol}) failed (last_error={code}: {message})",
        )
    if mt5.symbol_info(symbol) is None:  # type: ignore[attr-defined]
        raise DataError(DataErrorCode.SYMBOL_NOT_FOUND, f"symbol {symbol!r} does not exist")


def _copy(mt5: object, call: str, *args: object) -> list[dict[str, object]]:
    try:
        rows = getattr(mt5, call)(*args)
    except Exception as exc:
        raise DataError(
            DataErrorCode.API_ERROR, f"{call} raised: {type(exc).__name__}", retryable=True
        ) from exc
    if rows is None:
        code, message = _last_error(mt5)
        raise DataError(
            DataErrorCode.API_RETURNED_NONE,
            f"{call} returned None (last_error={code}: {message})",
            retryable=True,
        )
    return [_row_to_dict(row) for row in rows]


# The terminal receives no account credential and exposes no bar count.
# Position probes are therefore the only read-only way to locate the oldest
# available bar: copy_rates_from() is documented to return bars at or before its
# date argument, so a pre-history date cannot identify the first modern bar.
HISTORY_SEARCH_MAX_PROBES = 64
HISTORY_SEARCH_MAX_POSITION = 100_000_000


def _probe_position(
    mt5: object, symbol: str, value: int, position: int
) -> list[dict[str, object]]:
    """Returns the bar at position; an empty list means no bar is available.

    An empty list is a usable history-search boundary. ``None`` is only a
    provisional boundary: the real terminal also returns None when a position is
    past the oldest bar, but the same response can be a transient terminal
    failure. Callers must verify the resulting candidate independently before
    reporting it as known; this probe never turns None into a date by itself.
    """
    try:
        rows = mt5.copy_rates_from_pos(symbol, value, position, 1)  # type: ignore[attr-defined]
    except Exception as exc:
        raise DataError(
            DataErrorCode.API_ERROR,
            f"copy_rates_from_pos raised: {type(exc).__name__}",
            retryable=True,
        ) from exc
    if rows is None:
        code, message = _last_error(mt5)
        raise DataError(
            DataErrorCode.API_RETURNED_NONE,
            f"copy_rates_from_pos(position={position}) returned None "
            f"(last_error={code}: {message})",
            retryable=True,
        )
    return [_row_to_dict(row) for row in rows]


def _read_rates_from(
    mt5: object, symbol: str, value: int, date_from: datetime, count: int
) -> list[dict[str, object]]:
    """Reads a bounded date window for independent oldest-bar verification.

    ``copy_rates_from`` returns up to ``count`` bars whose open time is at or
    before ``date_from``, oldest first. The real terminal returns the oldest
    available bar for dates before the history starts, which lets the caller
    distinguish "this really is the oldest bar" from "a position probe failed".
    None is always an API error here, never an empty result.
    """
    try:
        rows = mt5.copy_rates_from(symbol, value, date_from, count)  # type: ignore[attr-defined]
    except Exception as exc:
        raise DataError(
            DataErrorCode.API_ERROR,
            f"copy_rates_from raised: {type(exc).__name__}",
            retryable=True,
        ) from exc
    if rows is None:
        code, message = _last_error(mt5)
        raise DataError(
            DataErrorCode.API_RETURNED_NONE,
            f"copy_rates_from returned None (last_error={code}: {message})",
            retryable=True,
        )
    return [_row_to_dict(row) for row in rows]


@dataclass(frozen=True)
class OldestBoundary:
    """The oldest-bar search result, including why it is unknown."""

    bar: dict[str, object] | None
    status: str
    reason: str
    error: str | None = None


def _oldest_bar(
    mt5: object,
    symbol: str,
    value: int,
    *,
    maxbars: int,
    latest: list[dict[str, object]],
) -> OldestBoundary:
    """Locates the oldest available bar by a bounded position search + verification.

    copy_rates_from_pos(0) is the latest bar and increasing positions walk
    backwards. The terminal exposes no bar count, so an exponential probe finds
    a provisional upper bound and a binary search narrows the last valid
    position. A None probe is treated as a provisional upper bound, never as a
    date: the candidate is then verified with copy_rates_from(candidate - 1s, 2).
    If that call returns exactly the candidate as its oldest row, the bar is
    known. Any other result is unknown with a diagnostic reason, so a transient
    failure can neither fabricate an oldest bar nor discard the readable latest
    bar.
    """
    if not latest:
        return OldestBoundary(None, "no_history", "no_latest_bar")
    limit = maxbars if maxbars > 0 else HISTORY_SEARCH_MAX_POSITION
    limit = min(limit, HISTORY_SEARCH_MAX_POSITION)
    probes = 0
    lower = 0
    upper: int | None = None
    step = 1
    while step <= limit and probes < HISTORY_SEARCH_MAX_PROBES:
        probes += 1
        try:
            rows = _probe_position(mt5, symbol, value, step)
        except DataError as exc:
            if exc.code is DataErrorCode.API_RETURNED_NONE:
                upper = step
                break
            return OldestBoundary(None, "unknown", "probe_error", exc.message)
        if not rows:
            upper = step
            break
        lower = step
        step *= 2
    if upper is None:
        return OldestBoundary(None, "unknown", "search_limit")
    while upper - lower > 1 and probes < HISTORY_SEARCH_MAX_PROBES:
        probes += 1
        middle = (lower + upper) // 2
        try:
            rows = _probe_position(mt5, symbol, value, middle)
        except DataError as exc:
            if exc.code is DataErrorCode.API_RETURNED_NONE:
                upper = middle
                continue
            return OldestBoundary(None, "unknown", "probe_error", exc.message)
        if not rows:
            upper = middle
        else:
            lower = middle
    if upper - lower > 1:
        return OldestBoundary(None, "unknown", "search_limit")
    probes += 1
    try:
        rows = _probe_position(mt5, symbol, value, lower)
    except DataError as exc:
        return OldestBoundary(None, "unknown", "candidate_error", exc.message)
    if not rows:
        return OldestBoundary(None, "unknown", "candidate_missing")
    candidate = rows[0]
    cutoff = datetime.fromtimestamp(int(candidate["time"]) - 1, tz=UTC)
    try:
        verified = _read_rates_from(mt5, symbol, value, cutoff, 2)
    except DataError as exc:
        return OldestBoundary(None, "unknown", "verification_error", exc.message)
    if not verified:
        return OldestBoundary(None, "unknown", "verification_empty")
    if int(verified[0]["time"]) != int(candidate["time"]):
        return OldestBoundary(None, "unknown", "verification_found_older_bar")
    return OldestBoundary(candidate, "known", "verified_by_copy_rates_from")


def _ranges(mt5: object, symbol: str, terminal_path: str | None) -> dict[str, object]:
    _initialize(mt5, terminal_path)
    try:
        _ensure_selected(mt5, symbol)
        terminal = _terminal_summary(mt5) or {}
        maxbars = max(0, int(terminal.get("maxbars", 0) or 0))
        out: dict[str, object] = {}
        for name in TIMEFRAME_ORDER:
            value = mt5_value(name)
            latest = _copy(mt5, "copy_rates_from_pos", symbol, value, 0, 1)
            boundary = _oldest_bar(
                mt5, symbol, value, maxbars=maxbars, latest=latest
            )
            out[name] = {
                "latest": latest[0] if latest else None,
                "oldest": boundary.bar,
                "oldest_status": boundary.status,
                "oldest_method": "copy_rates_from_pos_date_verified",
                "oldest_reason": boundary.reason,
                "oldest_error": boundary.error,
                "empty": not latest,
            }
        return {"timeframes": out, "maxbars": maxbars}
    finally:
        try:
            mt5.shutdown()  # type: ignore[attr-defined]
        except Exception:
            pass


def _rates(
    mt5: object,
    symbol: str,
    timeframe: str,
    from_ms: int,
    to_ms: int,
    terminal_path: str | None,
) -> dict[str, object]:
    _initialize(mt5, terminal_path)
    try:
        _ensure_selected(mt5, symbol)
        start = datetime.fromtimestamp(from_ms / 1000, tz=UTC)
        end = datetime.fromtimestamp(to_ms / 1000, tz=UTC)
        rows = _copy(mt5, "copy_rates_range", symbol, mt5_value(timeframe), start, end)
        return {
            "timeframe": timeframe,
            "from": start.isoformat(timespec="seconds"),
            "to": end.isoformat(timespec="seconds"),
            "rows": rows,
            "empty": not rows,
        }
    finally:
        try:
            mt5.shutdown()  # type: ignore[attr-defined]
        except Exception:
            pass


def child_main() -> int:
    """Reads one request from stdin and writes exactly one JSON response."""
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        print(_json_line(_error_payload(DataErrorCode.INVALID_ARGUMENT, "request is not JSON")))
        return 0
    if not isinstance(request, dict):
        print(_json_line(_error_payload(DataErrorCode.INVALID_ARGUMENT, "request must be an object")))
        return 0
    forbidden = sorted(_CREDENTIAL_KEYS.intersection(request))
    if forbidden:
        print(
            _json_line(
                _error_payload(
                    DataErrorCode.INVALID_ARGUMENT,
                    f"request contains forbidden fields: {', '.join(forbidden)}",
                )
            )
        )
        return 0
    action = str(request.get("action", ""))
    if action not in ALLOWED_ACTIONS:
        print(_json_line(_error_payload(DataErrorCode.INVALID_ARGUMENT, f"unknown action {action!r}")))
        return 0
    symbol = str(request.get("symbol", "XAUUSDm"))
    if symbol != "XAUUSDm":
        print(_json_line(_error_payload(DataErrorCode.INVALID_ARGUMENT, "only XAUUSDm is supported")))
        return 0
    terminal_path_raw = request.get("terminal_path")
    terminal_path = str(terminal_path_raw) if terminal_path_raw else None

    try:
        import MetaTrader5 as mt5  # noqa: PLC0415
    except Exception:
        print(
            _json_line(
                _error_payload(
                    DataErrorCode.MT5_UNAVAILABLE,
                    "MetaTrader5 package is not installed (install the optional mt5 extra)",
                )
            )
        )
        return 0

    try:
        if action == "doctor":
            payload = _doctor(mt5, terminal_path, symbol)
        elif action == "ranges":
            payload = _ranges(mt5, symbol, terminal_path)
        else:
            timeframe = str(request.get("timeframe", ""))
            if timeframe not in TIMEFRAME_ORDER:
                raise DataError(
                    DataErrorCode.INVALID_ARGUMENT, f"unsupported timeframe {timeframe!r}"
                )
            from_ms = int(request.get("from_ms", 0))
            to_ms = int(request.get("to_ms", 0))
            if from_ms <= 0 or to_ms <= from_ms:
                raise DataError(DataErrorCode.INVALID_ARGUMENT, "invalid from_ms/to_ms")
            payload = _rates(mt5, symbol, timeframe, from_ms, to_ms, terminal_path)
        print(_json_line({"ok": True, "action": action, **payload}))
    except DataError as error:
        print(_json_line(_error_payload(error.code, error.message, retryable=error.retryable)))
    except Exception as exc:
        print(
            _json_line(
                _error_payload(DataErrorCode.API_ERROR, f"unexpected child failure: {type(exc).__name__}")
            )
        )
    return 0


_ENV_ALLOWLIST = frozenset(
    {
        # Windows process startup and path lookup.
        "PATH",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        # Package resolution and the test-only fake module's scenario.
        "PYTHONPATH",
        "FAKE_MT5_SCENARIO_PATH",
        "FAKE_MT5_CALL_LOG",
        # POSIX process startup and locale.
        "HOME",
        "TMPDIR",
        "LANG",
        "TZ",
        "LC_ALL",
        "LC_CTYPE",
    }
)


def _runtime_env(extra: Mapping[str, str] | None) -> dict[str, str]:
    # Do not hand the child unrelated secrets from the parent environment (for
    # example MT5_PASSWORD or a broker token). Only process startup variables
    # and locale pass through; an explicit caller env is added afterwards.
    env = {
        key: value
        for key, value in os.environ.items()
        if key in _ENV_ALLOWLIST or key.startswith("LC_")
    }
    src_root = str(Path(__file__).resolve().parents[2])
    extra_env = dict(extra) if extra else {}
    # An injected PYTHONPATH (the fixture package) must not displace the
    # package root; the child imports quant_runtime from this checkout first.
    extra_path = extra_env.pop("PYTHONPATH", "")
    existing = env.get("PYTHONPATH", "")
    ordered = [src_root, extra_path, existing]
    env["PYTHONPATH"] = os.pathsep.join(part for part in ordered if part)
    env.update(extra_env)
    return env


@dataclass
class Mt5Client:
    """Parent-side adapter: one fresh child per operation, no MT5 import."""

    python_executable: str = sys.executable
    terminal_path: str | None = None
    timeout_s: float = 30.0
    env: Mapping[str, str] | None = None
    cancel_event: object | None = None

    def _run(self, payload: Mapping[str, object]) -> dict[str, object]:
        request = dict(payload)
        request["symbol"] = "XAUUSDm"
        if self.terminal_path is not None:
            request["terminal_path"] = self.terminal_path
        result: ProcessResult = run_one_shot(
            [self.python_executable, "-m", "quant_runtime.broker.mt5"],
            stdin=_json_line(request).encode("utf-8"),
            timeout_s=self.timeout_s,
            capture_limit=_DEFAULT_CAPTURE,
            env=_runtime_env(self.env),
            cancel_event=self.cancel_event,  # type: ignore[arg-type]
        )
        if result.cancelled:
            raise DataError(DataErrorCode.CANCELLED, "MT5 child was cancelled")
        if result.timed_out:
            raise DataError(
                DataErrorCode.TIMEOUT,
                f"MT5 child exceeded {self.timeout_s:.1f}s",
                details={"duration_ms": result.duration_ms},
            )
        if result.returncode != 0:
            raise DataError(
                DataErrorCode.CHILD_EXIT,
                f"MT5 child exited with {result.returncode}",
                details={
                    "returncode": result.returncode,
                    "stderr": result.stderr_text()[:2000],
                },
            )
        if result.stdout_truncated:
            raise DataError(
                DataErrorCode.CHILD_EXIT, "MT5 child response exceeded the capture limit"
            )
        response: dict[str, object] | None = None
        for line in reversed(result.stdout_text().splitlines()):
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                break
            if isinstance(parsed, dict):
                response = parsed
                break
        if response is None:
            raise DataError(
                DataErrorCode.CHILD_EXIT,
                "MT5 child wrote no JSON response",
                details={"stderr": result.stderr_text()[:2000]},
            )
        if not response.get("ok"):
            raw = response.get("error")
            error = raw if isinstance(raw, dict) else {}
            code_text = str(error.get("code", DataErrorCode.API_ERROR.value))
            try:
                code = DataErrorCode(code_text)
            except ValueError:
                code = DataErrorCode.API_ERROR
            raise DataError(
                code,
                str(error.get("message", "MT5 child reported an error")),
                retryable=bool(error.get("retryable", False)),
            )
        return response

    def doctor(self) -> dict[str, object]:
        return self._run({"action": "doctor"})

    def ranges(self) -> dict[str, object]:
        return self._run({"action": "ranges"})

    def fetch_range(self, timeframe: str, from_ms: int, to_ms: int) -> Sequence[object]:
        payload = self._run(
            {
                "action": "rates",
                "timeframe": timeframe,
                "from_ms": from_ms,
                "to_ms": to_ms,
            }
        )
        rows = payload.get("rows")
        if not isinstance(rows, list):
            raise DataError(DataErrorCode.API_ERROR, "MT5 child returned no rows array")
        return rows


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess
    raise SystemExit(child_main())
