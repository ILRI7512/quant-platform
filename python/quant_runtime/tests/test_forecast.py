"""Synthetic, in-memory close-time clocks and independently computed examples."""

import pytest

from quant_runtime import forecast

M = 60_000
ORIGIN = 10_000 * M
FIRST = 48 * 60
END = 96 * 60


def bars(n, *, gaps=(), prices=None, opens=None):
    """All fixture indexes are minute numbers at CLOSE, counted from origin."""
    prices = prices or {}
    opens = opens or {}
    return [
        (ORIGIN + (t - 1) * M, opens.get(t, 100), prices.get(t, 100))
        for t in range(1, n + 1) if t not in gaps
    ]


def run(rows, h=5):
    return forecast.forecast_horizon(rows, origin_ms=ORIGIN, horizon=h)


@pytest.mark.parametrize("h", [5, 15, 30])
def test_expanding_folds_purge_equality_and_protect_holdout(h):
    report = run(bars(END), h)
    assert report["horizon"] == h
    assert len(report["folds"]) == 4
    predictions = report["predictions"]
    assert [p["time_ms"] for p in predictions] == [
        ORIGIN + t * M for t in range(FIRST, END + 1)
    ]
    for i, fold in enumerate(report["folds"]):
        start = FIRST + 720 * i
        assert fold["start_ms"] == ORIGIN + start * M
        assert fold["end_ms"] == ORIGIN + (start + 720) * M
        assert fold["holdout"] is (i == 3)
        assert fold["status"] == "ok"
        # First training decisions 6..2159-h. Calibration starts at 2160.
        assert fold["train_n"] == 2154 + 720 * i - h
        assert fold["train_excluded"] == {"warmup": 5, "purged": h}
        assert fold["calibration_n"] == 720 - h
        assert fold["calibration_excluded"] == {"purged": h}
        segment = [p for p in predictions if p["fold"] == i]
        if i < 3:
            assert len(segment) == 720
            assert [p["purged"] for p in segment] == [False] * (720 - h) + [True] * h
            assert segment[-1]["actual"] == 0
        else:
            assert len(segment) == 721
            assert not any(p["purged"] for p in segment)
            assert segment[-h - 1]["status"] == "settled"
            assert [p["status"] for p in segment[-h:]] == ["pending"] * h


@pytest.mark.parametrize(("h", "want"), [(5, .05), (15, -.15), (30, 0)])
def test_exact_due_close_without_rounding_or_using_open(h, want):
    rows = bars(FIRST + 30, prices={FIRST + 5: 105, FIRST + 15: 85}, opens={FIRST + h: 1})
    p = run(rows, h)["predictions"][0]
    assert p["due_ms"] == ORIGIN + (FIRST + h) * M
    assert p["actual"] == pytest.approx(want)
    assert p["status"] == "settled" and p["reason"] is None


def test_calibration_uses_only_independent_window_and_keeps_training_baseline():
    # Training is flat, even though C(2160), the first calibration close,
    # jumps. The only positive calibration label starts at 2161 and ends at
    # 2166. Flat returns count as non-up. A jump at t=2880 must not be fitted.
    prices = {2160: 101, 2166: 102, FIRST: 130}
    report = run(bars(FIRST + 10, prices=prices))
    fold = report["folds"][0]
    assert fold["volatility_cutoff"] == 0
    assert fold["calibration_n"] == 715
    p = report["predictions"][-1]
    assert p["base_p"] == p["base_p10"] == p["base_p90"] == p["raw_p"] == 0
    assert p["p10"] == p["p50"] == p["p90"] == 0
    assert p["calibrated"] is True and p["fallback"] is False
    assert p["p_up"] == pytest.approx(1 / (715 + 20))
    assert fold["calibration_bins"][0]["n"] == 715
    assert fold["calibration_bins"][0]["up_n"] == 1


def test_m5_open_affects_group_only_after_the_complete_utc_m5_closes():
    # Constant M1 closes, unseen positive M5 body at 48:05. Its opening
    # price is already known at 48:01 but may not yet change the group.
    report = run(bars(FIRST + 5, opens={FIRST + 1: 80}))
    forecasts = report["predictions"]
    assert [p["fallback"] for p in forecasts] == [False] * 5 + [True]
    last = forecasts[-1]
    assert last["p_up"] == last["base_p"] == 0
    assert last["calibrated"] is False


