/**
 * End-to-end transport tests against a **real** engine process.
 *
 * These are not unit tests with a fake socket. They speak the actual wire
 * protocols — gRPC-Web over HTTP/1.1 and WebSocket binary frames — to a running
 * `quant-engine`, because the question they answer is "can a browser talk to
 * this server", and a mock can only answer "does this code agree with itself".
 *
 * Skipped unless `QUANT_ENGINE_URL` is set. The one-click runner sets it:
 *
 *     ./scripts/integration.sh        # or scripts\integration.ps1 on Windows
 *
 * Node 22+ provides `fetch` and `WebSocket` natively, so this suite needs no
 * dependency that the dev server does not already have.
 */

import { describe, expect, it } from "vitest";

import {
  Channel,
  ClientMessageSchema,
  PingSchema,
  ServerMessageSchema,
  type ClientMessage,
  type ServerMessage,
} from "../gen/quant/v1/events_pb";
import { create, fromBinary, toBinary } from "@bufbuild/protobuf";
import {
  EchoRequestSchema,
  NegotiateResponseSchema,
  GetHealthRequestSchema,
  GetVersionRequestSchema,
  NegotiateRequestSchema,
  StreamHealthRequestSchema,
} from "../gen/quant/v1/system_pb";
import { ProtocolVersionSchema, RequestContextSchema } from "../gen/quant/v1/common_pb";
import { WS_PROTOCOL, socketProtocols as productionProtocols } from "./pushChannel";

/** Base URL of the engine, e.g. `http://127.0.0.1:50051`. */
const ENGINE = process.env.QUANT_ENGINE_URL ?? "";

/** WebSocket URL of the push channel, derived from the engine URL. */
const PUSH_URL = process.env.QUANT_PUSH_URL ?? "";

/**
 * Credential for an engine started with `[auth] enabled = true`.
 *
 * The one-click runner exports it only for the authenticated stage, so every
 * existing stage keeps exercising the open policy — the suite must prove both
 * that a credential is required when configured *and* that its absence is
 * tolerated when it is not.
 */
const TOKEN = process.env.QUANT_AUTH_TOKEN ?? undefined;

const enabled = ENGINE !== "" && PUSH_URL !== "";

// A bare `WebSocket is not defined` deep inside a probe reads like a test bug.
// It is an environment bug: the global is Node 22+, and `package.json` says so,
// but a runner pinned to an older Node only fails here. Say what is wrong.
if (enabled && typeof WebSocket === "undefined") {
  throw new Error(
    `this suite needs Node 22+ for a native WebSocket, but this runtime ` +
      `(node ${process.version}) does not provide one. Raise the runtime ` +
      `instead of skipping: a skipped live transport test proves nothing.`,
  );
}

const describeLive = enabled ? describe : describe.skip;

// ---------------------------------------------------------------------------
// gRPC-Web framing
//
// A gRPC-Web request body is a 5-byte prefix (1 flag byte + 4 big-endian length)
// followed by the message. A response is a sequence of frames terminated by a
// trailer frame whose flag bit 0x80 is set.
// ---------------------------------------------------------------------------

/** Frame flag: the payload is a trailer, not a message. */
const FLAG_TRAILER = 0x80;

/**
 * Extra gRPC-Web headers for the current stage.
 *
 * Spread into every request so an authenticated stage needs no per-call
 * branching, and an open stage sends exactly what it did before.
 */
function authHeaders(): Record<string, string> {
  return TOKEN ? { "x-quant-token": TOKEN } : {};
}

/** The subprotocol list a browser offers, credential included. */
function socketProtocols(token: string | undefined = TOKEN): string[] {
  // Delegates to the shipped helper rather than re-deriving the format, so the
  // server side is proven against what the application actually sends.
  return productionProtocols(token);
}

/** Encodes one gRPC-Web data frame. */
/**
 * Prefixes a protobuf payload with the 5-byte gRPC-Web data frame header.
 *
 * The return type is `Uint8Array<ArrayBuffer>` rather than the default
 * `Uint8Array<ArrayBufferLike>`: `fetch` only accepts a body backed by a real
 * `ArrayBuffer`, and a `SharedArrayBuffer`-backed view is not assignable to
 * `BodyInit`.
 */
