# Tail Risk Specification

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Applies to: phase 8

Tail risk measurement for a strategy whose backtest has already run. This layer
**reads** results; it never produces trades. That separation matters: a risk
metric that can influence the simulation it measures is a metric that will be
tuned into agreement.

---

## 1. What is measured, and why each

| Metric | Definition | Why it is here |
| --- | --- | --- |
| `VaR_95` / `VaR_99` | loss at the quantile of the return distribution | the conventional number everyone asks for |
| `ES_95` / `ES_99` | mean loss beyond the quantile | VaR hides the size of the tail |
| `CVaR` | *synonym for ES*, reported under both names | two communities, one number |
| `MDD` | maximum peak-to-trough equity decline | the number that causes redemptions |
| `CDaR` | max drawdown using conditional (tail) expectations | duration-aware, unlike MDD |
| `Ulcer Index` | RMS of drawdowns | penalises long slow bleeds MDD ignores |
| `EVT` (GPD fit) | tail shape parameter ξ, extrapolated quantiles | estimates beyond observed data |
| `Bootstrap` | resampled distribution with CI | shows how much of the number is luck |
| `Monte Carlo` | path simulation from fitted distribution | distribution of *paths*, not just endpoints |
| `Risk of Ruin` | P(equity ≤ ruin threshold) | the only one that can veto |

`VaR` and `ES` are reported together always. Reporting `VaR_95` alone is the most
common way a fat-tailed strategy passes risk review: the 95th percentile looks
fine and the mean of the worst 5% is catastrophic.

---

## 2. Estimation rules

### 2.1 VaR / ES — historical, not parametric

Computed empirically from the realised return series. No normal assumption.

```
VaR_q = -quantile(returns, 1 - q)
ES_q  = -mean(returns[returns <= quantile(returns, 1 - q)])
```

A parametric (normal) VaR is available as a *comparison* column and is explicitly
labelled `parametric`. It is never the headline number, because financial returns
are not normal and the deviation is precisely in the tail we care about.

### 2.2 Minimum sample

| Sample size | Behaviour |
| --- | --- |
| < 250 observations | **refuse to compute**; report `insufficient_data` |
| 250 – 1000 | compute, flag `low_confidence` |
| > 1000 | compute normally |

A `VaR_99` from 30 observations is the second-worst day multiplied by a guess. The
refusal is deliberate and is enforced by raising, not by returning `NaN` — a `NaN`
gets plotted as zero by someone eventually.

### 2.3 Overlapping windows

For multi-day horizons, returns overlap. Overlapping windows inflate the effective
sample and therefore understate uncertainty. The implementation uses
**non-overlapping** sampling by default and reports the horizon; overlapping is
opt-in and flagged.

### 2.4 EVT

Generalised Pareto fit to exceedances over a threshold.

| Step | Rule |
| --- | --- |
| Threshold | `90th` percentile of losses, or user-specified |
| Fit | GPD via `scipy.stats.genpareto`, MLE |
| Shape ξ | reported; `ξ > 0` means a genuinely heavy tail |
| Extrapolation | permitted to `1/10` of the sample size, no further |
| Failure | if the fit does not converge, report `evt_failed`, do not fall back to normal |

The extrapolation limit is the honest part. Fitting 1000 days and quoting a
`VaR_99.99` means estimating an event expected once per 10,000 days from 1000 —
the number is arithmetic, not evidence.

### 2.5 Bootstrap

`n_resamples` (default 2000), block bootstrap with block length
`ceil(sqrt(n))` to preserve some autocorrelation. Reports the 5/50/95 percentile
of each metric. A metric whose bootstrap CI spans an order of magnitude is not a
measurement.

### 2.6 Monte Carlo

Path simulation, not endpoint resampling — the difference matters for drawdown,
which is path-dependent. Two generators:

| Generator | When |
| --- | --- |
| `stationary_block` | default; preserves autocorrelation, no distributional assumption |
| `gpd_tail` | body from empirical, tail from the GPD fit |

`n_paths` default 10000. Seeded from `RunSpec.seed`; the seed is recorded so the
path set is reproducible.

