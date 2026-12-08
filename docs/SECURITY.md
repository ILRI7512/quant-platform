# Quant Platform — Security

Scope: the M0 skeleton. The controls below are implemented; the ones that are
not are marked with the milestone that adds them, and with what makes them
possible.

The threat model is a **local-first desktop tool**: the engine binds loopback,
the operator is trusted, and the network is the boundary. That is not a reason
to be careless — it is the reason the controls can be strict without costing
usability.

---

## 1. Trust boundaries

```
┌───────────────────────── trusted ──────────────────────────┐
│  Engine process          Python runtime            Operator│
│  (config, secrets)       (broker credentials)      (local) │
└──────────┬──────────────────────┬──────────────────────────┘
           │                      │
     loopback only          loopback only
           │                      │
┌──────────▼──────────────────────▼──────────────────────────┐
│  Untrusted: browser JS, plugin processes, broker responses  │
└─────────────────────────────────────────────────────────────┘
```

Everything crossing a boundary is validated at the boundary. A plugin is
untrusted even though the operator installed it: it is the component most likely
to be third-party code.

| Boundary | Validated by |
| --- | --- |
| Browser ↔ engine | Origin allow-list, size limits, protocol revision |
| Plugin ↔ engine | Manifest, permissions, frame validation |
| Engine ↔ broker | Response parsing, no credential echo |
| Operator ↔ CLI | Argument validation |

---

## 2. Credentials

### Rules

1. **Never in a log**, at any level, including `trace` and including a panic
   message.
2. **Never in the database.** Not in a config table, not in `audit_log.detail`.
3. **Never in a protocol message.** No `password` field exists in `quant.v1`.
4. **Never in a config file that is committed.**
5. **Never in a crash report.** Backtraces are scrubbed before they leave the
   process.
6. **Never on a command line.** A worker's `command` and `args` are visible to
   every other process of the same user through the platform's process list.
   [`Config::validate`](../crates/engine/src/config/workers.rs) refuses to start
   when it finds a `-password`, `-token`, `-secret`, `-api-key` and similarly
   named flag with a value, and the rejection message names the flag but never
   repeats the value — an error ends up in a log, and copying the secret there
   is the failure the rule exists to prevent. Pass credentials through
   `[workers.env]` instead.

   This rule is checked **before** the `command` and `cwd` rules. Both of those
   quote configuration text back to the operator, and the command rule also
   resolves a path — so a secret-bearing command line is refused for being
   secret-bearing, never reported as an unresolvable path with the secret
   quoted inside the message. When the command rule does report a failure it
   masks any credential-shaped token as `***`; a credential-free command is
   still quoted verbatim, because an operator debugging a typo needs to see it.

### Worker environment: what may go where

`[workers.env]` is an **add-only** map of variables placed into a spawned
worker's environment. Three distinct things travel this way, and they carry
different risks:

| Kind | Example | Risk |
| --- | --- | --- |
| Ordinary configuration | `QUANT_MODE = "worker"` | None. Plain settings; fine to commit |
| Inherited secret | Not written in TOML at all — the engine's own environment already holds it and the child inherits it | Low. The value never enters a file, but it is visible to the same user through the process environment |
| Secret written into TOML | `MT5_PASSWORD = "hunter2"` | **Highest.** The config file is committed, copied and backed up |

The third row is the one to avoid. The rule is the same as `[auth].token_env`:
**TOML names the variable, the environment holds the value.** A config file that
contains only names can be committed safely; one that contains values cannot.

```toml
# Correct: the name, not the value.
# The engine's own environment supplies MT5_PASSWORD before it starts.
[workers.env]
QUANT_MODE = "worker"
# MT5_PASSWORD is inherited — do not repeat it here.

# Wrong: the secret is now in version control.
# [workers.env]
# MT5_PASSWORD = "hunter2"
```

`[workers.env]` deliberately cannot *remove* a variable: there is no way to
express "prune the environment", because a worker that needs a pruned
environment is asking for something the engine cannot reason about. A worker
that must not see a parent secret should be started with a launcher that owns
that decision.

