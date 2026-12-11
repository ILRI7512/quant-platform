import { describe, expect, it } from "vitest";
import { fromBinary } from "@bufbuild/protobuf";

import {
  ClientMessageSchema,
  Channel,
  CloseReason,
  type ClientMessage,
} from "../gen/quant/v1/events_pb";
import { PushChannel } from "./pushChannel";
import {
  applyFatalCallback,
  applyProbeEvidence,
  applyReplayCompleteReport,
  applyWelcomeCallback,
} from "../hooks/usePlatformConnection";
import {
  beginRecovery,
  canConsume,
  confirmRecovery,
  createIntegrityRecord,
  createRecoveryState,
} from "../state/recoveryController";
import type {
  GapInterval,
  RecoveryState,
  RecoveryTicket,
  WelcomeObservation,
} from "../models";
import {
  FakeClock,
  FakeSocket,
  SocketFactory,
  errorFrame,
  gapFrame,
  goingAwayFrame,
  logFrame,
  replayCompleteFrame,
  welcomeFrame,
} from "./testing";
import type { GapObservation } from "./pushChannel";
import type {
  HistoryIncomplete,
  PushEvent,
  StreamFence,
  PushState,
  ResyncRequest,
  TransportLogEntry,
} from "../models";

/** A channel wired to fakes, plus everything a test wants to assert on. */
function harness(
  options: {
    readonly channels?: readonly Channel[];
    readonly pingIntervalMs?: number;
    readonly handshakeTimeoutMs?: number;
    readonly maxResyncAttempts?: number;
    readonly backoff?: { initialMs: number; factor: number; maxMs: number; jitterMs: number };
    readonly freshTicket?: RecoveryTicket;
    /** Per-Welcome application verdicts; omitted entries accept by returning void. */
    readonly welcomeDecisions?: (boolean | void)[];
    /** Optional application verdict per event; omitted entries accept. */
    readonly eventDecisions?: (boolean | void | Promise<boolean | void>)[];
    /** Overrides the event callback entirely, for races and throws. */
    readonly onEvent?: (
      event: PushEvent,
      fence: StreamFence,
    ) => boolean | void | Promise<boolean | void>;
    readonly maxBufferedEvents?: number;
  } = {},
) {
  const clock = new FakeClock();
  const factory = new SocketFactory();
  const events: PushEvent[] = [];
  const log: TransportLogEntry[] = [];
  const states: PushState[] = [];
  const resyncRequests: ResyncRequest[] = [];
  const incomplete: HistoryIncomplete[] = [];
  const fatal: string[] = [];
  const epochs: string[] = [];
  const gaps: GapObservation[] = [];
  const replayCompletes: import("./pushChannel").ReplayCompleteInfo[] = [];
  const welcomes: { welcome: WelcomeObservation; fence: import("../models").TransactionFence }[] = [];
  const freshFailures: { reason: string; fence: import("../models").TransactionFence }[] = [];
  let recovery: RecoveryState | null =
    options.freshTicket === undefined
      ? null
      : createRecoveryState({
          phase: "freshConnecting",
          transportState: "closed",
          pendingRecoveryTxn: true,
          freshChannels: "unverified",
          txnTicket: options.freshTicket,
        });

  const channel = new PushChannel({
    url: "/ws",
    clientId: "web-ui/0.1.0",
    ...(options.channels === undefined ? {} : { channels: options.channels }),
    ...(options.pingIntervalMs === undefined ? {} : { pingIntervalMs: options.pingIntervalMs }),
    ...(options.handshakeTimeoutMs === undefined
      ? {}
      : { handshakeTimeoutMs: options.handshakeTimeoutMs }),
    ...(options.backoff === undefined ? {} : { backoff: options.backoff }),
    ...(options.maxResyncAttempts === undefined
      ? {}
      : { maxResyncAttempts: options.maxResyncAttempts }),
    ...(options.maxBufferedEvents === undefined
      ? {}
      : { maxBufferedEvents: options.maxBufferedEvents }),
    socketFactory: factory.factory,
    scheduler: clock,
    random: () => 0,
    onEvent: (event, fence) => {
      events.push(event);
      if (options.onEvent !== undefined) {
        return options.onEvent(event, fence);
      }
      return options.eventDecisions?.shift();
    },
    onLog: (entry) => log.push(entry),
    onStateChange: (state) => states.push(state),
    onResync: (epoch) => epochs.push(epoch),
    onResynchronisationRequired: (request) => resyncRequests.push(request),
    onHistoryIncomplete: (info) => incomplete.push(info),
    onGap: (gap) => gaps.push(gap),
    onReplayComplete: (info) => replayCompletes.push(info),
    onFatal: (reason) => fatal.push(reason),
    onFreshFailure: (reason, fence) => freshFailures.push({ reason, fence }),
    onWelcome: (welcome, fence) => {
      welcomes.push({ welcome, fence });
      return options.welcomeDecisions?.shift();
    },
    ...(recovery === null
      ? {}
      : {
          readRecoveryState: () => recovery as RecoveryState,
          onStreamOpen: (fence: { readonly streamGen: number }) => {
            recovery = { ...(recovery as RecoveryState), streamGen: fence.streamGen };
          },
        }),
  });

  return {
    channel,
    clock,
    factory,
    events,
    log,
    states,
    resyncRequests,
    incomplete,
    fatal,
    epochs,
    gaps,
    replayCompletes,
    welcomes,
    freshFailures,
  };
}

/** A steady, fully verified controller snapshot bound to one epoch. */
function steadyState(overrides: Partial<RecoveryState> = {}): RecoveryState {
  const epoch = "epoch-b";
  return createRecoveryState({
    phase: "steady",
    transportState: "open",
    streamGen: 4,
    observedEpoch: epoch,
    epochVerified: true,
    finalTicketVerified: true,
    businessState: {
      kind: "valid",
      epoch,
      source: "memory",
      since: null,
      proof: null,
    },
    integrity: createIntegrityRecord({
      kind: "verified",
      epoch,
      source: "welcome",
      recordedAtStreamGen: 4,
    }),
    freshChannels: "verified",
    batch: 2,
    attempt: 1,
    gen: 3,
    ...overrides,
  });
}

/** A Welcome observation with every optional field spelled out. */
function welcomeAt(
  streamGen: number,
  overrides: Partial<WelcomeObservation> = {},
): WelcomeObservation {
  return {
    streamGen,
    epoch: "epoch-b",
    resumeAfter: 0n,
    resyncRequired: false,
    channels: ["SYSTEM", "HEALTH", "LOG"],
    historyComplete: true,
    ...overrides,
  };
}

/**
 * Plays a server that refuses to recover the client's position, once per
 * connection attempt, for `totalMs` of fake time.
 *
 * This is the shape the engine produces when `Hello.resume_after` cannot be
 * bridged: `Welcome{resync_required}` (carrying `sequence == 0`), then
 * `GoingAway{RESYNC_REQUIRED}`, then the transport closes. Driving it here means
 * the retry loop is exercised through the real socket lifecycle rather than
 * asserted on a helper.
 */
