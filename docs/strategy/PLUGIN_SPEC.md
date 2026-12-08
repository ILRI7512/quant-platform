# Strategy Plugins — Specification

- Status: **design only. No plugin loader, no supervisor, no SDK exists.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md)

This document **extends** [`../PLUGIN_SPEC.md`](../PLUGIN_SPEC.md); it does not
replace it. The platform-wide manifest, lifecycle state machine, isolation rules
and audit fields are defined there and are inherited here unchanged. What this
document adds is the part that is specific to `kind = "strategy"`: the parameter
contract, the signal submission contract, the SDK surface, and the extra
permissions a strategy must *not* be able to request.

---

## 1. Relationship to the platform plugin spec

| Concern | Defined in | Status here |
| --- | --- | --- |
| Manifest key set | `../PLUGIN_SPEC.md` §3 | Inherited verbatim |
| Lifecycle `VALIDATED → STARTING → READY → …` | `../PLUGIN_SPEC.md` §4 | Inherited verbatim |
| Process isolation, no cross-plugin imports | `../PLUGIN_SPEC.md` §5 | Inherited verbatim |
| Audit of every transition | `../PLUGIN_SPEC.md` §7 | Inherited, plus strategy fields (§7) |
| `QUANT_PLUGIN_ENDPOINT` allocation | `../PLUGIN_SPEC.md` §3 | Inherited |
| Protocol version range | `../PLUGIN_SPEC.md` §6 | Inherited |
| **Parameter schema** | **this document §3** | New |
| **`permissions` profile for strategies** | **this document §4** | New |
| **Signal submission & backpressure** | **this document §5** | New |
| **The SDK surface** | **this document §6** | New |

One rule is worth stating because it is easy to get wrong: **a strategy plugin
is a plugin first and a strategy second.** If the platform cannot start it, the
platform does not care that it contains alpha. A strategy that needs an
exemption from process isolation is a strategy that will not be loaded.

---

## 2. Package layout

```
my_strategy/
├── plugin.toml              # manifest — required, validated, no unknown keys
├── pyproject.toml           # package metadata + pinned SDK range
├── src/my_strategy/
│   ├── __init__.py          # exports the Strategy subclass
│   ├── strategy.py          # on_start / on_bar / on_regime / on_stop
│   └── params_schema.json   # JSON Schema for parameters (required)
├── tests/
│   ├── test_params.py       # schema accepts/rejects the right things
│   └── test_signals.py      # recorded bars → expected signals
└── README.md                # operator-facing: what it does, what it needs
```

`params_schema.json` is required for strategies and is an **extension** of the
platform manifest, referenced from `plugin.toml`:

```toml
[plugin]
id = "io.example.ema-cross"
kind = "strategy"

[plugin.strategy]
params_schema = "src/my_strategy/params_schema.json"
# Bars this strategy needs before it can produce its first valid signal.
warmup_bars = 200
# The instance refuses to start if it cannot get this.
required_history_days = 30
# Symbols it is allowed to be instantiated on. "*" is allowed only with
# a declared rationale in the README, because it hides venue assumptions.
symbols = ["EURUSD", "GBPUSD"]
# Regimes in which it is allowed to emit signals at all.
regimes = ["TRENDING", "RANGING"]
```

`[plugin.strategy]` is a new section. The rule "an unknown key is a load error"
(§3 of the platform spec) applies, so an old host refuses a strategy manifest it
does not understand rather than starting it partially configured. That is the
correct failure.

---

## 3. Parameter contract

| Rule | Detail |
| --- | --- |
| Declared, not inferred | Parameters are exactly the properties in `params_schema.json` |
| Typed | JSON Schema types; `number` is rejected in favour of `integer` or `string`-decimal for anything that sizes a position |
| Bounded | Every numeric parameter carries `minimum` and `maximum`; an unbounded parameter is a load error |
| Defaulted | Every parameter has a `default`, so an empty instance config is valid |
| No secrets | A parameter matching a credential-shaped name (`key`, `token`, `password`, `secret`, `account`) is rejected at load |
| Immutable per instance | Changing `params` means a new `strategy_instance` row, because `params_hash` is part of the uniqueness constraint |
| Hashed | `params_hash` = SHA-256 of the canonical JSON (sorted keys, no whitespace) |

