# Technology Selection

- Status: **planning draft, verified against upstream as of 2026-12-08**
- Date: 2026-12-08
- Decision records: ADR-0009, ADR-0010

Every version, licence and constraint below was read from the upstream repository
or package metadata on the date above, not recalled. Where a claim could not be
verified it is marked **U-n** and listed in §8.

---

## 1. Selections

| Role | Choice | Version verified | Licence |
| --- | --- | --- | --- |
| Event-driven backtest | NautilusTrader | `1.231.0` (2026-08-02), `2.0.0rc2` | LGPL-3.0 |
| Vectorised research | vectorbt | `1.2.2` (2026-11-28) | Apache-2.0 **+ Commons Clause** |
| Data frame | Polars | `2.2.0` (2026-11-24) | MIT |
| Columnar store (M4+) | Parquet via `pyarrow` | — | Apache-2.0 |
| Analytics DB (M4+) | DuckDB | `2.0.1` (2026-11-20) | MIT |
| Statistics | SciPy / statsmodels / arch | — | BSD-3 |
| Hyperparameter search | Optuna | `5.1.0` (2026-11-16) | MIT |
| Plotting | Plotly | `6.x` | MIT |
| Regime detection | statsmodels (primary), hmmlearn (optional) | — | BSD-3 / BSD-3 |

**Deliberately excluded:** MLflow (needs a standalone server and a database; too
heavy for the first version of experiment tracking — Parquet plus file naming is
sufficient), TA-Lib (C library requiring a prebuilt wheel; availability on Windows
for Python 3.13 is **U-3** and unverified).

---

## 2. NautilusTrader — the decisive constraints

Read from `MIGRATION_V2.md` in the upstream repository. These are not preferences;
they shape the design.

| Constraint | Consequence for us |
| --- | --- |
| v1 and v2 **cannot coexist** in one virtualenv | pin one; the worker venv is disposable, so a v2 cutover is a venv rebuild |
| v2 package lives in `python/`, import name stays `nautilus_trader` | import paths in our worker code do not change |
| `BacktestNode` cannot register custom portfolio statistics before a run | if we need custom statistics, use `BacktestEngine` directly |
| `BacktestNode` catalog config does **not** support v1 data-client factories, download engines, custom data or DataFrame input | our own Parquet is the source of truth; NT's catalog is an input format only |
| requires `Builder::new_multi_thread().enable_all()`; current-thread runtime is refused | our Rust core must not hand it a current-thread runtime (it does not — the worker is a separate process) |
| v1 → v2 broke the order-event schema (`activation_price`, `OrderFilled.info`) | pre-v2 catalogs are unreadable; regenerate |
| `OrderStatus.VOIDED` added in v2 | our `OrderState` enum needs a mapping entry |
| capnp `BarSpec.step` widened UInt32 → UInt64 | long-history bar specs survive |

The `BacktestNode` limitations are why ADR-0009 chose **`BacktestEngine` as the
primary entry point** rather than the higher-level node. The node is more
convenient and exactly as capable as it is convenient — which is not enough.

### 2.1 Release-branch risk

Upstream states that `develop` is migrating to v2-only and that `v1` moves to
`develop_v1`, receiving **security fixes only for roughly three months** from
2026-08. That window closes around **2026-11**, i.e. already or almost closed at
the time of writing.

This does not force an immediate v2 adoption — `1.231.0` is a released, pinned,
working version — but it means **v1 is a dead end for fixes.** The mitigation is
the v2 GA gate in ADR-0009 rather than an early migration: migrate when `2.0.0`
GA ships and passes the three gate conditions, not before.

### 2.2 Windows wheel

`nautilus_trader-1.231.0-cp313-cp313-win_amd64.whl` exists in the release
assets, matching the local toolchain (Python 3.13.5). This was the single largest
unknown in the selection and it resolved favourably.

---

## 3. vectorbt — licence and scope

### 3.1 The licence, read carefully

`LICENSE.md` is **Apache-2.0 with the Commons Clause**. The operative sentence:

> the grant of rights under the License will not include … the right to **Sell**
> the Software

and "Sell" is defined to include providing services whose value derives
substantially from the Software, including hosted/managed/consulting arrangements.

| Use | Permitted |
| --- | --- |
| Personal / internal research | yes |
| Modified internal fork | yes |
| Selling a product whose value derives from vectorbt | **no** |
| Hosted or managed service built on it | **no** |
| Consulting/support around it | **no** |

The project is personal-use today, so it is usable. **This is recorded as a
commercialisation blocker, not a footnote** — see §7 and the tracking item.

### 3.2 Scope constraint

vectorbt is a **research instrument**, never an admission authority. Its
vectorised fills cannot express partial fills, queue position, intrabar ordering
or margin calls, which are precisely the mechanisms `EXECUTION_MODEL_SPEC.md`
exists to model. A vectorbt result is a hypothesis; the event engine is the test.

This is enforced structurally: `RunResult.admitted` is only ever set by the
NautilusTrader path, and the vectorbt path physically cannot produce it.

### 3.3 Dependency constraints

`pyproject.toml` declares `requires-python = ">=3.11,<3.15"` and
`numpy>=2.4.6`, `pandas>=3.0.3,<4.0`, `numba>=0.66`, `plotly>=4.12.0`,
`scikit-learn`. Local Python is 3.13.5, inside the range.

