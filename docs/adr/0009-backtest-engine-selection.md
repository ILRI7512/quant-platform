# ADR-0009 — NautilusTrader v2 is the event-driven engine, vectorbt is the research engine

- Status: Accepted (pending the v2 GA gate, see Consequences)
- Date: 2026-12-08
- Milestone: M3 planning (backtest subsystem)

## Context

The backtest subsystem needs two engines, not one, because the two jobs
disagree about what "correct" means:

- **Research** wants breadth. Thousands of parameter combinations over years
  of bars, where the answer is a ranking, not a fill price.
- **Admission** wants fidelity. One strategy, one run, where the answer must
  survive a pessimistic model of how an order actually fills.

Running research on the fidelity engine is too slow; running admission on the
breadth engine is dishonest. The project therefore commits to a hybrid design
and must name one engine per role.

Evaluated candidates, measured against the repository on 2026-12-08:

| Candidate | Version | Language | License | Fit |
| --- | --- | --- | --- | --- |
| NautilusTrader | `1.231.0`, `2.0.0rc2` | Rust + PyO3, Python API | LGPL-3.0 | event-driven |
| QuantConnect LEAN | active | C# / .NET | Apache-2.0 | event-driven |
| vectorbt | `1.2.2` | Python (numba) | Apache-2.0 + Commons Clause | vectorised |

The platform is Rust + Python + protobuf with a hard rule that `crates/engine`
carries no third-party quant types. That rule is what decides the outcome.

## Decision

**Event-driven engine: NautilusTrader v2**, integrated as an isolated Python
worker process.

**Research engine: vectorbt**, integrated as a separate isolated worker
process.

**LEAN is retained as a reference only.** It is not deployed, not maintained
alongside, and not a fallback. Its value is that its `FillModel` / `FeeModel` /
`BuyingPowerModel` decomposition is the best available description of the
problem, and the first version of `EXECUTION_MODEL_SPEC.md` borrows that
decomposition directly. That is a document-level debt, not a runtime one.

### Why NautilusTrader over LEAN

1. **Same language family.** v2 is Rust + PyO3. LEAN is C#/.NET and would drag
   a .NET runtime plus `pythonnet` into the platform for one subsystem.
2. **Windows delivery is verified.** `v1.231.0` ships
   `nautilus_trader-1.231.0-cp313-cp313-win_amd64.whl`. LEAN needs a .NET SDK
   and a separate data download pipeline.
3. **Parquet-native catalogue.** v2 reads Parquet through Arrow, which is the
   storage format `docs/DATA_SCHEMA.md` already specifies. LEAN uses its own
   zipped CSV layout and would need a conversion layer.
4. **Determinism is a stated fix.** The `1.231.0` notes list
   "Fixed nondeterministic event ordering in backtests (#4480)". Reproducibility
   is a hard requirement here, so a project that treats ordering bugs as
   release-blocking is the right base.
5. **LGPL does not propagate across a process boundary.** See ADR-0010. The
   constraint this creates is enforceable by a CI check rather than by
   discipline.

### Why vectorbt for research

It is the only candidate that does parameter sweeps at this scale with a
maintained release (`1.2.2`, 2026-11-28). The cost is the Commons Clause, which
is acceptable because the current use is personal research and because the
replaceability requirement below keeps an exit.

### Why not both event engines

Maintaining two event-driven integrations doubles every execution-model fix, and
the two would drift until the "consistency check" between them became the thing
being debugged. One event engine, one research engine, one reference
implementation.

## Consequences

### Positive

- The worker boundary means neither engine can leak types into `crates/engine`.
  A CI check asserts no `nautilus*` or `vectorbt` dependency appears in any
  `Cargo.toml`.
- Separate virtual environments per engine are legitimate, which resolves the
  known conflict between vectorbt's `numpy>=2.4.6` / `pandas>=3.0.3` floor and
  whatever NautilusTrader pins.
- Replacing either engine touches one adapter file, not the platform.

### Negative and accepted risks

- **NautilusTrader v2 is a release candidate, not GA.** Upstream states that
  `develop` moves to v2-only and `develop_v1` receives only security backports
  for roughly three months. The adapter therefore ships with a v1.231.0
  fallback path selected by configuration, and the **v2 GA gate** below is a
  phase exit condition, not an aspiration.
- **LGPL-3.0 requires ongoing discipline.** Loading the package in a separate
  process is fine, but adding `nautilus_core` to a `Cargo.toml` is not. The CI
  check exists because intent does not survive a year of commits.
- **vectorbt's Commons Clause forbids "Sell the Software"**, including hosted or
  consulting arrangements whose value derives from it. Recorded as a
  commercialisation re-audit item; the replaceability test below is the
  mitigation, not a workaround.
- **NautilusTrader's catalogue schema is not our source of truth.** The v1→v2
  migration already breaks order-event data written before `activation_price`
  and `OrderFilled.info` existed. The subsystem therefore writes its own
  canonical Parquet artefacts and treats the engine catalogue as an input
  format only.

### The v2 GA gate

Phase 5 may not exit until all of the following hold:

1. A `2.0.0` (non-`rc`) wheel installs on the pinned Python and runs the
   reference backtest.
2. That run matches the v1.231.0 run within the tolerance in
   `VALIDATION_GATE_SPEC.md`.
3. The fallback path is deleted in the same commit that flips the default, so
   there is no long-lived dual-version state.

### The vectorbt replaceability gate

Phase 4 may not exit until a pure `polars` + `numpy` reference implementation
reproduces the vectorbt result for the reference strategy within `1e-9`
absolute difference. If it cannot, the business logic has been bound to
vectorbt's object model and the binding must be removed before proceeding.

## Alternatives considered

- **LEAN as the event engine.** Rejected on runtime and data-format grounds, not
  on capability. It remains the reference for model decomposition.
- **Both event engines, selected per run.** Rejected: doubles maintenance and
  makes the cross-engine consistency check unfalsifiable.
- **vectorbt for both roles.** Rejected: it cannot model order lifecycle,
  partial fills, rejects or margin at the fidelity admission requires. Using it
  for admission would mean admitting strategies against a model that cannot
  represent the failures that matter.
- **Write our own event engine in Rust.** Rejected for this milestone: it
  duplicates a mature implementation and the platform's stated goal is to
  integrate engines, not to become one. Revisit only if the worker boundary
  proves insufficient.