A parameter schema that accepts anything is legal JSON and a load error, because
it means the strategy author has not thought about bounds. The loader enforces
this; the documentation alone would not.

### 3.1 Example

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "additionalProperties": false,
  "required": ["fast", "slow"],
  "properties": {
    "fast":   { "type": "integer", "minimum": 2,   "maximum": 200,  "default": 12 },
    "slow":   { "type": "integer", "minimum": 3,   "maximum": 400,  "default": 26 },
    "min_strength": { "type": "string", "pattern": "^0\\.[0-9]{1,4}$", "default": "0.2000" }
  }
}
```

`min_strength` is a string-decimal rather than a `number` because it participates
in a comparison that feeds composition, and every comparison in this subsystem
uses exact decimals.

---

## 4. Permission profile

The platform manifest has `permissions.network`, `permissions.filesystem`,
`permissions.place_orders` and `permissions.read_account`. A strategy gets a
narrower profile, and three of those four are fixed — not configurable:

| Permission | Strategy default | May be `true`? | Why |
| --- | --- | --- | --- |
| `place_orders` | `false` | **Never** | Architecture rule 2; the SDK exposes no order handle |
| `read_account` | `false` | **Never** | A strategy that reads equity sizes by it; sizing is the composer's |
| `network` | `false` | No (M2–M6) | A local-first platform; a strategy calling out is an unreviewed data path |
| `filesystem` | `[]` | Only `["read:./data"]` | Read-only, inside its own package |

`place_orders = true` in a strategy manifest is not a privilege escalation
attempt to be reviewed — it is a **load error**, and the loader reports it as
`PERMISSION_REFUSED_FOR_KIND` rather than `FORBIDDEN`, because the request is
malformed rather than denied.

Rationale: a permission that can be granted but is never granted is a documented
policy. A permission that cannot be granted at all is an enforced boundary. The
second is what the constraint requires.

### 4.1 What the process can still do

Isolation is process-level, not permission-level. A strategy plugin process
technically *can* open a socket; the platform cannot prevent it with a manifest
flag. What the platform guarantees is:

1. It never gives the plugin an MT5 endpoint, credential, or order path.
2. It never accepts an order-shaped message from a plugin — the plugin protocol
   has no such message.
3. It audits what the plugin sent, so an out-of-contract message is visible.

Claiming more than that would be a security theatre claim, and `../SECURITY.md`
§2 is explicit that the threat model is "a buggy plugin", not "a hostile one".

---

## 5. Signal submission contract

### 5.1 Flow

```
plugin process                        Rust core
     │                                    │
     │  on_bar(bar) → [Signal, Signal]    │
     │                                    │
     ├── IngestSignals(batch) ───────────▶│
     │   (RequestContext, signals[])      │  validate → compose → sink
     │                                    │
     │◀── IngestSignalsResponse ──────────┤
     │   accepted=2, rejected=[],         │
     │   intent=Some(..), verdict=Some(..)│
