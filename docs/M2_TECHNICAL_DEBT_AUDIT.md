# M2 — M1 Technical Debt Audit

- Status: **complete (Phase 1 gate)**
- Date: 2026-12-08
- Milestone: M2
- Inputs: `docs/M1_ACCEPTANCE.md`, every crate under `crates/`, all protobuf
  contracts under `proto/`, `config/dev.toml`, the existing test suites.

Scope of this document: an inventory of what M1 handed over, sorted by what M2
must do about it. It is a *gate document* — no code was changed to produce it.
Nothing here adds trading, broker or storage functionality.

---

## 1. Method

1. Read `docs/M1_ACCEPTANCE.md` end to end (7 filed debts, 5 recommendations).
2. Read every source file under `crates/` — domain (`quant-engine`),
   application (`quant-engine-api`), transport (`quant-engine-server`),
   generated (`quant-proto`).
3. Read all four protobuf packages and the config loader.
4. Grepped for the failure modes a debt register tends to hide: `TODO`,
   `FIXME`, `unimplemented!`, `todo!`, `mock`, swallowed `let _ =` results,
   shared mutable state, unbounded queues.
5. Ran the baseline suite to confirm the starting point is green before
   recording anything: `cargo test --workspace` → **exit 0**.

Measured baseline at audit time:

| Check | Result |
| --- | --- |
| `cargo test --workspace` | pass, exit 0, 174 cases |
| `git status --short` | clean |
| `HEAD` | `3acbf01 docs: bring README status up to date with M1` |

### Line counts (source only, tests included per file)

| Area | Files | Notes |
| --- | --- | --- |
| `crates/engine/src` | `config.rs` 486, `error.rs` 257, `version.rs` 192, `health.rs` 187, `protocol.rs` 83 | domain, zero I/O |
| `crates/engine-api/src` | `redact.rs` 370, `events.rs` 265, `context.rs` 251, `usecases/mod.rs` 234, `app.rs` 91 | transport-free |
| `crates/engine-server/src` | `ws/session.rs` 705, `ws/hub.rs` 608, `grpc/service.rs` 540, `ws/mod.rs` 207, `server.rs` 202, `ws/pump.rs` 179, `conversion.rs` 153, `grpc/status.rs` 142, `ws/channels.rs` 134, `ws/codec.rs` 131 | tonic + axum |
| `crates/engine-server/tests` | `real_process.rs` 742, `push_channel.rs` 735, `journal_contract.rs` 449, `grpc_web.rs` 349, `protocol_compat.rs` 262, `system_service.rs` 149 | hermetic + real-process |

### Test inventory (measured, not estimated)

| Layer | Count |
| --- | --- |
| Rust unit (`src/**`, test attributes) | 124 |
| Rust integration (`tests/**`, test attributes) | 51 |
| Rust cases actually executed | **174** |
| Rust doctests | 0 |
| Python (no server) | 22 |
| Python (live server) | 10 |
| Web unit (vitest) | 32 |
| Web E2E (live server) | 19 |

### Dependency direction (verified, still acyclic)

```
quant-proto  ←  quant-engine-server
quant-engine  ←  quant-engine-api  ←  quant-engine-server
```

`quant-engine` imports no transport crate. `quant-engine-api` imports no
`tonic`, `axum`, `hyper` or protobuf type. The adapter crate is the only place
that knows a wire format exists. This is the property M2 must not break — every
task below is planned around it.

### Negative findings worth recording

These were checked and came back clean, so they are *not* in the register:

- No `TODO`, `FIXME`, `unimplemented!` or `todo!` anywhere in `crates/`,
  `proto/`, `python/` or `web/src`. The word "mock" appears only inside
  comments explaining why a mock was *not* used.
- No `unwrap()`/`expect()` outside test modules and startup paths that are
  allowed to abort (`main`, `resolve_config_path`).
- No unbounded channel: the event bus is `broadcast` with `BUS_CAPACITY = 1024`,
  the journal is a `VecDeque` with a fixed capacity, the WebSocket session uses
  a bounded outbound channel.
