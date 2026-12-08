# ADR-0012 — An injectable clock is the precondition for reproducibility

- Status: Proposed
- Date: 2026-12-08
- Milestone: M2 (blocks backtest phases 4+)

## Context

There is no time abstraction in the workspace. Seven production call sites read
the ambient clock directly:

| File:line | Read |
| --- | --- |
| `crates/engine-api/src/context.rs:136` | process uptime, via `OnceLock<Instant>` |
| `crates/engine-api/src/context.rs:148` | audit timestamp (`SystemTime`) |
| `crates/engine-api/src/usecases/mod.rs:106` | use-case latency measurement |
| `crates/engine-server/src/grpc/service.rs:452` | request timestamp |
| `crates/engine-server/src/ws/hub.rs:35` | epoch construction (`pid + nanos + seq`) |
| `crates/engine-server/src/ws/session.rs:136` | ping schedule |
| `crates/engine-server/src/ws/session.rs:137,145,166,170,251` | idle / last-seen tracking |

Test files under `crates/engine-server/tests/` also read `Instant::now()`, but
those are deadline helpers inside test bodies and are correctly excluded from the
trait requirement — a test waiting for a condition should use real time.

Note: an earlier audit listed this as six sites with `service.rs:54` and
`context.rs:148` as the `Instant` read. The table above is the verified list as of
this date; the difference does not change the decision.

For the shipped functionality this is fine — nothing needs to be replayable
today. It becomes a blocking problem the moment backtests exist, for three
distinct reasons:

1. **`RunSpec.config_hash` promises reproducibility.** `BACKTEST_DOMAIN_MODEL.md`
   §3.6 states that two runs with the same hash and the same data must produce
   byte-identical artefacts. Any artefact carrying a wall-clock timestamp makes
   that false.
2. **The validation gate's G0 determinism check** re-runs a 1% sample and compares
   bytes. Same problem, enforced at a gate.
3. **Epoch identity is derived from `nanos`.** `hub.rs:35` builds the epoch from
   `pid + nanos + seq`, so the epoch is not a function of anything declared — it
   cannot be predicted, recorded, or reproduced. `real_process.rs:672` asserts
   that a restart produces a *different* epoch, which is correct behaviour, but
   there is no way to produce a *specified* one for a replay.

## Decision

Introduce a `Clock` trait in `engine-api`, and thread it through every site that
currently reads the ambient clock. Two implementations ship:

- `SystemClock` — the current behaviour, used in production.
- `FixedClock` — returns a caller-supplied instant, used in tests and replays.

The trait is deliberately minimal:

```rust
pub trait Clock: Send + Sync + 'static {
    fn now(&self) -> SystemTime;
    fn now_instant(&self) -> Instant;
}
```

`Instant` is in the trait because the heartbeat and idle timers use monotonic
time, and a clock that only provides `SystemTime` would silently reintroduce the
ambient read for those two call sites.

Injected at composition time (`main.rs`, the single composition root), never
constructed inside a use case.

## Consequences

### Positive

- A backtest replay can be given a deterministic clock, so timestamps in artefacts
  are reproducible.
- Tests can assert time-dependent behaviour (deadline expiry, heartbeat) without
  sleeping.
- The determinism gate G0 becomes implementable rather than aspirational.

### Negative

- Every function that currently calls `SystemTime::now()` needs a new parameter.
  This is mechanical but touches signatures across four crates, and it is a
  breaking change to internal APIs.
- `FixedClock` invites misuse: a production path accidentally wired to a fixed
  clock would report a constant time, which is worse than a wrong one. Mitigated
  by constructing the clock only in `main.rs` and by an integration test asserting
  that `/health` timestamps advance across two calls.
- The epoch derivation changes. `hub.rs:35` must take its `nanos` from the clock,
  which means an epoch is only as unique as the clock — a `FixedClock` used twice
  at the same instant would collide. Mitigated by keeping `pid` and `seq` in the
  derivation, so collisions require identical pid *and* seq *and* clock, which
  cannot happen within one process.

## Alternatives considered

**A thread-local or global clock override.** Rejected: it makes the dependency
invisible at the call site, and a test that forgets to reset it corrupts every
subsequent test in the same thread. Explicit injection is more verbose and
honest.

**A `tracing`-style contextual clock.** Rejected as over-engineering for six call
sites; if the count grows past roughly twenty, reconsider.

**Defer until the backtest phases need it.** Rejected: every artefact format,
every gate, and every schema written before the clock lands would carry a wall
timestamp that has to be migrated later. The cost of doing it after phase 4 is
much higher than the cost of doing it now.

## Enforced by

- An integration test asserting `/health` timestamps advance between two calls
  under the system clock.
- A determinism test asserting that two runs under `FixedClock` produce identical
  artefact hashes.
- A grep-level CI assertion that `SystemTime::now()` and `Instant::now()` appear
  only inside the clock implementations.

The third is the one that keeps the decision true over time: without it, the 7th
call site will read the ambient clock and nobody will notice until a replay
disagrees with itself.
