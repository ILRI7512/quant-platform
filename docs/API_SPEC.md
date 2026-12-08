# Quant Platform — API Specification

Covers `quant.v1`, the contract M0 ships. Everything here is generated from
`proto/quant/v1/`; if this document and the `.proto` files disagree, the
`.proto` files win and this document is the bug.

| Item | Value |
| --- | --- |
| Protobuf package | `quant.v1.{common,system,events}` |
| Protocol revision | `major = 1`, `minor = 0` |
| gRPC endpoint | `127.0.0.1:50051` |
| gRPC-Web endpoint | `127.0.0.1:50051` (same listener, `tonic-web` framing) |
| WebSocket endpoint | `ws://127.0.0.1:50052/ws` |
| Max message size | 4 MiB (`server.max_message_bytes`, `websocket.max_frame_bytes`) |

---

## 1. Common types (`quant.v1.common`)

### `Version`

| Field | Type | Notes |
| --- | --- | --- |
| `major`, `minor`, `patch` | `uint32` | Semantic version |
| `pre` | `string` | Pre-release tag, empty for a release |
| `git_sha` | `string` | Build commit, empty when unknown |
| `build_time` | `Timestamp` | Absent for development builds |

### `ProtocolVersion`

| Field | Type | Notes |
| --- | --- | --- |
| `major` | `uint32` | Breaking-revision counter |
| `minor` | `uint32` | Additive-revision counter |

**Compatibility rule.** Accepted when `major` matches **and**
`client.minor <= server.minor`. A client speaking a newer minor is refused: it
would otherwise receive fields it cannot interpret.

### `RequestContext`

| Field | Type | Notes |
| --- | --- | --- |
| `request_id` | `string` | Opaque correlation id. Server mints one when empty |
| `client` | `string` | Client identity, e.g. `web-ui/0.1.0` |
| `deadline_unix_ms` | `int64` | Absolute deadline; `0` means none |
| `labels` | `map<string,string>` | Audit context. Never secrets |

The server echoes the effective request id in the response and stamps it on
every log line for that call.

### `ErrorCode`

| Value | Name | gRPC status | Meaning |
| --- | --- | --- | --- |
| 0 | `ERROR_CODE_UNSPECIFIED` | — | Never sent |
| 1 | `ERROR_CODE_INVALID_ARGUMENT` | `INVALID_ARGUMENT` | Malformed or rejected input |
| 2 | `ERROR_CODE_NOT_FOUND` | `NOT_FOUND` | Named resource absent |
| 3 | `ERROR_CODE_PROTOCOL_MISMATCH` | `FAILED_PRECONDITION` | Unsupported revision |
| 4 | `ERROR_CODE_FORBIDDEN` | `PERMISSION_DENIED` | Not permitted |
| 5 | `ERROR_CODE_UNAVAILABLE` | `UNAVAILABLE` | Dependency not reachable |
| 6 | `ERROR_CODE_RISK_REJECTED` | `PERMISSION_DENIED` | Risk layer refused (M1+) |
| 7 | `ERROR_CODE_INTERNAL` | `INTERNAL` | Server fault |
| 8 | `ERROR_CODE_DEADLINE_EXCEEDED` | `DEADLINE_EXCEEDED` | Deadline passed |
| 9 | `ERROR_CODE_UNAUTHENTICATED` | `UNAUTHENTICATED` | No credential, or one the server does not accept |

### The two code spaces, and why they are never mixed

A response carries **two different numbers**, and conflating them is a real
defect rather than a style preference:

- **`ErrorCode`** is the platform's own taxonomy, defined in
  `proto/quant/v1/common.proto`. It is stable across transports and is what a
  Quant client switches on. Values are dense (`1..9`) and platform-owned.
- **gRPC `status`** is the transport's taxonomy (`INVALID_ARGUMENT`,
  `UNAVAILABLE`, ...). Its numeric values are a *different* sequence, owned by
  gRPC, and several of them mean nothing to us.