There is no secret manager in this stage and none is planned here. The
mechanism is: the operator's environment supplies the value, the config names
it, `SECURITY.md` rule 1 keeps it out of the logs, and
`crates/engine-api/src/redact.rs` scrubs the free-form shapes that slip through.
Anything more — a vault, per-worker key derivation, rotation — is a separate
change with its own ADR.

### Working directory and relative commands

A worker's `command` is resolved against its own `cwd`, not the engine's, and
the supervisor spawns the process in that same directory. Resolution and spawn
share one base on purpose: resolving against a different directory than the one
the process runs in is a class of bug that only shows up in production, when the
engine and the worker happen to be started from different places.

A declared `cwd` must be an existing directory; a file is refused, because the
spawn would otherwise fail with a far less actionable message. Both the `cwd`
and `command` rules are skipped for `enabled = false`, so parking a worker whose
directory is temporarily absent does not make the engine touch the filesystem.

Resolution checks existence, not runnability. On Windows a file can carry an
executable extension and still fail to start (truncated image, missing DLL, a
`.bat` needing a shell that is absent); on Unix the execute bit is not a
portable question. Claiming "this will run" from an `is_file()` would be a
promise validation cannot keep, so a resolution failure is reported as itself
and anything subtler is left to the spawn error, which is where the operating
system's own explanation lives.

### Where they live

| Secret | Source | Lifetime |
| --- | --- | --- |
| MT5 account password | Environment variable, read once at broker start | Process lifetime |
| MT5 terminal path | Config file (not secret) | — |
| Broker API keys | Environment variable | Process lifetime |
| Plugin credentials | Environment, injected by the supervisor per manifest `env_allowlist` | Plugin process lifetime |

The environment is chosen because it is the only channel that is neither a file
(which gets committed, copied or backed up) nor an argv entry (which is visible
in a process list to every user on the machine).

### Redaction

Defence in depth, not a licence to log secrets. `crates/engine-api/src/redact.rs`
scrubs free-form text **before** an event reaches the bus, so no transport can
forward a secret that was logged by accident.

It handles the shapes that actually occur:

| Pattern | Example |
| --- | --- |
| `key=value` | `mt5_password=hunter2` |
| `key: value` | `password: hunter2` |
| JSON pair | `"token": "abc123"` |
| Auth header | `Authorization: Bearer abc123` |
| Bare scheme | `Bearer abc123` |

Sensitive keys include `password`, `passwd`, `secret`, `token`, `api_key`,
`access_key`, `private_key`, `authorization`, `credential`, `session_key`,
`mt5_password`, `broker_password`. Matching is case-insensitive and
substring-based, so `MT5_PASSWORD` and `mt5Password` are both caught.

Replacement text is `***REDACTED***`.

Redaction is linear in input length because it runs on every log line. It
advances by whole UTF-8 characters, so a non-ASCII log message is not split
mid-codepoint.

**Redaction is not permission.** The rule remains "do not pass a credential to
the logger". The scrubber exists for the stack trace nobody meant to include.

---

## 3. Trading safety

M0 has no order path. The switches exist now so the milestone that adds one
finds them already in place, already safe.

```toml
[safety]
live_trading_enabled = false
read_only_account = true
```

| Guard | Behaviour |
| --- | --- |
| `live_trading_enabled = false` | Live order submission is refused at the risk layer, not at the UI |
| `read_only_account = true` | The broker connector authenticates with read scope; account-modifying calls are not made |
| Default in code | Both default to the safe value; a config file can only confirm, never silently enable |
| Audit | Any attempt to submit while disabled is logged as `denied` with the request id |

**Defence in depth**: the UI hides the control, the risk layer refuses the
request, and the broker connector does not implement the call. Three
independent layers, because a UI toggle is not a security control.

Enabling live trading requires a milestone that implements the risk layer. It is
not a configuration change the operator can make in M0, because nothing would
enforce it.

---

## 4. Network exposure

| Surface | Bind | Default |
| --- | --- | --- |
| gRPC + gRPC-Web | `127.0.0.1:50051` | Loopback only |
| WebSocket | `127.0.0.1:50052` | Loopback only |
| Plugin gRPC | `127.0.0.1:0` (OS-assigned) | Loopback only |