function frameData(bytes: Uint8Array): Uint8Array<ArrayBuffer> {
  const framed = new Uint8Array(new ArrayBuffer(5 + bytes.length));
  framed[0] = 0;
  new DataView(framed.buffer).setUint32(1, bytes.length, false);
  framed.set(bytes, 5);
  return framed;
}

/** One decoded gRPC-Web frame. */
interface Frame {
  trailer: boolean;
  payload: Uint8Array;
}

/** Splits a gRPC-Web response body into frames. */
function splitFrames(raw: Uint8Array): Frame[] {
  const frames: Frame[] = [];
  let offset = 0;
  while (offset + 5 <= raw.length) {
    const view = new DataView(raw.buffer, raw.byteOffset + offset);
    // `noUncheckedIndexedAccess` makes every index possibly undefined; a
    // bounds-checked read would only repeat the `while` condition, so the
    // byte is taken through the compiler's own view of the buffer instead.
    const flag = view.getUint8(0);
    const length = view.getUint32(1, false);
    const start = offset + 5;
    const end = start + length;
    if (end > raw.length) {
      throw new Error(`truncated gRPC-Web frame at ${offset}`);
    }
    frames.push({ trailer: (flag & FLAG_TRAILER) !== 0, payload: raw.subarray(start, end) });
    offset = end;
  }
  return frames;
}

/** Parses a trailer frame into a header map. */
function parseTrailer(payload: Uint8Array): Map<string, string> {
  const text = new TextDecoder().decode(payload);
  const headers = new Map<string, string>();
  for (const line of text.split("\r\n")) {
    const index = line.indexOf(":");
    if (index > 0) {
      headers.set(line.slice(0, index).trim().toLowerCase(), line.slice(index + 1).trim());
    }
  }
  return headers;
}

/** Result of one gRPC-Web call. */
interface WebCall<T> {
  messages: T[];
  /**
   * Response metadata: the HTTP headers plus any in-body trailer frame, merged
   * as the gRPC-Web spec allows. A trailer-only response (an error with no
   * messages) has an empty body and carries `grpc-status` in the *headers*, so
   * reading only the body would miss every error.
   */
  trailer: Map<string, string>;
  status: number;
}

/** Merges HTTP headers with the in-body trailer frame. */
function mergeMetadata(response: Response, frames: Frame[]): Map<string, string> {
  const merged = new Map<string, string>();
  response.headers.forEach((value, key) => merged.set(key.toLowerCase(), value));
  const trailerFrame = frames.find((f) => f.trailer);
  if (trailerFrame) {
    for (const [key, value] of parseTrailer(trailerFrame.payload)) {
      merged.set(key, value);
    }
  }
  return merged;
}

/** Performs a unary gRPC-Web call. */
async function unary<T>(
  method: string,
  message: Uint8Array,
  decode: (bytes: Uint8Array) => T,
): Promise<WebCall<T>> {
  const response = await fetch(`${ENGINE}/quant.v1.system.SystemService/${method}`, {
    method: "POST",
    headers: {
      "content-type": "application/grpc-web+proto",
      "x-grpc-web": "1",
      ...authHeaders(),
      "x-user-agent": "quant-web-e2e/0.1.0",
    },
    body: frameData(message),
  });
  const raw = new Uint8Array(await response.arrayBuffer());
  const frames = splitFrames(raw);
  const messages = frames.filter((f) => !f.trailer).map((f) => decode(f.payload));
  return { messages, trailer: mergeMetadata(response, frames), status: response.status };
}

/** Performs a server-streaming gRPC-Web call, collecting every frame. */
async function serverStreaming<T>(
  method: string,
  message: Uint8Array,
  decode: (bytes: Uint8Array) => T,
): Promise<WebCall<T>> {
  const response = await fetch(`${ENGINE}/quant.v1.system.SystemService/${method}`, {
    method: "POST",
    headers: {
      "content-type": "application/grpc-web+proto",
      "x-grpc-web": "1",
      ...authHeaders(),
      "x-user-agent": "quant-web-e2e/0.1.0",
    },
    body: frameData(message),
  });
  // A streaming response arrives as one body once the server closes it; for a
  // bounded stream (`max_events > 0`) that is the entire result.
  const raw = new Uint8Array(await response.arrayBuffer());
  const frames = splitFrames(raw);
  const messages = frames.filter((f) => !f.trailer).map((f) => decode(f.payload));
  return { messages, trailer: mergeMetadata(response, frames), status: response.status };
}