The mapping lives in exactly one place — `code_for` in
`crates/engine-server/src/grpc/status.rs:47` — and the direction is one-way:
a domain error produces both a status and a detail, never one derived from the
other's number. `6` is the trap: it is `RISK_REJECTED` on the platform and
`ALREADY_EXISTS` in gRPC. A client that reads `6` and concludes "risk rejected"
would be wrong on any transport-mapped error, which is why the numeric
`ErrorCode` travels inside `ErrorDetail` and never as the status code itself.

`ERROR_CODE_RISK_REJECTED` (6) is defined and unreachable: the risk layer does
not exist yet, and no Rust error variant maps to it. It is in the taxonomy now
so that adding it later does not reshape the enum. `UNAUTHENTICATED` (9) is
reachable since M2 and is distinct from `FORBIDDEN` (4): the first means "who
are you?", the second means "I know you, and no".

### WebSocket errors

The push channel has no status codes at all. It carries the same `ErrorDetail`
as a `ServerMessage` body (`events.proto:134`), so a WebSocket client and a
gRPC client act on identical `ErrorCode` values. A handshake refusal happens
before the socket opens and is therefore an HTTP `401` with
`WWW-Authenticate: Token`, not an `ErrorCode` — a client must handle both
surfaces, and `SECURITY.md:202` records that as a requirement.

### `ErrorDetail`

| Field | Type | Notes |
| --- | --- | --- |
| `code` | `int32` | Numeric `ErrorCode` |
| `message` | `string` | Safe to display; never contains secrets |
| `request_id` | `string` | Correlation id |
| `metadata` | `map<string,string>` | Structured context |

The same message travels in three places — as a gRPC status detail, inside
`NegotiateResponse.error`, and as a `ServerMessage` body — so a client has one
handler, not three.

### `HealthStatus`

`HEALTH_STATUS_UNSPECIFIED = 0`, `SERVING = 1`, `DEGRADED = 2`, `DOWN = 3`.

### `ComponentHealth`

| Field | Type | Notes |
| --- | --- | --- |
| `component` | `string` | Stable name, unique in a snapshot |
| `status` | `HealthStatus` | |
| `detail` | `string` | Empty when `SERVING` |
| `changed_at` | `Timestamp` | When this status was observed |

---

## 2. `SystemService` (`quant.v1.system`)

The only service in M0. Every method is unary except `StreamHealth`.

### 2.0 Where the status lives over gRPC-Web

A gRPC-Web response is HTTP 200 even when the call fails, so the HTTP status
carries no verdict and a client — or a shell probe — must not switch on it. The
`grpc-status` appears in one of two places depending on the outcome:

| Outcome | Envelope | Where `grpc-status` is |
| --- | --- | --- |
| Rejected before the handler runs (unauthorised, unknown method) | Trailers-only: no message frame | HTTP headers |
| Handler ran, success or failure | Message frame(s), then a trailer frame | Inside the final trailer frame of the body |

Both are legal gRPC-Web, and a client that reads only one of them will report a
working call as status-less. `scripts/integration.sh` reads both and prefers the
body, because that one is the real trailer.

A request body must also be a valid frame: 1 flag byte plus a 4-byte
big-endian length. An empty POST body is not an empty message — it reaches the
decoder and fails there with `INTERNAL` (13), which is indistinguishable from a
broken gate.

### 2.1 `GetVersion`

```protobuf
rpc GetVersion(GetVersionRequest) returns (GetVersionResponse);
```

Static identity. Takes no request context: it must work before a client knows
which protocol revision to send.

**Response** — `ServerInfo`:

| Field | Type | Notes |
| --- | --- | --- |
| `version` | `Version` | Engine semantic version |
| `protocol` | `ProtocolVersion` | Revision the server speaks |
| `started_at` | `Timestamp` | Process start |
| `platform` | `string` | `os/arch`, e.g. `windows/x86_64` |
| `edition` | `string` | Cargo profile, e.g. `debug` \| `release` |

