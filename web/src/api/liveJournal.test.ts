/**
 * Live journal-eviction and scope-expansion tests for D-30-D C-27/C-28.
 *
 * These speak to a **real** engine over the real WebSocket and gRPC-Web
 * transports. They are deliberately separate from `live.test.ts`: forcing the
 * journal window closed requires a dedicated engine started with
 * `config/journal-small.toml`, and a plain `npm test` must not depend on that
 * configuration.
 *
 * The dedicated integration stage exports:
 *
 *     QUANT_JOURNAL_TEST=1
 *     QUANT_ENGINE_URL=http://127.0.0.1:50051
 *     QUANT_PUSH_URL=ws://127.0.0.1:50052/ws
 *
 * With the gate absent every test here skips, matching the live suite's
 * convention.
 */

import { create, fromBinary, toBinary } from "@bufbuild/protobuf";
import { describe, expect, it } from "vitest";

import {
  Channel,
  ClientMessageSchema,
  ServerMessageSchema,
  type ClientMessage,
} from "../gen/quant/v1/events_pb";
import { GetHealthRequestSchema } from "../gen/quant/v1/system_pb";
import type { PushEvent, ResyncRequest } from "../models";
import { toBytes } from "./frames";
import {
  PushChannel,
  socketProtocols,
  type SocketLike,
} from "./pushChannel";

/** Base URL of the dedicated engine, e.g. `http://127.0.0.1:50051`. */
const ENGINE = process.env.QUANT_ENGINE_URL ?? "";

/** WebSocket URL of the dedicated push channel. */
const PUSH_URL = process.env.QUANT_PUSH_URL ?? "";

/** Credential for an authenticated engine; absent in the journal stage. */
const TOKEN = process.env.QUANT_AUTH_TOKEN ?? undefined;

const enabled =
  process.env.QUANT_JOURNAL_TEST === "1" && ENGINE !== "" && PUSH_URL !== "";

if (enabled && typeof WebSocket === "undefined") {
  throw new Error(
    "the journal suite needs Node 22+ for a native WebSocket; raise the runtime " +
      "instead of skipping a live test",
  );
}

const describeJournal = enabled ? describe : describe.skip;

// ---------------------------------------------------------------------------
// gRPC-Web helpers
//
// Only what this suite needs: one unary GetHealth call per journal entry. The
// full framing explanation lives in live.test.ts.
// ---------------------------------------------------------------------------

/** Frame flag marking a gRPC-Web trailer block. */
const FLAG_TRAILER = 0x80;

function authHeaders(): Record<string, string> {
  return TOKEN ? { "x-quant-token": TOKEN } : {};
}

function frameData(bytes: Uint8Array): Uint8Array<ArrayBuffer> {
  const framed = new Uint8Array(new ArrayBuffer(5 + bytes.length));
  framed[0] = 0;
  new DataView(framed.buffer).setUint32(1, bytes.length, false);
  framed.set(bytes, 5);
  return framed;
}

/** Extracts `grpc-status` from an in-body trailer frame. */
function trailerStatus(raw: Uint8Array): string | undefined {
  let offset = 0;
  while (offset + 5 <= raw.length) {
    const view = new DataView(raw.buffer, raw.byteOffset + offset);
    const flag = view.getUint8(0);
    const length = view.getUint32(1, false);
    const start = offset + 5;
    const end = start + length;
    if (end > raw.length) {
      return undefined;
    }
    if ((flag & FLAG_TRAILER) !== 0) {
      const text = new TextDecoder().decode(raw.subarray(start, end));
      return /grpc-status:\s*(\d+)/.exec(text)?.[1];
    }
    offset = end;
  }
  return undefined;
}

/** Performs one real GetHealth call and insists that it succeeded. */
async function getHealth(): Promise<void> {
  const response = await fetch(
    `${ENGINE}/quant.v1.system.SystemService/GetHealth`,
    {
      method: "POST",
      headers: {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        ...authHeaders(),
        "x-user-agent": "quant-web-journal-e2e/0.1.0",
      },
      body: frameData(
        toBinary(GetHealthRequestSchema, create(GetHealthRequestSchema, {})),
      ),
    },
  );
  const status =
    response.headers.get("grpc-status") ??
    trailerStatus(new Uint8Array(await response.arrayBuffer()));
  if (status !== "0") {
    throw new Error(`GetHealth failed: grpc-status ${status ?? "missing"}`);
  }
}

// ---------------------------------------------------------------------------
// Push helpers
// ---------------------------------------------------------------------------

let requestCounter = 0;
function nextRequestId(): string {
  requestCounter += 1;
  return `web-journal-e2e-${Date.now()}-${requestCounter}`;
}

