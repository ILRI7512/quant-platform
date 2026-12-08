# ADR-0013 — How a browser presents the control-plane credential

- Status: Accepted
- Date: 2026-12-08
- Milestone: M2

## Context

D-02 added a shared-secret gate in front of both transports: a `tower` layer
outside the gRPC router, and the same `AuthPolicy` consulted at the WebSocket
handshake. The header carrying the secret is `x-quant-token` (with
`authorization` accepted as a spelling).

That works for the Python runtime and for every native client. It does not work
for a browser, and the two transports fail differently:

| Transport | Can JS set the header? | Why |
| --- | --- | --- |
| gRPC-Web (`fetch`) | **Yes** | `fetch` accepts an arbitrary header |
| WebSocket (`new WebSocket`) | **No** | the constructor takes a URL and subprotocols; nothing else |

`ws/mod.rs` therefore contained an explicit refusal to read a credential from
`Sec-WebSocket-Protocol`, with the reason stated in a comment: that header is
*negotiated*, so a compliant server echoes the selected value back, and echoing
the secret writes it into the response headers — and from there into any proxy
log or `HAR` capture.

The refusal was correct as a statement about `WebSocketUpgrade::protocols()`,
which exists to select and echo. It left the Web client with no way to
authenticate at all, which is not an acceptable resting place for a milestone
whose acceptance criterion is "no credential, no call".

## Decision

**A browser presents the credential on both transports, and the server never
echoes it.**

### gRPC-Web

An interceptor attaches `x-quant-token` to every request. The token is read
from a single module (`web/src/api/auth.ts`) so there is one place that knows
where a secret lives.

### WebSocket

The browser offers two subprotocols:

```
Sec-WebSocket-Protocol: quant.v1, quant.token.<hex>
```

- `quant.v1` is a **constant**. It is what the server echoes, so the response
  header reveals nothing but the protocol revision the client already knows.
- `quant.token.<hex>` carries the UTF-8 token, hex-encoded because RFC 7230
  `tchar` forbids `=` (base64 padding), `+`, `/` and `"` — a raw base64 or a
  raw secret would be an invalid token and some clients would refuse to send
  it.
- The server parses the token out of `requested_protocols()` and selects
  `quant.v1` if — and only if — the client offered it. `set_selected_protocol`
  is called with a `'static` constant, so the secret cannot reach the response
  by construction.

The conditional selection is not a detail. RFC 6455 §4.2.2 requires the server
to answer with a subprotocol the client actually requested; a strict client
(such as `tungstenite`) rejects a handshake that selects something else with
`SecWebSocketSubProtocolError`. The first implementation selected the constant
unconditionally and the new integration test caught it immediately. Since the
selected value is a compile-time constant, offering it can never reflect the
token — so the secret stays out of the response either way.

Hex rather than base64 keeps the Rust side dependency-free: decoding is a
five-line loop, and M2 must not add a mainline dependency.

### Where the token comes from

`sessionStorage` under `quant.auth.token`, written by the UI when the operator
pastes it. `sessionStorage` over `localStorage` because the credential should
not outlive the tab: a stale token in a shared profile is a worse failure than
re-entering it.

This is a **local-first** trade-off and it is documented as one. A browser
secret in any storage is readable by same-origin script, so an XSS bug is a
credential leak. The alternative — the Vite dev proxy injecting the header so
the browser never holds it — is supported and preferred for development (see
`SECURITY.md` §3.1), because it keeps the secret out of the page entirely.

## Consequences

### Positive

- The Web client can authenticate on both transports with one token.
- The echo vector that made the header unusable is closed by construction, not
  by discipline: the only value ever selected is a compile-time constant.
- Hex encoding keeps the Rust side free of a new dependency.
- `AuthPolicy` remains the single decision point; the subprotocol is only
  another way to *present* a credential, not another way to *decide*.

### Negative

- A token now travels in a header the server used to ignore, so the
  "never echo" invariant is load-bearing and needs a test. It has one:
  `the_handshake_echoes_only_the_constant_protocol`.
- Hex doubles the token length, which is irrelevant for a local header.
- `sessionStorage` is XSS-readable. Accepted for a loopback-only tool; the
  proxy-injection path exists for anyone who disagrees.

## Alternatives considered

- **Token in the query string** (`/ws?token=...`). Rejected: query strings are
  recorded in access logs, proxy logs and browser history by default, so the
  secret leaks to places outside our control.
- **`Sec-WebSocket-Protocol` as the raw token, with the server echoing it.**
  Rejected: exactly the vector the previous comment described.
- **No subprotocol; upgrade first, then send the token as a frame.** Rejected:
  it authenticates *after* the socket is open, so an unauthenticated peer can
  consume a session slot, a journal subscription and the handshake read
  deadline. The refusal must happen at the HTTP layer, where it costs nothing.
- **A ticket minted over gRPC-Web, then passed as a subprotocol.** Rejected for
  M2: it needs server-side ticket state and an expiry sweep for a problem a
  static local secret already solves. Worth revisiting if the platform ever
  binds off-host.
