"""Fixed, expanding windows for synthetic, known-session M1 examples.

Times below are UTC closes. Only a fully observed path gives a label. The
test clock never advances training or calibration within the same fold.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from statistics import median, pstdev
from typing import NamedTuple

from .research import M1, MINUTE, _distribution, _validate

_STEP = 12 * 60 * MINUTE
_MIN_N = 20
_PRIOR_WEIGHT = 20
_BINS = 5


class _Features(NamedTuple):
    trend_up: bool
    m5_up: bool
    volatility: float

    def group(self, cutoff):
        return self.trend_up, self.m5_up, self.volatility > cutoff


def _features(bars, t, origin):
    # The six rolling closes and the latest complete UTC M5 overlap. The
    # earliest needed bar is the older of the two starting closes.
    m5 = t - t % (5 * MINUTE)
    first = min(t - 5 * MINUTE, m5 - 4 * MINUTE)
    if first <= origin:
        return None, "warmup"
    if any(k not in bars for k in range(first, t + MINUTE, MINUTE)):
        return None, "history_gap"
    prices = [bars[t - i * MINUTE][1] for i in range(5, -1, -1)]
    volatility = pstdev(b / a - 1 for a, b in zip(prices, prices[1:]))
    return _Features(
        prices[-1] > prices[0], bars[m5][1] > bars[m5 - 4 * MINUTE][0], volatility,
    ), None


def _outcome(bars, t, due, asof):
    if due > asof:
        return None, "pending"
    if any(k not in bars for k in range(t + MINUTE, due + MINUTE, MINUTE)):
        return None, "future_gap"
    return bars[due][1] / bars[t][1] - 1, None


def _labelled(samples, start, end, lead):
    """Count a missing close separately from a gap in a label or feature."""
    excluded = Counter()
    examples = []
    for t in range(start, end, MINUTE):
        if t not in samples:
            excluded["missing_close"] += 1
        elif t + lead >= end:
            excluded["purged"] += 1
        else:
            features, actual, reason = samples[t]
            if reason:
                excluded[reason] += 1
            else:
                examples.append((features, actual))
    return examples, dict(excluded)


def _bin_index(probability):
    # Left-closed bins, with probability one included in the last.
    return min(_BINS - 1, int(probability * _BINS))


def _fit(samples, origin, start, lead, holdout):
    split = start - _STEP
    train, train_excluded = _labelled(samples, origin + MINUTE, split, lead)
    calibration, calibration_excluded = _labelled(samples, split, start, lead)
    fold = {
        "start_ms": start, "end_ms": start + _STEP, "holdout": holdout,
        "train_start_ms": origin, "calibration_start_ms": split,
        "train_n": len(train), "train_excluded": train_excluded,
        "calibration_n": len(calibration), "calibration_excluded": calibration_excluded,
        "status": "ok", "volatility_cutoff": None, "calibration_bins": [],
    }
    if len(train) < _MIN_N or len(calibration) < _MIN_N:
        fold["status"] = "insufficient_train" if len(train) < _MIN_N else "insufficient_calibration"
        return fold, None, {}

    cutoff = median(f.volatility for f, _ in train)
    baseline = _distribution([r for _, r in train])
    outcomes = defaultdict(list)
    for features, actual in train:
        outcomes[features.group(cutoff)].append(actual)
    groups = {k: _distribution(v) for k, v in outcomes.items() if len(v) >= _MIN_N}

    bins = [{"n": 0, "up_n": 0} for _ in range(_BINS)]
    for features, actual in calibration:
        raw = groups.get(features.group(cutoff), baseline)["p_up"]
        bucket = bins[_bin_index(raw)]
        bucket["n"] += 1
        bucket["up_n"] += int(actual > 0)
    fold.update(volatility_cutoff=cutoff, calibration_bins=bins)
    return fold, baseline, groups


def _predict(t, due, sample, index, fold, baseline, groups):
    features, actual, reason = sample
    p = {
        "time_ms": t, "due_ms": due, "fold": index,
        "purged": not fold["holdout"] and due >= fold["end_ms"],
        "p_up": None, "raw_p": None, "p10": None, "p50": None, "p90": None,
        "base_p": None, "base_p10": None, "base_p90": None,
        "fallback": False, "calibrated": False,
        "status": "unavailable", "actual": None,
    }
    if features is None or baseline is None:
        return {**p, "reason": reason if features is None else fold["status"]}

    key = features.group(fold["volatility_cutoff"])
    distribution = groups.get(key, baseline)
    raw = distribution["p_up"]
    bucket = fold["calibration_bins"][_bin_index(raw)]
    # Shrink the bin frequency towards the training prediction. Sparse
    # groups retain the unconditional distribution including its probability.
    calibrated = key in groups and bucket["n"] >= _MIN_N
    p_up = (bucket["up_n"] + _PRIOR_WEIGHT * raw) / (bucket["n"] + _PRIOR_WEIGHT) if calibrated else raw
    return {
        **p, **distribution, "p_up": p_up, "raw_p": raw, "calibrated": calibrated,
        "fallback": key not in groups, "base_p": baseline["p_up"],
        "base_p10": baseline["p10"], "base_p90": baseline["p90"],
        "status": {None: "settled", "future_gap": "gap", "pending": "pending"}[reason],
        "reason": reason, "actual": actual,
    }


def forecast_horizon(rows: Sequence[M1], *, origin_ms: int, horizon: int) -> dict:
    """Use a fixed 96-hour fixture or a closed prefix of that same fixture.

    Training expands from 36 hours. Each test starts after its own 12-hour
    calibration segment. A cross-fold test label is retained for inspection
    but flagged for exclusion from scores and backtests. The final holdout
    includes the last close, with no outcomes beyond the fixture.
    """
    _validate(rows, horizon, origin_ms)
    stop = origin_ms + 8 * _STEP
    lead = horizon * MINUTE
    asof = min(rows[-1][0] + MINUTE, stop) if rows else origin_ms
    bars = {s + MINUTE: (o, c) for s, o, c in rows if origin_ms <= s < stop}
    samples = {}
    for t in bars:
        features, reason = _features(bars, t, origin_ms)
        actual = None
        if features is not None:
            actual, reason = _outcome(bars, t, t + lead, asof)
        samples[t] = features, actual, reason

    folds, predictions = [], []
    for i in range(4):
        start = origin_ms + (4 + i) * _STEP
        if start > asof:
            break
        fold, baseline, groups = _fit(samples, origin_ms, start, lead, i == 3)
        folds.append(fold)
        end = stop + MINUTE if fold["holdout"] else fold["end_ms"]
        for t in range(start, end, MINUTE):
            if t in samples:
                predictions.append(_predict(t, t + lead, samples[t], i, fold, baseline, groups))
    return {"horizon": horizon, "folds": folds, "predictions": predictions}