### 2.7 Risk of Ruin

```
P(ruin) = fraction of simulated paths whose equity <= ruin_threshold * initial
```

`ruin_threshold` default `0.5` (half the capital). This is the metric with a hard
gate attached, and the only one where the threshold is a policy decision rather
than a measurement.

---

## 3. Comparability rules

Risk numbers are only meaningful relative to a stated basis. Every report carries:

| Field | Why |
| --- | --- |
| `return_frequency` | daily vs per-trade changes every number |
| `sample_size` and `effective_sample_size` | confidence |
| `horizon` | 1-day VaR ≠ 10-day VaR |
| `confidence_levels` | |
| `cost_model` | gross and net are different strategies |
| `n_paths` (MC) | |

Two reports without matching bases are not comparable, and the report format
makes that visible rather than requiring the reader to remember.

---

## 4. What this layer must not do

- **Must not modify the simulation.** It reads artefacts.
- **Must not gate on a metric it can influence.** No feedback loop.
- **Must not silently substitute.** Failed EVT → `evt_failed`, not a normal
  approximation.
- **Must not report a single number without its interval.** Every headline has a
  bootstrap CI beside it.
- **Must not annualise without saying so.** `√252` scaling is stated in the field
  name, not assumed.

The second rule is the structural one. If the risk layer could change the run, a
strategy author would eventually tune until the risk number passed, and the
measurement would become a target — Goodhart's law with a Sharpe ratio attached.

---

## 5. Output

`artifacts/{run_id}/tail_risk.json`:

```json
{
  "basis": {"frequency": "daily", "sample": 1825, "horizon": 1, "costs": "net"},
  "var": {"95": 0.0123, "99": 0.0281, "parametric_95": 0.0098},
  "es":  {"95": 0.0198, "99": 0.0412},
  "drawdown": {"mdd": 0.184, "cdar_95": 0.221, "ulcer": 0.071},
  "evt": {"xi": 0.18, "var_999": 0.061, "status": "ok"},
  "bootstrap": {"var_99_ci": [0.021, 0.039], "n": 2000},
  "monte_carlo": {"paths": 10000, "ruin_prob": 0.003, "p95_mdd": 0.31},
  "warnings": ["low_confidence"]
}
```

Plus a per-path summary in `tail_paths.parquet` when MC ran, so the distribution
can be inspected rather than trusted.

---

## 6. Acceptance thresholds

Enforced by `VALIDATION_GATE_SPEC.md` §7, gate G4:

| Requirement | Level |
| --- | --- |
| `ES_99` within strategy-declared bound | hard |
| `MDD` within strategy-declared bound | hard |
| `risk_of_ruin` <= declared threshold (default 0.01) | hard |
| `insufficient_data` | hard — blocks admission |
| `evt_failed` | soft — warning, admissible |
| Bootstrap CI width > 3× point estimate | soft — warning |

`evt_failed` being soft is deliberate: EVT is an extrapolation and its failure
says more about the sample than about the strategy. `insufficient_data` being hard
is the same principle in the other direction — a number computed from too little
data is not weak evidence, it is not evidence.

---

## 7. Testing requirements

| Test | Assertion |
| --- | --- |
| Known distribution | normal sample reproduces analytic VaR within tolerance |
| Fat tail | Student-t sample gives `ES > VaR` by the analytic margin |
| Insufficient data | 100 samples raises, does not return |
| VaR/ES consistency | `ES_q >= VaR_q` always |
| Drawdown | hand-computed equity path gives exact MDD |
| CDaR | shorter than MDD path gives CDaR <= MDD |
| EVT convergence | fitted ξ recovers the generating ξ within CI on synthetic GPD |
| EVT non-convergence | reports `evt_failed`, no fallback |
| Bootstrap reproducibility | same seed → same CI |
| MC ruin | a path set with known ruin fraction recovers it |
| No feedback | risk layer cannot import the simulation module |

The last is an import-level architectural assertion, in the same family as the
`execution.py`/`account.py` one in the domain model. Rules enforced only by
convention survive exactly until the first deadline.