Binding to a non-loopback address requires TLS. It is possible by editing the
config, and `Config::validate` refuses to start when either listener binds a
non-loopback address with `tls.enabled = false` — the coupling lives in code
rather than in a warning, because a default that only holds until someone edits
an unrelated line is not a guarantee. The change is recorded as an audit event
at startup.

### Transport security

`[tls]` is optional and off by default, which is what keeps a fresh checkout
runnable without certificate setup. A disabled block is inert (paths may be
blank), so the section is a compatible addition to a configuration file that
predates it.

| Setting | Meaning |
| --- | --- |
| `tls.enabled` | Terminate TLS on **both** the gRPC and the push-channel listener |
| `tls.cert_path` | PEM certificate chain, leaf first |
| `tls.key_path` | PEM private key matching the leaf |
| `tls.client_ca_path` | CA for client certificates; setting it turns on mutual TLS |

Three properties are deliberate:

- **Paths, never inline PEM.** A private key pasted into a configuration file
  ends up in a repository. The key is read once at startup and its bytes never
  reach a log line.
- **Both listeners share one block and one certificate.** A half-encrypted
  engine is worse than an obviously unencrypted one: the browser would push
  `wss://` frames next to `http://` RPCs and the asymmetry would be invisible.
- **Mutual TLS is optional.** A browser cannot present a client certificate, so
  `client_ca_path` is a deployment choice; the shared token still authenticates
  the caller. The engine installs rustls's `ring` provider explicitly at
  startup rather than relying on feature unification, because a dependency
  graph that later pulls in `aws-lc-rs` would otherwise panic at the first
  handshake.

See [ADR-0014](adr/0014-tls-optional-but-coupled-to-bind.md) for the reasoning
and the alternatives that were rejected.

### CORS

`server.allowed_origins` and `websocket.allowed_origins` both default to `[]`,
which means **no browser origin is allowed**. The Vite dev server reaches the
engine through its proxy, which rewrites `Origin` to the engine's own, so the
default stays closed even in development.

This is why the browser never dials the engine directly: the proxy owns routing,
and the allow-list stays empty.

### Authentication

The control plane accepts a **shared secret**. It is off by default (an
`[auth]` block that is absent means "open", which is what the local test
configuration relies on) and is enabled by naming an environment variable:

```toml
[auth]
enabled = true
token_env = "QUANT_AUTH_TOKEN"   # never the token itself
exempt_methods = ["/quant.v1.system.SystemService/Ping"]
```

| Property | Behaviour |
| --- | --- |
| Where the secret lives | An environment variable. TOML holds only the *name*, so a config file can be committed safely |
| What it protects | Every gRPC / gRPC-Web method **and** the WebSocket handshake |
| What is exempt | Only what `exempt_methods` names; by convention the liveness probe, because a load balancer cannot hold a token |
| Refusal code | `UNAUTHENTICATED` (gRPC) / `401` (WebSocket handshake) — never a dropped connection, so a client can branch on it |
| Minimum length | 16 characters; startup fails below that rather than serving a guessable secret |
| Startup check | `enabled = true` with an unset or too-short variable is a **startup error**, not a first-call surprise |

Three transports, three ways to present the same secret (ADR-0013):

| Client | Header / channel |
| --- | --- |
| Rust, Python, any native client | `x-quant-token: <token>` (or `authorization`) |
| Browser, gRPC-Web | The same header, attached by an interceptor |
| Browser, WebSocket | `Sec-WebSocket-Protocol: quant.v1, quant.token.<hex>` — the only channel JavaScript has |

The WebSocket path deserves the note: a browser cannot set a header on
`new WebSocket(...)`, so the token rides in the subprotocol list. The server
parses it and echoes **only** the constant `quant.v1`; the token entry is never
selected, so it cannot reach the response headers or any log that records them.
Two tests pin this — `a_browser_presents_its_token_as_a_subprotocol_and_gets_no_echo`
and the RFC 6455 conformance case it caught on the first run.

