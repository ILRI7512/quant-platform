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

### D-01 — No TLS on either listener (carried from M1 #1) — closed 2026-12-08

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
- **Status: closed 2026-12-08.** `crates/engine-server/src/tls.rs` adds
  `TlsGuard` (material loaded and validated once at startup, never re-read, so
  the check-then-use gap does not exist) and `TlsListener` (per-connection
  `HANDSHAKE_TIMEOUT` of 10 s so a silent peer cannot hold a slot). Both
  listeners share one `[tls]` block and one certificate — ADR-0014 records why a
  half-encrypted engine is rejected as a configuration. ALPN advertises `h2`
  and `http/1.1`, the latter because a WebSocket upgrade is HTTP/1.1 even under
  TLS. The `ring` provider is installed once at load: `rustls` 0.23 refuses to
  guess when feature unification brings in more than one, so the choice is made
  deterministically instead of at first handshake. `Config::validate_exposure`
  is the coupling that makes this relevant rather than optional — a non-loopback
  bind with `tls.enabled = false` is a startup error.
- **Acceptance evidence**: `grpc_over_tls_serves_the_system_service` (valid CA
  over gRPC), `the_push_channel_upgrades_over_tls` (valid CA over `wss`),
  `a_client_that_distrusts_the_ca_is_refused`, `a_plaintext_client_cannot_use_a_tls_listener`
  (asserts the first byte back is a TLS alert, 21 — a plaintext HTTP/2 reply
  would mean the listener never terminated TLS),
  `an_expired_certificate_is_refused` (chain and name are correct; only the
  validity window is wrong, so the failure can only be expiry). The last test was
  added while closing this item: the original four left "an expired certificate
  fails closed" untested, and `rcgen` needed an explicit `(not_before, not_after)`
  to mint one.
- **One part of the acceptance text is met in a different place than written.**
  Certificates are *not* validity-checked by `TlsGuard::load`; `rustls`
  validates peers, not its own material, so the engine binds with an expired
  certificate and the refusal happens in the client. That is the real
  deployment shape (the connecting party decides whether the channel opens), but
  it means an operator who swaps in an expired certificate gets a healthy-looking
  listener that every client fails to reach. Recorded here rather than described
  as a startup check.

### D-02 — No service authentication or authorization (carried from M1 #2) — closed 2026-12-08 (one clause deferred)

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
- **Status: closed 2026-12-08, with one acceptance clause deliberately not
  built.** `crates/engine-api/src/auth.rs` holds `AuthPolicy`
  (`open()` / `shared(token, exempt)`), the secret in a `SharedSecret` whose
  hand-written `Debug` prints `SharedSecret(***)` — a derived `Debug` is the
  classic way a token reaches a log line without anyone writing it there, so
  the possibility is removed structurally rather than by review. Comparison is
  constant-time and length-independent: a byte-by-byte `==` returns at the
  first difference, which makes the comparison cost proportional to the shared
  prefix, and over a local socket that channel is measurable. The header is
  `x-quant-token`, with `authorization` and a `Bearer ` prefix accepted as
  spellings of the same secret rather than a second authentication path.
  The gRPC side is a `tower` layer (`grpc/auth_layer.rs`) outside the router, so
  a new RPC is guarded by existing rather than by remembering to add it; the
  push channel consults the same policy at the handshake (`ws/mod.rs:160`). The
  token itself is never in a config file: `[auth] token_env` names an
  environment variable (`config/auth.toml` is committed and safe because it
  contains no secret). ADR-0013 records how a browser presents it on each
  transport — a `fetch` header for gRPC-Web, and a `quant.token.<hex>`
  subprotocol for the WebSocket, with the server echoing only the constant
  `quant.v1` so the secret never enters a response header.
- **Acceptance evidence**: `credentials_are_required_and_honoured_on_both_transports`,
  `the_websocket_handshake_is_guarded_by_the_same_policy`,
  `a_browser_presents_its_token_as_a_subprotocol_and_gets_no_echo`,
  `a_subprotocol_without_a_token_is_still_refused`,
  `an_open_configuration_still_admits_every_call` (`tests/auth.rs` — the admit
  case matters as much as the refuse case, because a gate that refuses everyone
  would pass a refusal-only suite);
  `every_declared_rpc_is_refused_without_a_credential` and
  `every_declared_rpc_answers_when_the_policy_is_open`
  (`tests/auth_enforcement.rs`, driven from the proto's declared method list so a
  newly added RPC is covered without editing the test);
  `the_exemption_list_names_only_the_liveness_probe` pins the exemption set so
  widening the open surface requires an explicit visible decision.
- **The "role without permission" clause is not implemented.** There is exactly
  one identity today — a verified caller — and no permission table, because
  there is no mutating RPC to gate. `EngineError::Forbidden` and
  `Code::PermissionDenied` exist and are mapped
  (`crates/engine-server/src/grpc/status.rs:52`), so the vocabulary is ready,
  but `PERMISSION_DENIED` is unreachable in M2. Building a role table now would
  mean inventing roles for a system with one caller; D-07 records the same
  boundary from the protocol side. This is a gap against the acceptance text as
  written, not a defect in what exists.
