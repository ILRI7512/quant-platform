"""In-memory checks for synthetic, known-session M1 data only.

Rows are (UTC open milliseconds, open, close) for completed minutes. Supply
only the closed prefix available at replay time. No calendar, live quotes,
execution, calibration or claims of predictive validity are implied here.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from math import isfinite
from statistics import fmean, median, pstdev, quantiles

MINUTE = 60_000
M1 = tuple[int, float, float]


def _validate(rows: Sequence[M1], horizon: int, time_ms: int) -> None:
    if type(horizon) is not int or horizon not in (5, 15, 30):
        raise ValueError("horizon must be 5, 15 or 30 minutes")
    if type(time_ms) is not int or time_ms % MINUTE:
        raise ValueError("expected a UTC minute boundary in milliseconds")
    previous = None
    for start, opening, close in rows:
        if type(start) is not int or start % MINUTE or (previous is not None and start <= previous):
            raise ValueError("M1 opens must be aligned and strictly increasing")
        if any(type(p) not in (int, float) or not isfinite(p) or p <= 0 for p in (opening, close)):
            raise ValueError("expected finite positive prices")
        previous = start


def _distribution(values: list[float]) -> dict[str, float]:
    cuts = quantiles(values, n=10, method="inclusive") if len(values) > 1 else values * 9
    return {
        "p_up": fmean(x > 0 for x in values),
        "p10": cuts[0], "p50": cuts[4], "p90": cuts[8],
    }


def _score(pairs: list[tuple[dict, float]]) -> dict[str, float] | None:
    if not pairs:
        return None
    return {
        "brier": fmean((p["p_up"] - (r > 0)) ** 2 for p, r in pairs),
        "coverage": fmean(p["p10"] <= r <= p["p90"] for p, r in pairs),
        "width": fmean(p["p90"] - p["p10"] for p, _ in pairs),
    }


def evaluate_m1(rows: Sequence[M1], *, horizon: int, test_start_ms: int) -> dict:
    """Single chronological holdout with a fixed, training-only empirical model.

    Test decisions begin at test_start_ms inclusive. Training labels must end
    strictly before this boundary. A forecast survives gaps after its decision,
    but only exact, uninterrupted outcomes contribute to either score.
    """
    _validate(rows, horizon, test_start_ms)
    excluded = Counter()
    train = []
    test = []
    for i, (start, _, close) in enumerate(rows):
        t = start + MINUTE
        due = t + horizon * MINUTE
        if i < 5:
            excluded["warmup"] += 1
            continue
        if rows[i - 5][0] != start - 5 * MINUTE:
            excluded["history_gap"] += 1
            continue
        if t < test_start_ms <= due:
            excluded["purged"] += 1
            continue

        history = [row[2] for row in rows[i - 5:i + 1]]
        trend = close / history[0] - 1
        volatility = pstdev(b / a - 1 for a, b in zip(history, history[1:]))
        # On a strictly increasing minute grid, matching both time and row
        # distance proves that every intervening minute is present.
        actual = None
        observed = min(horizon, len(rows) - i - 1)
        if rows[i + observed][0] != start + observed * MINUTE:
            excluded["future_gap"] += 1
        elif observed < horizon:
            excluded["pending"] += 1
        else:
            actual = rows[i + horizon][2] / close - 1
        if t >= test_start_ms:
            test.append({
                "time_ms": t, "due_ms": due, "return_5m": trend,
                "volatility": volatility, "actual": actual,
            })
        elif actual is not None:
            train.append((trend, volatility, actual))

    cutoff = median(v for _, v, _ in train) if train else None
    baseline = _distribution([r for _, _, r in train]) if train else None
    buckets = defaultdict(list)
    for trend, vol, outcome in train:
        buckets[trend > 0, vol > cutoff].append(outcome)
    groups = {k: _distribution(rs) for k, rs in buckets.items() if len(rs) >= 5}
    scored = []
    if baseline is not None and cutoff is not None:
        for p in test:
            key = (p["return_5m"] > 0, p["volatility"] > cutoff)
            p.update(groups.get(key, baseline), fallback=key not in groups)
            if p["actual"] is not None:
                scored.append((p, p["actual"]))
    else:
        excluded["no_train"] += sum(p["actual"] is not None for p in test)
    status = "ok" if scored else "insufficient_test"
    return {
        "status": status if train else "insufficient_train",
        "horizon": horizon, "test_start_ms": test_start_ms,
        "train_n": len(train), "test_n": len(scored),
        "excluded": dict(excluded), "flat_n": sum(r == 0 for _, r in scored),
        "volatility_cutoff": cutoff, "baseline": baseline,
        "predictions": test if train else [],
        "grouped": _score(scored),
        "unconditional": _score([(baseline, r) for _, r in scored]),
    }


def historical_return(
    rows: Sequence[M1], *, signal_ms: int, horizon: int,
    spread: float, slippage: float, commission: float, swap: float,
) -> dict:
    """One preselected historical example, one unit, hypothetical midpoint opens.

    The signal bar closes at signal_ms. Use the next bar's open and the open
    exactly h minutes later. All costs are explicit, nonnegative round-trip
    amounts per unit in the price currency, including both sides where relevant.
    """
    _validate(rows, horizon, signal_ms)
    costs = dict(spread=spread, slippage=slippage, commission=commission, swap=swap)
    if any(type(c) not in (int, float) or not isfinite(c) or c < 0 for c in costs.values()):
        raise ValueError("each cost must be a finite nonnegative assumption")
    opens = {start: opening for start, opening, _ in rows}
    if signal_ms - MINUTE not in opens:
        raise ValueError("signal must coincide with an observed M1 close")
    end = signal_ms + horizon * MINUTE
    event = {"signal_ms": signal_ms, "exit_ms": end, "costs": costs}
    for t in range(signal_ms, end + MINUTE, MINUTE):
        if t not in opens:
            if t > rows[-1][0]:
                return {**event, "status": "pending"}
            reason = {signal_ms: "missing_entry", end: "missing_exit"}.get(t, "gap")
            return {**event, "status": reason}
    entry, exit_open = opens[signal_ms], opens[end]
    gross = exit_open - entry
    cost = sum(costs.values())
    return {
        **event, "status": "hypothetical_midpoint", "entry_open": entry, "exit_open": exit_open,
        "gross_return": gross / entry, "net_return": (gross - cost) / entry,
        "double_cost_return": (gross - 2 * cost) / entry,
    }
