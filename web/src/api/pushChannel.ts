/**
 * The push channel: one WebSocket carrying protobuf frames both ways.
 *
 * gRPC-Web carries request/response and server streaming, but it cannot push an
 * unsolicited frame: a browser cannot open a bidirectional stream, and polling
 * a "stream" for market data would put a round trip in front of every tick. So
 * live market data, order transitions, log records and lifecycle events travel
 * here, where the server can write at any time.
 *
 * This module owns only the connection: handshake sequencing, keepalive,
 * resumption and retry. Framing lives in `frames.ts` and the retry arithmetic in
 * `retry.ts`.
 */

import { Channel } from "../gen/quant/v1/events_pb";

import {
  classify,
  encodeHello,
  encodePing,
  encodeSubscribe,
  encodeUnsubscribe,
  fromFrame,
  toBytes,
  toFrame,
} from "./frames";
import {
  DEFAULT_BACKOFF,
  realScheduler,
  type BackoffConfig,
  type Cancel,
  type Scheduler,
} from "./retry";
import { backoffDelay } from "./retry";

import { TOKEN_PROTOCOL_PREFIX, hexEncode, loadToken } from "./auth";

import type { PushEvent, PushState, TransportLogEntry } from "../models";

/** Default endpoint; the dev proxy forwards `/ws` to the engine. */
export const DEFAULT_URL = "/ws";

/** Channels subscribed when the caller names none. */
export const DEFAULT_CHANNELS: readonly Channel[] = [
  Channel.HEALTH,
  Channel.LOG,
  Channel.SYSTEM,
];

/**
 * The slice of `WebSocket` this module needs.
 *
 * Narrowing the surface lets reconnect be exercised against a fake socket,
 * which is the only way to test backoff and resumption without waiting.
 */
export interface SocketLike {
  binaryType: string;
  readonly readyState: number;
  send(data: ArrayBufferLike | ArrayBufferView): void;
  close(code?: number, reason?: string): void;
  onopen: (() => void) | null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null;
  onerror: ((event: unknown) => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
}

/** `WebSocket.OPEN`, restated so a fake need not reference the global. */
const SOCKET_OPEN = 1;

/** Constructor options. */
export interface PushChannelOptions {
  /** Endpoint; a relative value is resolved against the page origin. */
  readonly url?: string;
  /** Identity announced in `Hello`. */
  readonly clientId?: string;
  /** Channels requested in `Hello`. */
  readonly channels?: readonly Channel[];
  /** Socket constructor, for tests. */
  readonly socketFactory?: (url: string) => SocketLike;
  /** Timer source, for tests. */
  readonly scheduler?: Scheduler;
  /** Retry policy. */
  readonly backoff?: BackoffConfig;
  /** Interval between application-level pings. 0 disables them. */
  readonly pingIntervalMs?: number;
  /** How long to wait for `Welcome` before calling the attempt failed. */
  readonly handshakeTimeoutMs?: number;
  /** Called for each decoded event. */
  readonly onEvent?: (event: PushEvent) => void;
  /** Called for connection diagnostics. */
  readonly onLog?: (entry: TransportLogEntry) => void;
  /** Called when the state changes. */
  readonly onStateChange?: (state: PushState) => void;
  /**
   * Called when the server turned out to be a different process than the one
   * the cached sequence came from, so previously delivered state is stale.
   * Receives the new epoch.
   */
  readonly onResync?: (epoch: string) => void;
  /** Randomness for jitter, for tests. */
  readonly random?: () => number;
}

/**
 * Subprotocol the server echoes.
 *
 * A constant is required: a browser sends every offered subprotocol, and the
 * server answers with only this one. Offering the token alongside it is the
 * only way a page can present a credential over a WebSocket (ADR-0013).
 */
export const WS_PROTOCOL = "quant.v1";

/**
 * The subprotocol list to offer.
 *
 * Always includes {@link WS_PROTOCOL}, because a client offering nothing gets
 * no selection back. The token entry is appended only when one is stored; with
 * no token the request is a plain `quant.v1` offer, which the engine refuses
 * when auth is enforced and accepts when it is not.
 */
export function socketProtocols(token = loadToken()): string[] {
  const protocols = [WS_PROTOCOL];
  if (token) {
    protocols.push(`${TOKEN_PROTOCOL_PREFIX}${hexEncode(token)}`);
  }
  return protocols;
}

/** Opens a real WebSocket; the default factory. */
function defaultSocketFactory(url: string): SocketLike {
  const socket = new WebSocket(url, socketProtocols()) as unknown as SocketLike;
  socket.binaryType = "arraybuffer";
  return socket;
}

/** Resolves a relative endpoint against the page origin. */
function resolveUrl(raw: string): string {
  if (/^wss?:\/\//u.test(raw)) {
    return raw;
  }
  const origin = globalThis.location?.origin ?? "http://127.0.0.1";
  const wsBase = origin.replace(/^http/u, "ws");
  return `${wsBase}${raw.startsWith("/") ? raw : `/${raw}`}`;
}

/** Monotonic suffix for request ids; a counter beats a timestamp for testing. */
let requestCounter = 0;

/** Builds a request id. */
function nextRequestId(prefix: string): string {
  requestCounter += 1;
  return `${prefix}-${requestCounter}`;
}

/**
 * A supervised push connection.
 *
 * Consumers get decoded events plus a state string; they never see a socket.
 * Every transition happens in one place, so the ordering of "close, schedule,
 * reopen" is stated once.
 */
export class PushChannel {
  private readonly url: string;
  private readonly clientId: string;
  private channelSet: readonly Channel[];
  /** Channels the server granted on the last Welcome; echoed as resume_scope. */
  private grantedChannels: readonly Channel[] = [];
  private readonly socketFactory: (url: string) => SocketLike;
  private readonly scheduler: Scheduler;
  private readonly backoff: BackoffConfig;
  private readonly pingIntervalMs: number;
  private readonly handshakeTimeoutMs: number;
  private readonly random: () => number;