**Errors** — none in practice.

### 2.2 `Negotiate`

```protobuf
rpc Negotiate(NegotiateRequest) returns (NegotiateResponse);
```

Handshake. An unsupported revision is **not** an RPC failure: the call succeeds
with `compatible = false` and an `error`, so the client can explain the problem
to a human instead of surfacing a generic status.

**Request**

| Field | Type | Notes |
| --- | --- | --- |
| `protocol` | `ProtocolVersion` | What the client speaks |
| `client` | `string` | Must not be blank — an anonymous caller cannot be audited |
| `context` | `RequestContext` | Correlation and deadline |

**Response**

| Field | Type | Notes |
| --- | --- | --- |
| `compatible` | `bool` | False when refused |
| `protocol` | `ProtocolVersion` | Revision the server will speak |
| `error` | `ErrorDetail` | Present when `compatible = false` |
| `server_time` | `Timestamp` | Server clock |

**Errors**

| Condition | Status | `ErrorCode` |
| --- | --- | --- |
| Blank `client` | `INVALID_ARGUMENT` | `INVALID_ARGUMENT` |
| Revision unsupported | *success*, `compatible = false` | `PROTOCOL_MISMATCH` |

### 2.3 `GetHealth`

```protobuf
rpc GetHealth(GetHealthRequest) returns (GetHealthResponse);
```

One-shot health snapshot.

**Response**

| Field | Type | Notes |
| --- | --- | --- |
| `status` | `HealthStatus` | Aggregate |
| `components` | `repeated ComponentHealth` | Only wired components |
| `checked_at` | `Timestamp` | Observation time |

A component that was never contacted is never reported as serving. The
aggregate is the worst component status.

### 2.4 `Ping`

```protobuf
rpc Ping(google.protobuf.Empty) returns (google.protobuf.Empty);
```

Liveness probe. Cheap by contract: no allocation beyond the frame, no I/O.

### 2.5 `Echo`

```protobuf
rpc Echo(EchoRequest) returns (EchoResponse);
```

Round-trip probe used by the cross-language suite.

**Request**

| Field | Type | Notes |
| --- | --- | --- |
| `context` | `RequestContext` | Send a `request_id` to assert echo |
| `payload` | `string` | Returned unchanged |

**Response**

| Field | Type | Notes |
| --- | --- | --- |
| `payload` | `string` | Echoed |
| `request_id` | `string` | Effective id (echoed or server-minted) |
| `processing_micros` | `uint64` | Server processing time |
| `server_version` | `string` | What the client talked to |

### 2.6 `StreamHealth`

```protobuf
rpc StreamHealth(StreamHealthRequest) returns (stream HealthEvent);
```

Server streaming. Verified over both native gRPC and gRPC-Web.

**Request**

| Field | Type | Notes |
| --- | --- | --- |
| `context` | `RequestContext` | |
| `max_events` | `uint32` | Frame cap, clamped to `1..=1000`; `0` = until cancelled |
| `interval_ms` | `uint32` | Delay between frames, clamped to `10..=60000` |

**Frame** — `HealthEvent`:

| Field | Type | Notes |
| --- | --- | --- |
| `status` | `HealthStatus` | Aggregate at the time of the frame |
| `components` | `repeated ComponentHealth` | |
| `observed_at` | `Timestamp` | |
| `sequence` | `uint64` | 1-based, strictly increasing within this stream |

Cancelling the client stream aborts the server task; no frame is buffered for a
cancelled stream.

---

## 3. Push channel (`quant.v1.events`)

### 3.1 Framing

- **One protobuf message per binary WebSocket frame.**
- **No length prefix** — WebSocket framing already delimits messages.
- **Text frames are rejected** with `GoingAway(PROTOCOL_ERROR)`.
- Frames larger than `max_frame_bytes` are rejected.

### 3.1a Authentication at the handshake

The push channel has no header channel from a browser, so the credential may
ride in the subprotocol list (ADR-0013):

