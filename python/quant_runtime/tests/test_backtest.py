"""Hand-checked M1 histories. No store, broker or live observations."""

from decimal import localcontext

import pytest

from quant_runtime.backtest import backtest_horizon

M = 60_000
COSTS = {"spread": .2, "slippage": .1, "commission": .05, "swap": .15}


def bars(n, opens=None):
    return [(i * M, (opens or {}).get(i, 100), 80 + i) for i in range(n)]


def forecast(t, p=.55, h=5):
    return {"time_ms": t * M, "due_ms": (t + h) * M, "p_up": p}


@pytest.mark.parametrize("h", [5, 15, 30])
def test_next_open_and_fixed_exit_open_determine_price_amounts_not_the_label(h):
    # The forecast label is positive, while the two executable opens fall.
    rows = bars(h + 2, {1: 100.4, h + 1: 100.1})
    result = backtest_horizon(rows, [forecast(1, h=h)], horizon=h, **COSTS)
    event, = result["events"]
    assert result["price_basis"] == "hypothetical_midpoint"
    assert result["admitted"] is False
    assert (result["units"], result["threshold"], result["horizon"]) == (1, .55, h)
    assert result["costs"] == result["cost_totals"] == COSTS
    assert (event["time_ms"], event["exit_ms"]) == (M, (h + 1) * M)
    assert (event["entry_open"], event["exit_open"]) == (100.4, 100.1)
    for record in (event, result):
        assert (record["gross"], record["net"], record["double_net"]) == (-.3, -.8, -1.3)
    assert (result["max_drawdown"], result["double_max_drawdown"]) == (.8, 1.3)


def test_exit_bar_must_close_before_next_signal_can_be_accepted():
    predictions = [forecast(1), forecast(2), forecast(6), forecast(7)]
    rows = bars(13, {1: 102, 6: 104, 7: 100, 12: 99})
    result = backtest_horizon(rows, predictions, horizon=5, **COSTS)
    events = result["events"]
    assert [e["status"] for e in events] == ["settled", "occupied", "occupied", "settled"]
    assert [e["net"] for e in events] == [1.5, None, None, -1.5]
    assert (result["signal_n"], result["trade_n"], result["unresolved_n"]) == (4, 2, 0)
    assert result["cost_totals"] == {"spread": .4, "slippage": .2, "commission": .1, "swap": .3}
    assert (result["gross"], result["net"], result["double_net"]) == (1, 0, -1)
    assert (result["max_drawdown"], result["double_max_drawdown"]) == (1.5, 2)


def test_none_and_below_threshold_do_not_consume_position_or_invent_performance():
    predictions = [forecast(1, None), forecast(2, .54999)]
    result = backtest_horizon(bars(9), predictions, horizon=5, **COSTS)
    assert (result["prediction_n"], result["unavailable_n"], result["below_threshold_n"]) == (2, 1, 1)
    assert result["events"] == []
    assert result["signal_n"] == result["trade_n"] == 0
    assert result["gross"] is result["net"] is result["double_net"] is None
    assert result["max_drawdown"] is result["double_max_drawdown"] is None


def test_future_label_fields_and_fold_metadata_cannot_change_historical_decisions():
    rows = bars(13)
    predictions = [forecast(1), forecast(2), forecast(7)]
    altered = [dict(p, status="gap", actual=-.5, reason="future_gap", fold=i)
               for i, p in enumerate(predictions)]
    expected = backtest_horizon(rows, predictions, horizon=5, **COSTS)
    assert backtest_horizon(rows, altered, horizon=5, **COSTS) == expected


@pytest.mark.parametrize(("n", "missing", "status", "entry", "exit_open"), [
    (1, None, "pending_entry", None, None),
    (6, None, "pending_exit", 100, None),  # Label ready, exit bar not closed.
    (7, 1, "missing_entry", None, None),
    (5, 2, "gap", 100, None),  # Known hole even before the end.
    (7, 2, "gap", 100, 100),
    (8, 6, "missing_exit", 100, None),
])
def test_missing_or_pending_never_backfills_or_recognizes_profit(n, missing, status, entry, exit_open):
    rows = bars(n)
    if missing is not None:
        del rows[missing]
    result = backtest_horizon(rows, [forecast(1)], horizon=5, **COSTS)
    event, = result["events"]
    assert (event["status"], event["entry_open"], event["exit_open"]) == (status, entry, exit_open)
    assert event["gross"] is event["net"] is event["double_net"] is None
    assert result["trade_n"] == 0
    assert result["counts"][status] == result["unresolved_n"] == 1
    assert result["net"] is None
    assert sum(result["cost_totals"].values()) == 0