  private socket: SocketLike | null = null;
  private state: PushState = "idle";
  private lastSequence = 0n;
  /**
   * Epoch of the process {@link lastSequence} belongs to.
   *
   * A restarted server reuses sequence numbers from 1, so a position is only
   * meaningful together with the process that issued it. Empty means "no
   * position yet", which is what a fresh session sends.
   */
  private epoch = "";
  private attempt = 0;
  private cancelRetry: Cancel | null = null;
  private cancelPing: Cancel | null = null;
  private cancelHandshake: Cancel | null = null;
  private stopped = false;

  public constructor(private readonly options: PushChannelOptions = {}) {
    this.url = resolveUrl(options.url ?? DEFAULT_URL);
    this.clientId = options.clientId ?? "web-ui/0.1.0";
    this.channelSet = options.channels ?? DEFAULT_CHANNELS;
    this.socketFactory = options.socketFactory ?? defaultSocketFactory;
    this.scheduler = options.scheduler ?? realScheduler;
    this.backoff = options.backoff ?? DEFAULT_BACKOFF;
    this.pingIntervalMs = options.pingIntervalMs ?? 20_000;
    this.handshakeTimeoutMs = options.handshakeTimeoutMs ?? 5_000;
    this.random = options.random ?? Math.random;
  }

  /** Current connection state. */
  public get currentState(): PushState {
    return this.state;
  }

  /** Highest server sequence processed, for diagnostics and assertions. */
  public get sequence(): bigint {
    return this.lastSequence;
  }

  /** Channels currently subscribed. */
  public get channels(): readonly Channel[] {
    return this.channelSet;
  }

  /**
   * Opens the channel, retrying until {@link close} is called.
   *
   * Calling it twice while connecting or connected is a no-op, so a React
   * effect that re-runs does not open a second socket.
   */
  public connect(): void {
    this.stopped = false;
    if (this.state === "connecting" || this.state === "open") {
      return;
    }
    this.attempt = 0;
    this.openOnce();
  }

  /**
   * Closes the channel for good.
   *
   * A normal close frame is sent rather than dropping the socket, so the server
   * logs a client-initiated close instead of a transport fault.
   */
  public close(): void {
    this.stopped = true;
    this.clearTimers();
    this.setState("closed");
    const socket = this.socket;
    this.socket = null;
    if (socket !== null) {
      detach(socket);
      try {
        socket.close(1000, "client closing");
      } catch {
        // Already closed by the peer; nothing to do.
      }
    }
  }