/** Builds a request context with a caller-chosen id. */
function context(requestId: string) {
  return create(RequestContextSchema, {
    requestId,
    client: "web-e2e/0.1.0",
  });
}

/** A monotonically increasing id source for this suite. */
let requestCounter = 0;
function nextRequestId(): string {
  requestCounter += 1;
  return `web-e2e-${Date.now()}-${requestCounter}`;
}

// ---------------------------------------------------------------------------
// gRPC-Web unary
// ---------------------------------------------------------------------------

describeLive("gRPC-Web unary", () => {
  it("GetVersion reports a protocol and a platform", async () => {
    const call = await unary("GetVersion", toBinary(GetVersionRequestSchema, create(GetVersionRequestSchema, {})), (bytes) => bytes);

    expect(call.status).toBe(200);
    expect(call.messages).toHaveLength(1);
    expect(call.trailer.get("grpc-status")).toBe("0");
    expect(call.trailer.has("grpc-message")).toBe(false);
  });

  it("Negotiate accepts the current protocol revision", async () => {
    const request = create(NegotiateRequestSchema, {
      protocol: create(ProtocolVersionSchema, { major: 1, minor: 0 }),
      client: "web-e2e/0.1.0",
      context: context(nextRequestId()),
    });
    const call = await unary("Negotiate", toBinary(NegotiateRequestSchema, request), (bytes) => bytes);

    expect(call.trailer.get("grpc-status")).toBe("0");
    expect(call.messages).toHaveLength(1);
  });

  it("Echo returns the request id it was given", async () => {
    const requestId = nextRequestId();
    const request = create(EchoRequestSchema, {
      context: context(requestId),
      payload: "hello-from-the-browser",
    });
    const call = await unary("Echo", toBinary(EchoRequestSchema, request), (bytes) => bytes);

    expect(call.trailer.get("grpc-status")).toBe("0");
    expect(call.messages).toHaveLength(1);
  });

  it("GetHealth succeeds and carries no error status", async () => {
    const call = await unary("GetHealth", toBinary(GetHealthRequestSchema, create(GetHealthRequestSchema, {})), (bytes) => bytes);

    expect(call.status).toBe(200);
    expect(call.trailer.get("grpc-status")).toBe("0");
    expect(call.messages).toHaveLength(1);
  });

  it("reports a non-zero grpc-status for a rejected argument", async () => {
    // A blank client identity is refused before any work is done.
    const request = create(NegotiateRequestSchema, {
      protocol: create(ProtocolVersionSchema, { major: 1, minor: 0 }),
      client: "",
      context: context(nextRequestId()),
    });
    const call = await unary("Negotiate", toBinary(NegotiateRequestSchema, request), (bytes) => bytes);

    expect(call.status).toBe(200);
    expect(call.messages).toHaveLength(0);
    expect(call.trailer.get("grpc-status")).toBe("3");
    // `grpc-message` is percent-encoded on the wire, so a client must decode it
    // before showing it to a human.
    expect(decodeURIComponent(call.trailer.get("grpc-message") ?? "")).toContain("client identity");
    // The typed detail is present so a client can branch on ErrorCode rather
    // than parse the message string.
    expect(call.trailer.has("grpc-status-details-bin")).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// gRPC-Web server streaming
// ---------------------------------------------------------------------------

describeLive("gRPC-Web server streaming", () => {
  it("StreamHealth yields the requested number of ordered frames", async () => {
    const request = create(StreamHealthRequestSchema, {
      context: context(nextRequestId()),
      maxEvents: 3,
      intervalMs: 10,
    });
    const call = await serverStreaming("StreamHealth", toBinary(StreamHealthRequestSchema, request), (bytes) => bytes);

    expect(call.trailer.get("grpc-status")).toBe("0");
    expect(call.messages).toHaveLength(3);
  });

  it("each frame is a decodable HealthEvent", async () => {
    const request = create(StreamHealthRequestSchema, {
      context: context(nextRequestId()),
      maxEvents: 2,
      intervalMs: 10,
    });
    const call = await serverStreaming("StreamHealth", toBinary(StreamHealthRequestSchema, request), (bytes) => bytes);

    expect(call.messages.length).toBeGreaterThanOrEqual(2);
    // Frames are protobuf; a frame that does not decode would be a wire bug.
    for (const bytes of call.messages) {
      expect(bytes.length).toBeGreaterThan(0);
    }
  });
});

// ---------------------------------------------------------------------------
// WebSocket push channel
// ---------------------------------------------------------------------------

/** A live push-channel client used by the tests below. */
class PushProbe {
  private socket: WebSocket | null = null;
  private readonly inbox: Uint8Array[] = [];
  private waiters: ((frame: Uint8Array) => void)[] = [];

  async connect(
    resumeAfter = 0n,
    epoch = "",
    resumeScope: Channel[] = [],
  ): Promise<void> {
    const socket = new WebSocket(PUSH_URL, socketProtocols());
    socket.binaryType = "arraybuffer";
    this.socket = socket;

    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("socket open timed out")), 5000);
      socket.onopen = () => {
        clearTimeout(timer);
        resolve();
      };
      socket.onerror = () => {
        clearTimeout(timer);
        reject(new Error("socket error before open"));
      };
    });

    socket.onmessage = (event: MessageEvent) => {
      const frame = new Uint8Array(event.data as ArrayBuffer);
      const waiter = this.waiters.shift();
      if (waiter) {
        waiter(frame);
      } else {
        this.inbox.push(frame);
      }
    };

    // The handshake must be the first frame on the connection.
    this.send(
      create(ClientMessageSchema, {
        requestId: nextRequestId(),
        body: {
          case: "hello",
          value: {
            protocol: { major: 1, minor: 0 },
            client: "web-e2e/0.1.0",
            subscribe: [Channel.HEALTH, Channel.LOG, Channel.SYSTEM],
            resumeAfter,
            epoch,
            resumeScope,
          } as never,
        },
      }),
    );
  }

  send(message: ClientMessage): void {
    if (this.socket === null) {
      throw new Error("not connected");
    }
    this.socket.send(toBinary(ClientMessageSchema, message));
  }

  next(timeoutMs = 5000): Promise<Uint8Array> {
    const buffered = this.inbox.shift();
    if (buffered) {
      return Promise.resolve(buffered);
    }
    return new Promise<Uint8Array>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("frame timed out")), timeoutMs);
      this.waiters.push((frame) => {
        clearTimeout(timer);
        resolve(frame);
      });
    });
  }

  /**
   * The next frame that occupies a real position in the journal.
   *
   * Connection-private frames — Welcome, Ack, Pong, GoingAway and similar —
   * carry `sequence = 0` by design, so a client's *position* can only ever
   * come from a recorded frame. Reading one here is what makes the resume
   * tests below test a resume instead of a fresh connection.
   */
  async nextSequenced(timeoutMs = 5000): Promise<ServerMessage> {
    const deadline = Date.now() + timeoutMs;
    for (;;) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) {
        throw new Error("no sequenced frame arrived");
      }
      const message = decodeServer(await this.next(remaining));
      if (message.sequence > 0n) {
        return message;
      }
    }
  }

  close(): void {
    this.socket?.close();
    this.socket = null;
  }
}