def test_group_percentiles_and_calibration_with_an_independent_sparse_bin():
    # Each isolated 11-minute run has one complete label at its midpoint.
    # Five flat M1 returns leave just the closed M5 body to distinguish groups.
    def window(t, m5_open, final):
        return [
            (ORIGIN + (k - 1) * M, m5_open if k == t - 4 else 100, final if k == t + 5 else 100)
            for k in range(t - 5, t + 6)
        ]

    rows = []
    for i in range(40):
        rows += window(10 + 15 * i, 90 if i < 20 else 110, 110 + i % 5 * 10 if i < 20 else 80)
    for i in range(39):
        rows += window(2170 + 15 * i, 90 if i < 20 else 110, 101 if i < 5 else 100)
    rows += window(FIRST, 90, 100) + window(FIRST + 15, 110, 100)
    report = run(rows)
    fold = report["folds"][0]
    assert (fold["train_n"], fold["calibration_n"]) == (40, 39)
    assert fold["calibration_bins"][-1] == {"n": 20, "up_n": 5}
    assert fold["calibration_bins"][0] == {"n": 19, "up_n": 0}
    first, second = [p for p in report["predictions"] if p["status"] == "settled"]
    assert [first[k] for k in ("p10", "p50", "p90")] == pytest.approx([.1, .3, .5])
    # P90 over 40 sorted returns interpolates 10% from index 35 to 36.
    assert [first[k] for k in ("base_p", "base_p10", "base_p90")] == pytest.approx([.5, -.2, .41])
    assert first["raw_p"] == 1 and first["p_up"] == .625 and first["calibrated"]
    assert second["raw_p"] == second["p_up"] == 0
    assert not second["calibrated"] and not second["fallback"]


def test_prefix_matches_full_forecasts_even_across_folds_and_future_shocks():
    length = FIRST + 2 * 720 + 17
    history = bars(length, prices={t: 100 + t % 13 for t in range(1, length + 1)})
    prefix = run(history, 15)
    complete = run(history + bars(END, prices={length + 1: 1, length + 15: 1000})[length:], 15)
    assert prefix["folds"] == complete["folds"][:3]
    for earlier, later in zip(prefix["predictions"], complete["predictions"]):
        if earlier["status"] == "pending":
            assert earlier == {**later, "status": "pending", "actual": None, "reason": "pending"}
        else:
            assert earlier == later
    assert prefix["predictions"][-1]["actual"] is None
    assert complete["predictions"][length - FIRST]["actual"] == pytest.approx(1000 / (100 + length % 13) - 1)


def test_gap_cannot_erase_a_forecast_or_shift_the_due_time():
    full = bars(FIRST + 12, gaps={FIRST + 2})
    before = run(full[:FIRST + 1])["predictions"][0]
    assert before["status"] == "pending" and before["actual"] is None
    assert run(full[:FIRST + 3])["predictions"][0] == before
    after = run(full)["predictions"]
    assert after[0] == {**before, "status": "gap", "reason": "future_gap"}
    assert len(after) == 12
    # M1 history has recovered at +8, but M5 ending at +5 is incomplete.
    for p in after[2:9]:
        assert p["status"] == "unavailable" and p["reason"] == "history_gap"
        assert p["actual"] is p["p_up"] is p["raw_p"] is p["p50"] is None
    assert after[9]["time_ms"] == ORIGIN + (FIRST + 10) * M
    assert after[9]["p_up"] == 0


@pytest.mark.parametrize(("lo", "hi", "why"), [
    (1, 2159, "insufficient_train"), (2160, FIRST - 1, "insufficient_calibration"),
])
def test_missing_training_or_calibration_never_backfills_from_test(lo, hi, why):
    rows = bars(FIRST + 15, gaps=range(lo, hi + 1))
    report = run(rows)
    assert report["folds"][0]["status"] == why
    p = report["predictions"][10]
    assert p["status"] == "unavailable" and p["reason"] == why
    assert all(p[k] is None for k in ("p_up", "raw_p", "base_p", "p10", "p50", "p90", "actual"))


def test_clock_is_fixed_even_for_truncated_or_extended_input():
    assert run([])["folds"] == []
    assert run(bars(FIRST - 1))["predictions"] == []
    assert run(bars(END + 30, prices={END + 5: 110})) == run(bars(END))


def test_invalid_horizon_or_unordered_input_is_rejected():
    with pytest.raises(ValueError):
        run([], 10)
    with pytest.raises(ValueError):
        run(bars(2)[::-1])
