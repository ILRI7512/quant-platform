import { describe, expect, it } from "vitest";
import { fromBinary } from "@bufbuild/protobuf";

import {
  ClientMessageSchema,
  Channel,
  type ClientMessage,
} from "../gen/quant/v1/events_pb";
import { PushChannel } from "./pushChannel";
import {
  FakeClock,
  SocketFactory,
  errorFrame,
  goingAwayFrame,
  logFrame,
  welcomeFrame,
} from "./testing";
import type { PushEvent, PushState, TransportLogEntry } from "../models";

/** A channel wired to fakes, plus everything a test wants to assert on. */
function harness(
  options: {
    readonly channels?: readonly Channel[];
    readonly pingIntervalMs?: number;
    readonly handshakeTimeoutMs?: number;
    readonly backoff?: { initialMs: number; factor: number; maxMs: number; jitterMs: number };
  } = {},
) {
  const clock = new FakeClock();
  const factory = new SocketFactory();
  const events: PushEvent[] = [];
  const log: TransportLogEntry[] = [];
  const states: PushState[] = [];

  const channel = new PushChannel({
    url: "/ws",
    clientId: "web-ui/0.1.0",
    ...(options.channels === undefined ? {} : { channels: options.channels }),
    ...(options.pingIntervalMs === undefined ? {} : { pingIntervalMs: options.pingIntervalMs }),
    ...(options.handshakeTimeoutMs === undefined
      ? {}
      : { handshakeTimeoutMs: options.handshakeTimeoutMs }),
    ...(options.backoff === undefined ? {} : { backoff: options.backoff }),
    socketFactory: factory.factory,
    scheduler: clock,
    random: () => 0,
    onEvent: (event) => events.push(event),
    onLog: (entry) => log.push(entry),
    onStateChange: (state) => states.push(state),
  });

  return { channel, clock, factory, events, log, states };
}

/** Decodes every frame the socket received. */
function sentMessages(socket: { sent: Uint8Array[] }): ClientMessage[] {
  return socket.sent.map((bytes) => fromBinary(ClientMessageSchema, bytes));
}

describe("PushChannel handshake", () => {
  it("sends Hello as the very first frame, before anything else", () => {
    const { channel, factory } = harness();
    channel.connect();
    factory.latest.open();

    const [hello] = sentMessages(factory.latest);
    expect(hello?.body.case).toBe("hello");
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.client).toBe("web-ui/0.1.0");
    expect(hello.body.value.protocol?.major).toBe(1);
    expect(hello.body.value.resumeAfter).toBe(0n);
  });

  it("requests the configured channels", () => {
    const { channel, factory } = harness({ channels: [Channel.HEALTH, Channel.ORDERS] });
    channel.connect();
    factory.latest.open();

    const [hello] = sentMessages(factory.latest);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.subscribe).toEqual([Channel.HEALTH, Channel.ORDERS]);
  });

  it("becomes open only after Welcome, not when the socket opens", () => {
    const { channel, factory, states } = harness();
    channel.connect();
    expect(channel.currentState).toBe("connecting");

    factory.latest.open();
    // A socket that is merely open has not yet been accepted by the session.
    expect(channel.currentState).toBe("connecting");

    factory.latest.deliver(welcomeFrame());
    expect(channel.currentState).toBe("open");
    expect(states).toEqual(["connecting", "open"]);
  });

  it("retries when the server never answers the handshake", () => {
    const { channel, clock, factory } = harness({ handshakeTimeoutMs: 1_000 });
    channel.connect();
    factory.latest.open();

    clock.advance(999);
    expect(factory.count).toBe(1);
    clock.advance(1);
    // A half-open socket must be abandoned, not waited on forever. The retry
    // itself is not immediate: it waits out the backoff first.
    expect(factory.count).toBe(1);
    expect(channel.currentState).toBe("reconnecting");
    clock.advance(250);
    expect(factory.count).toBe(2);
  });

  it("reports a protocol error frame and starts over", () => {
    const { channel, clock, factory, log } = harness({ backoff: { initialMs: 100, factor: 2, maxMs: 1_000, jitterMs: 0 } });
    channel.connect();
    const socket = factory.latest;
    socket.open();
    socket.deliver(
      welcomeFrame(),
    );
    socket.deliver(
      // A mismatched revision arrives as Welcome followed by Error.
      { ...logFrame(2, "unused"), body: { case: "error", value: { $typeName: "quant.v1.common.ErrorDetail", code: 3, message: "protocol mismatch", requestId: "", metadata: {} } } },
    );

    expect(log.some((entry) => entry.message.includes("protocol mismatch"))).toBe(true);
    expect(channel.currentState).toBe("reconnecting");
    clock.advance(100);
    expect(factory.count).toBe(2);
  });
});