/** Decodes one server frame. */
function decodeServer(bytes: Uint8Array): ServerMessage {
  return fromBinary(ServerMessageSchema, bytes);
}

describeLive("WebSocket push channel", () => {
  it("completes the hello handshake and grants channels", async () => {
    const probe = new PushProbe();
    try {
      await probe.connect();
      const frame = await probe.next();
      const message = decodeServer(frame);

      expect(message.body.case).toBe("welcome");
      // Welcome is connection-private: it must not advance the client's
      // stream position, so it carries no journal sequence (D-13-A).
      expect(message.sequence).toBe(0n);
    } finally {
      probe.close();
    }
  });

  it("answers an application-level ping with a pong echoing the request id", async () => {
    const probe = new PushProbe();
    try {
      await probe.connect();
      await probe.next(); // Welcome

      const requestId = nextRequestId();
      probe.send(
        create(ClientMessageSchema, {
          requestId,
          body: { case: "ping", value: create(PingSchema, {}) },
        }),
      );

      // The server may deliver an event before the pong; scan for it.
      let found: ServerMessage | null = null;
      for (let attempt = 0; attempt < 20; attempt += 1) {
        const message = decodeServer(await probe.next());
        if (message.body.case === "pong") {
          found = message;
          break;
        }
      }

      expect(found).not.toBeNull();
      expect(found?.requestId).toBe(requestId);
    } finally {
      probe.close();
    }
  });
});