function serveRejections(
  factory: SocketFactory,
  clock: FakeClock,
  totalMs: number,
  retryAfterMs = 1_000,
): number {
  let elapsed = 0;
  while (elapsed < totalMs) {
    const socket = factory.latest;
    if (socket.readyState === 0) {
      socket.open();
      socket.deliver(welcomeFrame({ sequence: 0, resyncRequired: true }));
      socket.deliver(
        goingAwayFrame(0, retryAfterMs, CloseReason.RESYNC_REQUIRED),
      );
      socket.drop(1000);
    }
    clock.advance(retryAfterMs);
    elapsed += retryAfterMs;
  }
  return factory.count;
}

function eventMessage(event: PushEvent | undefined): string | null {
  return event?.kind === "log" ? event.entry.message : null;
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
    // Welcome is a control frame and carries no business position. The
    // applied prefix is built only by events 1, 2 and 3.
    factory.latest.deliver(welcomeFrame());
    factory.latest.deliver(logFrame(1, "first"));
    factory.latest.deliver(logFrame(2, "second"));
    factory.latest.deliver(logFrame(3, "third"));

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
    factory.latest.deliver(welcomeFrame());
    for (let sequence = 1; sequence <= 9; sequence += 1) {
      factory.latest.deliver(logFrame(sequence, `frame ${sequence}`));
    }

    factory.latest.drop();
    clock.advance(10);
    // A fresh connection replays from an older point; the client must keep 9.
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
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
    factory.latest.deliver(welcomeFrame());
    factory.latest.deliver(logFrame(1, "engine ready"));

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

describe("PushChannel recovery rejection", () => {
  /** Opens the newest socket and answers its Hello with a refusal. */
  function refuse(socket: FakeSocket): void {
    socket.open();
    socket.deliver(welcomeFrame({ sequence: 0, resyncRequired: true }));
  }

  it("C-11 never reports open when the welcome refuses the recovery", () => {
    const { channel, factory, states } = harness({ pingIntervalMs: 0 });
    channel.connect();

    refuse(factory.latest);

    expect(channel.currentState).toBe("resync_required");
    expect(states).not.toContain("open");
  });

  it("C-12 starts no keepalive and moves no position after a refusal", () => {
    const { channel, clock, factory } = harness({ pingIntervalMs: 100 });
    channel.connect();
    const socket = factory.latest;

    refuse(socket);
    clock.advance(1_000);

    const pings = sentMessages(socket).filter((message) => message.body.case === "ping");
    expect(pings).toHaveLength(0);
    expect(channel.sequence).toBe(0n);
  });

  it("C-13 delivers no business event once the recovery was refused", () => {
    const { channel, factory, events } = harness({ pingIntervalMs: 0 });
    channel.connect();
    const socket = factory.latest;

    refuse(socket);
    // The server may still have frames in flight for the connection it is
    // closing; none of them may reach the application.
    socket.deliver(logFrame(1, "in flight after the refusal"));

    expect(events).toHaveLength(0);
    expect(channel.sequence).toBe(0n);
  });

  it("C-14 treats GoingAway(RESYNC_REQUIRED) as a refusal, not a retry", () => {
    const { channel, clock, factory } = harness({ pingIntervalMs: 0 });
    channel.connect();
    factory.latest.open();

    factory.latest.deliver(goingAwayFrame(0, 1_000, CloseReason.RESYNC_REQUIRED));

    expect(channel.currentState).toBe("resync_required");
    clock.advance(10_000);
    expect(factory.count).toBe(1);
  });

  it("C-15 reports one refusal when Welcome and GoingAway describe the same one", () => {
    const { channel, factory, resyncRequests, clock } = harness({ pingIntervalMs: 0 });
    channel.connect();
    const socket = factory.latest;

    refuse(socket);
    socket.deliver(goingAwayFrame(0, 1_000, CloseReason.RESYNC_REQUIRED));
    socket.drop(1000);
    clock.advance(60_000);

    expect(resyncRequests).toHaveLength(1);
    expect(factory.count).toBe(1);
  });

  it("C-16 resumes with a fresh position instead of the refused one", () => {
    const { channel, factory } = harness({
      pingIntervalMs: 0,
      freshTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
    });
    channel.connect();
    const first = factory.latest;
    first.open();
    first.deliver(welcomeFrame({ epoch: "epoch-a" }));
    for (let sequence = 1; sequence <= 5; sequence += 1) {
      first.deliver(logFrame(sequence, `refused frame ${sequence}`));
    }
    expect(channel.sequence).toBe(5n);

    first.deliver(welcomeFrame({ sequence: 0, epoch: "epoch-a", resyncRequired: true }));

    channel.resumeConsumption();
    const second = factory.latest;
    second.open();

    const [hello] = sentMessages(second);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    // The refused position is not offered again, and the scope proof that went
    // with it is not reused either: a fresh session proves nothing.
    expect(hello.body.value.resumeAfter).toBe(0n);
    expect(hello.body.value.resumeScope).toEqual([]);
    // The epoch is still echoed, so a restarted server is still detectable.
    expect(hello.body.value.epoch).toBe("epoch-a");
  });

  it("C-17 stops retrying once the server refuses to recover the position", () => {
    const { channel, clock, factory, resyncRequests, states } = harness({ pingIntervalMs: 0 });
    channel.connect();

    // One minute of a server that answers every attempt with the same refusal.
    const sockets = serveRejections(factory, clock, 60_000);

    // Reconnecting with the refused position is what turns one rejection into a
    // loop: before the fix this was 61 sockets, one per second.
    expect(sockets).toBe(1);
    expect(channel.currentState).toBe("resync_required");
    expect(states).toEqual(["connecting", "resync_required"]);
    expect(resyncRequests).toHaveLength(1);
    expect(channel.sequence).toBe(0n);
  });

  it("C-18 (transport) does not read a later fresh welcome as proof the application is ready", () => {
    const { channel, factory, events, states } = harness({ pingIntervalMs: 0 });
    channel.connect();
    const socket = factory.latest;

    refuse(socket);
    // A handshake that looks perfectly healthy, replayed on the abandoned
    // socket: success on the wire is not the same as a rebuilt application.
    socket.deliver(welcomeFrame({ sequence: 1 }));

    expect(channel.currentState).toBe("resync_required");
    expect(states).not.toContain("open");
    expect(events).toHaveLength(0);
  });

  it("D-05 opens exactly one generation per socket and ignores the old socket", () => {
    const clock = new FakeClock();
    const factory = new SocketFactory();
    const opened: number[] = [];
    const welcomes: number[] = [];
    let recovery = createRecoveryState({
      phase: "freshConnecting",
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
    });

    const channel = new PushChannel({
      url: "/ws",
      clientId: "web-ui/0.1.0",
      channels: [Channel.HEALTH, Channel.LOG, Channel.SYSTEM],
      socketFactory: factory.factory,
      scheduler: clock,
      random: () => 0,
      readRecoveryState: () => recovery,
      onStreamOpen: (fence) => {
        opened.push(fence.streamGen);
        recovery = { ...recovery, streamGen: fence.streamGen };
      },
      onWelcome: (welcome) => {
        welcomes.push(welcome.streamGen);
      },
    });

    channel.connect();
    expect(channel.currentStreamGen).toBe(1);
    const first = factory.created[0]!;
    first.open();
    first.deliver(welcomeFrame({ epoch: "epoch-a" }));
    for (let sequence = 1; sequence <= 5; sequence += 1) {
      first.deliver(logFrame(sequence, `generation frame ${sequence}`));
    }
    expect(channel.sequence).toBe(5n);
    expect(welcomes).toEqual([1]);

    channel.resumeConsumption();
    expect(channel.currentStreamGen).toBe(2);
    const second = factory.created[1]!;
    second.open();
    second.deliver(welcomeFrame({ sequence: 0, epoch: "epoch-a" }));
    expect(welcomes).toEqual([1, 2]);
    expect(channel.sequence).toBe(0n);

    // A frame from the superseded socket is not consumed at all: no callback,
    // no sequence movement, no epoch adoption.
    first.deliver(welcomeFrame({ sequence: 99, epoch: "epoch-z" }));
    expect(welcomes).toEqual([1, 2]);
    expect(channel.sequence).toBe(0n);
    expect(opened).toEqual([1, 2]);
  });

  it("C-18 (application) stops at awaitingConfirmation after a probe", () => {
    const steady = steadyState();
    const rebuilding = beginRecovery(steady);
    const fence = {
      streamGen: rebuilding.streamGen,
      batch: rebuilding.batch,
      attempt: rebuilding.attempt,
    };

    const awaiting = applyProbeEvidence(rebuilding, fence);

    // The probe is evidence: it freezes the transaction but never confirms it,
    // never advances gen, and never opens the consumption gate.
    expect(awaiting.phase).toBe("awaitingConfirmation");
    expect(awaiting.gen).toBe(steady.gen);
    expect(awaiting.pendingRecoveryTxn).toBe(true);
    expect(canConsume(awaiting, { streamGen: awaiting.streamGen })).toBe(false);

    // Only the explicit confirmation path may move on.
    const confirmed = confirmRecovery(awaiting, fence);
    expect(confirmed.phase).toBe("freshConnecting");
    expect(confirmed.gen).toBe(steady.gen);
  });

  it("does not promote a probe while the Fresh attempt is in rebuildFailed", () => {
    const steady = steadyState();
    const failed: RecoveryState = { ...beginRecovery(steady), phase: "rebuildFailed" };
    const fence = {
      streamGen: failed.streamGen,
      batch: failed.batch,
      attempt: failed.attempt,
    };
    expect(applyProbeEvidence(failed, fence)).toBe(failed);
    expect(applyProbeEvidence(failed, fence).phase).toBe("rebuildFailed");
  });

  it("fatal is terminal for the live stream and ignored from a stale one", () => {
    const steady = steadyState();
    const fatal = applyFatalCallback(steady, { streamGen: steady.streamGen });
    expect(fatal.phase).toBe("fatal");
    expect(fatal.pendingRecoveryTxn).toBe(false);
    expect(canConsume(fatal, { streamGen: fatal.streamGen })).toBe(false);

    const stale = applyFatalCallback(steady, { streamGen: steady.streamGen - 1 });
    expect(stale).toBe(steady);
    expect(stale.phase).toBe("steady");

    const stopped = { ...steady, phase: "stopped" as const };
    expect(applyFatalCallback(stopped, { streamGen: stopped.streamGen })).toBe(stopped);
    expect(applyFatalCallback(fatal, { streamGen: fatal.streamGen })).toBe(fatal);
  });

  it("D-01 discards a probe result from an older attempt", () => {
    const steady = steadyState();
    const rebuilding: RecoveryState = { ...beginRecovery(steady), attempt: 2 };
    const stale = {
      streamGen: rebuilding.streamGen,
      batch: rebuilding.batch,
      attempt: 1,
    };

    expect(applyProbeEvidence(rebuilding, stale)).toBe(rebuilding);
    expect(applyProbeEvidence(rebuilding, stale).phase).toBe("rebuilding");

    const current = { ...stale, attempt: 2 };
    const awaiting = applyProbeEvidence(rebuilding, current);
    expect(awaiting.phase).toBe("awaitingConfirmation");
    expect(awaiting.attempt).toBe(2);
  });

  it("D-04 drops an event from an older stream generation", () => {
    const steady = steadyState();
    expect(canConsume(steady, { streamGen: steady.streamGen - 1 })).toBe(false);
    expect(canConsume(steady, { streamGen: steady.streamGen })).toBe(true);
  });

  it("D-05 drops a Welcome from an older stream generation", () => {
    const steady = steadyState();
    const oldWelcome = welcomeAt(steady.streamGen - 1, {
      epoch: "epoch-a",
      resumeAfter: 9n,
    });
    const result = applyWelcomeCallback(steady, oldWelcome, {
      streamGen: steady.streamGen - 1,
      batch: steady.batch,
      attempt: steady.attempt,
    });

    expect(result.action).toBe("dropped");
    expect(result.state).toBe(steady);
    expect(result.state.phase).toBe("steady");
    expect(result.state.observedEpoch).toBe("epoch-b");
    expect(result.state.streamGen).toBe(steady.streamGen);
  });

  it("D-05 drops a Welcome from an older transaction on the current stream", () => {
    const steady = steadyState();
    const result = applyWelcomeCallback(steady, welcomeAt(steady.streamGen), {
      streamGen: steady.streamGen,
      batch: steady.batch - 1,
      attempt: steady.attempt,
    });

    expect(result.action).toBe("dropped");
    expect(result.state).toBe(steady);
  });

  it("H-15 discards a stale replay report before it can touch integrity", () => {
    const archivedGaps: readonly GapInterval[] = [
      { fromSequence: 10n, toSequence: 20n },
    ];
    const steady = steadyState({
      integrityHistory: [
        { epoch: "epoch-a", gaps: archivedGaps, archivedAtStreamGen: 2 },
      ],
    });
    const newGaps: readonly GapInterval[] = [
      { fromSequence: 50n, toSequence: 60n },
    ];

    const staleStream = applyReplayCompleteReport(steady, {
      epoch: "epoch-a",
      gaps: newGaps,
      fence: {
        streamGen: steady.streamGen - 1,
        batch: steady.batch,
        attempt: steady.attempt,
      },
    });

    expect(staleStream.status).toBe("stale_fence");
    expect(staleStream.state).toBe(steady);
    expect(staleStream.state.integrityHistory).toBe(steady.integrityHistory);
    expect(staleStream.state.integrity?.kind).toBe("verified");

    const staleBatch = applyReplayCompleteReport(steady, {
      epoch: "epoch-b",
      gaps: newGaps,
      fence: {
        streamGen: steady.streamGen,
        batch: steady.batch - 1,
        attempt: steady.attempt,
      },
    });

    expect(staleBatch.status).toBe("stale_fence");
    expect(staleBatch.state).toBe(steady);
    expect(staleBatch.state.integrityHistory).toHaveLength(1);
  });

  it("the first Welcome moves idle to steady and opens consumption", () => {
    const idle = createRecoveryState();
    const result = applyWelcomeCallback(idle, welcomeAt(1, { resumeAfter: 0n }), {
      streamGen: 1,
      batch: 0,
      attempt: 0,
    });

    expect(result.action).toBe("applied");
    expect(result.accept).toBe(true);
    expect(result.state.phase).toBe("steady");
    expect(result.state.streamGen).toBe(1);
    expect(result.state.observedEpoch).toBe("epoch-b");
    expect(canConsume(result.state, { streamGen: 1 })).toBe(true);
  });

  it("a Fresh Welcome commits only after confirmation, then closes at gen plus one", () => {
    const steady = steadyState();
    const rebuilding = beginRecovery(steady);
    const fence = {
      streamGen: rebuilding.streamGen,
      batch: rebuilding.batch,
      attempt: rebuilding.attempt,
    };
    const awaiting = applyProbeEvidence(rebuilding, fence);
    const freshConnecting = confirmRecovery(awaiting, fence);
    expect(freshConnecting.phase).toBe("freshConnecting");

    const result = applyWelcomeCallback(
      freshConnecting,
      welcomeAt(freshConnecting.streamGen, { resumeAfter: 0n }),
      {
        streamGen: freshConnecting.streamGen,
        batch: freshConnecting.batch,
        attempt: freshConnecting.attempt,
      },
    );

    expect(result.action).toBe("committed");
    expect(result.accept).toBe(true);
    expect(result.state.phase).toBe("steady");
    expect(result.state.gen).toBe(steady.gen + 1);
    expect(canConsume(result.state, { streamGen: result.state.streamGen })).toBe(true);
  });

  it("S7 ignores an ordinary Welcome while a transaction is rebuilding", () => {
    const steady = steadyState();
    const rebuilding = beginRecovery(steady);
    const result = applyWelcomeCallback(rebuilding, welcomeAt(rebuilding.streamGen), {
      streamGen: rebuilding.streamGen,
      batch: rebuilding.batch,
      attempt: rebuilding.attempt,
    });

    expect(result.action).toBe("dropped");
    expect(result.accept).toBe(false);
    expect(result.state).toBe(rebuilding);
    expect(result.state.phase).toBe("rebuilding");
  });

  it("S7 keeps the transport closed to consumption when the application refuses a Welcome", () => {
    const factory = new SocketFactory();
    const states: string[] = [];
    let recovery: RecoveryState = createRecoveryState();
    const channel = new PushChannel({
      url: "/ws",
      socketFactory: factory.factory,
      pingIntervalMs: 0,
      readRecoveryState: () => recovery,
      onStateChange: (next) => states.push(next),
      onStreamOpen: (fence) => {
        recovery = { ...recovery, streamGen: fence.streamGen };
      },
      onWelcome: (welcome, fence) => {
        const result = applyWelcomeCallback(recovery, welcome, fence);
        recovery = result.state;
        return result.accept;
      },
    });

    channel.connect();
    const socket = factory.latest;
    socket.open();
    // A transaction is in progress when the transport reconnects on its own.
    recovery = { ...recovery, phase: "rebuilding", batch: 1, attempt: 1 };
    socket.deliver(welcomeFrame({ sequence: 7 }));

    expect(states).not.toContain("open");
    expect(channel.currentState).not.toBe("open");
    expect(channel.sequence).toBe(0n);
    expect(recovery.phase).toBe("rebuilding");
  });

  it("C-19 resumes consumption only after the upper layer confirms", () => {
    const { channel, factory, events } = harness({
      pingIntervalMs: 0,
      freshTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
    });
    channel.connect();
    refuse(factory.latest);
    expect(events).toHaveLength(0);

    channel.resumeConsumption();
    const fresh = factory.latest;
    fresh.open();
    fresh.deliver(welcomeFrame());
    expect(channel.currentState).toBe("open");

    fresh.deliver(logFrame(1, "after the rebuild"));
    expect(events).toHaveLength(1);
    expect(channel.sequence).toBe(1n);
  });

  it("C-21 keeps the epoch-change path distinct from a refusal", () => {
    const { channel, clock, factory, epochs, resyncRequests } = harness({
      pingIntervalMs: 0,
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
    });
    channel.connect();
    const first = factory.latest;
    first.open();
    first.deliver(welcomeFrame({ sequence: 7, epoch: "epoch-a" }));
    first.drop();

    clock.advance(10);
    const second = factory.latest;
    second.open();
    second.deliver(welcomeFrame({ sequence: 0, epoch: "epoch-b" }));

    // The old position was dropped before it could be compared with the new
    // stream, the consumer was told, and the connection stayed usable.
    expect(epochs).toEqual(["epoch-b"]);
    expect(channel.sequence).toBe(0n);
    expect(channel.currentState).toBe("open");
    expect(resyncRequests).toHaveLength(0);
  });

  it("C-22 gives up after the configured number of refused rebuilds", () => {
    const { channel, clock, factory, fatal, resyncRequests } = harness({
      pingIntervalMs: 0,
      maxResyncAttempts: 2,
      freshTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
    });
    channel.connect();

    for (let attempt = 0; attempt < 3; attempt += 1) {
      refuse(factory.latest);
      channel.resumeConsumption();
    }

    expect(channel.currentState).toBe("failed");
    expect(fatal).toHaveLength(1);
    // The first two refusals were reported; the third crossed the bound.
    expect(resyncRequests).toHaveLength(2);

    const sockets = factory.count;
    clock.advance(600_000);
    expect(factory.count).toBe(sockets);
  });

  it("C-23 does not notify when the user closes during a pending resync", () => {
    const { channel, clock, factory, resyncRequests } = harness({ pingIntervalMs: 0 });
    channel.connect();
    refuse(factory.latest);

    channel.close();
    clock.advance(60_000);

    expect(channel.currentState).toBe("closed");
    expect(factory.count).toBe(1);
    expect(resyncRequests).toHaveLength(1);
  });

  it("C-24 still retries a plain GoingAway(SHUTDOWN)", () => {
    const { channel, clock, factory, resyncRequests } = harness({
      pingIntervalMs: 0,
      backoff: { initialMs: 250, factor: 1, maxMs: 250, jitterMs: 0 },
    });
    channel.connect();
    factory.latest.open();

    factory.latest.deliver(goingAwayFrame(0, 250, CloseReason.SHUTDOWN));
    expect(channel.currentState).toBe("reconnecting");
    expect(resyncRequests).toHaveLength(0);

    clock.advance(250);
    expect(factory.count).toBe(2);
  });

  it("C-25 reports incomplete history without treating it as a refusal", () => {
    const { channel, factory, incomplete, resyncRequests } = harness({ pingIntervalMs: 0 });
    channel.connect();
    const socket = factory.latest;
    socket.open();

    socket.deliver(welcomeFrame({ sequence: 1, firstAvailableSequence: 42, historyComplete: false }));

    expect(channel.currentState).toBe("open");
    expect(resyncRequests).toHaveLength(0);
    expect(incomplete).toHaveLength(1);
    expect(incomplete[0]?.firstAvailableSequence).toBe(42n);
    expect(incomplete[0]?.historyComplete).toBe(false);
  });

  it("survives a storm of repeated refusals and closes without extra sockets", () => {
    const { channel, clock, factory, resyncRequests } = harness({ pingIntervalMs: 0 });
    channel.connect();
    const socket = factory.latest;

    refuse(socket);
    for (let repeat = 0; repeat < 5; repeat += 1) {
      socket.deliver(goingAwayFrame(0, 1_000, CloseReason.RESYNC_REQUIRED));
      socket.drop(1000);
    }
    clock.advance(120_000);

    expect(factory.count).toBe(1);
    expect(resyncRequests).toHaveLength(1);
    expect(channel.currentState).toBe("resync_required");
  });

  it("ignores frames from a socket that has been replaced", () => {
    const { channel, factory, states } = harness({
      pingIntervalMs: 0,
      freshTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
    });
    channel.connect();
    const stale = factory.latest;
    refuse(stale);

    channel.resumeConsumption();
    const fresh = factory.latest;
    fresh.open();
    fresh.deliver(welcomeFrame({ sequence: 1 }));
    expect(channel.currentState).toBe("open");

    // A late frame from the abandoned socket must not move the state back.
    stale.deliver(goingAwayFrame(0, 1_000, CloseReason.RESYNC_REQUIRED));
    expect(channel.currentState).toBe("open");
    expect(states.at(-1)).toBe("open");
  });

  it("D-06 consumes the first Event delivered in the same batch as the Fresh Welcome", () => {
    const factory = new SocketFactory();
    const events: PushEvent[] = [];
    const fences: import("../models").TransactionFence[] = [];
    let recovery: RecoveryState = createRecoveryState({
      phase: "freshConnecting",
      transportState: "closed",
      batch: 1,
      attempt: 1,
      gen: 3,
      streamGen: 0,
      observedEpoch: "test-epoch",
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 1, attempt: 1, epoch: "test-epoch" },
      businessState: {
        kind: "stale",
        epoch: "test-epoch",
        source: "memory",
        since: null,
        proof: null,
      },
    });
    const channel = new PushChannel({
      url: "/ws",
      pingIntervalMs: 0,
      socketFactory: factory.factory,
      onEvent: (event) => {
        events.push(event);
      },
      readRecoveryState: () => recovery,
      onStreamOpen: (fence) => {
        recovery = { ...recovery, streamGen: fence.streamGen };
      },
      onWelcome: (welcome, fence) => {
        fences.push(fence);
        const result = applyWelcomeCallback(recovery, welcome, fence);
        recovery = result.state;
        return result.accept;
      },
    });

    channel.resumeConsumption();
    const socket = factory.latest;
    socket.open();
    socket.deliver(welcomeFrame({ epoch: "test-epoch", channels: 5 }));
    // Delivered in the same synchronous batch as the commit, with no yield.
    socket.deliver(logFrame(1, "first frame after the rebuild"));

    expect(fences[0]).toEqual({ streamGen: 1, batch: 1, attempt: 1 });
    expect(channel.currentState).toBe("open");
    expect(events).toHaveLength(1);
    expect(channel.sequence).toBe(1n);
    expect(canConsume(recovery, { streamGen: 1 })).toBe(true);

    const [hello] = sentMessages(socket);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.resumeAfter).toBe(0n);
    expect(hello.body.value.resumeScope).toHaveLength(0);
  });

  it("G-03 freezes the Fresh ticket so a later attempt cannot be borrowed", () => {
    const factory = new SocketFactory();
    const events: PushEvent[] = [];
    const fences: import("../models").TransactionFence[] = [];
    let recovery: RecoveryState = createRecoveryState({
      phase: "freshConnecting",
      transportState: "closed",
      batch: 1,
      attempt: 1,
      gen: 3,
      streamGen: 0,
      observedEpoch: "test-epoch",
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 1, attempt: 1, epoch: "test-epoch" },
      businessState: {
        kind: "stale",
        epoch: "test-epoch",
        source: "memory",
        since: null,
        proof: null,
      },
    });
    const channel = new PushChannel({
      url: "/ws",
      pingIntervalMs: 0,
      socketFactory: factory.factory,
      onEvent: (event) => {
        events.push(event);
      },
      readRecoveryState: () => recovery,
      onStreamOpen: (fence) => {
        recovery = { ...recovery, streamGen: fence.streamGen };
      },
      onWelcome: (welcome, fence) => {
        fences.push(fence);
        const result = applyWelcomeCallback(recovery, welcome, fence);
        recovery = result.state;
        return result.accept;
      },
    });

    channel.resumeConsumption();
    const socket = factory.latest;
    socket.open();
    // The application moved on to a newer attempt while this socket was in flight.
    recovery = {
      ...recovery,
      attempt: 2,
      txnTicket: { batch: 1, attempt: 2, epoch: "test-epoch" },
    };
    socket.deliver(welcomeFrame({ sequence: 1, epoch: "test-epoch", channels: 5 }));

    expect(fences[0]).toEqual({ streamGen: 1, batch: 1, attempt: 1 });
    expect(recovery.phase).toBe("freshConnecting");
    expect(recovery.attempt).toBe(2);
    expect(channel.currentState).not.toBe("open");
    expect(events).toHaveLength(0);
    expect(canConsume(recovery, { streamGen: 1 })).toBe(false);
  });

  it("closes a Fresh handshake that times out without arming a retry", () => {
    const { channel, clock, factory, freshFailures } = harness({
      pingIntervalMs: 0,
      handshakeTimeoutMs: 500,
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
      freshTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
    });
    channel.connect();
    refuse(factory.latest);
    channel.resumeConsumption();
    const fresh = factory.latest;
    fresh.open();

    clock.advance(500);
    expect(freshFailures).toHaveLength(1);
    expect(freshFailures[0]?.fence).toEqual({ streamGen: 2, batch: 1, attempt: 1 });
    expect(channel.currentState).toBe("closed");
    expect(factory.count).toBe(2);

    clock.advance(60_000);
    expect(factory.count).toBe(2);
  });

  it("closes a Fresh connection that drops before Welcome without reconnecting", () => {
    const { channel, clock, factory, freshFailures } = harness({
      pingIntervalMs: 0,
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
      freshTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
    });
    channel.connect();
    refuse(factory.latest);
    channel.resumeConsumption();
    const fresh = factory.latest;
    fresh.open();
    fresh.drop(1006);

    expect(freshFailures).toHaveLength(1);
    expect(channel.currentState).toBe("closed");
    expect(factory.count).toBe(2);

    clock.advance(60_000);
    expect(factory.count).toBe(2);
  });

  it("refuses to open a Fresh socket without a recovery ticket", () => {
    const { channel, factory, log } = harness({ pingIntervalMs: 0 });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ sequence: 1 }));

    channel.resumeConsumption();

    expect(factory.count).toBe(1);
    expect(log.some((entry) => entry.message.includes("no recovery ticket"))).toBe(true);
  });

});

