/**
 * Test doubles for the push channel.
 *
 * A real `WebSocket` and real timers would make the reconnect tests both slow
 * and flaky. These fakes put the clock and the socket under the test's control:
 * time only advances when the test says so, and the socket only does what the
 * test tells it to.
 */

import { create, toBinary } from "@bufbuild/protobuf";

import type { Scheduler, Cancel } from "./retry";
import { toBytes } from "./frames";
import type { SocketLike } from "./pushChannel";
import {
  CloseReason,
  ServerMessageSchema,
  type ServerMessage,
} from "../gen/quant/v1/events_pb";

/** A scheduler whose timers fire only when the test advances time. */
export class FakeClock implements Scheduler {
  private now = 0;
  private nextHandle = 1;
  private readonly timers = new Map<number, { at: number; callback: () => void }>();

  public schedule(callback: () => void, delayMs: number): Cancel {
    const handle = this.nextHandle;
    this.nextHandle += 1;
    this.timers.set(handle, { at: this.now + delayMs, callback });
    return () => {
      this.timers.delete(handle);
    };
  }

  /** Moves time forward, running every timer that becomes due, in order. */
  public advance(ms: number): void {
    const target = this.now + ms;
    // A timer may schedule another timer, so keep draining until nothing is due
    // at or before the target time.
    for (;;) {
      const due = [...this.timers.entries()]
        .filter(([, timer]) => timer.at <= target)
        .sort((a, b) => a[1].at - b[1].at || a[0] - b[0]);
      const next = due[0];
      if (next === undefined) {
        break;
      }
      const [handle, timer] = next;
      this.timers.delete(handle);
      this.now = timer.at;
      timer.callback();
    }
    this.now = target;
  }

  /** Number of timers currently pending. */
  public get pending(): number {
    return this.timers.size;
  }

  /** Current fake time. */
  public get elapsed(): number {
    return this.now;
  }

  /** Drops every pending timer, as a shutdown would. */
  public clear(): void {
    this.timers.clear();
  }
}

/** A socket whose lifecycle the test drives. */
export class FakeSocket implements SocketLike {
  public binaryType = "arraybuffer";
  public readyState = 0;
  public onopen: (() => void) | null = null;
  public onclose: ((event: { code?: number; reason?: string }) => void) | null = null;
  public onerror: ((event: unknown) => void) | null = null;
  public onmessage: ((event: { data: unknown }) => void) | null = null;

  /** Every frame the channel wrote, in order. */
  public readonly sent: Uint8Array[] = [];
  /** Whether `close` was called. */
  public closed = false;
  /** Code passed to `close`. */
  public closeCode: number | undefined;

  public constructor(public readonly url: string) {}

  public send(data: ArrayBufferLike | ArrayBufferView): void {
    if (this.readyState !== 1) {
      throw new Error("socket is not open");
    }
    const bytes = toBytes(data);
    if (bytes === null) {
      throw new Error("send received something that is not bytes");
    }
    this.sent.push(bytes);
  }

  public close(code?: number, _reason?: string): void {
    this.closed = true;
    this.closeCode = code;
    this.readyState = 3;
  }

  /** Simulates the transport coming up. */
  public open(): void {
    this.readyState = 1;
    this.onopen?.();
  }

  /** Simulates the transport dropping. */
  public drop(code = 1006): void {
    this.readyState = 3;
    this.onclose?.({ code });
  }

  /** Delivers one server message. */
  public deliver(message: ServerMessage): void {
    this.readyState = 1;
    this.onmessage?.({ data: toBinary(ServerMessageSchema, message) });
  }

  /** Delivers raw bytes, for the malformed-frame path. */
  public deliverRaw(bytes: Uint8Array): void {
    this.onmessage?.({ data: bytes });
  }
}

/** Records every socket a factory produced, so a test can drive the latest. */
export class SocketFactory {
  public readonly created: FakeSocket[] = [];

  public readonly factory = (url: string): SocketLike => {
    const socket = new FakeSocket(url);
    this.created.push(socket);
    return socket;
  };

  /** The most recently created socket. */
  public get latest(): FakeSocket {
    const socket = this.created[this.created.length - 1];
    if (socket === undefined) {
      throw new Error("no socket was created");
    }
    return socket;
  }

  /** Number of connection attempts so far. */
  public get count(): number {
    return this.created.length;
  }
}

