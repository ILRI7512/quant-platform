# Strategy Engine — API Specification

- Status: **design only, nothing implemented.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md)

Every signature below is normative. Rust types are given in the style of
`crates/engine` (plain structs, no transport types); the wire form is
`DATA_CONTRACTS.md`; the Python SDK surface is §5.

---

## 1. Design rules that shaped these signatures

| Rule | Consequence in the API |
| --- | --- |
| A signal carries no size | `StrategySignal` has `direction` + `strength`, no `quantity` |
| An intent carries a target | `TradeIntent.target_quantity`, not `delta_quantity` |
| Money is exact | `rust_decimal::Decimal` in domain, canonical `TEXT` on the wire |
| Time is injected | Every `now` comes from `Clock`; no `SystemTime::now()` in this subsystem |
| Fail closed | `Composer::compose` returns `Err(ComposeError::NoSink)` rather than a default intent |
| No transport types in `engine` | No `tonic`, no `prost`, no `serde` derives on domain types |
| Deterministic composition | Same inputs + same `policy_hash` → byte-identical intent |
| Everything versioned | `schema_version` on every persisted type |

---

## 2. Domain types (`quant-engine`)

### 2.1 `StrategySignal`

```rust
/// What a single strategy instance believes, with no sizing decision.
pub struct StrategySignal {
    /// Stable id of the strategy that produced it.
    pub strategy_id: StrategyId,
    /// Instance that produced it (a strategy may run several, e.g. per symbol).
    pub instance_id: InstanceId,
    /// Instrument this opinion is about.
    pub symbol: Symbol,
    /// Direction of the opinion. `FLAT` is an opinion, not an absence.
    pub direction: Direction,
    /// Conviction in [0, 1]. Unitless; comparability is the composer's problem.
    pub strength: f64,
    /// Bar or tick time that triggered it, from the injected clock.
    pub as_of: Timestamp,
    /// Monotonic per instance; detects reordering and duplicates.
    pub sequence: u64,
    /// Optional regime the strategy believed it was operating in.
    pub regime: Option<RegimeKind>,
    /// Free-form, bounded, non-authoritative annotation.
    pub rationale: Option<String>,
}
```

`Direction` is `LONG | SHORT | FLAT`. `FLAT` is explicit and meaningful: it is
how a strategy says "I want no position", which the composer must be able to
distinguish from "I have no opinion" (the latter is the absence of a signal).

Validation on construction:

* `strength` finite and within `[0.0, 1.0]`; NaN and ±∞ rejected.
* `symbol` matches the configured universe.
* `sequence` strictly greater than the instance's previous sequence.
* `as_of` not more than `max_signal_age` behind the clock (default 5s).

### 2.2 `RegimeState`

```rust
pub struct RegimeState {
    pub symbol: Symbol,
    /// The classified state.
    pub kind: RegimeKind,
    /// How the classification was reached.
    pub source: RegimeSource,
    /// Confidence in [0, 1]; 1.0 for a pure rule with no ambiguity.
    pub confidence: f64,
    /// Time the observation applies to.
    pub as_of: Timestamp,
    /// True when rule and model disagreed and the rule won.
    pub disagreement: bool,
}

pub enum RegimeKind { Trending, Ranging, Volatile, Quiet, Unknown }
pub enum RegimeSource { Rule, Model, RuleOverModel }
```

`Unknown` is not a fallback for "not computed yet" — it is a first-class
classification meaning "the features do not support any of the four". A
strategy may refuse to trade under `Unknown`, and the default configuration does.

### 2.3 `TradeIntent`