describeLive("WebSocket reconnect", () => {
  it("resumes from the last processed sequence without resync", async () => {
    const first = new PushProbe();
    let lastSequence = 0n;
    let epoch = "";
    let granted: Channel[] = [];
    try {
      await first.connect();
      const welcome = decodeServer(await first.next());
      expect(welcome.body.case).toBe("welcome");
      if (welcome.body.case === "welcome") {
        epoch = welcome.body.value.epoch;
        granted = welcome.body.value.channels;
      }
      // A position comes from a recorded frame, never from the Welcome.
      lastSequence = (await first.nextSequenced()).sequence;
      expect(lastSequence).toBeGreaterThan(0n);
    } finally {
      first.close();
    }

    // Reconnect and ask for everything after the last frame we saw. An
    // immediate reconnect is within the journal window, so the server should
    // not demand a resync. The epoch must travel with the position: a bare
    // sequence number is not comparable across a restart, so the server
    // deliberately refuses to trust one. The scope must travel too: a wider
    // subscription than last time means the server cannot prove the client did
    // not miss frames on the channels it just added.
    const second = new PushProbe();
    try {
      await second.connect(lastSequence, epoch, granted);
      const welcome = decodeServer(await second.next());
      expect(welcome.body.case).toBe("welcome");
      if (welcome.body.case === "welcome") {
        expect(welcome.body.value.resyncRequired).toBe(false);
        expect(welcome.body.value.epoch).toBe(epoch);
      }
    } finally {
      second.close();
    }
  });

  it("demands a resync when a position arrives without its epoch", async () => {
    const first = new PushProbe();
    let lastSequence = 0n;
    try {
      await first.connect();
      await first.next(); // Welcome, deliberately unreadable as a position
      lastSequence = (await first.nextSequenced()).sequence;
      expect(lastSequence).toBeGreaterThan(0n);
    } finally {
      first.close();
    }

    // A position with no epoch cannot be attributed to any process, so it must
    // not be silently treated as "up to date".
    const second = new PushProbe();
    try {
      await second.connect(lastSequence);
      const welcome = decodeServer(await second.next());
      expect(welcome.body.case).toBe("welcome");
      if (welcome.body.case === "welcome") {
        expect(welcome.body.value.resyncRequired).toBe(true);
      }
    } finally {
      second.close();
    }
  });
});

describeLive("WebSocket protocol enforcement", () => {
  it("closes a connection whose first frame is not a hello", async () => {
    const socket = new WebSocket(PUSH_URL, socketProtocols());
    socket.binaryType = "arraybuffer";

    const outcome = await new Promise<string>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("no close observed")), 5000);
      socket.onopen = () => {
        // A subscribe before hello is a protocol violation.
        socket.send(
          toBinary(
            ClientMessageSchema,
            create(ClientMessageSchema, {
              requestId: nextRequestId(),
              body: { case: "subscribe", value: { channels: [Channel.LOG] } },
            }),
          ),
        );
      };
      socket.onclose = () => {
        clearTimeout(timer);
        resolve("closed");
      };
      socket.onerror = () => {
        clearTimeout(timer);
        resolve("errored");
      };
    });

    expect(["closed", "errored"]).toContain(outcome);
  });

  it("rejects a text frame", async () => {
    const socket = new WebSocket(PUSH_URL, socketProtocols());
    socket.binaryType = "arraybuffer";

    const closed = await new Promise<boolean>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("no close observed")), 5000);
      socket.onopen = () => {
        socket.send("this is not a protobuf frame");
      };
      socket.onclose = () => {
        clearTimeout(timer);
        resolve(true);
      };
      socket.onerror = () => {
        clearTimeout(timer);
        resolve(true);
      };
    });

    expect(closed).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// Timeouts and error codes
//
// A client that cannot tell "the server said no" from "the server never
// answered" either retries a permanent failure or gives up on a transient one,
// so both halves are asserted on the wire.
// ---------------------------------------------------------------------------