describe("PushChannel sequence model", () => {
  it("does not advance its position for connection-private control frames", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();

    // S-03: `sequence = 0` marks a control frame. Welcome is the first thing a
    // client sees, and it must not look like "one frame consumed".
    factory.latest.deliver(welcomeFrame({ sequence: 0, epoch: "epoch-a" }));
    expect(channel.sequence).toBe(0n);

    factory.latest.deliver(logFrame(1, "recorded"));
    expect(channel.sequence).toBe(1n);

    // A GoingAway carrying 0 is still a control frame: it must neither move
    // the position forward nor reset it to zero, because that would make the
    // next Hello replay frames the client already applied.
    factory.latest.deliver(goingAwayFrame(0, 10));
    expect(channel.sequence).toBe(1n);

    clock.advance(10);
    factory.latest.open();
    const [hello] = sentMessages(factory.latest);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.resumeAfter).toBe(1n);
  });

  it("does not advance its position for an Error frame", () => {
    const { channel, factory } = harness();
    channel.connect();
    factory.latest.open();

    factory.latest.deliver(welcomeFrame({ sequence: 0, epoch: "epoch-b" }));
    factory.latest.deliver(logFrame(1, "recorded"));
    expect(channel.sequence).toBe(1n);

    // S-02: the `Error` that ends an incompatible-protocol session is a control
    // frame a healthy session never sees. It is the last frame before the
    // server closes, so it must not be read as a consumed position -- a client
    // that counted it would resume past a frame it never applied.
    factory.latest.deliver(errorFrame(0, 3, "protocol 2.0 is not compatible with 1.0"));
    expect(channel.sequence).toBe(1n);
  });
});

describe("PushChannel reconnect", () => {
  it("reconnects after an unexpected drop", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 100, factor: 2, maxMs: 1_000, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());

    factory.latest.drop(1006);
    expect(channel.currentState).toBe("reconnecting");

    clock.advance(100);
    expect(factory.count).toBe(2);
    // The timer fired and opened the socket, but the session is not accepted
    // until Welcome, so the state is "connecting" on the first attempt after a
    // reset. Here the attempt counter is 1, so it reads "reconnecting".
    expect(channel.currentState).toBe("reconnecting");
  });

  it("resumes from the last frame it actually consumed", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 50, factor: 2, maxMs: 500, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 1 }));
    factory.latest.deliver(logFrame(2, "first"));
    factory.latest.deliver(logFrame(3, "second"));

    factory.latest.drop();
    clock.advance(50);
    factory.latest.open();

    const [hello] = sentMessages(factory.latest);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    // Resuming after 3 (not 1, and not 0) is what prevents a replay gap: the
    // client has consumed the log frames, so asking for them again would
    // duplicate records.
    expect(hello.body.value.resumeAfter).toBe(3n);
  });

  it("never moves the resume point backwards", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 5 }));
    factory.latest.deliver(logFrame(9, "ahead"));

    factory.latest.drop();
    clock.advance(10);
    // A fresh connection replays from an older point; the client must keep 9.
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 1 }));
    factory.latest.deliver(logFrame(3, "stale"));

    expect(channel.sequence).toBe(9n);
  });

  it("backs off further on each failed attempt", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 100, factor: 2, maxMs: 1_000, jitterMs: 0 },
    });
    channel.connect();

    // First attempt: drops before Welcome.
    factory.latest.open();
    factory.latest.drop();
    clock.advance(100);
    expect(factory.count).toBe(2);

    // Second attempt: also drops, so the wait must double. The second socket is
    // created by the timer, and it drops when opened.
    factory.latest.open();
    factory.latest.drop();
    clock.advance(199);
    expect(factory.count).toBe(2);
    clock.advance(1);
    expect(factory.count).toBe(3);
  });

  it("resets the backoff once a connection succeeds", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 100, factor: 2, maxMs: 10_000, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.drop();
    clock.advance(100);
    factory.latest.open();
    factory.latest.drop();
    clock.advance(200);
    expect(factory.count).toBe(3);

    // Third attempt succeeds…
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 10 }));
    expect(channel.currentState).toBe("open");

    // …so the next drop starts again from the initial delay, not from 400 ms.
    factory.latest.drop();
    clock.advance(100);
    expect(factory.count).toBe(4);
  });

  it("honours the retry delay the server asks for when going away", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
    factory.latest.deliver(goingAwayFrame(2, 5_000));

    clock.advance(10);
    // The client's own backoff says 10 ms, but the server asked for 5 s; a
    // restarting engine must not be stampeded by eager clients.
    expect(factory.count).toBe(1);
    clock.advance(4_990);
    expect(factory.count).toBe(2);
  });

  it("stops retrying once closed", () => {
    const { channel, clock, factory } = harness({
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
    factory.latest.drop();
    channel.close();

    clock.advance(10_000);
    expect(factory.count).toBe(1);
    expect(channel.currentState).toBe("closed");
  });

  it("is idempotent: a second connect does not open a second socket", () => {
    const { channel, factory } = harness();
    channel.connect();
    channel.connect();
    channel.connect();
    expect(factory.count).toBe(1);
  });
});

