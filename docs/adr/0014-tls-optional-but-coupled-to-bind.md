# ADR-0014 — TLS is optional, but a non-loopback bind without it is a startup error

- Status: Accepted
- Date: 2026-12-08
- Milestone: M2

## Context

M0 bound both listeners to loopback and did not terminate TLS. That was
defensible for exactly one reason: the traffic never left the machine, so
confidentiality and integrity were properties of the operating system rather
than of the protocol.

M2 adds a shared-secret gate (§4 of `SECURITY.md`), which proves *who* is
calling but says nothing about whether the channel is private. The moment the
engine is reachable from another host — a laptop driving a desktop engine, a
container reaching the host, a colleague reproducing a bug — the token crosses
the wire in a cleartext header and any process on the path can read it.

The naive fix, "add a `tls.enabled` flag and document that production should
turn it on", has a specific and well-known failure mode: the flag defaults to
off, defaults are what people deploy, and the setting is invisible until
someone audits the config. A default that is only safe when nobody edits it is
not a safe default.

There is a second, narrower hazard. `[auth]` and `[tls]` are independent
blocks. If the coupling between "reachable off-host" and "encrypted" lives in
a README, nothing stops a deployment from opening `server.host = "0.0.0.0"`
and leaving `[tls]` disabled — a configuration that passes validation, starts
cleanly, and leaks the token to the first packet capture.

## Decision

TLS is **off by default and coupled to the bind address in code**, not in
documentation.

1. `[tls]` is an optional configuration section. A disabled block is inert —
   the paths may be blank — so the section is a compatible addition to a
   configuration file that predates it.
2. `Config::validate` refuses to start when either listener binds a
   non-loopback address and `tls.enabled` is false. The error names the
   offending host and the setting to change.
3. TLS file paths, never inline PEM. A private key pasted into a configuration
   file ends up in a repository; the key file is read once at startup and its
   bytes never reach a log line.
4. Both listeners are covered. The gRPC listener and the WebSocket push channel
   share one `[tls]` block and one certificate, because a half-encrypted engine
   is worse than an obviously unencrypted one: the browser would push
   `wss://` frames next to `http://` RPCs and the asymmetry would be invisible.
5. The push channel is optional at the client. A browser cannot present a
   client certificate, so mutual TLS (`tls.client_ca_path`) is a deployment
   choice rather than a requirement; the shared token still authenticates the
   caller.
6. Plaintext stays supported for loopback, unchanged. Requiring a certificate
   to run `cargo test` would push every developer toward permanently disabling
   verification.

## Consequences

### Positive

- Opening the engine to the network is a two-setting change, and the compiler
  of the configuration refuses the half of it that leaks.
- A fresh checkout still runs with no setup: loopback, no certificate, no
  environment variable.
- The rule is testable without a network: `a_non_loopback_bind_without_tls_is_refused`
  and `a_non_loopback_bind_with_tls_validates` pin both sides at the
  configuration layer.
- End-to-end coverage is real rather than mocked: `tests/tls_e2e.rs` generates
  a CA and leaf with `rcgen`, serves both transports over TLS, and asserts that
  a client which distrusts the CA is refused and that a *plaintext* client is
  refused with a TLS alert rather than silently downgraded.

### Negative

- Two code paths per listener for the lifetime of the project. `axum::serve` is
  generic over the listener, so the TLS and plaintext arms cannot be unified
  into one `impl Listener` without boxing; the match is the honest form.
- Certificate issuance and rotation are out of scope. The engine reads files at
  startup and does not reload them, so a rotated certificate needs a restart.
  This is recorded as a known gap for M3, where the MT5 adapter raises the
  question of long-running processes.
- rustls 0.23 requires exactly one crypto provider to be installed. The engine
  installs `ring` explicitly at startup rather than relying on feature
  unification, because a dependency graph that later pulls in `aws-lc-rs`
  would otherwise make the process panic at the first handshake.

## Alternatives considered

- **TLS always on, including loopback.** Safest-looking, but it makes the test
  suite and every local experiment depend on certificate generation, which in
  practice ends with verification disabled somewhere. Rejected.
- **TLS always off, terminate at a reverse proxy.** A legitimate production
  posture, but the engine is local-first and M2 has no proxy in the deployment
  story; relying on one would leave the default configuration unsafe for the
  only deployment that exists. Rejected as the *only* option, kept as a
  supported one.
- **A `tls.enabled` flag with no coupling to the bind address.** Rejected: this
  is the failure mode described in Context. A validation rule costs ten lines
  and removes the possibility.
- **SPIFFE/mTLS-only identity instead of the shared token.** Directionally
  right for a multi-host deployment, but it is a control-plane dependency the
  local-first scope does not have, and it would not remove the need for
  encryption. Deferred, not refused.
