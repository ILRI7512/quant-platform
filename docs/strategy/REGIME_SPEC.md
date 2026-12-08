# Market Regime — Specification

- Status: **design only. No classifier exists in code.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md)

Given decision: regime identification is **Hybrid (rule-based + ML)**. This
document specifies the rule layer completely, the ML layer's boundary exactly,
and what happens when they disagree.

The rule layer is fully specified because it must be testable, reproducible and
auditable. The ML layer is specified only at its boundary because a model's
internals are not a design decision — they are an artifact, versioned and
replaced.

---

## 1. What regime classification is for

Regime is an **input to strategy gating**, not a trading signal.

| It does | It does not |
| --- | --- |
| Decide which strategies are allowed to emit this bar | Decide direction |
| Provide context recorded with every signal | Size a position |
| Make a shadow-vs-baseline comparison meaningful | Override a strategy's own logic |
| Drive the conditional arm of the composer | Place or block an order |

The last row matters: regime can *exclude* a strategy from composition, but it
can never *create* an intent. A regime is never traded. If the composer had a
"trend regime → go long" rule it would be a strategy in disguise, and it would
have no id, no version and no audit trail.

### 1.1 The failure mode this design avoids

The tempting design is a five-state classifier with tuned thresholds that a
backtest optimises. It produces a number that looks authoritative and cannot be
reproduced, because the thresholds were fitted on the same data used to evaluate
them.

This design instead:

1. Fixes the thresholds in configuration, hashed into `policy_hash`.
2. Records the *observations* that produced the classification
   (`features_hash`, `DATA_CONTRACTS.md` §6.4).
3. Treats ML output as a *tiebreaker and disagreement detector*, never as the
   authority.
4. Makes `Unknown` a legal, common answer.

A classifier that says "I cannot tell" and gates everything off is more useful
than one that guesses, because a strategy that trades in a misclassified regime
loses money and the platform cannot explain why.

---

## 2. Features

All features are computed from bars the platform already has
(`DATA_SCHEMA.md` §3.1). No new data source, no vendor indicator service.

| Feature | Definition | Window | Purpose |
| --- | --- | --- | --- |
| `atr_ratio` | ATR(14) ÷ ATR(100) | 14, 100 bars | Volatility expansion vs its own baseline |
| `adx` | Wilder ADX(14) | 14 bars | Trend strength |
| `ema_slope` | (EMA(20)ₜ − EMA(20)ₜ₋ₙ) ÷ (n · ATR(14)) | n = 20 | Directional drift, normalised by volatility |
| `range_ratio` | mean(high−low, 20) ÷ mean(high−low, 100) | 20, 100 | Compression vs expansion |
| `close_location` | mean((close−low)÷(high−low), 20) | 20 | Whether closes cluster at bar extremes |
| `efficiency` | \|closeₜ − closeₜ₋₂₀\| ÷ Σ\|closeᵢ − closeᵢ₋₁\| | 20 | How much of the path was progress |

Every feature is dimensionless by construction. That is not aesthetic: a
classifier comparing absolute ATR across EURUSD (5 digits) and an index would
need per-symbol thresholds, and per-symbol thresholds are per-symbol overfitting.

`features_hash` is the SHA-256 of the canonical JSON of the feature vector plus
the window parameters. It makes "the same classification on the same features"
checkable rather than asserted.

### 2.1 Feature guard rails

| Guard | Rule |
| --- | --- |
| Insufficient history | Fewer than 100 bars → `Unknown`, `confidence = 0` |
| Zero-variance window | `efficiency` denominator 0 → feature omitted, classification degrades to the remaining features |
| NaN / inf | Observation rejected, logged, previous regime retained |
| Stale bars | Last bar older than 2 × timeframe → `Unknown` |

A classifier that returns a confident answer from insufficient data is worse
than one that abstains, and `Unknown` exists to make abstention expressible.

---

## 3. The rule classifier

### 3.1 Decision order

Rules are evaluated in a fixed order and the first match wins. Order is part of
the specification because it is observable in output.

```
1. Guard:                insufficient / stale  ─────────────▶ Unknown
2. Volatile:             atr_ratio ≥ 2.0 ∧ range_ratio ≥ 1.8 ─▶ Volatile
3. Quiet:                atr_ratio ≤ 0.6 ∧ range_ratio ≤ 0.7 ─▶ Quiet
4. Trending:             adx ≥ 25 ∧ efficiency ≥ 0.35
                            ∧ |ema_slope| ≥ 0.5 ─────────────▶ Trending
5. Ranging:              adx ≤ 20 ∧ efficiency ≤ 0.20 ────────▶ Ranging
6. Otherwise:                                                  Unknown
```

Volatile and Quiet are checked **before** Trending and Ranging because a
volatile trend and a quiet trend behave very differently for risk, and a
strategy that gates on "trending" alone will size the same in both. Checking
volatility first means the answer that reaches the composer always carries the
information that most affects loss.