def test_unknown_exit_blocks_even_far_later_signals_without_rewriting_earlier_ones():
    predictions = [forecast(t) for t in [1, 3, 6, 8, 25]]
    rows = bars(31)
    before_gap = backtest_horizon(rows[:6], predictions[:3], horizon=5, **COSTS)
    del rows[6]
    result = backtest_horizon(rows, predictions, horizon=5, **COSTS)
    assert before_gap["events"][1:] == result["events"][1:3]
    assert [e["status"] for e in result["events"]] == [
        "missing_exit", "occupied", "occupied", "blocked", "blocked",
    ]
    assert result["counts"]["blocked"] == 2
    assert result["signal_n"] == sum(result["counts"].values()) == 5
    assert result["trade_n"] == 0


@pytest.mark.parametrize("missing", [1, 4, 6, None])
def test_every_prefix_makes_the_same_accept_or_reject_decision_as_the_full_run(missing):
    rows = bars(21, {6: 200, 12: 30, 18: 1})
    if missing is not None:
        del rows[missing]
    predictions = [forecast(t // M + 1) for t, _, _ in rows]
    result = backtest_horizon(rows, predictions, horizon=5, **COSTS)
    for i, event in enumerate(result["events"], 1):
        prefix = backtest_horizon(rows[:i], predictions[:i], horizon=5, **COSTS)
        latest = prefix["events"][-1]
        rejected = event["status"] in {"occupied", "blocked"}
        assert latest["status"] == (event["status"] if rejected else "pending_entry")
        assert latest["entry_open"] is latest["exit_open"] is latest["net"] is None
    if missing in (1, 6):
        assert result["events"][-1]["status"] == "blocked"


def test_gap_between_known_endpoints_excludes_event_and_visible_exit_releases_position():
    rows = bars(13)
    del rows[4]
    result = backtest_horizon(rows, [forecast(1), forecast(7)], horizon=5, **COSTS)
    assert [e["status"] for e in result["events"]] == ["gap", "settled"]
    assert result["unresolved_n"] == result["trade_n"] == 1
    assert result["cost_totals"] == COSTS
    assert result["net"] == -.5


def test_explicit_zero_cost_is_only_a_hypothetical_scenario():
    zero = dict.fromkeys(COSTS, 0)
    result = backtest_horizon(bars(7), [forecast(1)], horizon=5, **zero)
    assert result["admitted"] is False
    assert result["gross"] == result["net"] == result["double_net"] == 0
    assert result["costs"] == zero


def test_decimal_context_of_the_caller_cannot_change_amounts():
    rows = bars(7, {1: 100.01, 6: 101.24})
    with localcontext() as ctx:
        ctx.prec = 2
        result = backtest_horizon(rows, [forecast(1)], horizon=5, **COSTS)
    assert (result["gross"], result["net"], result["double_net"]) == (1.23, .73, .23)


def test_overflow_of_double_cost_cannot_leak_nonfinite_json():
    with pytest.raises(ValueError):
        backtest_horizon(bars(7), [forecast(1)], horizon=5, **dict(COSTS, swap=1e308))


@pytest.mark.parametrize("key", COSTS)
def test_incomplete_or_invalid_cost_cannot_be_silently_dropped_even_without_signals(key):
    costs = COSTS.copy()
    del costs[key]
    with pytest.raises(TypeError):
        backtest_horizon([], [], horizon=5, **costs)
    for value in (None, False, "0", -.1, float("inf"), float("nan")):
        costs[key] = value
        with pytest.raises(ValueError):
            backtest_horizon([], [], horizon=5, **costs)


@pytest.mark.parametrize("predictions", [
    [forecast(0)], [forecast(8)], [forecast(1), forecast(1)], [forecast(2), forecast(1)],
    [forecast(1, h=15)], [forecast(1, p=True)], [forecast(1, p=-.1)], [forecast(1, p=1.1)],
    [forecast(1, p=float("nan"))], [dict(forecast(1), due_ms=6 * M + 1)],
    [{"time_ms": M, "due_ms": 6 * M}],
])
def test_invalid_or_unordered_forecasts_rejected(predictions):
    with pytest.raises(ValueError):
        backtest_horizon(bars(7), predictions, horizon=5, **COSTS)


@pytest.mark.parametrize("rows", [
    [(M, 101, 101), (0, 100, 100)], [(0, 100, 100)] * 2,
    [(1, 100, 100)], [(0, 0, 100)], [(0, 100, float("nan"))],
])
def test_invalid_bars_cannot_be_silently_reordered_or_skipped(rows):
    with pytest.raises(ValueError):
        backtest_horizon(rows, [], horizon=5, **COSTS)