describe("Welcome ordering", () => {
  /**
   * A Fresh connection carrying a position from an older epoch. The application
   * has not yet answered the Welcome, so the timer is the only thing protecting
   * the socket from hanging.
   */
  function primeRefusedFreshWelcome(options: {
    readonly decisions?: (boolean | void)[];
  } = {}) {
    const h = harness({
      pingIntervalMs: 0,
      handshakeTimeoutMs: 500,
      backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
      freshTicket: { batch: 1, attempt: 1, epoch: "epoch-a" },
      welcomeDecisions: options.decisions ?? [false],
    });
    const view = h.channel as unknown as {
      epoch: string;
      applied: bigint;
      received: bigint;
      grantedChannels: readonly Channel[];
    };
    // Authorise a ticket-bound Fresh connection, then give the transport a
    // position from before it: the next Welcome belongs to an older epoch.
    h.channel.resumeConsumption();
    const socket = h.factory.latest;
    view.epoch = "epoch-a";
    view.applied = 7n;
    view.received = 7n;
    view.grantedChannels = [Channel.HEALTH, Channel.LOG];
    socket.open();
    return { ...h, view, socket };
  }

  it("a refused Fresh Welcome changes no epoch, position, grant or resync state", () => {
    const { channel, view, epochs, states, socket } = primeRefusedFreshWelcome();

    socket.deliver(welcomeFrame({ sequence: 9, epoch: "epoch-b", channels: 5 }));

    expect(view.epoch).toBe("epoch-a");
    expect(channel.sequence).toBe(7n);
    expect(view.grantedChannels).toEqual([Channel.HEALTH, Channel.LOG]);
    expect(epochs).toHaveLength(0);
    expect(states).not.toContain("open");
    expect(channel.currentState).not.toBe("open");
  });

  it("a refused Fresh Welcome cannot clear the live handshake timeout", () => {
    const { clock, factory, freshFailures, socket } = primeRefusedFreshWelcome();

    socket.deliver(welcomeFrame({ sequence: 9, epoch: "epoch-b", channels: 5 }));
    // The refused Welcome must not have cancelled the timer: this is the socket
    // the application refused, and it still needs its timeout.
    clock.advance(500);

    expect(freshFailures).toHaveLength(1);
    expect(freshFailures[0]?.reason).toContain("handshake timeout");
    expect(factory.count).toBe(1);
  });

  it("an accepted Fresh Welcome still opens and consumes its first batched Event", () => {
    const { channel, events, factory } = harness({
      pingIntervalMs: 0,
      freshTicket: { batch: 1, attempt: 1, epoch: "test-epoch" },
      welcomeDecisions: [true],
    });

    channel.resumeConsumption();
    const socket = factory.latest;
    socket.open();
    socket.deliver(welcomeFrame({ epoch: "test-epoch", channels: 5 }));
    socket.deliver(logFrame(1, "first frame after the rebuild"));

    expect(channel.currentState).toBe("open");
    expect(events).toHaveLength(1);
    expect(channel.sequence).toBe(1n);
  });

  it("an accepted epoch change still drops the cached position and notifies once", () => {
    const { channel, epochs, factory } = harness({ pingIntervalMs: 0 });
    const view = channel as unknown as {
      epoch: string;
      applied: bigint;
      received: bigint;
      retentionFloor: bigint;
    };
    view.epoch = "epoch-a";
    view.applied = 7n;
    view.received = 7n;

    channel.connect();
    const socket = factory.latest;
    socket.open();
    socket.deliver(welcomeFrame({ epoch: "epoch-b", channels: 5 }));

    expect(epochs).toEqual(["epoch-b"]);
    expect(view.epoch).toBe("epoch-b");
    // A Welcome is a control frame: it cannot carry the new epoch position.
    // The old 7 belonged to the previous process and must be gone.
    expect(channel.sequence).toBe(0n);
    expect(channel.currentState).toBe("open");
  });
});