- No `unsafe` (workspace lint `unsafe_code = "forbid"`).
- One shared lock only: `Arc<Mutex<EventJournal>>` in `ws/hub.rs`, and it is
  never held across an `await`.

---

## 2. Debt register

Severity: **S1** blocks later work · **S2** must be handled in M2 · **S3** can
wait for the milestone that needs it. Priority: **P0** M2 mandatory · **P1** M2
should · **P2** defer.

### D-01 — No TLS on either listener (carried from M1 #1)

- **Where**: `crates/engine-server/src/server.rs:91` (`Server::builder()`, no
  `.tls_config()`), `crates/engine-server/src/server.rs:160` (`axum::serve`
  with no TLS acceptor).
- **Impact**: traffic is plaintext. Acceptable only while both listeners bind
  loopback. `docs/SECURITY.md` records this as the standing assumption.
- **Severity S2 / Priority P0** — an explicit M2 deliverable.
- **Blocked by**: nothing. `tonic` 0.14.9 already vendors `tokio-rustls`.
- **Fix**: opt-in TLS in config, rustls with the `ring` provider (matches
  `tonic`'s `tls-ring` feature), certificate loading at startup, fail-closed on
  a bad certificate, and a hard rule that an authenticated listener never falls
  back to plaintext.
- **Acceptance**: handshake succeeds with a valid CA; a client trusting the
  wrong CA, an expired certificate and a self-signed leaf without the CA all
  fail closed; a plaintext client against a TLS listener cannot complete an
  RPC.

### D-02 — No service authentication or authorization (carried from M1 #2)

- **Where**: every RPC entry point. `crates/engine-server/src/grpc/service.rs`
  builds a `RequestContext` and calls a use case;
  `crates/engine-server/src/ws/mod.rs:126` checks `Origin` and nothing else.
- **Impact**: any local process can call every RPC and open the push channel.
  M1 filed this as "M7"; the M2 brief pulls it forward.
- **Severity S2 / Priority P0**.
- **Blocked by**: D-01 in practice — an identity asserted over plaintext on a
  non-loopback socket is not an identity.
- **Fix**: a credential presented per connection (`authorization` metadata for
  gRPC/gRPC-Web, a `Hello` field for the push channel), verified against a
  configured token store, mapped to a *role*, and a per-RPC permission table.
  The domain already has `EngineError::Forbidden`, `ErrorCode.FORBIDDEN = 4`
  and `CloseReason.UNAUTHORIZED = 4` — all three are currently unreferenced,
  so the skeleton was left for exactly this work.
- **Acceptance**: unauthenticated call refused; wrong token refused; a role
  without permission refused with `PERMISSION_DENIED`; the refusal never
  degrades to plaintext; no token appears in a log line, an event or a status
  message.

### D-03 — No performance baseline (carried from M1 #6)

- **Where**: no benchmark target, no harness, no recorded numbers.
- **Impact**: every later claim about performance is unverifiable, and M5's
  process-isolation decision would be made on intuition.
- **Severity S2 / Priority P0**.
- **Fix**: a repeatable harness driving real RPCs and real push traffic through
  a real process, reporting throughput, p50/p95/p99/max, error and timeout
  rate, and CPU/memory; results written to `docs/performance/M2_BASELINE.md`
  with the exact command that produced them.
- **Acceptance**: the harness runs from one command, is deterministic enough to
  re-run, and reports the machine it ran on. No number may be extrapolated into
  a guarantee — the document must say so.

### D-04 — Event bus is process-local only (carried from M1 #6/#7, architectural)

- **Where**: `crates/engine-api/src/events.rs` — `tokio::sync::broadcast`,
  in-process, no persistence, no acknowledgement, no replay, no cross-process
  delivery. `crates/engine-server/src/ws/hub.rs` keeps the replay ring, also
  in-process.
- **Impact**: a plugin running in its own process (M5) cannot publish or
  subscribe. A second engine process cannot share state. Multi-process
  deployment would force a rewrite of every producer and consumer.
- **Severity S2 / Priority P0** — the M2 brief names this the most important
  decision of the milestone.
- **Fix**: an ADR comparing in-process, cross-process and hybrid, with a
  decision and an implementation of whichever boundary is chosen, expressed as
  a trait so the in-process implementation stays the default for local
  deployment.
- **Acceptance**: the ADR decides rather than lists; the implementation keeps
  every existing test green; the in-process path is not made slower by the
  abstraction.

### D-05 — Journal ring capacity is a compile-time constant (carried from M1 #3)

- **Where**: `crates/engine-server/src/ws/hub.rs:21`
  `DEFAULT_JOURNAL_CAPACITY = 512`; `config.websocket.event_buffer` (256)
  configures the *session* buffer, not the journal.
- **Impact**: a reconnect window longer than 512 recorded frames forces a full
  resync even when the operator configured a larger buffer. The two numbers
  have the same name in the operator's head and different meanings in code.
- **Severity S3 / Priority P1**.
- **Fix**: wire the journal capacity to configuration, document the difference
  between the session buffer and the replay journal, and default the journal to
  a value at least as large as the session buffer.
- **Acceptance**: a config test proves the configured value reaches the journal;
  a journal-contract test proves the ring holds exactly that many entries.

### D-06 — `version_to_proto` drops `git_sha` and `build_time` (carried from M1 #4)

- **Where**: `crates/engine-server/src/conversion.rs:24-34` fills
  `git_sha: String::new()`, `build_time: None`; `server_info()` then patches
  both back in.
- **Impact**: two conversion paths for one message. Any future caller of
  `version_to_proto` silently loses the fields, and a support report cannot say
  which commit is running.
- **Severity S3 / Priority P1**.
- **Fix**: one conversion function that carries the real values; `server_info`
  stops patching.
- **Acceptance**: a unit test asserts `git_sha`/`build_time` survive the single
  conversion; the duplicate patch is deleted.

### D-07 — Protocol revision is checked, but only as a response field

- **Where**: `crates/engine/src/protocol.rs`,
  `crates/engine-api/src/usecases/mod.rs` (`negotiate`), and
  `crates/engine-server/src/grpc/service.rs` — `GetHealth`, `Echo` and
  `StreamHealth` do **not** require a successful negotiation first.
- **Impact**: a client that never negotiates still gets served. That is
  deliberate for a read-only probe, but it means "business preconditions"
  (M1's stated boundary) are not enforced anywhere yet — nothing today is a
  business call.
- **Severity S3 / Priority P2** — becomes real when the first mutating RPC
  exists.
- **Fix**: none in M2. Recorded so the boundary is not silently widened when
  the first order RPC lands.

### D-08 — No durability anywhere (business decision, re-confirmed)

- **Where**: nothing persists. `docs/adr/0005-deferred-storage.md` records the
  decision.
- **Impact**: a restart loses the journal, the epoch changes, and every
  reconnecting client is told to resync. This is *correct* behaviour for M2,
  not a defect.
- **Severity S3 / Priority P2**.
- **Fix**: none. M2's brief explicitly forbids introducing SQLite/Parquet/
  DuckDB. The event-bus ADR must restate that the resync-on-restart path is the
  accepted consequence rather than an oversight.

### D-09 — Python runtime has no process model

- **Where**: `python/quant_runtime` is a gRPC client library plus tests. There
  is no long-running process, no supervision, no reconnect loop.
- **Impact**: the "runtime" half of the architecture is a library, not a
  process. M3 needs it to actually run.
- **Severity S3 / Priority P2** — out of M2 scope; listed so it is not lost.

### D-10 — Web ESLint ruleset is deliberately minimal

- **Where**: the Web ESLint configuration.
- **Impact**: type-aware lint rules are absent, so a class of bug passes CI.
- **Severity S3 / Priority P2**. Not M2 work; recorded because M1 filed it.

### D-11 — Error swallowing in teardown paths

- **Where**: `crates/engine-server/src/ws/session.rs` (`let _ =
  send_going_away(...)`, `let _ = socket.send(...)`),
  `crates/engine-server/src/ws/pump.rs:75` (`let _ = frames.publish(...)`),
  `crates/engine-api/src/events.rs:112-127` (`let _ = self.publish(...)`),
  `crates/engine-server/src/server.rs:121` (`let _ = self.join.await`).
- **Impact**: these are **intentional** — a socket that is already gone cannot
  be told why, and a publish with no subscriber is not an error. The risk is
  that the same idiom spreads to a path where the error *is* meaningful.
- **Severity S3 / Priority P2**.
- **Fix**: no code change. Every site must keep a comment saying why ignoring
  is correct; a review rule rather than a patch.

### D-12 — Port-occupancy race in real-process tests

- **Where**: `crates/engine-server/tests/real_process.rs` writes a port into a
  temp config after a free-port probe, so a bind races another process.
- **Impact**: CI occasionally hits `EADDRINUSE`; M1 mitigated it with retries
  rather than removing the race.
- **Severity S3 / Priority P2**. Re-measured here: 0 failures in the baseline
  run, but the window still exists.

---

## 3. Triage against the M2 brief

| Brief requirement | Debt items | Decision |
| --- | --- | --- |
| TLS and identity authentication | D-01, D-02 | **M2 must** |
| Performance baseline and harness | D-03 | **M2 must** |
| Event bus boundary across processes | D-04, D-05 | **M2 must** |
| Existing M1 debts not to be ignored | D-01…D-12 | all enumerated above |
| Storage | D-08 | **M2 must not** (forbidden by the brief) |
| Trading / MT5 | — | **M2 must not** |

### Deferred with rationale

- **D-07** (no preconditions yet) — there is no mutating RPC to gate. Building
  the gate now would mean inventing a caller.
- **D-09** (Python process model) — belongs to M3, which owns the runtime
  process; doing it in M2 would be scope expansion.
- **D-10** (ESLint) — quality tooling, not an infrastructure constraint, and
  M1 already recorded it as accepted.

---

## 4. Architectural risk register (for the three M2 decisions)

These are the *costs* each M2 decision has to be weighed against. They are
recorded now so the later ADR can be judged against a pre-committed list.

| Risk | Trigger | Consequence | Mitigation planned in M2 |
| --- | --- | --- | --- |
| R-1 Auth added but not enforced uniformly | one RPC or the WebSocket path forgets the check | a single unauthenticated hole defeats the whole control | one shared gate, not per-method code; a test that enumerates every method and asserts refusal without a credential |
| R-2 TLS bolted on below the adapter | `serve_on` grows a `tls` branch | the plaintext and TLS paths diverge and the untested one rots | a single `serve_on` that takes a listener already wrapped in a TLS acceptor, so the plaintext path is the same code with a pass-through acceptor |
| R-3 Performance work changes semantics | optimisation inside the use case | correctness regresses to make a number look better | the harness only *measures*; no production code path may be restructured to satisfy a latency target in M2 |
| R-4 Bus abstraction becomes the new coupling | the trait exposes a transport concept | domain or adapter starts importing a message-broker type | the trait is expressed in `EngineEvent` terms only; no new crate exports a broker type |
| R-5 Cross-process bus makes local deployment heavier | a broker becomes mandatory | a single-user desktop install needs an extra daemon | the in-process implementation stays the default; cross-process is opt-in and absent from the default config |
| R-6 M2 test counts drop while refactoring | a suite is disabled instead of fixed | a green build that proves less | the acceptance report must show per-suite counts and compare them with the M1 table above |

---

## 5. What Phase 1 hands to Phase 2

- A confirmed green baseline and the exact command that reproduces it.
- Twelve enumerated debts with file/line anchors, severity and priority.
- A triage that keeps storage and trading out of M2 by name, not by omission.
- Six pre-committed risks the later ADRs and design docs must answer.

No code has been modified. Phase 2 starts from this register.