- **A related residual risk**: the exemption list is matched by full method
  path, and `Ping` is exempt. A typo in that list fails *closed* (the method is
  simply not exempt), so the failure mode is safe rather than silent.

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
- **Status: closed 2026-12-08.** `crates/bench-harness` (`quant-bench`) spawns
  the release `quant-engine` binary, waits for both listeners, and drives three
  phases over real sockets: sequential `Echo` (splits round trip into engine work
  vs transport using the server-reported `processing_micros`), a real
  `CHANNEL_LOG` WebSocket subscriber, and `StreamHealth`. Emits
  `docs/performance/M2_BASELINE.md` plus a JSON twin for mechanical comparison.
  Error count is reported per latency row; timeouts are not separated from other
  errors — a timed-out call is counted as an error and its reason is not
  classified. That is the one part of the acceptance text not met literally;
  it is recorded here rather than papered over.
- **What building it found** (all fixed in the harness, none were engine bugs):
  1. `Echo` does not audit, so a `CHANNEL_LOG` subscriber fed by `Echo` traffic
     receives only its handshake frame. The push phase now drives `GetHealth`,
     which audits on every call, and reports frames-per-audit-record so the
     figure cannot silently describe an idle pipe again.
  2. Sampling at 100 ms produced a CPU column of zeros: `sysinfo` ignores a
     refresh sooner than its platform minimum (200 ms on Windows and Linux). The
     interval now derives from `sysinfo::MINIMUM_CPU_UPDATE_INTERVAL`.
  3. Sampling scoped to the unary batch returned nothing on a fast machine — the
     batch finished inside one polling interval. The window now spans all
     measured phases and stops before shutdown.
  4. First-sample CPU attributed the process's entire idle past to one instant;
     the sampler primes at construction.
- **Recorded finding for later milestones**: requested `StreamHealth` intervals
  are quantised to the host tick on this machine (20 ms request → ~31 ms gap,
  50 → ~61, 200 → ~215; a ~15.6 ms grid). Any cadence below roughly 64 ms is not
  honoured as written. This constrains M4+ tick handling and is documented in the
  baseline itself.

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
- **Status: closed 2026-12-08.** `websocket.journal_capacity` (default 512, must
  be positive) now reaches `SharedJournal::with_capacity` through
  `Serving::journal_capacity` → `WsState::new`. The two knobs were also
  separated in the type system: `event_buffer` was *also* dead — the frame
  fan-out used `FrameBus::default()` (1024) and read neither — so it now sizes
  `SessionConfig::frame_buffer` → `FrameBus`. Both are proven by
  `crates/engine/src/config.rs` (`journal_capacity_defaults_larger_than_the_live_client_buffer`,
  `the_live_client_buffer_and_the_replay_journal_are_distinct_knobs`,
  `a_configured_journal_capacity_is_parsed`, `a_zero_journal_capacity_is_rejected`)
  and `crates/engine-server/tests/journal_contract.rs`
  (`the_configured_journal_capacity_reaches_the_ring`, which configures 3,
  publishes 5, and asserts the ring holds exactly 3 with a non-zero
  `evicted_before`).
- **Left undone, deliberately**: a configured `journal_capacity` smaller than
  `event_buffer` is warned about, not rejected. Inverting the two is a
  legitimate (if odd) choice, and refusing it would break a configuration that
  works. The warning names both numbers so the operator can see the inversion.
- **Recorded, not fixed**: `Config::from_toml_str` validates as part of parsing,
  so a "parses fine, fails validation" test is not expressible — the parser
  already returns `Err`. The tests assert on the error text instead.

### D-06 — `version_to_proto` drops `git_sha` and `build_time` (carried from M1 #4) — closed 2026-12-08

- **Where**: `crates/engine-server/src/conversion.rs:24-34` filled
  `git_sha: String::new()`, `build_time: None`; `server_info()` then patched
  both back in.
- **Impact**: two conversion paths for one message. Any future caller of
  `version_to_proto` silently loses the fields, and a support report cannot say
  which commit is running.
- **A worse defect found while fixing it**: `server_info()` patched
  `build_time` with `started_at` — the *process* start time. A support report
  asking "which build is running" was answered with "when did it start". This
  was not a missing field but a wrong one, and the wires carried it as an
  ordinary timestamp, so no reader could tell.
- **Root cause**: `BuildInfo` had no `build_time` at all (only `version`,
  `git_sha`, `platform`, `edition`), and `QUANT_GIT_SHA` was never actually
  injected — no `build.rs` exists in the repository, so `option_env!` always
  yielded `None` and `git_sha` was always empty in practice.
- **Severity S3 / Priority P1**.
- **Fix**: added `build_time: Option<OffsetDateTime>` to `BuildInfo`, read at
  compile time from `QUANT_BUILD_TIME` (RFC 3339, dropped if unparsable — a
  missing stamp must not stop the engine). Added `build_to_proto()` as the one
  place that stamps a version, and `timestamp_to_proto()` as the one place that
  converts an instant. `server_info()` no longer patches anything and sources
  `build_time` only from the binary. `version_to_proto()` documents why its
  stamp fields stay empty.
- **Acceptance**: `server_info_keeps_build_time_apart_from_start_time` asserts
  the two timestamps differ and land in their own fields;
  `build_identity_reaches_the_wire` asserts the stamp survives the single
  conversion; `an_unstamped_build_stays_empty_rather_than_inventing_a_time`
  asserts absence is reported as absence; `a_bare_version_carries_no_build_stamp`
  pins the bare-version behaviour. The duplicate patch is deleted.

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
| TLS and identity authentication | D-01, D-02 | **done** — both closed; D-02's role clause deferred with D-07 |
| Performance baseline and harness | D-03 | **done** |
| Event bus boundary across processes | D-04, D-05 | **done** — D-05 closed; D-04 decided in ADR-0008 |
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