describe("PushChannel D-30-A continuous application", () => {
  const quick = {
    pingIntervalMs: 0,
    backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
  } as const;

  function openWith(
    h: { readonly channel: PushChannel; readonly factory: SocketFactory },
    welcome = welcomeFrame(),
  ): FakeSocket {
    h.channel.connect();
    const socket = h.factory.latest;
    socket.open();
    socket.deliver(welcome);
    return socket;
  }

  async function flush(): Promise<void> {
    for (let index = 0; index < 8; index += 1) {
      await Promise.resolve();
    }
  }

  it("advances applied only after the callback accepts the event", () => {
    const { channel, factory, events } = harness(quick);
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "first"));
    expect(events).toHaveLength(1);
    expect(channel.appliedSequence).toBe(1n);
    expect(channel.receivedSequence).toBe(1n);
    expect(channel.sequence).toBe(1n);
  });

  it("stops at a hole and applies 2 then 3 when 2 arrives", () => {
    const { channel, factory } = harness(quick);
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "one"));
    socket.deliver(logFrame(3, "three"));
    expect(channel.appliedSequence).toBe(1n);
    expect(channel.receivedSequence).toBe(3n);
    expect(channel.sequence).toBe(1n);

    socket.deliver(logFrame(2, "two"));
    expect(channel.appliedSequence).toBe(3n);
    expect(channel.receivedSequence).toBe(3n);
  });

  it("does not apply the same sequence twice", () => {
    let calls = 0;
    const { channel, factory } = harness({
      ...quick,
      onEvent: () => {
        calls += 1;
        return true;
      },
    });
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "once"));
    socket.deliver(logFrame(1, "duplicate"));
    expect(calls).toBe(1);
    expect(channel.appliedSequence).toBe(1n);
  });

  it("does not advance applied when the callback throws", () => {
    let calls = 0;
    const { channel, factory, fatal } = harness({
      ...quick,
      onEvent: () => {
        calls += 1;
        if (calls === 2) {
          throw new Error("consumer failed");
        }
        return true;
      },
    });
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "accepted"));
    socket.deliver(logFrame(2, "rejected"));
    expect(channel.appliedSequence).toBe(1n);
    expect(channel.currentState).toBe("failed");
    expect(fatal).toHaveLength(1);
  });

  it("does not advance applied while an asynchronous callback is unresolved", async () => {
    let resolve: ((value: boolean | void) => void) | null = null;
    const { channel, factory } = harness({
      ...quick,
      onEvent: () =>
        new Promise<boolean | void>((done) => {
          resolve = done;
        }),
    });
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "pending"));
    expect(channel.appliedSequence).toBe(0n);
    expect(channel.receivedSequence).toBe(1n);

    (resolve as ((value: boolean | void) => void) | null)?.(true);
    await flush();
    expect(channel.appliedSequence).toBe(1n);
  });
});