```rust
pub struct TradeIntent {
    /// Idempotency key. Deterministic from (instance, symbol, sequence, policy_hash).
    pub intent_id: IntentId,
    pub symbol: Symbol,
    /// Absolute target, signed. `0` means flat.
    pub target_quantity: Decimal,
    /// What the composer believes the position is right now.
    pub observed_quantity: Decimal,
    /// `target - observed`, precomputed for the consumer's convenience.
    pub delta_quantity: Decimal,
    /// Order type the engine recommends; the gateway may override.
    pub recommended_order_type: OrderTypeHint,
    /// Price guard for limit/stop hints. `None` for market.
    pub limit_price: Option<Decimal>,
    pub stop_price: Option<Decimal>,
    /// Why this intent exists, for the audit trail.
    pub composition: CompositionTrace,
    /// Aggregate conviction, in [0, 1].
    pub confidence: f64,
    /// Intents older than this are not executable.
    pub expires_at: Timestamp,
    pub created_at: Timestamp,
    /// Hash of the policy that produced it. Reproducibility anchor.
    pub policy_hash: String,
    pub schema_version: u32,
}

pub struct CompositionTrace {
    /// Strategy id → contribution to the net direction, signed.
    pub contributions: Vec<(StrategyId, f64)>,
    /// Weights actually applied, after gating.
    pub applied_weights: Vec<(StrategyId, f64)>,
    /// Regime in force when composed.
    pub regime: Option<RegimeKind>,
    /// Which composition mode won.
    pub mode: CompositionMode,
}

pub enum CompositionMode { Independent, Weighted, Conditional }
pub enum OrderTypeHint { Market, Limit, Stop, StopLimit }
```

Two invariants hold by construction and are asserted in tests:

* `delta_quantity == target_quantity - observed_quantity` (exact decimal maths).
* `intent_id` is a pure function of its inputs — two identical compositions
  yield the same id, so a duplicate is detectable without a database lookup.

### 2.4 `PositionTarget` and `PositionView`

```rust
/// What the engine wants. Not what is true.
pub struct PositionTarget {
    pub symbol: Symbol,
    pub quantity: Decimal,
    pub reason: TargetReason,
    pub updated_at: Timestamp,
}

/// What is true, projected read-only from Execution Engine.
pub struct PositionView {
    pub symbol: Symbol,
    pub quantity: Decimal,
    /// Venue-reported, may lag. Never written by this subsystem.
    pub as_of: Timestamp,
    /// True when the projection is older than `stale_after`.
    pub stale: bool,
}
```

`PositionView` is `read_only` in the strongest sense available: it is produced by
a trait the strategy side does not implement.

### 2.5 Errors

```rust
pub enum ComposeError {
    /// No sink configured. The engine refuses to emit.
    NoSink,
    /// All inputs conflicted and the conflict policy resolved to "do nothing".
    Conflicting { detail: String },
    /// The regime gate excluded every active strategy.
    RegimeExcluded { regime: RegimeKind },
    /// An input failed validation (NaN strength, stale signal, …).
    InvalidInput { field: &'static str, detail: String },
    /// Arithmetic would exceed configured precision.
    Precision { detail: String },
}

pub enum PositionError {
    /// The projection is too old to act on.
    StaleView { age_ms: u64 },
    /// Target and view disagree by more than the configured tolerance.
    Drift { tolerance: Decimal, actual: Decimal },
    /// An in-flight order makes the delta unknowable.
    InFlight { intent_id: IntentId },
}
```

Each maps to an existing gRPC code (`DATA_CONTRACTS.md` §5). No new error code
is introduced; `RISK_REJECTED = 6` already exists for the gateway's verdicts.

---

## 3. Service contracts (`quant-engine-api`)

### 3.1 `StrategyUseCases`

The single entry point adapters call. It owns no transport types.

