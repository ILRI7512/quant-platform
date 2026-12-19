"""Hand-checkable synthetic M1 examples, with no terminal or store."""

import pytest

from quant_runtime.research import evaluate_m1, historical_return

M = 60_000


def bars(closes):
    return [(i * M, 100.0, close) for i, close in enumerate(closes)]


@pytest.mark.parametrize(("horizon", "expected"), [(5, .05), (15, -.15), (30, 0)])
def test_label_uses_exact_close_and_features_stop_at_the_decision(horizon, expected):
    closes = [100] * 80
    closes[34:40] = [80, 100, 100, 100, 100, 100]
    closes[44], closes[54], closes[69] = 105, 85, 100
    report = evaluate_m1(bars(closes), horizon=horizon, test_start_ms=40 * M)
    first = report["predictions"][0]
    assert first["time_ms"] == 40 * M
    assert first["due_ms"] == (40 + horizon) * M
    assert first["actual"] == pytest.approx(expected)
    assert first["return_5m"] == pytest.approx(.25)
    # Five one-minute returns [25%, 0, 0, 0, 0] have population SD 10%.
    assert first["volatility"] == pytest.approx(.1)


def test_future_prices_cannot_affect_fitted_bounds_or_an_earlier_forecast():
    history = [100 + i % 7 for i in range(60)]
    short = evaluate_m1(bars(history), horizon=5, test_start_ms=50 * M)
    long = evaluate_m1(bars(history + [1000, 1] * 100), horizon=5, test_start_ms=50 * M)
    pending = short["predictions"][-1]
    assert pending["actual"] is None
    matured = next(p for p in long["predictions"] if p["time_ms"] == 60 * M)
    assert short["volatility_cutoff"] == long["volatility_cutoff"]
    assert matured == {**pending, "actual": pytest.approx(1000 / 103 - 1)}


def test_split_purges_labels_at_boundary_and_counts_unobserved_outcomes():
    report = evaluate_m1(bars([100] * 30), horizon=5, test_start_ms=20 * M)
    # Decisions 6..14 train, 15..19 purged, 20..25 score, 26..30 pending.
    assert report["train_n"] == 9
    assert report["test_n"] == report["flat_n"] == 6
    assert report["excluded"] == {"warmup": 5, "purged": 5, "pending": 5}
    assert report["grouped"]["brier"] == 0
    assert report["grouped"]["coverage"] == 1
    assert report["predictions"][0]["p_up"] == 0