describe("PushChannel D-30-A resume position", () => {
  const quick = {
    pingIntervalMs: 0,
    backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
  } as const;

  function openWith(
    h: { readonly channel: PushChannel; readonly factory: SocketFactory },
    welcome = welcomeFrame(),
  ): FakeSocket {
    h.channel.connect();
    const socket = h.factory.latest;
    socket.open();
    socket.deliver(welcome);
    return socket;
  }

  it("asks Hello to resume after applied, not after received", () => {
    let calls = 0;
    const { channel, clock, factory } = harness({
      ...quick,
      onEvent: () => {
        calls += 1;
        return calls <= 2;
      },
    });
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "one"));
    socket.deliver(logFrame(2, "two"));
    socket.deliver(logFrame(3, "three"));
    socket.deliver(logFrame(4, "four"));
    expect(channel.appliedSequence).toBe(2n);
    expect(channel.receivedSequence).toBe(4n);
    expect(channel.sequence).toBe(2n);

    socket.drop();
    clock.advance(10);
    const second = factory.latest;
    second.open();
    const [hello] = sentMessages(second);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.resumeAfter).toBe(2n);
  });

  it("uses applied for a Welcome refusal and a RESYNC_REQUIRED request", () => {
    const refused = harness({ ...quick, eventDecisions: [true, true] });
    const first = openWith(refused);
    first.deliver(logFrame(1, "one"));
    first.deliver(logFrame(2, "two"));
    first.deliver(welcomeFrame({ sequence: 0, resyncRequired: true }));
    expect(refused.resyncRequests.at(-1)?.resumeAfter).toBe(2n);

    const away = harness({ ...quick, eventDecisions: [true, true] });
    const second = openWith(away);
    second.deliver(logFrame(1, "one"));
    second.deliver(logFrame(2, "two"));
    second.deliver(goingAwayFrame(0, 100, CloseReason.RESYNC_REQUIRED));
    expect(away.resyncRequests.at(-1)?.resumeAfter).toBe(2n);
  });

  it("sets a Fresh retention floor and continues from the first available event", () => {
    const { channel, factory } = harness({
      ...quick,
      freshTicket: { batch: 1, attempt: 1, epoch: "test-epoch" },
    });
    channel.resumeConsumption();
    const socket = factory.latest;
    socket.open();
    socket.deliver(
      welcomeFrame({
        sequence: 0,
        firstAvailableSequence: 42,
        historyComplete: false,
      }),
    );
    expect(channel.retentionFloorSequence).toBe(41n);
    expect(channel.appliedSequence).toBe(0n);
    expect(channel.sequence).toBe(41n);

    socket.deliver(logFrame(42, "first available"));
    expect(channel.appliedSequence).toBe(42n);
    expect(channel.sequence).toBe(42n);
  });

  it("does not set a retention floor for a complete Fresh history", () => {
    const { channel, factory } = harness({
      ...quick,
      freshTicket: { batch: 1, attempt: 1, epoch: "test-epoch" },
    });
    channel.resumeConsumption();
    const socket = factory.latest;
    socket.open();
    socket.deliver(welcomeFrame({ sequence: 0, historyComplete: true }));
    expect(channel.retentionFloorSequence).toBe(0n);
    expect(channel.sequence).toBe(0n);
    socket.deliver(logFrame(1, "first"));
    expect(channel.appliedSequence).toBe(1n);
  });
});