`Trending` and `Ranging` require *both* a strength condition (adx) and a shape
condition (efficiency), because ADX alone is positive in a widening range and
efficiency alone is high in a steady grind with no ADX.

### 3.2 Thresholds

Fixed defaults, all overridable, all hashed into `policy_hash`:

```toml
[regime.thresholds]
volatile_atr_ratio      = 2.0
volatile_range_ratio    = 1.8
quiet_atr_ratio         = 0.6
quiet_range_ratio       = 0.7
trending_adx            = 25.0
trending_efficiency     = 0.35
trending_ema_slope      = 0.5
ranging_adx             = 20.0
ranging_efficiency      = 0.20
```

Changing a threshold changes every stored classification's meaning, which is why
`policy_hash` covers them: an old observation with a different hash is not
reinterpreted under the new thresholds.

### 3.3 Hysteresis

A classifier that flips on a single bar produces a strategy that is gated on and
off every other bar, and the churn is visible in the intent stream as a strategy
that "keeps trying". Two mechanisms prevent it:

| Mechanism | Rule |
| --- | --- |
| Confirmation window | A new class must persist `confirm_bars` (default 3) consecutive observations before it replaces the current one |
| Exit margin | Leaving a class requires crossing the threshold by `exit_margin` (default 10%), so entering and leaving use different levels |

During the confirmation window the *previous* regime remains in force and the
pending candidate is recorded but not acted on. `RegimeState.kind` is therefore
always the confirmed regime, and the transition is monotone-safe: a strategy
never sees two regime changes in one bar.

Hysteresis is deterministic (it depends only on the observation sequence), so it
does not break reproduction.

### 3.4 Confidence

`confidence` is a rule-side number in `[0,1]`, computed as the minimum of
normalised distances past the thresholds that fired:

```
confidence = min over fired conditions of  (observed − threshold) / threshold
```

`min`, not mean, so one barely-met condition caps the whole confidence. A
classification that satisfies three conditions strongly and one by a hair is not
a confident classification, and a mean would say it was.

`Unknown` from step 6 has `confidence = 0`. `Unknown` from a guard has
`confidence = 0` and `source = Rule` with no model consulted — there is nothing
to combine.

---

## 4. The ML layer

### 4.1 What it may be

| Constraint | Rule |
| --- | --- |
| Form | A plugin, `kind = "model"`, own process (`PLUGIN_SPEC.md` §2) |
| Input | The same `MarketFeatures` vector the rule layer used, plus its own params |
| Output | `ModelRegime { kind: RegimeKind, confidence: f64, model_version: String }` |
| Training | **Outside this runtime.** The engine never trains |
| Weights | Not in the repo, not in the database; loaded by the plugin from its own package |
| Version | Reported on every output and recorded |

The engine does not import the model, does not link it, and cannot call it
synchronously in the hot path without a timeout. It is a plugin like any other.

### 4.2 What it may not be

| Prohibited | Why |
| --- | --- |
| A direction predictor | Predictions feed regime, never direction (ADR-0016) |
| A position sizer | Sizing is the composer's |
| An override of the rule layer | The given decision is hybrid with rules as authority |
| A source of untracked confidence | Every output carries `model_version` |
| A dependency of the composer | Composition proceeds with `regime = None` if the model is down |

The last row is the operational one: a model plugin that crashes must not stop
trading logic. The rule layer keeps classifying, `disagreement` becomes
unavailable (`false`, with `source = Rule`), and the system continues.

### 4.3 Invocation contract

```rust
pub struct ModelRegime {
    pub kind: RegimeKind,
    pub confidence: f64,
    pub model_version: String,
}

pub trait RegimeModel: Send + Sync {
    /// Called at most once per (symbol, bar close).
    /// MUST return within `model_timeout_ms` (default 50).
    fn classify(&self, features: &MarketFeatures) -> Result<ModelRegime, ModelError>;
}
```

| Rule | Value |
| --- | --- |
| Timeout | 50 ms; on timeout the model result is absent, not an error |
| Call rate | Once per bar close per symbol, never per tick |
| Caching | Result cached with the rule result; both expire together |
| Failure mode | Absent result ⇒ rule-only classification, `disagreement = false` |

A per-tick model call would make the hot path depend on a Python process, which
is the coupling this architecture spends its whole budget avoiding.

---

## 5. Combining the two

### 5.1 The rule

```
if model is None:            source = Rule;                 kind = rule.kind
if model.kind == rule.kind:  source = Rule (confirmed);     kind = rule.kind
if they disagree:            source = RuleOverModel;        kind = rule.kind
                             disagreement = true
                             confidence = rule.confidence × 0.5
```