```
Sec-WebSocket-Protocol: quant.v1, quant.token.<lowercase hex of the UTF-8 token>
```

| Rule | Detail |
| --- | --- |
| Which entry carries the token | `quant.token.<hex>` only |
| Which entry the server echoes | `quant.v1` — a compile-time constant, and **only** when the client offered it |
| Why hex | RFC 7230 `tchar` excludes base64's `=`, `+`, `/`, `"`, so base64 would be an invalid subprotocol |
| Native clients | May keep using `x-quant-token`; the header takes precedence when both are present |
| Refusal | `401` before the upgrade, so an unauthenticated peer never occupies a session |

A server that echoed the token entry would write the secret into the response
headers and from there into proxy logs and `HAR` captures. The selection is
therefore a constant, and two tests pin it.

### 3.2 Session lifecycle

```
client ──── Hello ─────────────────────────▶ server
client ◀─── Welcome ────────────────────── server
client ◀─── [replayed ServerMessage…] ──── server      (if resume_after > 0)
client ◀─── [live ServerMessage…] ──────── server
client ──── Subscribe / Unsubscribe ─────▶ server
client ──── Ping ─────────────────────────▶ server
client ◀─── Pong ───────────────────────── server
client ◀─── GoingAway ──────────────────── server      (shutdown / overflow)
```

**The first client frame must be `Hello`, within 10 seconds.** Anything else —
including a text frame — ends the session with `PROTOCOL_ERROR`.

`Hello.subscribe` empty → `default_channels()` = `{HEALTH, SYSTEM}`. Unknown
enum values are dropped, not rejected, so a newer client can still connect to
an older server.

### 3.3 `Channel`

| Value | Name | M0 traffic |
| --- | --- | --- |
| 0 | `CHANNEL_UNSPECIFIED` | Never subscribed |
| 1 | `CHANNEL_HEALTH` | Health frames |
| 2 | `CHANNEL_LOG` | Runtime log records |
| 3 | `CHANNEL_MARKET` | Defined, nothing emitted |
| 4 | `CHANNEL_ORDERS` | Defined, nothing emitted |
| 5 | `CHANNEL_SYSTEM` | Lifecycle events |

### 3.4 `CloseReason`

`CLOSE_REASON_SHUTDOWN`, `PROTOCOL_ERROR`, `SUBSCRIBER_OVERFLOW`, `UNAUTHORIZED`.

### 3.5 `ClientMessage`

| Field | Type | Notes |
| --- | --- | --- |
| `request_id` | `string` | Echoed in the matching ack |
| `body` | oneof | `hello` \| `subscribe` \| `unsubscribe` \| `ping` |

`Hello`:

| Field | Type | Notes |
| --- | --- | --- |
| `protocol` | `ProtocolVersion` | |
| `client` | `string` | Blank → `default_client` |
| `subscribe` | `repeated Channel` | Empty → defaults |
| `resume_after` | `uint64` | Last sequence fully processed; `0` = fresh |

`Subscribe` / `Unsubscribe`: `repeated Channel channels`.

`Ping`: empty. Answered with `Pong{server_time}` echoing `request_id`.

### 3.6 `ServerMessage`

| Field | Type | Notes |
| --- | --- | --- |
| `sequence` | `uint64` | 1-based, strictly increasing; the resume cursor |
| `at` | `Timestamp` | |
| `request_id` | `string` | Echo when answering a client request |
| `body` | oneof | `welcome` \| `error` \| `log` \| `market_tick` \| `order_status` \| `health` \| `pong` \| `ack` \| `going_away` |

`Welcome`:

| Field | Type | Notes |
| --- | --- | --- |
| `client` | `string` | |
| `protocol` | `ProtocolVersion` | Negotiated revision |
| `channels` | `repeated Channel` | Actually granted (may be a subset) |
| `connection_id` | `string` | For log correlation |
| `resync_required` | `bool` | True when `resume_after` could not be honoured |
| `replayed_from` | `uint64` | First replayed sequence, `0` when none |