def test_gap_never_shifts_targets_or_removes_an_existing_forecast():
    rows = bars([100] * 40)
    del rows[24]  # no close at 25, breaking labels for decisions 20..24
    report = evaluate_m1(rows, horizon=5, test_start_ms=20 * M)
    assert report["excluded"]["future_gap"] == 5
    assert report["excluded"]["history_gap"] == 5
    assert report["test_n"] == 5
    assert [p["time_ms"] // M for p in report["predictions"][:6]] == [20, 21, 22, 23, 24, 31]
    assert all(p["actual"] is None for p in report["predictions"][:5])


def test_known_gap_is_not_counted_as_merely_waiting_for_the_endpoint():
    rows = bars([100] * 24)
    del rows[21]  # Close 22 already missing before decision 20 matures at 25.
    report = evaluate_m1(rows, horizon=5, test_start_ms=20 * M)
    assert report["excluded"]["future_gap"] == 2
    assert sum(report["excluded"].values()) + report["train_n"] + report["test_n"] == len(rows)


@pytest.mark.parametrize("rows", [
    [(0, 100, 100), (0, 100, 100)],
    [(M, 100, 100), (0, 100, 100)],
    [(1, 100, 100)], [(0, 100, 0)], [(0, float("nan"), 100)],
])
def test_invalid_input_is_not_reordered_or_imputed(rows):
    with pytest.raises(ValueError):
        evaluate_m1(rows, horizon=5, test_start_ms=20 * M)


def test_unsupported_horizon_is_rejected():
    with pytest.raises(ValueError):
        evaluate_m1(bars([100] * 40), horizon=10, test_start_ms=20 * M)


def isolated_windows(examples):
    # Each 11-bar window permits one fully observed five-minute outcome.
    rows = []
    for n, (history, final) in enumerate(examples):
        for i, close in enumerate(history + [32] * 4 + [final]):
            rows.append(((n * 20 + i) * M, 32, close))
    return rows


UP = [1, 2, 4, 8, 16, 32]
DOWN = [1024, 512, 256, 128, 64, 32]
TRAIN = [(UP, x) for x in [32, 36, 40, 44, 48]] + [(DOWN, x) for x in [16, 20, 24, 28, 32]]


def test_group_probabilities_percentiles_and_scores_against_unconditional_training():
    rows = isolated_windows(TRAIN + [(UP, 40), (DOWN, 32)])
    report = evaluate_m1(rows, horizon=5, test_start_ms=200 * M)
    assert (report["train_n"], report["test_n"]) == (10, 2)
    first = report["predictions"][0]
    assert first["p_up"] == .8
    assert [first[k] for k in ("p10", "p50", "p90")] == pytest.approx([.05, .25, .45])
    assert report["grouped"] == pytest.approx({"brier": .02, "coverage": .5, "width": .4})
    assert report["unconditional"] == pytest.approx({"brier": .26, "coverage": 1, "width": .775})


def test_unseen_volatility_group_falls_back_to_training_distribution():
    rows = isolated_windows(TRAIN + [([16] * 5 + [32], 40)])
    report = evaluate_m1(rows, horizon=5, test_start_ms=200 * M)
    assert report["predictions"][0]["fallback"] is True
    assert report["predictions"][0]["p_up"] == .4
    assert report["grouped"] == report["unconditional"]


@pytest.mark.parametrize("split", [5, 50])
def test_no_training_or_no_test_never_reports_a_score(split):
    report = evaluate_m1(bars([100] * 30), horizon=5, test_start_ms=split * M)
    assert report["grouped"] is report["unconditional"] is None
    assert report["status"] == ("insufficient_train" if split == 5 else "insufficient_test")


COSTS = {"spread": .2, "slippage": .1, "commission": .05, "swap": .15}


def test_fixed_example_uses_next_open_and_exit_open_with_one_round_trip_cost():
    # Signal at t=1, close-to-close label +50%, next open 100, exit open 102.
    rows = bars([80, 90, 95, 100, 105, 120, 150])
    rows[-1] = (6 * M, 102, 150)
    result = historical_return(rows, signal_ms=M, horizon=5, **COSTS)
    assert result["status"] == "hypothetical_midpoint"
    assert result["entry_open"] == 100
    assert result["exit_open"] == 102
    assert result["gross_return"] == pytest.approx(.02)
    assert result["costs"] == COSTS
    assert result["net_return"] == pytest.approx(.015)
    assert result["double_cost_return"] == pytest.approx(.01)


@pytest.mark.parametrize(("missing", "status"), [
    (1, "missing_entry"), (4, "gap"), (6, "missing_exit"), (7, "pending"),
])
def test_unresolved_example_never_uses_a_later_available_open(missing, status):
    rows = bars([100] * 8)
    if status == "pending":
        rows = rows[:6]
    else:
        del rows[missing]
    result = historical_return(rows, signal_ms=M, horizon=5, **COSTS)
    assert result["status"] == status
    assert result["signal_ms"] == M
    assert "net_return" not in result


def test_fixed_example_requires_an_observed_signal_close_and_all_four_costs():
    rows = bars([100] * 8)
    with pytest.raises(ValueError):
        historical_return(rows[1:], signal_ms=M, horizon=5, **COSTS)
    for key in COSTS:
        incomplete = COSTS.copy()
        del incomplete[key]
        with pytest.raises(TypeError):
            historical_return(rows, signal_ms=M, horizon=5, **incomplete)
        for value in [None, False, -.01, float("inf"), float("nan")]:
            with pytest.raises(ValueError):
                historical_return(rows, signal_ms=M, horizon=5, **incomplete, **{key: value})