```rust
pub struct StrategyUseCases {
    registry: Arc<StrategyRegistry>,
    regime: Arc<RegimeService>,
    composer: Arc<ComposerService>,
    positions: Arc<PositionManager>,
    sink: Option<Arc<dyn TradeIntentSink>>,
    clock: Arc<dyn Clock>,
    bus: EventBus,
}

impl StrategyUseCases {
    /// Registers a strategy definition. Idempotent on (id, version).
    pub async fn register(&self, ctx: &RequestContext, spec: StrategySpec)
        -> Result<Registration, StrategyError>;

    /// Enables/disables an instance. Disabling is safe at any time.
    pub async fn set_enabled(&self, ctx: &RequestContext, id: &InstanceId, on: bool)
        -> Result<InstanceState, StrategyError>;

    /// Accepts a batch of signals and runs one composition cycle.
    pub async fn ingest(&self, ctx: &RequestContext, signals: Vec<StrategySignal>)
        -> Result<Option<TradeIntent>, StrategyError>;

    /// Current regime for a symbol, computing it if the cache is cold.
    pub async fn regime(&self, ctx: &RequestContext, symbol: &Symbol)
        -> Result<RegimeState, StrategyError>;

    /// Snapshot of every instance the registry knows.
    pub async fn list(&self, ctx: &RequestContext) -> Vec<InstanceStatus>;

    /// Target vs actual for one symbol.
    pub async fn position(&self, ctx: &RequestContext, symbol: &Symbol)
        -> Result<PositionReport, StrategyError>;
}
```

`ingest` returning `Option<TradeIntent>` rather than `TradeIntent` is deliberate:
"nothing to do" is the normal case, not an error. A cycle that produces no
intent because all strategies were flat is a success.

### 3.2 `TradeIntentSink` — the risk boundary

```rust
/// The only way an intent leaves the strategy engine.
///
/// Implemented by the Risk Gateway. The strategy engine never sees the
/// gateway's internals, limits, or account state — only this verdict.
#[async_trait]
pub trait TradeIntentSink: Send + Sync {
    async fn submit(&self, ctx: &RequestContext, intent: TradeIntent)
        -> Result<IntentVerdict, SinkError>;
}

pub enum IntentVerdict {
    Accepted { order_id: String },
    Rejected { code: ErrorCode, reason: String },
    /// The gateway is not ready; the intent must not be retried blindly.
    Deferred { retry_after_ms: u64 },
}

pub enum SinkError {
    Unavailable(String),
    Timeout,
    Protocol(String),
}
```

Three properties are required of any implementation and are asserted by the
contract test suite (`ACCEPTANCE.md` §4.4):

1. `submit` is **idempotent** on `intent_id`: a repeat returns the original
   verdict, it does not place a second order.
2. `Rejected` never carries a code outside the existing taxonomy.
3. `Deferred` is not a retry instruction for the strategy engine — it means
   "the gateway is busy". The engine logs it and moves on.

The strategy engine holds `Option<Arc<dyn TradeIntentSink>>`. When it is
`None`, `ingest` returns `Err(ComposeError::NoSink)` and no intent is produced.
This is the fail-closed rule from ADR-0015 expressed in the type system: there is
no code path where an intent is built with no sink to hand it to.

### 3.3 `StrategyRegistry`

```rust
pub trait StrategyRegistry: Send + Sync {
    fn add(&self, spec: StrategySpec) -> Result<(), RegistryError>;
    fn remove(&self, id: &StrategyId) -> Result<(), RegistryError>;
    fn get(&self, id: &StrategyId) -> Option<Arc<StrategySpec>>;
    fn instances(&self) -> Vec<InstanceStatus>;
    /// Enabled strategies that pass the current regime gate.
    fn active_for(&self, symbol: &Symbol, regime: Option<RegimeKind>) -> Vec<ActiveStrategy>;
}
```

The registry is in-memory and rebuilt from SQLite at startup. It holds
*definitions and parameters*, not strategy logic — the logic is in a plugin
process, reachable only over the plugin protocol.

### 3.4 `RegimeService`

```rust
impl RegimeService {
    /// Rule-based classification from features only. Pure.
    pub fn classify_rule(&self, features: &MarketFeatures) -> RegimeState;

    /// Combines the rule result with an optional model output.
    /// The rule wins on disagreement; the fact of disagreement is recorded.
    pub fn combine(&self, rule: RegimeState, model: Option<ModelRegime>)
        -> RegimeState;

    /// Cached accessor with TTL. Cache is keyed by (symbol, bar_spec).
    pub async fn current(&self, symbol: &Symbol) -> Result<RegimeState, RegimeError>;
}
```