### Where the browser keeps it

`sessionStorage`, under `quant.auth.token`, written when the operator pastes
the token. Chosen over `localStorage` so the credential does not outlive the
tab.

**This is an XSS-readable location**, and that is an accepted local-first
trade-off rather than an oversight. The alternative is preferred for
development: let the Vite dev proxy inject the header, so the page never holds
a secret at all. See §3.1 of `ARCHITECTURE.md`.

The authenticated surface has one test that matters more than the rest:
`every_declared_rpc_is_refused_without_a_credential` parses the RPC names out
of `system.proto` and calls each one with no credential. A new `rpc` line is
therefore covered automatically, and a new RPC that escapes the check fails the
suite instead of shipping.

### Frame and message limits

| Limit | Value | Enforced at |
| --- | --- | --- |
| gRPC message | 4 MiB | `server.max_message_bytes` |
| WebSocket frame | 4 MiB | `websocket.max_frame_bytes` |

A frame over the limit is rejected and the session ends with
`PROTOCOL_ERROR`. It is not truncated: a truncated protobuf is a parse error at
best and a misinterpreted message at worst.

---

## 5. Audit

Append-only, in SQLite (`audit_log`), never updated or deleted by the
application.

Recorded events:

| Action | When |
| --- | --- |
| `engine.start` / `engine.stop` | Process lifecycle |
| `config.load` | Effective config hash at startup |
| `plugin.install` / `plugin.start` / `plugin.stop` | With `plugin_id` |
| `order.submit` / `order.cancel` | M1+, with the risk verdict |
| `auth.attempt` | Broker login, outcome only — never the credential |
| `safety.change` | Any change to the `[safety]` block |

Every row carries `at`, `actor`, `action`, `subject`, `request_id`, `outcome`,
and a **redacted** `detail`. The `request_id` is what ties an audit row to the
application logs for the same call.

An audit row answers "who asked, what happened, was it allowed". It never
answers "what was the password".

---

## 6. Input validation

| Input | Rule |
| --- | --- |
| `client` identity | Non-blank; blank is `INVALID_ARGUMENT` |
| Protocol revision | `major` must match, `minor` must not exceed the server's |
| `request_id` | Server-generated when absent or malformed |
| `deadline_unix_ms` | Converted to a monotonic instant at construction |
| Enum values on the wire | Unknown values are dropped, not rejected, for channels; rejected where a wrong value would change semantics |
| `max_events` / `interval_ms` | Clamped to their documented ranges, not rejected |
| Plugin manifest | Unknown key is a load error |
| Symbol strings | Validated against the instrument table before use (M4) |

Clamping versus rejecting is deliberate: a client asking for a 1 ms interval
wants "as fast as possible", and refusing is less useful than honouring the
nearest legal value. A blank identity, by contrast, cannot be repaired by
guessing.

---

## 7. Known gaps in M0

Recorded so they are not mistaken for oversights.

| Gap | Impact | Milestone |
| --- | --- | --- |
| ~~No TLS~~ | **Closed in M2**: terminated on both listeners, required for a non-loopback bind, see §4 | done |
| No certificate rotation | Certificates are read at startup; rotating one needs a restart | M3 |
| ~~No authentication~~ | **Closed in M2**: shared-secret gate on both transports, see §4 | done |
| No plugin sandbox | Permissions are declared and audited, not enforced by the OS | M5 |
| No rate limiting | A local client can saturate the engine | M7 |
| No secret rotation | Credentials live for the process lifetime | M3 |

The shared secret does not replace TLS: it proves *who is calling*, not that the
channel is private. On loopback the two properties coincide, which is why the
authentication milestone pairs them and why a non-loopback bind requires TLS
rather than a proxy.

Each of these is acceptable **because** the boundary is loopback and the
operator is trusted. None of them is acceptable once the engine binds off-host,
which is why that remains an explicit, audited configuration change rather than
a default.

---

## 8. Reporting

A security issue in this repository should be reported privately to the
maintainer rather than in a public issue. Include the version, the platform, and
the smallest reproduction; do not include a live credential.