The rule layer always wins. That is what "rule-based + ML" with rules as the
authority means, and it is what makes the classifier reproducible: running the
platform with the model plugin absent must produce the same *decisions*, only
with different confidence and a `source` difference.

### 5.2 Why disagreement is recorded rather than resolved

| Alternative | Rejected because |
| --- | --- |
| Trust the model | The model is unaccountable; a wrong decision has no traceable cause |
| Average confidences | Invents a third opinion neither component produced |
| Take the higher confidence | Confident-but-wrong wins, which is the worst tiebreak |
| Drop to `Unknown` on disagreement | A disagreement is information, not a failure; gating everything off hides it |

Recording it makes the disagreement measurable: "how often does the model
disagree, and was the rule right" is answerable from `regime_observation` rows
where `disagreement = 1`, joined against realised outcomes. That is how a model
earns a larger role, and it is an evidence-based path rather than a config flag.

### 5.3 Confidence under disagreement

Halved, not zeroed. Zero would make every gated strategy exclude on any model
disagreement — a single plugin's opinion would effectively stop the platform.
Halving reduces urgency while keeping the system live, and
`regime_observation.disagreement` preserves the full information.

---

## 6. Regime and composition

Regime reaches the composer as an optional gate (`COMPOSER_SPEC.md` §4):

| Regime state | Composition effect |
| --- | --- |
| `Trending` | Strategies declaring `trending` may contribute; others excluded |
| `Ranging` | Strategies declaring `ranging` may contribute; others excluded |
| `Volatile` | Contribution weights scaled by `volatile_weight_factor` (default 0.5) |
| `Quiet` | Contribution weights scaled by `quiet_weight_factor` (default 1.0) |
| `Unknown` | Every strategy excluded; no intent is produced |

`Unknown` excluding everything is the conservative choice and is deliberate: a
platform that trades when it cannot classify the market is a platform whose
losses cannot be explained. An operator can override this per instance with
`regimes = ["UNKNOWN"]`, which is recorded as an explicit configuration rather
than a default.

Scaling for `Volatile` rather than exclusion is the "risk-aware, not
risk-averse" choice: volatility is when a trend strategy is most profitable and
most dangerous, so size is reduced and the decision is still made.

---

## 7. Storage and replay

Per `DATA_CONTRACTS.md` §6.4, every observation is one row:

```
(symbol, kind, source, confidence, disagreement, as_of, features_hash, recorded_at)
```

Replay is a pure function: given the bars and the threshold config, recomputing
produces the same `features_hash` and the same `kind`. `UNIQUE(symbol, as_of,
features_hash)` makes a re-computation idempotent rather than a duplicate.

An acceptance test asserts replay equality over a recorded day of bars: same
config in, same classifications out, byte-identical (`ACCEPTANCE.md` §4.5).

---

## 8. Configuration

```toml
[regime]
enabled = true
classifier = "rule+model"        # "rule" | "rule+model"
confirm_bars = 3
exit_margin = 0.10
model_timeout_ms = 50
volatile_weight_factor = 0.5
quiet_weight_factor = 1.0
max_observation_age_secs = 120

[regime.thresholds]
# ... §3.2
```

`classifier = "rule"` is a supported production configuration, not a degraded
one. It is what the platform runs before any model exists, and it is what
`ACCEPTANCE.md` gates on, so that the substrate is proven before the optional
layer is added.

---

## 9. Failure modes

| Failure | Behaviour | Recovery |
| --- | --- | --- |
| Insufficient bars | `Unknown`, all gated off | Automatic as history fills |
| Bar feed stalls | `Unknown` after 2 × timeframe | Automatic when bars resume |
| Model plugin crashes | Rule-only, `source = Rule` | Supervisor restarts plugin (`PLUGIN_SPEC` §4) |
| Model times out | Rule-only for this bar | Automatic next bar |
| Model disagrees persistently | Rule wins, `disagreement` recorded | Operator review; evidence in `regime_observation` |
| Thresholds changed | New `policy_hash`; old rows not reinterpreted | Old observations stay valid under their own hash |
| Feature computation error | Observation rejected, previous regime retained | Logged with `request_id` |

"Previous regime retained" rather than "`Unknown`" for a transient computation
error is deliberate: a single bad bar should not stop a running strategy, and
the staleness guard already handles a feed that has genuinely stopped.

---

## 10. What this document does not specify

| Not specified | Why |
| --- | --- |
| The ML model's architecture or features | It is a plugin artifact, not an architecture decision |
| Threshold optimisation procedure | Rules are configured, not fitted on the evaluation set |
| Multi-timeframe regime fusion | V1 classifies per `(symbol, timeframe)`; fusion is a later feature with its own spec |
| Regime persistence beyond 90 days | Retention per `DATA_CONTRACTS.md` §9 |
| Automatic model promotion | Promotion is an operator action, same as shadow (`SHADOW_SPEC.md` §6) |