`GoingAway`:

| Field | Type | Notes |
| --- | --- | --- |
| `reason` | `CloseReason` | |
| `message` | `string` | Safe to log |
| `retry_after_ms` | `uint32` | Suggested delay; overrides client backoff |

### 3.7 Replay and resync

The server keeps a bounded journal of recent sequenced messages. Its depth is
`websocket.journal_capacity` (default `512`). It is not the same number as
`websocket.event_buffer`, which bounds one **connected** client's backlog before
it is declared lagged: the journal answers "can a client that went away be
caught up", the buffer answers "how far behind may a client that stayed be".
A journal smaller than the buffer is accepted but warned about, because it
inverts the intent — a reconnecting client would be refused a replay that a
merely-slow live client was allowed to survive.

| Journal state | `resync_required` | `replayed_from` | Client action |
| --- | --- | --- | --- |
| Client is up to date | `false` | `0` | Nothing; live frames continue |
| History held | `false` | First replayed sequence | Apply frames in order |
| History gone | `true` | `0` | Discard cached state, reload |

Replay is best-effort by design. A client that cannot be caught up is told so
rather than silently drifting.

### 3.8 Keepalive and timeouts

| Parameter | Default | Meaning |
| --- | --- | --- |
| `ping_interval` | 30 s | Server → client `Ping` control frame |
| `idle_timeout` | 90 s | Silence after which the session is reaped |
| Handshake budget | 10 s | Time allowed for `Hello` |
| `max_frame_bytes` | 4 MiB | Largest accepted client frame |

A client may also send application-level `Ping` and receives `Pong`; that is
independent of the WebSocket control-frame ping.

---

## 4. Error handling rules

1. **Transport status and platform code are separate.** The gRPC status code is
   what a generic client switches on. The `ErrorCode` rides in
   `grpc-status-details-bin` as an `ErrorDetail` so a Quant client can act on
   the platform taxonomy and show the correlation id.
2. **One `ErrorDetail` shape everywhere.** gRPC detail, negotiation error and
   push-channel error body are the same message.
3. **A `request_id` is always present** on any error the server produced. If the
   client sent none, the server minted one; it is in the error, in the response,
   and in the log.
4. **A dropped socket is not an error.** The session returns why it ended as a
   value, not as a failure; a client disconnect is normal operation.
5. **Errors never carry secrets.** `ErrorDetail.message` is constructed from
   static text and field names; no upstream payload is interpolated into it.

---

## 5. Client conformance checklist

A client is conformant with `quant.v1` when it:

- [ ] sends `ProtocolVersion{1,0}` and handles `compatible = false`;
- [ ] supplies a non-blank `client` identity;
- [ ] sends a `request_id` and logs the one it gets back;
- [ ] treats `open` on the push channel as "Welcome received", not "socket up";
- [ ] resumes with `Hello.resume_after` set to the last **processed** sequence;
- [ ] honours `resync_required` by discarding cached state;
- [ ] honours `GoingAway.retry_after_ms` over its own backoff;
- [ ] switches on `ErrorCode`, not on message text;
- [ ] reads `grpc-status` from the headers *and* the trailer frame, and does not
      treat the HTTP status as the verdict;
- [ ] rejects text frames on the push channel;
- [ ] presents `x-quant-token` on RPCs and `quant.token.<hex>` on the WebSocket
      when it is a browser;
- [ ] never logs a credential.

---

## 6. Versioning policy

| Change | Allowed in `v1`? |
| --- | --- |
| Add a field | Yes |
| Add an enum value | Yes |
| Add an RPC | Yes |
| Rename a field | No — `quant.v2` |
| Change a field number | No |
| Change a field type | No |
| Remove a field | No — reserve the number |
| Change semantics of an existing field | No |

Removed field numbers are `reserved` so they are never reused.

Protocol revision bumps: additive → `minor + 1`; breaking → `major + 1` with a
side-by-side `quant.v2` package.