```

Unary, not streaming, because the plugin must know whether its signals were
accepted before it advances its own state. A strategy that emits and forgets
cannot distinguish "composed" from "dropped", and its internal state will drift
from the platform's.

### 5.2 Rules the plugin must follow

| # | Rule | Consequence of violation |
| --- | --- | --- |
| 1 | One `IngestSignals` per `on_bar`, awaited before returning | Out-of-order sequences are rejected |
| 2 | `sequence` strictly increasing per instance, starting at 1 | `INVALID_ARGUMENT`, batch rejected |
| 3 | At most `max_signals_per_bar` (default 8) | Batch rejected, not truncated |
| 4 | `strength` finite, in `[0,1]` | `INVALID_ARGUMENT`, batch rejected |
| 5 | `as_of` from the injected clock, not wall clock | Rejected when outside tolerance |
| 6 | Never retry a rejected *intent* | Duplicate `intent_id` returns the stored verdict |
| 7 | Never assume the intent was executed | Verdict `ACCEPTED` means "gateway took it", not "filled" |
| 8 | Batch is all-or-nothing on validation | A partially-valid batch is rejected whole |

Rule 8 is a choice: partial acceptance makes a strategy's own bookkeeping
ambiguous ("which of my three signals landed?"), and ambiguity in a strategy's
state is how strategies drift from reality.

### 5.3 Backpressure

A plugin that emits faster than the core composes will be told so, not queued
indefinitely:

| Signal | Plugin action |
| --- | --- |
| `IngestSignals` returns `UNAVAILABLE` | Back off `retry_after_ms`, then retry the *batch* |
| Three consecutive `UNAVAILABLE` | Plugin reports `DEGRADED` via health |
| Health `DOWN` for `startup_timeout_secs` | Supervisor restarts per `../PLUGIN_SPEC.md` §4 |

The core never buffers unboundedly for a plugin. `EventBus` already drops for
slow subscribers (`BUS_CAPACITY = 1024`, `BusError::Lagged`); the plugin path
mirrors that policy rather than inventing a different one.

### 5.4 Warmup

`warmup_bars` from the manifest is a hard gate. The instance is `WARMING` until
it has seen that many bars; during `WARMING` its signals are accepted but
**never composed** — they are recorded with `excluded = WarmupIncomplete`. This
makes "why did it not trade in the first hour" a query rather than a guess.

---

## 6. The SDK

A thin package, `quant-strategy-sdk` (Python), whose entire job is to remove
boilerplate without widening authority.

```python
# The whole public surface, in one screen.
__all__ = [
    "Strategy", "Signal", "Direction", "RegimeKind", "RegimeState",
    "Bar", "PositionView", "StrategyContext", "Clock", "Logger",
    "StrategyError", "ValidationError",
]
```

Twenty names. Anything not in this list is private; a strategy importing a
private module gets no compatibility promise and is flagged by the SDK surface
test.

### 6.1 `Bar`

```python
@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    open_time: int      # ns since epoch, UTC
    close_time: int
    timeframe: str      # e.g. "1-MINUTE-LAST-EXTERNAL"
    synthetic: bool     # from DATA_SCHEMA §3.4; strategies MUST NOT trade on it