function helloMessage(
  channels: readonly Channel[],
  resumeAfter = 0n,
  epoch = "",
  resumeScope: readonly Channel[] = [],
): ClientMessage {
  return create(ClientMessageSchema, {
    requestId: nextRequestId(),
    body: {
      case: "hello",
      value: {
        protocol: { major: 1, minor: 0 },
        client: "web-journal-e2e/0.1.0",
        subscribe: [...channels],
        resumeAfter,
        epoch,
        resumeScope: [...resumeScope],
      } as never,
    },
  });
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Polls a probe until it produces a value, or fails with the timeout label. */
async function until<T>(
  label: string,
  timeoutMs: number,
  probe: () => T | null | Promise<T | null>,
): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  let lastError: unknown;
  while (Date.now() < deadline) {
    try {
      const value = await probe();
      if (value !== null) {
        return value;
      }
    } catch (error) {
      lastError = error;
    }
    await sleep(50);
  }
  const suffix = lastError === undefined ? "" : `: ${String(lastError)}`;
  throw new Error(`timed out waiting for ${label}${suffix}`);
}

async function openSocket(timeoutMs = 5_000): Promise<WebSocket> {
  return await new Promise<WebSocket>((resolve, reject) => {
    const socket = new WebSocket(PUSH_URL, socketProtocols());
    socket.binaryType = "arraybuffer";
    const timer = setTimeout(() => {
      socket.close();
      reject(new Error("socket open timed out"));
    }, timeoutMs);
    socket.onopen = () => {
      clearTimeout(timer);
      socket.onopen = null;
      socket.onerror = null;
      resolve(socket);
    };
    socket.onerror = () => {
      clearTimeout(timer);
      socket.onopen = null;
      socket.onerror = null;
      reject(new Error("socket error before open"));
    };
  });
}

function nextFrame(socket: WebSocket, timeoutMs = 5_000): Promise<Uint8Array> {
  return new Promise<Uint8Array>((resolve, reject) => {
    const timer = setTimeout(() => {
      socket.onmessage = null;
      reject(new Error("WebSocket frame timed out"));
    }, timeoutMs);
    socket.onmessage = (event: MessageEvent) => {
      clearTimeout(timer);
      socket.onmessage = null;
      if (!(event.data instanceof ArrayBuffer)) {
        reject(new Error("expected a binary WebSocket frame"));
        return;
      }
      resolve(new Uint8Array(event.data));
    };
  });
}

/**
 * Reads the Welcome of a brand-new connection.
 *
 * A fresh probe is the only way to ask the server where its retained window
 * starts without mistaking the primary client's cached position for the
 * server's current watermark.
 */
async function readFirstAvailable(): Promise<bigint> {
  const socket = await openSocket();
  try {
    socket.send(
      toBinary(ClientMessageSchema, helloMessage([Channel.LOG])),
    );
    const message = fromBinary(ServerMessageSchema, await nextFrame(socket));
    if (message.body.case !== "welcome") {
      throw new Error(
        `expected Welcome from the fresh probe, got ${message.body.case ?? "no body"}`,
      );
    }
    return message.body.value.firstAvailableSequence;
  } finally {
    socket.close();
  }
}

/** A WebSocket wrapper that records outgoing `Hello` frames. */
class RecordingSocket implements SocketLike {
  public binaryType = "arraybuffer";
  public onopen: (() => void) | null = null;
  public onclose: ((event: { code?: number; reason?: string }) => void) | null =
    null;
  public onerror: ((event: unknown) => void) | null = null;
  public onmessage: ((event: { data: unknown }) => void) | null = null;

  public constructor(
    private readonly socket: WebSocket,
    private readonly record: (bytes: Uint8Array) => void,
  ) {
    socket.binaryType = "arraybuffer";
    socket.onopen = () => {
      this.onopen?.();
    };
    socket.onclose = (event: CloseEvent) => {
      this.onclose?.({ code: event.code, reason: event.reason });
    };
    socket.onerror = (event: Event) => {
      this.onerror?.(event);
    };
    socket.onmessage = (event: MessageEvent) => {
      this.onmessage?.({ data: event.data });
    };
  }

  public get readyState(): number {
    return this.socket.readyState;
  }

  public send(data: ArrayBufferLike | ArrayBufferView): void {
    const bytes = toBytes(data);
    if (bytes !== null) {
      this.record(bytes);
    }
    this.socket.send(data);
  }

  public close(code?: number, reason?: string): void {
    this.socket.close(code, reason);
  }
}

interface RecordingFactory {
  readonly factory: (url: string) => SocketLike;
  readonly count: () => number;
  readonly hellos: ClientMessage[];
}

function recordingFactory(): RecordingFactory {
  const sockets: RecordingSocket[] = [];
  const hellos: ClientMessage[] = [];
  return {
    factory: (url: string) => {
      const socket = new WebSocket(url, socketProtocols());
      const recording = new RecordingSocket(socket, (bytes) => {
        const message = fromBinary(ClientMessageSchema, bytes);
        if (message.body.case === "hello") {
          hellos.push(message);
        }
      });
      sockets.push(recording);
      return recording;
    },
    count: () => sockets.length,
    hellos,
  };
}