`classify_rule` is a pure function over `MarketFeatures` so it can be tested
against recorded data with no runtime. `combine` implements the given top-level
decision (Hybrid, rule + ML) without letting the model override the rule.

### 3.5 `ComposerService`

```rust
impl ComposerService {
    /// The whole composition cycle. Pure; no I/O.
    pub fn compose(
        &self,
        inputs: &[StrategySignal],
        regime: Option<&RegimeState>,
        positions: &[PositionView],
        policy: &CompositionPolicy,
        now: Timestamp,
    ) -> Result<CompositionOutcome, ComposeError>;
}

pub struct CompositionOutcome {
    pub intents: Vec<TradeIntent>,
    /// Strategies that were gated out, and why.
    pub excluded: Vec<(StrategyId, ExclusionReason)>,
    pub mode: CompositionMode,
}
```

Multiple intents can come out of one cycle — one per symbol. The composer never
merges across symbols, because a merged cross-symbol intent has no meaning at
the venue.

### 3.6 `ShadowService`

```rust
impl ShadowService {
    /// Starts a shadow comparison run. Baseline is untouched by construction:
    /// the service has no write handle to it.
    pub async fn start(&self, ctx: &RequestContext, req: ShadowRequest)
        -> Result<ShadowRunId, ShadowError>;

    /// Compares a finished shadow run against its declared baseline.
    pub async fn evaluate(&self, ctx: &RequestContext, id: &ShadowRunId)
        -> Result<ShadowVerdict, ShadowError>;

    /// Operator action. Never automatic.
    pub async fn promote(&self, ctx: &RequestContext, id: &ShadowRunId,
                         approval: PromotionApproval)
        -> Result<(), ShadowError>;
}
```

`promote` takes an explicit `PromotionApproval` (operator id, timestamp,
reason). There is no default and no `unwrap_or(true)`.

### 3.7 `Clock`

Already decided by ADR-0012. This subsystem consumes it:

```rust
pub trait Clock: Send + Sync {
    fn now(&self) -> Timestamp;
}
```

Every `as_of`, `created_at`, `expires_at` and `updated_at` in this document comes
from this trait. A test clock makes composition deterministic.

---

## 4. The eleven planning interfaces

These are given signatures so they stop being names. **The strategy engine
implements none of them.** Owners are the backtest worker (Python) and the risk
layer. The strategy engine *calls* them, via the backtest worker, only when
running a shadow evaluation.

| Interface | Signature (Python, worker side) | Owner | Strategy engine's use |
| --- | --- | --- | --- |
| `IBacktestEngine` | `run(spec: RunSpec) -> RunResult` | Python worker | Shadow runs |
| `IExecutionModel` | `execute(intent: OrderIntent, book: BookState, cfg: ExecutionConfig) -> ExecutionDecision` | worker | Shadow only |
| `IFillModel` | `fill(decision: ExecutionDecision, bar: Bar, cfg: ExecutionConfig) -> FillReport \| None` | worker | Shadow only |
| `ISlippageModel` | `slip(side, qty, ref_price, cfg) -> Decimal` | worker | Shadow only |
| `ISpreadModel` | `spread(symbol, bar, cfg) -> Decimal` | worker | Shadow only |
| `IFeeModel` | `commission(fill_report, cfg) -> Decimal` | worker | Shadow only |
| `ILatencyModel` | `delay(side, qty, cfg) -> Duration` | worker | Shadow only |
| `IMarginModel` | `required(position, price, cfg) -> Decimal` | worker | Shadow only |
| `IStressScenario` | `apply(bars, scenario: StressSpec) -> Bars` | worker | Shadow only |
| `ITailRiskModel` | `tail(bars, confidence: f64) -> TailRiskReport` | worker | Shadow only |
| `IRiskAnalyzer` | `analyze(trades: Sequence[Trade], cfg) -> RiskReport` | `engine-api` (read-only) | Post-hoc reporting |

The last row is deliberately a different owner. Risk *analytics* over finished
trades is not pre-trade gating; conflating them is conflict C-10.