Known conflict: NautilusTrader and vectorbt both pin numpy/pandas, at different
levels. Satisfying both in one environment is not guaranteed. Hence §4.

---

## 4. Environment strategy

Four virtualenvs, because the dependency sets genuinely conflict:

| venv | Contents | Used by |
| --- | --- | --- |
| `runtime` | grpc, protobuf, quant_runtime | Python runtime (M2) |
| `nautilus` | nautilus_trader | event-engine worker |
| `vectorbt` | vectorbt, numba | research worker |
| `research` | polars, scipy, statsmodels, arch, optuna, plotly | analytics, tail risk |

**The core `quant_runtime` package must import cleanly in all four.** That is the
constraint that keeps the domain model free of heavy dependencies: if
`BACKTEST_DOMAIN_MODEL.md`'s types needed numpy, they could not be shared.

Cost: four environments to build and keep in sync. Accepted, because a single
environment that satisfies all four would pin every library to the intersection
of its constraints, which for numpy and pandas is close to nothing.

---

## 5. Polars over pandas

For new code. Rationale is not performance in the abstract:

| Property | Why it matters here |
| --- | --- |
| Strict typing, no silent upcast | a price column becoming `object` is a class of bug pandas permits |
| Lazy evaluation with explicit collect | the look-ahead risk is visible in the query plan |
| Native Parquet with predicate pushdown | bar loading reads only the needed range |
| No index semantics | the implicit pandas index is the source of most time-series off-by-one errors |

pandas remains, because vectorbt requires it. The boundary is: pandas for
vectorbt, polars for our code, conversion at the edge.

---

## 6. Version pinning

```
nautilus_trader==1.231.0     # pinned until v2 GA gate passes
vectorbt==1.2.2
polars==2.2.0
duckdb==2.0.1
optuna==5.1.0
```

Pinned exactly, not with `~=` or `>=`. A backtest result is only meaningful
relative to the engine that produced it, and a minor-version bump in a matching
engine can change fills. The pin is part of the reproducibility contract, recorded
in every run's metadata.

---

## 7. Risks

| # | Risk | Impact | Mitigation |
| --- | --- | --- | --- |
| R-1 | v1 support window closes (~2026-11) | no security fixes on the pinned version | v2 GA gate (ADR-0009 §3); upgrade is a venv rebuild |
| R-2 | Commons Clause blocks commercialisation | cannot sell a product built on vectorbt | **recorded as a pre-commercialisation audit item**; the reference implementation gate in ADR-0009 keeps replacement viable |
| R-3 | numpy/pandas conflict between NT and vectorbt | cannot share one environment | four venvs (§4) |
| R-4 | `BacktestNode` lacks custom statistics and custom data | would force a rewrite if discovered late | chose `BacktestEngine` from the start |
| R-5 | Windows wheel availability for future NT versions | upgrade blocked | verify per release; `1.231.0` confirmed |
| R-6 | NautilusTrader's own determinism | two runs might differ | upstream fixed nondeterministic event ordering in `1.231.0` (#4480); our determinism spot-check gate (G0) catches regressions |
| R-7 | numba JIT on Python 3.13 | compile failures or slow first run | verify on install; vectorbt is not on the critical path for admission |

R-7 is the only one that could block day-one work, and it is cheap to test: if
`numba` fails to compile on 3.13, the `vectorbt` venv drops to Python 3.12, which
is harmless because it is isolated.

---

## 8. Unverified items

| # | Item | Why it matters |
| --- | --- | --- |
| U-1 | `arch` version and Python 3.13 support | needed for the GARCH-family volatility models in phase 8 |
| U-2 | `hmmlearn` is stalled (last push 2024-10-31) | regime detection drops to statsmodels if it breaks |
| U-3 | TA-Lib Windows wheel for cp313 | if unavailable, indicators come from polars/numpy implementations |
| U-4 | actual install of `nautilus_trader` in a clean venv on this machine | wheel exists; install not yet executed |
| U-5 | wall-clock cost of a 10-year 1-minute event-driven run | determines whether walk-forward over many windows is practical |
| U-6 | whether NT's `BacktestEngine` exposes enough hooks for our custom statistics without forking | affects whether we need a fork, which affects LGPL obligations |
| U-7 | memory ceiling for 10-year tick data | the 2 GB estimate in `BACKTEST_ARCHITECTURE.md` §3.3 is arithmetic, not measured |
| U-8 | DuckDB 2.0.1 API stability vs 1.x | our schema is simple; risk is low but unmeasured |

None of these blocks planning. All of them must be resolved before the phases that
depend on them, and each is listed in the phase plan rather than here.

---

## 9. Dependency directions (enforced)

```
quant_runtime.backtest.domain        no heavy deps (stdlib + typing only)
        ▲
        │
quant_runtime.backtest.{execution,stress,tail,validation}
        ▲
        │
quant_runtime.worker.nautilus        nautilus_trader
quant_runtime.worker.vectorbt        vectorbt, numba
```

CI asserts:

1. the Rust workspace contains **no** `nautilus`/`vectorbt` dependency — the core
   never links a backtest engine;
2. `domain/` imports nothing outside the standard library;
3. `validation/` does not import `worker/` — the gate cannot reach into an engine;
4. `tail/` does not import `execution/` — risk measurement cannot influence what
   it measures.

These four are the architectural assertions that keep the diagram above true
rather than aspirational.