```

`Decimal`, not `float`, matching `BACKTEST_DOMAIN_MODEL.md` §3.1. A strategy that
does `bar.close * 1.0` loses exactness and the platform cannot detect it — which
is why the type is decimal in the first place.

`synthetic` is on every bar because the platform rule is that simulated data must
be labelled. A strategy running on synthetic data is legal in a test, and the
flag is what makes the report say so.

### 6.2 What the SDK does not provide

| Absent | Because |
| --- | --- |
| `submit_order`, `cancel_order`, `modify_order` | Architecture rule 2 |
| `account`, `balance`, `equity`, `margin` handles | Sizing is the composer's |
| `position.set(...)` | `PositionView` is read-only |
| `subscribe(symbol)` | Data arrives via `on_bar`; subscription control is the platform's |
| `http`, `requests`, sockets | `permissions.network = false` |
| `open()`, `Path` | `permissions.filesystem` is read-only and scoped |
| `time.time()`, `datetime.now()` | Non-injected clocks break determinism (ADR-0012) |

The absence of the clock is not enforceable in Python, and this document says so
rather than pretending otherwise: a strategy *can* call `time.time()`. What the
platform does is reject a signal whose `as_of` deviates from the injected clock
(rule 5, §5.2), so the outcome is detectable even though the call is not
blockable.

### 6.3 Determinism requirements

| Requirement | Checked how |
| --- | --- |
| No RNG unless seeded from `params` | Shadow run with identical params must reproduce |
| No wall clock | `as_of` tolerance check |
| No iteration over unordered containers when order affects output | Same-bars reproduction test |
| No floating-point accumulation of money | Type is `Decimal`; a `float` cast is visible in review |

Reproducibility is the acceptance criterion, not a style preference: a shadow
run that cannot be reproduced cannot be promoted (§`SHADOW_SPEC.md`).

---

## 7. Audit fields

Every strategy plugin transition is recorded, extending the platform's table
(§7 of `../PLUGIN_SPEC.md`) with four strategy-specific fields:

| Field | Example | Why |
| --- | --- | --- |
| `instance_id` | `01JG…` | Which instance, when one plugin runs several |
| `params_hash` | `sha256:…` | Which configuration was live; the operator may have edited it since |
| `signals_total` | `12844` | Progress, and a sanity check after a restart |
| `intents_total` / `rejects_total` | `37` / `4` | Ratio is the health signal |

Actions added to the `audit_log.action` vocabulary:

| Action | When |
| --- | --- |
| `strategy.register` | A definition is added or updated |
| `strategy.enable` / `strategy.disable` | Operator toggles an instance |
| `strategy.suspend` | Automatic: instance faulted or regime gate closed it |
| `intent.emit` | An intent left the composer |
| `intent.reject` | The gateway refused it (with `verdict_code`) |
| `shadow.start` / `shadow.promote` | Adaptation lifecycle (operator only) |

`intent.emit` on every intent is deliberate volume: it is the record that
answers "was a decision made", and volume is bounded by signal rate, not by
market data rate.

---

## 8. Versioning

Three version axes, all inherited from the platform and one new:

| Thing | Versioned by | Breaking change |
| --- | --- | --- |
| Manifest schema | `plugin.manifest_version` | New number; old refused |
| Plugin protocol | `plugin.requires.protocol` | Range no longer intersects |
| Plugin binary | `plugin.version` | Operator-visible |
| **Parameter schema** | `[plugin.strategy].params_schema` + `params_hash` | **Changes `params_hash`, so a new instance is created rather than an old one silently re-parameterised** |

The fourth is the strategy-specific one and it matters: without it, editing a
parameter file behind the platform's back would silently change what a stored
intent meant. With it, the intent's `policy_hash` no longer matches and the
mismatch is detectable.

A strategy that requires `protocol = ">=2.0"` will not load on a `1.x` engine,
per the platform rule. The same applies to the SDK range: `pyproject.toml` pins
it, and a mismatch is a load error rather than a runtime `AttributeError`.

---

## 9. Example manifest, complete

```toml
[plugin]
id = "io.example.ema-cross"
kind = "strategy"
version = "0.3.1"
display_name = "EMA Cross (example)"
description = "Two-EMA crossover with a strength threshold. Reference implementation."
manifest_version = 1

[plugin.requires]
protocol = ">=1.0, <2.0"
platform = ">=0.1"
capabilities = ["market.bars.1m"]

[plugin.process]
command = ["python", "-m", "my_strategy"]
workdir = "."
env_allowlist = ["PYTHONUNBUFFERED"]
startup_timeout_secs = 30
shutdown_timeout_secs = 10
restart = "on-failure"
max_restarts = 3

[plugin.transport]
mode = "grpc"
bind = "127.0.0.1:0"

[plugin.permissions]
network = false
filesystem = []
place_orders = false      # must be false for kind=strategy
read_account = false      # must be false for kind=strategy

[plugin.limits]
max_memory_mb = 256
max_cpu_percent = 25
max_open_files = 64

[plugin.strategy]
params_schema = "src/my_strategy/params_schema.json"
warmup_bars = 200
required_history_days = 30
symbols = ["EURUSD", "GBPUSD"]
regimes = ["TRENDING", "RANGING"]
max_signals_per_bar = 4
```

This manifest validates against the platform spec plus §2–§4 above, and it is the
fixture that `ACCEPTANCE.md` §4.3 asserts the loader accepts.

---

## 10. What this document defers

| Deferred | To |
| --- | --- |
| The loader implementation | M5 (plugin supervisor) |
| The supervisor's restart semantics | M5, `../PLUGIN_SPEC.md` §4 |
| Signature/trust for third-party plugins | Not planned; local-only deployment |
| A model-plugin spec (`kind = "model"`) | Separate document; only the boundary is fixed here (`PredictionView`, §`REGIME_SPEC.md` §5) |
| Sandboxing beyond process isolation | Not planned; `../SECURITY.md` §2 threat model |