  /**
   * Adds channels.
   *
   * Before `Welcome` the new set is simply included in the next `Hello`; after
   * it a `Subscribe` frame is sent so the server records an explicit change.
   */
  public subscribe(channels: readonly Channel[]): void {
    const added = channels.filter((channel) => !this.channelSet.includes(channel));
    if (added.length === 0) {
      return;
    }
    this.channelSet = [...this.channelSet, ...added];
    if (this.state === "open") {
      this.send(encodeSubscribe(added, nextRequestId("sub")));
    }
  }

  /** Removes channels, mirroring {@link subscribe}. */
  public unsubscribe(channels: readonly Channel[]): void {
    const removed = channels.filter((channel) => this.channelSet.includes(channel));
    if (removed.length === 0) {
      return;
    }
    this.channelSet = this.channelSet.filter((channel) => !removed.includes(channel));
    if (this.state === "open") {
      this.send(encodeUnsubscribe(removed, nextRequestId("unsub")));
    }
  }

  /** Opens one connection attempt. */
  private openOnce(): void {
    this.setState(this.attempt === 0 ? "connecting" : "reconnecting");
    const socket = this.socketFactory(this.url);
    this.socket = socket;

    socket.onopen = () => {
      this.log("info", `socket open (attempt ${this.attempt + 1})`);
      this.send(
        encodeHello({
          client: this.clientId,
          channels: this.channelSet,
          resumeAfter: this.lastSequence,
          epoch: this.epoch,
          requestId: nextRequestId("hello"),
          resumeScope: this.grantedChannels,
        }),
      );
      // A server that accepts the socket but never answers is half-open; give
      // up on it so the retry path runs instead of hanging forever.
      this.cancelHandshake = this.scheduler.schedule(() => {
        this.log("warn", "handshake timed out; retrying");
        this.failCurrent("handshake timeout");
      }, this.handshakeTimeoutMs);
    };

    socket.onmessage = (event) => {
      this.onFrame(event.data);
    };

    socket.onerror = () => {
      // `onclose` always follows, so the retry decision is made there.
      this.log("warn", "socket error");
    };

    socket.onclose = (event) => {
      if (this.socket !== socket) {
        return;
      }
      this.socket = null;
      this.clearTimers();
      if (this.stopped) {
        this.setState("closed");
        return;
      }
      this.log("warn", `socket closed (code ${event.code ?? 0}); will retry`);
      this.scheduleRetry(backoffDelay(this.attempt + 1, this.backoff, this.random));
    };
  }

  /** Decodes and dispatches one server frame. */
  private onFrame(data: unknown): void {
    const bytes = toBytes(data);
    if (bytes === null) {
      this.log("error", "received a non-binary frame; expected protobuf");
      this.failCurrent("non-binary frame");
      return;
    }

    let decoded;
    try {
      decoded = classify(fromFrame(bytes));
    } catch (error) {
      this.log("error", `cannot decode server frame: ${String(error)}`);
      this.failCurrent("decode error");
      return;
    }

    switch (decoded.kind) {
      case "welcome": {
        this.attempt = 0;
        this.clearHandshakeTimer();
        // A position is only comparable within the process that issued it. If
        // the server's epoch changed, everything cached is stale: the number
        // must be dropped before it can be compared with the new stream, and
        // the consumer is told to resynchronise.
        const restarted = this.epoch !== "" && decoded.epoch !== this.epoch;
        if (restarted) {
          this.lastSequence = 0n;
          this.log(
            "warn",
            `server epoch changed (${this.epoch} -> ${decoded.epoch}); ` +
              "cached sequence dropped and a resync is required",
          );
          this.options.onResync?.(decoded.epoch);
        }
        this.epoch = decoded.epoch;
        this.grantedChannels = decoded.grantedChannels;
        this.advanceTo(decoded.sequence);
        this.setState("open");
        this.log(
          "info",
          `connected as ${decoded.client} (${decoded.connectionId}); ` +
            `${decoded.channels} channel(s)` +
            (decoded.resyncRequired || restarted ? ", resync required" : ""),
        );
        this.startPing();
        return;
      }
      case "error": {
        this.advanceTo(decoded.sequence);
        this.log("error", `[${decoded.code}] ${decoded.message}`);
        this.failCurrent("server error frame");
        return;
      }
      case "goingAway": {
        this.advanceTo(decoded.sequence);
        this.log("warn", `server going away: ${decoded.message}`);
        // Honour the server's requested delay so a restart is not stampeded.
        this.failCurrent(
          "going away",
          decoded.retryAfterMs > 0 ? decoded.retryAfterMs : undefined,
        );
        return;
      }
      case "replayComplete": {
        // The recovery window is closed: everything up to `through` has been
        // delivered. `containsGap` is the server telling us the window itself
        // had a hole — no such frame is produced yet, so this is a guard.
        this.log(
          "info",
          `recovery complete through ${decoded.through.toString()} ` +
            `(${decoded.replayed.toString()} frame(s))` +
            (decoded.containsGap ? ", window contains a gap" : ""),
        );
        return;
      }
      case "event": {
        // Advancing on every frame — not just health — is what makes
        // resumption correct: the client must resume after the last frame it
        // actually consumed, whatever its type.
        this.advanceTo(decoded.sequence);
        this.options.onEvent?.(decoded.event);
        return;
      }
      case "ignore":
        return;
    }
  }