/** Builds a `ServerMessage` carrying a `Welcome`. */
export function welcomeFrame(options: {
  readonly sequence?: number;
  readonly channels?: number;
  readonly resyncRequired?: boolean;
  readonly epoch?: string;
  readonly firstAvailableSequence?: number;
  readonly historyComplete?: boolean;
  /** Capabilities echoed in Welcome.features; omitted keeps a pre-B-4 server. */
  readonly features?: readonly string[];
} = {}): ServerMessage {
  return create(ServerMessageSchema, {
    // Welcome is a control frame: its sequence never advances business
    // watermarks, so the default mirror is zero rather than the first event.
    sequence: BigInt(options.sequence ?? 0),
    requestId: "",
    body: {
      case: "welcome",
      value: {
        $typeName: "quant.v1.events.Welcome",
        client: "web-ui/0.1.0",
        protocol: { $typeName: "quant.v1.common.ProtocolVersion", major: 1, minor: 0 },
        channels: Array.from({ length: options.channels ?? 3 }, (_, index) => index + 1),
        connectionId: "conn-1",
        resyncRequired: options.resyncRequired ?? false,
        replayedFrom: 0n,
        epoch: options.epoch ?? "test-epoch",
        firstAvailableSequence: BigInt(options.firstAvailableSequence ?? 1),
        historyComplete: options.historyComplete ?? true,
        ...(options.features === undefined
          ? {}
          : {
              features: {
                $typeName: "quant.v1.events.Features",
                supported: [...options.features],
              },
            }),
      },
    },
  });
}

/** Builds a `ServerMessage` carrying a `Gap`. */
export function gapFrame(options: {
  readonly sequence: number;
  readonly afterSequence?: number;
  readonly lostCount?: number;
}): ServerMessage {
  return create(ServerMessageSchema, {
    sequence: BigInt(options.sequence),
    requestId: "",
    body: {
      case: "gap",
      value: {
        $typeName: "quant.v1.events.Gap",
        afterSequence: BigInt(options.afterSequence ?? 0),
        lostCount: BigInt(options.lostCount ?? 1),
      },
    },
  });
}

/** Builds a `ServerMessage` carrying a `ReplayComplete`. */
export function replayCompleteFrame(
  through: number,
  replayed: number,
  containsGap = false,
): ServerMessage {
  return create(ServerMessageSchema, {
    sequence: 0n,
    requestId: "",
    body: {
      case: "replayComplete",
      value: {
        $typeName: "quant.v1.events.ReplayComplete",
        through: BigInt(through),
        replayed: BigInt(replayed),
        containsGap,
      },
    },
  });
}

/** Builds a `ServerMessage` carrying a `LogRecord`. */
export function logFrame(sequence: number, message: string): ServerMessage {
  return create(ServerMessageSchema, {
    sequence: BigInt(sequence),
    requestId: "",
    body: {
      case: "log",
      value: {
        $typeName: "quant.v1.events.LogRecord",
        level: "INFO",
        target: "quant_engine::test",
        message,
        requestId: "",
        fields: {},
      },
    },
  });
}

/** Builds a `ServerMessage` carrying `ErrorDetail`. */
export function errorFrame(sequence: number, code: number, message: string): ServerMessage {
  return create(ServerMessageSchema, {
    sequence: BigInt(sequence),
    requestId: "",
    body: {
      case: "error",
      value: {
        $typeName: "quant.v1.common.ErrorDetail",
        code,
        message,
        requestId: "",
        metadata: {},
      },
    },
  });
}

/**
 * Builds a `ServerMessage` carrying `GoingAway`.
 *
 * `reason` defaults to `CLOSE_REASON_SHUTDOWN`, so every test written before the
 * recovery-rejection cases keeps the meaning it was written with. `retryAfterMs`
 * is advisory only: the protocol calls it a suggested delay, not an instruction.
 */
export function goingAwayFrame(
  sequence: number,
  retryAfterMs: number,
  reason: CloseReason = CloseReason.SHUTDOWN,
  message = "server is shutting down",
): ServerMessage {
  return create(ServerMessageSchema, {
    sequence: BigInt(sequence),
    requestId: "",
    body: {
      case: "goingAway",
      value: {
        $typeName: "quant.v1.events.GoingAway",
        reason,
        message,
        retryAfterMs,
      },
    },
  });
}