For each of these, `docs/backtest/` already contains the behaviour, the
parameters and the acceptance tests. This design adds no behaviour — it adds a
name and an owner, so a caller can depend on it.

---

## 5. Python SDK surface (`quant_strategy`)

The SDK is what a plugin author sees. Its surface is deliberately narrow: it
exposes the ability to *read* and *signal*, and nothing else.

```python
from quant_strategy import Strategy, Signal, Direction, Bar, RegimeKind

class MyStrategy(Strategy):
    """One instance per (symbol, params)."""

    #: Called once at READY. Must not block > warmup_timeout.
    def on_start(self, ctx: StrategyContext) -> None: ...

    #: Called on each closed bar. Return 0..n signals.
    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]: ...

    #: Optional. Called when regime changes for this symbol.
    def on_regime(self, regime: RegimeState, ctx: StrategyContext) -> None: ...

    #: Called before shutdown. Flush here.
    def on_stop(self) -> None: ...
```

`StrategyContext` exposes exactly:

| Member | Type | Notes |
| --- | --- | --- |
| `symbol` | `str` | This instance's instrument |
| `params` | `Mapping[str, Any]` | Validated against the manifest schema |
| `regime` | `RegimeState \| None` | Latest known |
| `position` | `PositionView \| None` | Read-only, may be stale |
| `logger` | `Logger` | Level-filtered, redacting |
| `clock` | `Clock` | Injected; no `time.time()` in strategy code |

`StrategyContext` exposes **no** account handle, **no** order handle, **no**
broker handle, **no** MT5 handle, and **no** file I/O. The absence is the
security boundary; it is asserted by an SDK surface test that enumerates the
public attributes of `StrategyContext` and fails on any addition that is not in
the table above.

### 5.1 `Signal` construction

```python
sig = Signal(
    direction=Direction.LONG,   # required
    strength=0.65,              # required, 0..1, validated
    rationale="ema cross",      # optional, bounded to 256 chars
)
```

There is no `quantity` parameter. This is not an oversight and there is no
`kwargs` escape hatch: the dataclass is `slots=True, frozen=True` with exactly
three fields. A strategy that wants to control size has misunderstood its role,
and the API tells it so by not offering the field.

---

## 6. Wire contract sketch (`quant.v1.strategy`)

Full message definitions are in `DATA_CONTRACTS.md` §3. The service shape:

```protobuf
service StrategyService {
  rpc Register(RegisterRequest) returns (RegisterResponse);
  rpc SetEnabled(SetEnabledRequest) returns (SetEnabledResponse);
  rpc ListStrategies(ListStrategiesRequest) returns (ListStrategiesResponse);
  rpc GetRegime(GetRegimeRequest) returns (GetRegimeResponse);
  rpc GetPosition(GetPositionRequest) returns (GetPositionResponse);
  rpc IngestSignals(IngestSignalsRequest) returns (IngestSignalsResponse);
  rpc StreamStrategyEvents(StreamStrategyEventsRequest)
      returns (stream StrategyEvent);
}
```

`IngestSignals` is unary, not streaming, because a plugin submitting signals is
request/response: it wants to know whether they were accepted. Push *to* the UI
is `StreamStrategyEvents`, and the same events also reach the WebSocket
`Channel::STRATEGY` — two consumers, one bus, no duplicate definitions
(ADR-0003).

---

## 7. What this API deliberately omits

| Omitted | Because |
| --- | --- |
| `place_order`, `cancel_order` | Not this subsystem's authority (architecture rule 2) |
| `get_account_balance` | A strategy that can read equity will size by it; sizing is the composer's |
| `subscribe_market_data` | Data arrives via `on_bar`; a strategy that can subscribe can starve others |
| Strategy-to-strategy calls | `PLUGIN_SPEC.md` §5 forbids plugin cross-imports |
| Auto-promotion of shadow strategies | ADR-0015 / `SHADOW_SPEC.md` §6 |
| A model-training API | Out of scope; the engine consumes models |
| Async signal submission with no ack | Every signal gets a verdict or a rejection |
