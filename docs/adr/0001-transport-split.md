# ADR-0001 — gRPC-Web for requests, WebSocket for push

- Status: Accepted
- Date: 2026-12-07
- Milestone: M0

## Context

The management UI is a browser application. It needs two things the platform
must serve:

1. **Request/response** — identity, health, negotiation, later strategy control
   and backtest submission.
2. **Server-initiated push** — live quotes, order-state changes, runtime logs,
   platform events.

gRPC-Web can do the first, including server streaming. It cannot do the second:
a browser has no way to receive a message that no request asked for.

## Decision

Run **two transports on two ports**, both speaking the same protobuf vocabulary:

- **gRPC-Web on :50051** — unary and server streaming. Shares the listener with
  native gRPC, framed by `tonic-web`.
- **WebSocket on :50052/ws** — bidirectional, protobuf-per-binary-frame,
  sequenced and resumable. Used only for server-initiated push.

## Consequences

### Positive

- Each transport does what it is good at; neither is contorted to cover the
  other's job.
- No protocol probe on a shared port: gRPC-Web is always gRPC-Web, WebSocket is
  always WebSocket.
- The push channel can carry its own semantics — sequencing, replay,
  `GoingAway` — without expressing them as gRPC metadata.

### Negative

- Two listeners to configure, two ports to open in a firewall, two allow-lists.
- Two client implementations in the browser.
- Both must be kept in step with the same `.proto` files.

### Mitigation

- One protobuf tree generates all three languages
  ([ADR-0003](0003-protobuf-single-source.md)); there is no second schema.
- The Vite dev proxy fronts both, so the browser sees one origin and the CORS
  allow-lists stay empty.
- `web/src/api/` keeps the two clients behind separate modules so a change to
  one cannot silently alter the other.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| gRPC-Web only, poll for updates | Polling cannot deliver a log line "now"; latency is the poll interval and load is constant |
| WebSocket for everything | Loses gRPC status codes, deadline propagation and streaming semantics for ordinary calls; reinvents request multiplexing |
| HTTP SSE for push | Server-to-client only; the push channel needs client frames for subscribe/unsubscribe/resume |
| One port, protocol sniffing | Behaviour differs behind proxies; a mis-detection is a hard-to-diagnose failure |