describe("PushChannel D-30-A consumption and backlog", () => {
  const quick = {
    pingIntervalMs: 0,
    backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
  } as const;

  function openWith(h: { readonly channel: PushChannel; readonly factory: SocketFactory }): FakeSocket {
    h.channel.connect();
    const socket = h.factory.latest;
    socket.open();
    socket.deliver(welcomeFrame());
    return socket;
  }

  it("keeps a refused event pending and retries it without a new frame", () => {
    const { channel, factory, fatal } = harness({
      ...quick,
      eventDecisions: [false, true],
    });
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "held"));
    expect(channel.appliedSequence).toBe(0n);
    expect(channel.currentState).toBe("open");
    expect(fatal).toHaveLength(0);

    channel.resumeDrain();
    expect(channel.appliedSequence).toBe(1n);
  });

  it("drops the socket instead of silently discarding a full backlog", () => {
    const { channel, clock, factory, log } = harness({
      ...quick,
      maxBufferedEvents: 2,
      eventDecisions: [true],
    });
    const socket = openWith({ channel, factory });
    socket.deliver(logFrame(1, "applied"));
    socket.deliver(logFrame(3, "hole"));
    socket.deliver(logFrame(4, "hole"));
    socket.deliver(logFrame(5, "overflow"));

    expect(channel.appliedSequence).toBe(1n);
    expect(channel.currentState).toBe("reconnecting");
    expect(socket.closed).toBe(true);
    expect(log.some((entry) => entry.message.includes("application backlog"))).toBe(true);

    clock.advance(10);
    const second = factory.latest;
    second.open();
    const [hello] = sentMessages(second);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.resumeAfter).toBe(1n);
  });
});