async function waitForState(
  channel: PushChannel,
  state: string,
  timeoutMs = 5_000,
): Promise<void> {
  await until(`state ${state}`, timeoutMs, () =>
    channel.currentState === state ? true : null,
  );
}

describeJournal("Web journal eviction and scope expansion (live)", () => {
  it(
    "C-27 refuses a reconnect after the journal evicted the client's position",
    async () => {
      const recorder = recordingFactory();
      const events: PushEvent[] = [];
      const notifications: ResyncRequest[] = [];
      const channel = new PushChannel({
        url: PUSH_URL,
        clientId: "web-journal-e2e/0.1.0",
        channels: [Channel.LOG],
        socketFactory: recorder.factory,
        pingIntervalMs: 0,
        handshakeTimeoutMs: 5_000,
        onEvent: (event) => {
          events.push(event);
        },
        onResynchronisationRequired: (request) => {
          notifications.push(request);
        },
      });

      try {
        channel.connect();
        await waitForState(channel, "open");
        // A Welcome alone produces no event; one real GetHealth writes the
        // audit LOG entry this test needs to observe a consumed position.
        await getHealth();
        await until("a LOG event before closing", 8_000, () =>
          events.some((event) => event.kind === "log") ? true : null,
        );
        const lastSequence = channel.sequence;
        expect(lastSequence).toBeGreaterThan(0n);
        expect(recorder.count()).toBe(1);

        channel.close();
        await waitForState(channel, "closed");

        // Fill the four-frame ring while the client is away. Every successful
        // GetHealth writes one audit LOG entry, so no mock or test-only
        // publisher is needed.
        for (let index = 0; index < 16; index += 1) {
          await getHealth();
        }

        const firstAvailable = await until(
          "the journal to evict the client's position",
          8_000,
          async () => {
            const value = await readFirstAvailable();
            return value > lastSequence + 1n ? value : null;
          },
        );
        expect(firstAvailable).toBeGreaterThan(lastSequence + 1n);

        channel.connect();
        await waitForState(channel, "resync_required");

        expect(notifications).toHaveLength(1);
        expect(recorder.count()).toBe(2);
        // The refusal is terminal for automation: a third socket within this
        // window would be exactly the reconnect loop C-27 exists to stop.
        await sleep(1_200);
        expect(recorder.count()).toBe(2);
        expect(notifications).toHaveLength(1);
      } finally {
        channel.close();
      }
    },
    40_000,
  );

  it(
    "C-28 requires a resync when a wider subscription outgrows the resume scope",
    async () => {
      const recorder = recordingFactory();
      const events: PushEvent[] = [];
      const notifications: ResyncRequest[] = [];
      const channel = new PushChannel({
        url: PUSH_URL,
        clientId: "web-journal-e2e/0.1.0",
        channels: [Channel.LOG],
        socketFactory: recorder.factory,
        pingIntervalMs: 0,
        handshakeTimeoutMs: 5_000,
        onEvent: (event) => {
          events.push(event);
        },
        onResynchronisationRequired: (request) => {
          notifications.push(request);
        },
      });

      try {
        channel.connect();
        await waitForState(channel, "open");
        // A Welcome alone produces no event; one real GetHealth writes the
        // audit LOG entry this test needs to observe a consumed position.
        await getHealth();
        await until("a LOG event before closing", 8_000, () =>
          events.some((event) => event.kind === "log") ? true : null,
        );
        const lastSequence = channel.sequence;
        expect(lastSequence).toBeGreaterThan(0n);
        expect(recorder.count()).toBe(1);

        channel.close();
        await waitForState(channel, "closed");

        // The next Hello must carry the previous grant (LOG) as its resume
        // scope while asking for the expanded set (LOG + HEALTH).
        channel.subscribe([Channel.HEALTH]);
        channel.connect();
        await waitForState(channel, "resync_required");

        expect(notifications).toHaveLength(1);
        expect(recorder.count()).toBe(2);

        const firstHello = recorder.hellos[0];
        const secondHello = recorder.hellos[1];
        if (firstHello?.body.case !== "hello" || secondHello?.body.case !== "hello") {
          throw new Error("the channel did not send two Hello frames");
        }
        expect(firstHello.body.value.resumeAfter).toBe(0n);
        expect(firstHello.body.value.resumeScope).toEqual([]);
        expect(secondHello.body.value.resumeAfter).toBe(lastSequence);
        expect(secondHello.body.value.resumeScope).toEqual([Channel.LOG]);
        expect(secondHello.body.value.subscribe).toEqual([
          Channel.LOG,
          Channel.HEALTH,
        ]);
        expect(secondHello.body.value.resumeScope).not.toEqual(
          secondHello.body.value.subscribe,
        );

        await sleep(1_200);
        expect(recorder.count()).toBe(2);
        expect(notifications).toHaveLength(1);
      } finally {
        channel.close();
      }
    },
    30_000,
  );
});