  /** Records a processed sequence number, never moving backwards. */
  private advanceTo(sequence: number): void {
    if (sequence <= 0) {
      return;
    }
    const next = BigInt(sequence);
    if (next > this.lastSequence) {
      this.lastSequence = next;
    }
  }

  /** Sends a `Ping` on an interval so idle proxies do not drop the socket. */
  private startPing(): void {
    if (this.pingIntervalMs <= 0) {
      return;
    }
    const tick = (): void => {
      if (this.state !== "open") {
        return;
      }
      this.send(encodePing(nextRequestId("ping")));
      this.cancelPing = this.scheduler.schedule(tick, this.pingIntervalMs);
    };
    this.cancelPing = this.scheduler.schedule(tick, this.pingIntervalMs);
  }

  /** Serialises and writes one frame, tolerating a socket that just died. */
  private send(message: ReturnType<typeof encodeHello>): void {
    const socket = this.socket;
    if (socket === null || socket.readyState !== SOCKET_OPEN) {
      return;
    }
    try {
      socket.send(toFrame(message));
    } catch (error) {
      this.log("warn", `send failed: ${String(error)}`);
    }
  }

  /** Closes the current attempt and schedules the next one. */
  private failCurrent(reason: string, overrideDelayMs?: number): void {
    this.clearTimers();
    const socket = this.socket;
    this.socket = null;
    if (socket !== null) {
      detach(socket);
      try {
        socket.close(1011, reason);
      } catch {
        // Already closed.
      }
    }
    if (this.stopped) {
      this.setState("closed");
      return;
    }
    this.scheduleRetry(
      overrideDelayMs ?? backoffDelay(this.attempt + 1, this.backoff, this.random),
    );
  }

  /** Arms the next attempt. */
  private scheduleRetry(delayMs: number): void {
    this.attempt += 1;
    this.setState("reconnecting");
    this.log("info", `reconnecting in ${delayMs}ms`);
    this.cancelRetry = this.scheduler.schedule(() => {
      this.cancelRetry = null;
      if (this.stopped) {
        return;
      }
      this.openOnce();
    }, delayMs);
  }

  /** Cancels every pending timer. */
  private clearTimers(): void {
    this.cancelRetry?.();
    this.cancelRetry = null;
    this.cancelPing?.();
    this.cancelPing = null;
    this.clearHandshakeTimer();
  }

  /** Cancels only the handshake timer. */
  private clearHandshakeTimer(): void {
    this.cancelHandshake?.();
    this.cancelHandshake = null;
  }

  /** Updates the visible state, notifying only on a real change. */
  private setState(next: PushState): void {
    if (this.state === next) {
      return;
    }
    this.state = next;
    this.options.onStateChange?.(next);
  }

  /** Emits one log line. */
  private log(level: "info" | "warn" | "error", message: string): void {
    this.options.onLog?.({
      at: new Date(),
      level,
      source: "websocket",
      message,
    });
  }
}

/** Removes every handler so a dead socket cannot call back into the channel. */
function detach(socket: SocketLike): void {
  socket.onopen = null;
  socket.onclose = null;
  socket.onerror = null;
  socket.onmessage = null;
}