describe("PushChannel D-30-A asynchronous generation isolation", () => {
  const quick = {
    pingIntervalMs: 0,
    backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
  } as const;

  async function flush(): Promise<void> {
    for (let index = 0; index < 8; index += 1) {
      await Promise.resolve();
    }
  }

  it("drops an old drain and lets a new generation apply independently", async () => {
    const resolutions: ((value: boolean | void) => void)[] = [];
    const { channel, clock, factory } = harness({
      ...quick,
      onEvent: () =>
        new Promise<boolean | void>((resolve) => {
          resolutions.push(resolve);
        }),
    });
    channel.connect();
    const first = factory.latest;
    first.open();
    first.deliver(welcomeFrame());
    first.deliver(logFrame(1, "old one"));
    first.deliver(logFrame(2, "old two"));
    expect(resolutions).toHaveLength(1);

    first.drop();
    clock.advance(10);
    const second = factory.latest;
    second.open();
    second.deliver(welcomeFrame());
    second.deliver(logFrame(1, "new one"));
    expect(resolutions).toHaveLength(2);

    resolutions[0]?.(true);
    await flush();
    expect(channel.appliedSequence).toBe(0n);

    // Delivering while the new generation is still draining must not start a
    // second concurrent drain from the old generation's finally block.
    second.deliver(logFrame(2, "new two"));
    expect(resolutions).toHaveLength(2);

    resolutions[1]?.(true);
    await flush();
    expect(channel.appliedSequence).toBe(1n);
    expect(resolutions).toHaveLength(3);

    resolutions[2]?.(true);
    await flush();
    expect(channel.appliedSequence).toBe(2n);
  });

  it("clears an old stream's pending queue before the next stream applies", () => {
    const { channel, clock, factory } = harness({
      ...quick,
      eventDecisions: [false, true, true],
    });
    channel.connect();
    const first = factory.latest;
    first.open();
    first.deliver(welcomeFrame());
    first.deliver(logFrame(1, "held"));
    first.deliver(logFrame(2, "also held"));

    first.drop();
    clock.advance(10);
    const second = factory.latest;
    second.open();
    second.deliver(welcomeFrame());
    second.deliver(logFrame(1, "new one"));
    second.deliver(logFrame(2, "new two"));
    expect(channel.appliedSequence).toBe(2n);
  });

  it("clears the old pending queue when a Fresh rebuild starts", () => {
    const { channel, factory } = harness({
      ...quick,
      eventDecisions: [false, true, true],
    });
    channel.connect();
    const first = factory.latest;
    first.open();
    first.deliver(welcomeFrame());
    first.deliver(logFrame(1, "held"));
    first.deliver(logFrame(2, "also held"));

    channel.reset();
    const second = factory.latest;
    second.open();
    second.deliver(welcomeFrame());
    second.deliver(logFrame(1, "fresh one"));
    second.deliver(logFrame(2, "fresh two"));
    expect(channel.appliedSequence).toBe(2n);
  });

  it("does not let an old asynchronous result write after close", async () => {
    let resolve: ((value: boolean | void) => void) | null = null;
    const { channel, factory } = harness({
      ...quick,
      onEvent: () =>
        new Promise<boolean | void>((done) => {
          resolve = done;
        }),
    });
    channel.connect();
    const socket = factory.latest;
    socket.open();
    socket.deliver(welcomeFrame());
    socket.deliver(logFrame(1, "inflight"));
    expect(channel.appliedSequence).toBe(0n);

    channel.close();
    (resolve as ((value: boolean | void) => void) | null)?.(true);
    await flush();
    expect(channel.appliedSequence).toBe(0n);
    expect(channel.currentState).toBe("closed");
  });
});