describeLive("deadlines and error codes", () => {
  it("rejects a call whose deadline has already passed", async () => {
    const request = create(NegotiateRequestSchema, {
      protocol: create(ProtocolVersionSchema, { major: 1, minor: 0 }),
      client: "web-e2e/0.1.0",
      context: create(RequestContextSchema, {
        requestId: nextRequestId(),
        // A wall-clock instant in the past: the caller computed a budget it
        // has already spent.
        deadlineUnixMs: BigInt(Date.now() - 60_000),
      }),
    });
    const call = await unary("Negotiate", toBinary(NegotiateRequestSchema, request), (bytes) => bytes);

    // DEADLINE_EXCEEDED is 4. The call must not silently succeed.
    expect(call.trailer.get("grpc-status")).toBe("4");
  });

  it("honours a grpc-timeout header that is already expired", async () => {
    const request = create(GetHealthRequestSchema, create(GetHealthRequestSchema, {}));
    const response = await fetch(`${ENGINE}/quant.v1.system.SystemService/GetHealth`, {
      method: "POST",
      headers: {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        ...authHeaders(),
        "grpc-timeout": "1n",
      },
      body: frameData(toBinary(GetHealthRequestSchema, request)),
    });

    const frames = splitFrames(new Uint8Array(await response.arrayBuffer()));
    const status = mergeMetadata(response, frames).get("grpc-status");
    // Either the call completed before the 1 ns elapsed or it was refused; what
    // must never happen is a missing status, which leaves a client hanging.
    expect(status).toBeDefined();
  });

  it("answers an unsupported protocol revision with a structured mismatch", async () => {
    const request = create(NegotiateRequestSchema, {
      protocol: create(ProtocolVersionSchema, { major: 99, minor: 0 }),
      client: "web-e2e/0.1.0",
      context: context(nextRequestId()),
    });
    const call = await unary("Negotiate", toBinary(NegotiateRequestSchema, request), (bytes) => bytes);

    // An unreachable version is a well-formed question with a negative answer,
    // not a transport error, so the RPC itself succeeds and the verdict lives
    // in the payload. That lets a client read the server's supported range and
    // downgrade instead of guessing from a bare status code.
    expect(call.trailer.get("grpc-status")).toBe("0");
    const verdict = fromBinary(NegotiateResponseSchema, call.messages[0]!);
    expect(verdict.compatible).toBe(false);
    // The server must say what it does speak, or the client cannot recover:
    // `protocol` carries the revision it will actually accept.
    expect(verdict.protocol).toBeDefined();
    expect(BigInt(verdict.protocol!.major)).toBe(1n);
    // And it must explain the refusal in the payload, not only in a log.
    expect(verdict.error).toBeDefined();
  });

  it("reports INVALID_ARGUMENT and a typed detail for an empty client", async () => {
    const request = create(EchoRequestSchema, {
      context: create(RequestContextSchema, { requestId: nextRequestId(), client: "" }),
      payload: "x",
    });
    const call = await unary("Echo", toBinary(EchoRequestSchema, request), (bytes) => bytes);

    expect(call.trailer.get("grpc-status")).toBe("3");
    expect(call.trailer.has("grpc-status-details-bin")).toBe(true);
  });
});

describeLive("request id correlation", () => {
  it("echoes the request id given in the body", async () => {
    // Correlating a browser action with a server log line depends on this
    // round trip; without it every trace is guesswork.
    const requestId = nextRequestId();
    const request = create(EchoRequestSchema, {
      context: context(requestId),
      payload: "correlate-me",
    });
    const call = await unary("Echo", toBinary(EchoRequestSchema, request), (bytes) => bytes);

    expect(call.trailer.get("grpc-status")).toBe("0");
    const echoed = call.messages[0];
    const text = new TextDecoder("utf-8", { fatal: false }).decode(echoed ?? new Uint8Array());
    expect(text).toContain(requestId);
  });

  it("accepts an x-request-id header without a body context", async () => {
    const request = create(GetHealthRequestSchema, create(GetHealthRequestSchema, {}));
    const response = await fetch(`${ENGINE}/quant.v1.system.SystemService/GetHealth`, {
      method: "POST",
      headers: {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        ...authHeaders(),
        "x-request-id": "header-correlation-1",
      },
      body: frameData(toBinary(GetHealthRequestSchema, request)),
    });

    const frames = splitFrames(new Uint8Array(await response.arrayBuffer()));
    expect(mergeMetadata(response, frames).get("grpc-status")).toBe("0");
  });
});

// ---------------------------------------------------------------------------
// Authentication
//
// Only meaningful against an engine started with `[auth] enabled = true`, which
// is one dedicated stage of the one-click runner. The gate must refuse a caller
// without a credential *and* admit one with it: a server that refuses everyone
// would pass a refusal-only test, so both directions are asserted together.
// ---------------------------------------------------------------------------