describe("PushChannel events", () => {
  it("surfaces log frames as log events", () => {
    const { channel, factory, events } = harness();
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 1 }));
    factory.latest.deliver(logFrame(2, "engine ready"));

    expect(events).toHaveLength(1);
    const [event] = events;
    if (event?.kind !== "log") {
      throw new Error("expected a log event");
    }
    expect(event.entry.message).toContain("engine ready");
    expect(event.entry.source).toBe("websocket");
  });

  it("ignores market and order frames that M0 never emits", () => {
    const { channel, factory, events } = harness();
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 1 }));
    factory.latest.deliver({
      ...logFrame(2, "placeholder"),
      body: {
        case: "marketTick",
        value: {
          $typeName: "quant.v1.events.MarketTick",
          symbol: "EURUSD",
          bid: 1.1,
          ask: 1.2,
          source: "unset",
          synthetic: true,
        },
      },
    });

    // Nothing is emitted for market data in M0, and the connection stays up.
    expect(events).toHaveLength(0);
    expect(channel.currentState).toBe("open");
  });

  it("drops the connection on a frame it cannot decode", () => {
    const { channel, clock, factory, log } = harness({
      backoff: { initialMs: 100, factor: 2, maxMs: 100, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
    factory.latest.deliverRaw(new Uint8Array([0x08, 0xff]));

    expect(log.some((entry) => entry.message.includes("cannot decode"))).toBe(true);
    // A corrupt frame means the stream is untrustworthy: reconnect rather than
    // keep parsing whatever follows.
    expect(channel.currentState).toBe("reconnecting");
    clock.advance(100);
    expect(factory.count).toBe(2);
  });

  it("rejects text frames instead of guessing at them", () => {
    const { channel, clock, factory, log } = harness({
      backoff: { initialMs: 100, factor: 2, maxMs: 100, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
    factory.latest.onmessage?.({ data: "text frame" });

    expect(log.some((entry) => entry.message.includes("non-binary"))).toBe(true);
    expect(channel.currentState).toBe("reconnecting");
    clock.advance(100);
    expect(factory.count).toBe(2);
  });
});

describe("PushChannel subscription changes", () => {
  it("sends Subscribe on an open connection", () => {
    const { channel, factory } = harness({ channels: [Channel.HEALTH] });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());

    channel.subscribe([Channel.ORDERS]);

    const last = sentMessages(factory.latest).at(-1);
    expect(last?.body.case).toBe("subscribe");
    if (last?.body.case !== "subscribe") {
      throw new Error("expected Subscribe");
    }
    expect(last.body.value.channels).toEqual([Channel.ORDERS]);
    expect(channel.channels).toContain(Channel.ORDERS);
  });

  it("carries a new subscription into the next Hello when not yet open", () => {
    const { channel, clock, factory } = harness({
      channels: [Channel.HEALTH],
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();
    factory.latest.drop();

    // Queued while disconnected: it must appear in the next Hello rather than
    // being silently lost with the dead socket.
    channel.subscribe([Channel.ORDERS]);
    clock.advance(10);
    factory.latest.open();

    const [hello] = sentMessages(factory.latest);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.subscribe).toEqual([Channel.HEALTH, Channel.ORDERS]);
  });

  it("sends Unsubscribe for channels it drops", () => {
    const { channel, factory } = harness({ channels: [Channel.HEALTH, Channel.LOG] });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());

    channel.unsubscribe([Channel.LOG]);

    const last = sentMessages(factory.latest).at(-1);
    if (last?.body.case !== "unsubscribe") {
      throw new Error("expected Unsubscribe");
    }
    expect(last.body.value.channels).toEqual([Channel.LOG]);
  });

  it("does nothing when subscribing to a channel it already has", () => {
    const { channel, factory } = harness({ channels: [Channel.HEALTH] });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
    const before = factory.latest.sent.length;

    channel.subscribe([Channel.HEALTH]);
    expect(factory.latest.sent.length).toBe(before);
  });
});

describe("PushChannel keepalive", () => {
  it("pings on the configured interval", () => {
    const { channel, clock, factory } = harness({ pingIntervalMs: 1_000 });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 1 }));

    clock.advance(1_000);
    clock.advance(1_000);

    const pings = sentMessages(factory.latest).filter((message) => message.body.case === "ping");
    expect(pings).toHaveLength(2);
  });

  it("stops pinging once the connection is closed", () => {
    const { channel, clock, factory } = harness({ pingIntervalMs: 100 });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
    channel.close();

    const before = factory.latest.sent.length;
    clock.advance(1_000);
    expect(factory.latest.sent.length).toBe(before);
  });
});