describe("PushChannel D-30-A control frames", () => {
  const quick = {
    pingIntervalMs: 0,
    backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
  } as const;

  it("never advances business watermarks from Welcome, Error or GoingAway", () => {
    const welcome = harness(quick);
    welcome.channel.connect();
    const first = welcome.factory.latest;
    first.open();
    first.deliver(welcomeFrame({ sequence: 9 }));
    expect(welcome.channel.appliedSequence).toBe(0n);
    expect(welcome.channel.receivedSequence).toBe(0n);

    const failure = harness(quick);
    failure.channel.connect();
    const second = failure.factory.latest;
    second.open();
    second.deliver(welcomeFrame({ sequence: 9 }));
    second.deliver(errorFrame(9, 1, "server error"));
    expect(failure.channel.appliedSequence).toBe(0n);
    expect(failure.channel.receivedSequence).toBe(0n);

    const away = harness(quick);
    away.channel.connect();
    const third = away.factory.latest;
    third.open();
    third.deliver(welcomeFrame({ sequence: 9 }));
    third.deliver(goingAwayFrame(9, 0, CloseReason.SHUTDOWN));
    expect(away.channel.appliedSequence).toBe(0n);
    expect(away.channel.receivedSequence).toBe(0n);
  });
});

describe("PushChannel B-4 Gap and capability negotiation", () => {
  const quick = {
    pingIntervalMs: 0,
    backoff: { initialMs: 10, factor: 1, maxMs: 10, jitterMs: 0 },
  } as const;

  it("declares gap-frames in Hello", () => {
    const { channel, factory } = harness(quick);
    channel.connect();
    factory.latest.open();
    const [hello] = sentMessages(factory.latest);
    if (hello?.body.case !== "hello") {
      throw new Error("expected Hello");
    }
    expect(hello.body.value.features?.supported).toEqual(["gap-frames"]);
  });

  it("leaves the stream unverified when Welcome carries no features (K-01)", () => {
    const { channel, factory } = harness(quick);
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame());
    expect(channel.currentStreamState).toBe("unverified");
  });

  it("marks a negotiated stream incomplete until ReplayComplete closes it", () => {
    const { channel, factory } = harness(quick);
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ features: ["gap-frames"] }));
    expect(channel.currentStreamState).toBe("incomplete");
    factory.latest.deliver(replayCompleteFrame(0, 0));
    expect(channel.currentStreamState).toBe("complete");
  });

  it("consumes a Gap without applying it or moving either watermark", () => {
    const { channel, factory, events, gaps } = harness(quick);
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ features: ["gap-frames"] }));
    factory.latest.deliver(logFrame(1, "before the hole"));
    expect(channel.appliedSequence).toBe(1n);
    expect(channel.receivedSequence).toBe(1n);

    factory.latest.deliver(gapFrame({ sequence: 2, afterSequence: 1, lostCount: 2 }));

    // The marker is a stream fact, never an applied event: it must not move
    // the resume position, so a reconnect still asks for the last real event.
    expect(gaps).toHaveLength(1);
    expect(gaps[0]?.sequence).toBe(2n);
    expect(gaps[0]?.afterSequence).toBe(1n);
    expect(gaps[0]?.lostCount).toBe(2n);
    expect(channel.appliedSequence).toBe(1n);
    expect(channel.receivedSequence).toBe(1n);
    expect(channel.sequence).toBe(1n);
    expect(channel.currentStreamState).toBe("incomplete");

    // Consumption continues after the hole instead of stalling on it.
    factory.latest.deliver(logFrame(3, "after the hole"));
    expect(events).toHaveLength(2);
    expect(events[1]?.kind).toBe("log");
    expect(eventMessage(events[1])).toBe("quant_engine::test: after the hole");
    expect(channel.appliedSequence).toBe(3n);
    expect(channel.receivedSequence).toBe(3n);
  });

  it("delivers a Gap even when the business prefix has not caught up yet", () => {
    const { channel, factory, events, gaps } = harness(quick);
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ features: ["gap-frames"] }));
    // A hole at 2 arrives before the event at 1 is applied: the report must
    // still reach the application immediately, not wait behind the backlog.
    factory.latest.deliver(gapFrame({ sequence: 2, afterSequence: 1, lostCount: 1 }));
    expect(gaps).toHaveLength(1);
    expect(channel.appliedSequence).toBe(0n);

    factory.latest.deliver(logFrame(1, "delayed"));
    factory.latest.deliver(logFrame(3, "later"));
    expect(events).toHaveLength(2);
    expect(channel.appliedSequence).toBe(3n);
  });

  it("keeps the stream incomplete when ReplayComplete reports contains_gap (D-37)", () => {
    const { channel, factory, replayCompletes } = harness(quick);
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ features: ["gap-frames"] }));
    factory.latest.deliver(gapFrame({ sequence: 2, afterSequence: 1, lostCount: 1 }));
    // A window that provably contains a hole cannot be closed as complete, no
    // matter what it claims about `through` or `replayed`.
    factory.latest.deliver(replayCompleteFrame(3, 3, true));
    expect(replayCompletes).toHaveLength(1);
    expect(replayCompletes[0]?.containsGap).toBe(true);
    expect(channel.currentStreamState).toBe("incomplete");
  });

  it("does not advance the applied prefix across an unresolved Gap when the application refuses (D-34)", () => {
    const { channel, factory } = harness({ ...quick, eventDecisions: [true, false, false] });
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ features: ["gap-frames"] }));
    factory.latest.deliver(logFrame(1, "before"));
    factory.latest.deliver(gapFrame({ sequence: 2, afterSequence: 1, lostCount: 1 }));
    factory.latest.deliver(logFrame(3, "after"));
    expect(channel.appliedSequence).toBe(1n);
    expect(channel.receivedSequence).toBe(3n);
    // The safe resume position never runs past an event the application has
    // refused, so it cannot skip the evidence that the stream is holed.
    expect(channel.sequence).toBe(1n);
  });

  it("reports a duplicate Gap once", () => {
    const { channel, factory, gaps } = harness(quick);
    channel.connect();
    factory.latest.open();
    factory.latest.deliver(welcomeFrame({ features: ["gap-frames"] }));
    const gap = gapFrame({ sequence: 2, afterSequence: 1, lostCount: 1 });
    factory.latest.deliver(gap);
    factory.latest.deliver(gap);
    expect(gaps).toHaveLength(1);
  });
});
