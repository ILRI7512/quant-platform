"""One frozen, hypothetical long-only rule on completed synthetic minutes."""

from collections.abc import Mapping, Sequence
from decimal import Context, Decimal, localcontext
from math import isfinite

from .research import M1, MINUTE, _validate

_THRESHOLD = .55
_UNRESOLVED = ("missing_entry", "missing_exit", "gap", "pending_entry", "pending_exit")


def _signals(opens: dict, predictions: Sequence[Mapping], horizon: int) -> tuple[list, int, int]:
    """Reserve a position before any lookup of its future opens."""
    events = []
    unavailable = below = 0
    previous = None
    active = None
    for prediction in predictions:
        try:
            t, due, p = prediction["time_ms"], prediction["due_ms"], prediction["p_up"]
        except (KeyError, TypeError) as exc:
            raise ValueError("each prediction requires time_ms, due_ms and p_up") from exc
        if type(t) is not int or t - MINUTE not in opens or (previous is not None and t <= previous):
            raise ValueError("predictions must follow observed M1 closes in strictly increasing order")
        if type(due) is not int or due != t + horizon * MINUTE:
            raise ValueError("prediction due time does not match the horizon")
        previous = t
        if p is None:
            unavailable += 1
            continue
        if type(p) not in (int, float) or not 0 <= p <= 1:
            raise ValueError("expected p_up in [0, 1] or None")
        if p < _THRESHOLD:
            below += 1
            continue

        status = None
        if active is not None:
            # Even at its scheduled exit the bar has not closed yet. Never
            # treat an unobservable fill as proof that the position is flat.
            if t <= active["exit_ms"]:
                status = "occupied"
            elif active["time_ms"] not in opens or active["exit_ms"] not in opens:
                status = "blocked"
        event = {
            "time_ms": t, "exit_ms": due, "p_up": p, "status": status,
            "entry_open": None, "exit_open": None, "cost": None,
            "gross": None, "net": None, "double_net": None,
        }
        events.append(event)
        if status is None:
            active = event
    return events, unavailable, below


def _resolve(event: dict, opens: dict, last_open: int) -> str:
    start, end = event["time_ms"], event["exit_ms"]
    if start not in opens:
        return "pending_entry" if start > last_open else "missing_entry"
    event["entry_open"] = opens[start]
    event["exit_open"] = opens.get(end)
    if end <= last_open and end not in opens:
        return "missing_exit"
    observed_until = min(end, last_open + MINUTE)
    if any(t not in opens for t in range(start + MINUTE, observed_until, MINUTE)):
        return "gap"
    return "pending_exit" if end > last_open else "settled"


def _amount(value: Decimal) -> float:
    amount = float(value)
    if not isfinite(amount):
        raise ValueError("historical amount exceeds the finite output range")
    return amount


def _performance(events: list, costs: dict) -> dict:
    """Accumulate decimal price amounts and convert only at the JSON boundary."""
    amounts = {key: Decimal(str(value)) for key, value in costs.items()}
    cost = sum(amounts.values())
    total = net = stress = Decimal(0)
    peak = stress_peak = drawdown = stress_drawdown = Decimal(0)
    n = 0
    for event in events:
        if event["status"] != "settled":
            continue
        gross = Decimal(str(event["exit_open"])) - Decimal(str(event["entry_open"]))
        result, doubled = gross - cost, gross - 2 * cost
        event.update(
            cost=_amount(cost), gross=_amount(gross),
            net=_amount(result), double_net=_amount(doubled),
        )
        n += 1
        total += gross
        net += result
        stress += doubled
        peak, stress_peak = max(peak, net), max(stress_peak, stress)
        drawdown = max(drawdown, peak - net)
        stress_drawdown = max(stress_drawdown, stress_peak - stress)
    return {
        "trade_n": n,
        "cost_totals": {key: _amount(n * value) for key, value in amounts.items()},
        "gross": _amount(total) if n else None,
        "net": _amount(net) if n else None,
        "double_net": _amount(stress) if n else None,
        "max_drawdown": _amount(drawdown) if n else None,
        "double_max_drawdown": _amount(stress_drawdown) if n else None,
    }


def backtest_horizon(
    rows: Sequence[M1], predictions: Sequence[Mapping], *,
    horizon: int, spread: float, slippage: float, commission: float, swap: float,
) -> dict:
    """Audit one preselected forecast stream using only completed M1 bars.

    Pass the out-of-sample decisions after applying the frozen fold boundaries.
    Signals at close t reserve one unit until the open at t+h is observable
    at t+h+1 minute. An interior gap voids P&L even with both fills known.
    Missing fills block subsequent entries. Costs are explicit hypothetical
    round-trip price amounts per unit, with all four doubled under stress.
    Drawdowns are peak-to-trough amounts on cumulative settled net starting
    at zero. Open risk and intrabar excursions are outside this calculation.
    """
    _validate(rows, horizon, 0)
    costs = dict(spread=spread, slippage=slippage, commission=commission, swap=swap)
    if any(type(c) not in (int, float) or not isfinite(c) or c < 0 for c in costs.values()):
        raise ValueError("each cost must be a finite nonnegative round-trip assumption")

    opens = {t: price for t, price, _ in rows}
    events, unavailable, below = _signals(opens, predictions, horizon)
    counts = dict.fromkeys(("settled", "occupied", "blocked", *_UNRESOLVED), 0)
    for event in events:
        if event["status"] is None:
            event["status"] = _resolve(event, opens, rows[-1][0])
        counts[event["status"]] += 1
    with localcontext(Context(prec=34)):
        performance = _performance(events, costs)
    return {
        "horizon": horizon, "threshold": _THRESHOLD, "units": 1,
        "price_basis": "hypothetical_midpoint", "admitted": False,
        "costs": costs, "cost_basis": "round_trip_per_unit",
        "summary_scope": "settled_only", "drawdown_basis": "cumulative_net_from_zero",
        "prediction_n": len(predictions), "unavailable_n": unavailable,
        "below_threshold_n": below, "signal_n": len(events),
        "unresolved_n": sum(counts[key] for key in _UNRESOLVED),
        "counts": counts, "events": events, **performance,
    }