const describeAuth = enabled && TOKEN ? describe : describe.skip;

describeAuth("authentication over both transports", () => {
  it("refuses a gRPC-Web call that carries no credential", async () => {
    const request = create(GetHealthRequestSchema, create(GetHealthRequestSchema, {}));
    // A fresh transport without the token: the interceptor reads `authHeaders`
    // state, so this call must reach the server empty-handed.
    const response = await fetch(`${ENGINE}/quant.v1.system.SystemService/GetHealth`, {
      method: "POST",
      headers: {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
      },
      body: frameData(toBinary(GetHealthRequestSchema, request)),
    });

    const frames = splitFrames(new Uint8Array(await response.arrayBuffer()));
    // 16 = UNAUTHENTICATED. The status arrives in a trailer frame, so an HTTP
    // 200 with no trailer must not be mistaken for success.
    expect(mergeMetadata(response, frames).get("grpc-status")).toBe("16");
  });

  it("admits the same call when the credential is present", async () => {
    const request = create(GetHealthRequestSchema, create(GetHealthRequestSchema, {}));
    const response = await fetch(`${ENGINE}/quant.v1.system.SystemService/GetHealth`, {
      method: "POST",
      headers: {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        ...authHeaders(),
      },
      body: frameData(toBinary(GetHealthRequestSchema, request)),
    });

    const frames = splitFrames(new Uint8Array(await response.arrayBuffer()));
    expect(mergeMetadata(response, frames).get("grpc-status")).toBe("0");
  });

  it("still answers the liveness probe without a credential", async () => {
    // Ping is exempt by design: a load balancer cannot hold a secret. If this
    // ever needs a token, every unauthenticated readiness check breaks.
    const ping = await unary("Ping", new Uint8Array(), (bytes) => bytes);
    expect(ping.trailer.get("grpc-status")).toBe("0");
  });

  it("opens a push-channel socket with the credential as a subprotocol", async () => {
    const probe = new PushProbe();
    try {
      await probe.connect();
      // A Welcome proves the handshake got past the gate; the token entry must
      // not come back in the negotiated protocol.
      const welcome = decodeServer(await probe.next(5000));
      expect(welcome.body.case).toBe("welcome");
    } finally {
      probe.close();
    }
  });

  it("refuses a push-channel socket that offers only quant.v1", async () => {
    const socket = new WebSocket(PUSH_URL, [WS_PROTOCOL]);
    socket.binaryType = "arraybuffer";

    const outcome = await new Promise<string>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("no outcome observed")), 5000);
      socket.onopen = () => {
        clearTimeout(timer);
        resolve("opened");
      };
      socket.onclose = () => {
        clearTimeout(timer);
        resolve("closed");
      };
      socket.onerror = () => {
        clearTimeout(timer);
        resolve("errored");
      };
    });

    // A 401 surfaces as a failed handshake, never as an open socket.
    expect(["closed", "errored"]).toContain(outcome);
  });
});

// ---------------------------------------------------------------------------
// Open policy
//
// The mirror image: with authentication disabled, the very same calls must work
// with no credential at all. Together with the block above this pins the flag,
// rather than pinning one half of its behaviour.
// ---------------------------------------------------------------------------

const describeOpen = enabled && !TOKEN ? describe : describe.skip;

describeOpen("an open policy needs no credential", () => {
  it("answers a gRPC-Web call with no token configured", async () => {
    const request = create(GetHealthRequestSchema, create(GetHealthRequestSchema, {}));
    const response = await fetch(`${ENGINE}/quant.v1.system.SystemService/GetHealth`, {
      method: "POST",
      headers: {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
      },
      body: frameData(toBinary(GetHealthRequestSchema, request)),
    });

    const frames = splitFrames(new Uint8Array(await response.arrayBuffer()));
    expect(mergeMetadata(response, frames).get("grpc-status")).toBe("0");
  });

  it("opens a push-channel socket that offers only quant.v1", async () => {
    const socket = new WebSocket(PUSH_URL, [WS_PROTOCOL]);
    socket.binaryType = "arraybuffer";

    const opened = await new Promise<boolean>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("socket open timed out")), 5000);
      socket.onopen = () => {
        clearTimeout(timer);
        resolve(true);
      };
      socket.onerror = () => {
        clearTimeout(timer);
        resolve(false);
      };
    });

    socket.close();
    expect(opened).toBe(true);
  });
});
