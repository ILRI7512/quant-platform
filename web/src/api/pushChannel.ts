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

import { Channel, CloseReason } from "../gen/quant/v1/events_pb";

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

import type {
  HistoryIncomplete,
  PushEvent,
  PushState,
  RecoveryState,
  RecoveryTicket,
  ResyncRequest,
  StreamFence,
  TransactionFence,
  TransportLogEntry,
  WelcomeObservation,
} from "../models";
import { isFreshFrame } from "../state/recoveryController";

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

/** The frame that closes a replay window, already decoded. */
export interface ReplayCompleteInfo {
  readonly through: bigint;
  readonly replayed: bigint;
  readonly containsGap: boolean;
}

/**
 * What the stream itself is known to be.
 *
 * This is deliberately small: B-4 only needs the capability verdict
 * (unverified when the server declared no gap-frames) and the two integrity
 * observations a Gap frame can produce. The full D-30-C recovery state machine
 * is a later gate and is not implemented here.
 */
export type StreamState = "unverified" | "incomplete" | "complete";

/** A recorded hole, already decoded. */
export interface GapObservation {
  /** Journal position of the Gap marker itself; never an applied position. */
  readonly sequence: bigint;
  /** Last sequence the server recorded contiguously before the loss. */
  readonly afterSequence: bigint;
  /** How many events the pump reports as lost after that anchor. */
  readonly lostCount: bigint;
}

/** Maps the numeric channel enum to the controller's protocol names. */
function channelName(channel: Channel): string {
  switch (channel) {
    case Channel.HEALTH:
      return "HEALTH";
    case Channel.LOG:
      return "LOG";
    case Channel.MARKET:
      return "MARKET";
    case Channel.ORDERS:
      return "ORDERS";
    case Channel.SYSTEM:
      return "SYSTEM";
    default:
      return "UNSPECIFIED";
  }
}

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
  /**
   * Reads the authoritative recovery snapshot.
   *
   * The channel never owns the recovery state machine: it only captions
   * callbacks with the generation in force when their input arrived, so the
   * upper layer can apply the D33-A predicates before mutating anything.
   */
  readonly readRecoveryState?: () => RecoveryState;
  /**
   * Called for each decoded event, with the stream generation that produced it.
   *
   * The result decides whether the event counts as applied:
   * - `true` or `void`: accepted; the continuous prefix advances;
   * - `false`: not accepted yet; the frame stays pending and the drain stops;
   * - a rejected promise or a thrown error: fatal; the prefix does not advance.
   */
  readonly onEvent?: (
    event: PushEvent,
    fence: StreamFence,
  ) => boolean | void | Promise<boolean | void>;
  /**
   * Called for every Gap frame from the current stream.
   *
   * Unlike {@link onEvent} this is not gated on consumption: a hole in the
   * stream is a fact about the stream, and a consumer that is refusing business
   * frames must still learn it. The channel consumes the marker itself, so the
   * drain can continue past it without treating it as an applied event.
   */
  readonly onGap?: (gap: GapObservation, fence: TransactionFence) => void;
  /** Called for connection diagnostics. */
  readonly onLog?: (entry: TransportLogEntry) => void;
  /** Called when the state changes. */
  readonly onStateChange?: (state: PushState) => void;
  /** Called once per newly created socket, before any frame can arrive. */
  readonly onStreamOpen?: (fence: StreamFence) => void;
  /**
   * Called for every Welcome before the channel acts on it. The fence contains
   * the stream generation plus the recovery transaction current at arrival.
   */
  readonly onWelcome?: (
    welcome: WelcomeObservation,
    fence: TransactionFence,
  ) => boolean | void;
  /**
   * Called when the server turned out to be a different process than the one
   * the cached sequence came from, so previously delivered state is stale.
   * Receives the new epoch.
   */
  readonly onResync?: (epoch: string, fence: StreamFence) => void;
  /**
   * Called once when the server refused to recover this client's position.
   *
   * The channel then stops retrying on its own: reconnecting with the same
   * refused position is what turns one refusal into an infinite loop. The upper
   * layer is expected to rebuild its state and call
   * {@link PushChannel.resumeConsumption}.
   */
  readonly onResynchronisationRequired?: (request: ResyncRequest, fence: StreamFence) => void;
  /**
   * Called when the server honoured the replay but no longer retains the
   * history in front of it (`history_complete = false`).
   *
   * This is not a refusal: the connection stays usable. It is reported so the
   * upper layer can decide whether a full refresh is warranted.
   */
  readonly onHistoryIncomplete?: (info: HistoryIncomplete, fence: StreamFence) => void;
  /** Called once the replay window closes, with its captured transaction fence. */
  readonly onReplayComplete?: (info: ReplayCompleteInfo, fence: TransactionFence) => void;
  /** Called when the channel cannot recover by retrying at all. */
  readonly onFatal?: (reason: string, fence: StreamFence) => void;
  /**
   * Called once when a ticket-bound Fresh connection fails before its Welcome
   * is committed (socket closed, handshake timeout, refused frame).
   *
   * A Fresh attempt is never retried automatically: only the upper layer, after
   * the human authorises another attempt, may open one. The channel therefore
   * stops instead of scheduling a retry.
   */
  readonly onFreshFailure?: (reason: string, fence: TransactionFence) => void;
  /**
   * How many consecutive refusals to tolerate.
   *
   * Each refusal already stops automatic retrying; this bound catches the case
   * where the upper layer keeps confirming and the server keeps refusing, which
   * would otherwise be an unbounded rebuild loop driven from above.
   */
  readonly maxResyncAttempts?: number;
  /**
   * Maximum number of decoded events waiting for application.
   *
   * Browsers cannot pause a WebSocket, so a full queue is treated as a lost
   * connection: the socket is dropped and the server is asked to replay from
   * the last applied position. The bound keeps a slow consumer from growing
   * memory without limit. Defaults to 1024.
   */
  readonly maxBufferedEvents?: number;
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
  /** Incremented exactly once for every socket this channel creates. */
  private streamGen = 0;
  /** Highest event sequence parsed on the current stream. */
  private received = 0n;
  /** Highest sequence whose event the application accepted as applied. */
  private applied = 0n;
  /**
   * History older than this was evicted before the client could receive it.
   *
   * It is a *floor*, not an application watermark: a Fresh connection whose
   * Welcome says history is incomplete may resume after it because the gap
   * is known to be unrecoverable, but it is never reported as applied.
   */
  private retentionFloor = 0n;
  /** Events received but not yet accepted, keyed by sequence. Bounded. */
  private readonly pending = new Map<
    bigint,
    { readonly event: PushEvent; readonly fence: StreamFence }
  >();
  /**
   * Highest sequence accounted for either by an applied event or by a Gap.
   *
   * It is not a business watermark: it lets the drain step over a recorded hole
   * without ever reporting the hole as applied. The applied watermark still
   * only moves when a business frame succeeds.
   */
  private consumed = 0n;
  /** Gap markers not yet stepped over, keyed by their Journal position. */
  private readonly gapPositions = new Set<bigint>();
  /** B-4 capability/integrity verdict; empty Welcome.features means unverified. */
  private streamState: StreamState = "unverified";
  /** Whether the latest accepted Welcome called its history complete. */
  private historyComplete = false;
  /** True while one drain loop is awaiting the application. */
  private draining = false;
  /** Invalidates every older drain when the stream or queue is reset. */
  private drainToken = 0;
  /**
   * Epoch of the process {@link applied} belongs to.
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
  /**
   * Whether the upper layer has already been told about the current refusal.
   *
   * `Welcome` and `GoingAway` describe the same event from two sides, and a run
   * of closes can repeat it, so the notification has to be deduplicated or the
   * application would rebuild its state several times for one refusal.
   */
  private resyncNotified = false;
  /** Consecutive refusals, reset by any successful recovery. */
  private resyncAttempts = 0;
  /**
   * Ticket frozen when this Fresh connection was authorised.
   *
   * It must never be re-read from the recovery snapshot when a Welcome or a
   * failure arrives: doing that would caption an old socket with a newer
   * attempt, which is exactly the confusion G-03 exists to prevent.
   */
  private freshTicket: RecoveryTicket | null = null;
  private readonly maxResyncAttempts: number;
  private readonly maxBufferedEvents: number;

  public constructor(private readonly options: PushChannelOptions = {}) {
    this.url = resolveUrl(options.url ?? DEFAULT_URL);
    this.clientId = options.clientId ?? "web-ui/0.1.0";
    this.channelSet = options.channels ?? DEFAULT_CHANNELS;
    this.socketFactory = options.socketFactory ?? defaultSocketFactory;
    this.scheduler = options.scheduler ?? realScheduler;
    this.backoff = options.backoff ?? DEFAULT_BACKOFF;
    this.pingIntervalMs = options.pingIntervalMs ?? 20_000;
    this.handshakeTimeoutMs = options.handshakeTimeoutMs ?? 5_000;
    this.maxResyncAttempts = options.maxResyncAttempts ?? 5;
    this.maxBufferedEvents = Math.max(1, Math.floor(options.maxBufferedEvents ?? 1024));
    this.random = options.random ?? Math.random;
  }

  /** Current connection state. */
  public get currentState(): PushState {
    return this.state;
  }

  /** Position the next connection asks the server to resume after. */
  public get sequence(): bigint {
    return this.resumeAfter();
  }

  /** Highest event sequence parsed on the current stream, for diagnostics. */
  public get receivedSequence(): bigint {
    return this.received;
  }

  /** Highest continuously applied event sequence, for diagnostics. */
  public get appliedSequence(): bigint {
    return this.applied;
  }

  /** What the stream is known to be; see {@link StreamState}. */
  public get currentStreamState(): StreamState {
    return this.streamState;
  }

  /** Eviction floor from the latest Fresh Welcome, if any. */
  public get retentionFloorSequence(): bigint {
    return this.retentionFloor;
  }

  /** Channels currently subscribed. */
  public get channels(): readonly Channel[] {
    return this.channelSet;
  }

  /** Generation of the current socket; increments exactly once per attempt. */
  public get currentStreamGen(): number {
    return this.streamGen;
  }

  /**
   * Reads the recovery snapshot without letting a consumer exception break the
   * transport. A missing reader means the channel is being exercised alone.
   */
  private recoveryState(): RecoveryState | null {
    try {
      return this.options.readRecoveryState?.() ?? null;
    } catch {
      return null;
    }
  }

  /** The fencing key for a transport frame produced by the current socket. */
  private frameFence(): StreamFence {
    return { streamGen: this.streamGen };
  }

  /** The fencing key for a recovery callback current at this moment. */
  private transactionFence(): TransactionFence {
    const ticket = this.freshTicket;
    if (ticket !== null) {
      // A Fresh connection is captioned with the identity frozen when the
      // human authorised it, not with whatever the controller says now.
      return { streamGen: this.streamGen, batch: ticket.batch, attempt: ticket.attempt };
    }
    const state = this.recoveryState();
    return {
      streamGen: this.streamGen,
      batch: state?.batch ?? 0,
      attempt: state?.attempt ?? 0,
    };
  }

  /** Whether the controller still considers this stream current. */
  private frameIsCurrent(): boolean {
    const state = this.recoveryState();
    return state === null || isFreshFrame(state, this.frameFence());
  }

  /**
   * Opens the channel, retrying until {@link close} is called.
   *
   * Calling it twice while connecting or connected is a no-op, so a React
   * effect that re-runs does not open a second socket.
   */
  public connect(): void {
    this.stopped = false;
    if (
      this.state === "connecting" ||
      this.state === "recovering" ||
      this.state === "open" ||
      this.state === "resyncing"
    ) {
      return;
    }
    // A refusal is cleared only by the upper layer confirming that its state was
    // rebuilt. Reconnecting with the refused position on our own is exactly the
    // loop this state exists to prevent.
    if (this.state === "resync_required") {
      this.log("warn", "connect ignored: a resynchronisation is required first");
      return;
    }
    this.attempt = 0;
    this.resyncNotified = false;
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
    this.freshTicket = null;
    this.resyncNotified = false;
    this.resetDrain();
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
   * Resumes consumption after the upper layer has rebuilt its state.
   *
   * This is the only way out of `resync_required`. The next connection is a
   * *fresh* one — `resume_after = 0` and no scope proof — because the refused
   * position must not be offered again, and because the channel cannot know
   * that the application's state is consistent with any later position.
   */
  public resumeConsumption(): void {
    // The ticket was frozen by the controller when the human confirmed. If the
    // snapshot carries none, this is not a ticket-bound Fresh connection and it
    // must not be opened as one.
    const ticket = this.recoveryState()?.txnTicket ?? null;
    if (ticket === null) {
      this.log("warn", "Fresh connection refused locally: no recovery ticket is in force");
      return;
    }
    this.freshTicket = ticket;
    // A previous Fresh attempt ended in `closed`; this explicit, human-confirmed
    // call is the only thing allowed to reopen it.
    this.stopped = false;
    this.rebuildFresh("upper layer confirmed its state was rebuilt", true);
  }

  /**
   * Discards the cached position and reconnects from scratch.
   *
   * A manual version of {@link resumeConsumption} for callers that know their
   * cached state is stale without the server having refused it.
   */
  public reset(): void {
    this.rebuildFresh("manual reset");
  }

  /** Drops every cached position and opens a fresh connection. */
  private rebuildFresh(reason: string, allowClosed = false): void {
    // `failed` is terminal for automation: retrying is what the bound was there
    // to stop, and a human deciding to start over means a new channel.
    if (this.stopped || this.state === "failed" || (!allowClosed && this.state === "closed")) {
      return;
    }
    this.discardSocket();
    this.resetStreamState();
    this.grantedChannels = [];
    this.resyncNotified = false;
    this.attempt = 0;
    this.log("info", `reconnecting fresh: ${reason}`);
    this.setState("resyncing");
    // A fresh socket, not a pill change: `resyncing` persists until the server
    // accepts the new connection, so the UI cannot show "open" in between.
    this.openOnce("resyncing");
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
  private openOnce(initialState?: PushState): void {
    // A new socket is a new stream: frames still waiting from the old one can
    // never be applied to it, and an in-flight drain must lose its authority.
    this.resetDrain();
    this.setState(
      initialState ??
        (this.attempt === 0
          ? this.resumeAfter() > 0n
            ? "recovering"
            : "connecting"
          : "reconnecting"),
    );
    const socket = this.socketFactory(this.url);
    this.socket = socket;
    // One socket, one generation. The increment happens before any handler is
    // installed, so every callback below can caption itself with the stream it
    // belongs to.
    this.streamGen += 1;
    this.options.onStreamOpen?.(this.frameFence());

    socket.onopen = () => {
      if (this.socket !== socket) {
        return;
      }
      this.log("info", `socket open (attempt ${this.attempt + 1})`);
      this.send(
        encodeHello({
          client: this.clientId,
          channels: this.channelSet,
          resumeAfter: this.resumeAfter(),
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
      // A socket that has already been replaced must not drive the state
      // machine: its frames describe a session we have left behind.
      if (this.socket !== socket) {
        return;
      }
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
      // The socket that carried any queued frames is gone. They are replayed
      // from the applied prefix on the next connection, never applied here.
      this.resetDrain();
      this.clearTimers();
      if (this.stopped) {
        this.setState("closed");
        return;
      }
      // A Fresh attempt is never retried automatically: a lost socket means
      // the upper layer must decide whether to authorise another one.
      if (this.failFresh(`socket closed (code ${event.code ?? 0}) before Welcome`)) {
        return;
      }
      // Nothing to retry towards: the position was refused, or the failure is
      // one that repeating cannot fix. Reconnecting here is what produced the
      // one-connection-per-second loop this state exists to stop.
      if (this.state === "resync_required" || this.state === "failed") {
        this.log(
          "warn",
          `socket closed (code ${event.code ?? 0}) while ${this.state}; not retrying`,
        );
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

    // First fence: a frame from a superseded stream must not move any
    // transport or application state, not even its sequence.
    const frameFence = this.frameFence();
    if (!this.frameIsCurrent()) {
      this.log("warn", `dropped a frame from stale stream generation ${frameFence.streamGen}`);
      return;
    }

    switch (decoded.kind) {
      case "welcome": {
        const requested = this.resumeAfter();
        // A position is only comparable within the process that issued it. If
        // the server's epoch changed, everything cached is stale: the number
        // must be dropped before it can be compared with the new stream, and
        // the consumer is told to resynchronise. Only a candidate is computed
        // here: the application must classify the Welcome before the transport
        // commits any of these consequences.
        const restarted = this.epoch !== "" && decoded.epoch !== this.epoch;
        // Position this Welcome may recover from. An epoch change invalidates
        // every cached sequence, so it is always zero for the new process.
        const startPosition = restarted ? 0n : requested;

        // Caption the Welcome with the recovery transaction in force when it
        // arrived. The upper layer decides whether that generation is current;
        // the channel does not reinterpret batch/attempt.
        const welcome: WelcomeObservation = {
          streamGen: frameFence.streamGen,
          epoch: decoded.epoch,
          resumeAfter: startPosition,
          resyncRequired: decoded.resyncRequired,
          channels: decoded.grantedChannels.map(channelName),
          historyComplete: decoded.historyComplete,
          // Captured from the frame that will decide whether a same-epoch
          // eviction is a proveable gap; the upper layer never re-reads it.
          firstAvailableSequence: decoded.firstAvailableSequence,
          features: decoded.features,
          gapFrames: decoded.features.includes("gap-frames"),
        };
        const callbackFence = this.transactionFence();
        const accepted = this.options.onWelcome?.(welcome, callbackFence);
        // The ticket is spent once the upper layer has moved off
        // `freshConnecting`, whether it committed, refused or went fatal. A
        // dropped Welcome on the same attempt keeps it so a retried frame is
        // still captioned with the identity that authorised this socket.
        const phaseAfter = this.recoveryState()?.phase ?? null;
        const leftFreshConnecting =
          phaseAfter !== null && phaseAfter !== "freshConnecting";
        if (accepted === true || leftFreshConnecting) {
          this.freshTicket = null;
        }
        if (accepted === false) {
          // S7: the application refused this Welcome (a recovery transaction is
          // in progress, a Fresh ticket no longer matches, or the stream is
          // stale). The transport must not advance the position, clear the
          // handshake timeout, or open the consumption gate on its behalf: the
          // application's verdict precedes every transport-side effect.
          this.log(
            "warn",
            "discarded a Welcome the application refused; transport stays closed to consumption",
          );
          return;
        }

        // From here the Welcome is accepted (either explicitly or by the
        // legacy void return). Only now may the transport act on it.
        this.clearHandshakeTimer();
        if (restarted) {
          this.resetStreamState();
          this.grantedChannels = [];
          this.log(
            "warn",
            `server epoch changed (${this.epoch} -> ${decoded.epoch}); ` +
              "cached sequence dropped and a resync is required",
          );
          this.options.onResync?.(decoded.epoch, frameFence);
        }
        this.epoch = decoded.epoch;
        this.historyComplete = decoded.historyComplete;
        // B-4 / K-01: a server that does not declare gap-frames may be an old
        // build that silently drops holes, so the stream stays unverified. A
        // declared server starts incomplete until its replay window closes.
        this.streamState = decoded.features.includes("gap-frames")
          ? "incomplete"
          : "unverified";

        // A refused recovery is not a connection: entering `open` here is what
        // let the client keep re-offering the same dead position.
        if (decoded.resyncRequired) {
          this.enterResyncRequired({
            source: "welcome",
            cause: "unknown",
            detail: "server refused to recover the requested position",
            resumeAfter: startPosition,
            firstAvailableSequence: decoded.firstAvailableSequence,
            retryAfterMs: null,
          });
          return;
        }

        this.attempt = 0;
        this.resyncNotified = false;
        this.resyncAttempts = 0;
        this.grantedChannels = decoded.grantedChannels;
        // A Fresh connection starts at zero. If the server says the history
        // before N is gone, the floor is N-1: resuming after it is honest
        // (the gap is known and unrecoverable), while the floor itself is
        // never reported as an applied event. A complete Fresh stays at 0.
        if (startPosition === 0n) {
          if (!decoded.historyComplete && decoded.firstAvailableSequence > 1n) {
            this.retentionFloor = decoded.firstAvailableSequence - 1n;
          } else if (decoded.historyComplete) {
            this.retentionFloor = 0n;
          }
        }
        this.setState("open");
        // A replay that was honoured over a window with a hole in front of it is
        // usable but not complete. Reporting it separately keeps the upper layer
        // from treating a partial rebuild as a full one; it is not a refusal, so
        // the connection stays open.
        if (!decoded.historyComplete) {
          this.options.onHistoryIncomplete?.({
            resumeAfter: startPosition,
            firstAvailableSequence: decoded.firstAvailableSequence,
            historyComplete: false,
          }, frameFence);
          this.log(
            "warn",
            `history before ${decoded.firstAvailableSequence.toString()} is no longer retained`,
          );
        }
        this.log(
          "info",
          `connected as ${decoded.client} (${decoded.connectionId}); ` +
            `${decoded.channels} channel(s)` +
            (restarted ? ", resync required" : ""),
        );
        this.startPing();
        return;
      }
      case "error": {
        this.log("error", `[${decoded.code}] ${decoded.message}`);
        this.failCurrent("server error frame");
        return;
      }
      case "goingAway": {
        this.log("warn", `server going away: ${decoded.message}`);
        // The reason enum is the only machine-readable signal; the message text
        // is for humans and is never parsed for a cause.
        if (decoded.reason === CloseReason.RESYNC_REQUIRED) {
          this.enterResyncRequired({
            source: "going-away",
            cause: "unknown",
            detail: decoded.message,
            resumeAfter: this.resumeAfter(),
            firstAvailableSequence: null,
            retryAfterMs: decoded.retryAfterMs > 0 ? decoded.retryAfterMs : null,
          });
          return;
        }
        if (
          decoded.reason === CloseReason.UNAUTHORIZED ||
          decoded.reason === CloseReason.PROTOCOL_ERROR
        ) {
          this.enterFatal(
            decoded.reason === CloseReason.UNAUTHORIZED
              ? "the server refused this client's credential"
              : "the server reported a protocol error",
            frameFence,
          );
          return;
        }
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
        if (this.streamState !== "unverified") {
          this.streamState =
            decoded.containsGap || !this.historyComplete ? "incomplete" : "complete";
        }
        this.log(
          "info",
          `recovery complete through ${decoded.through.toString()} ` +
            `(${decoded.replayed.toString()} frame(s))` +
            (decoded.containsGap ? ", window contains a gap" : ""),
        );
        // A late callback from an old stream or an old attempt is discarded by
        // the upper layer's isCurrentCallback gate; this fence is what it sees.
        this.options.onReplayComplete?.(
          {
            through: decoded.through,
            replayed: decoded.replayed,
            containsGap: decoded.containsGap,
          },
          this.transactionFence(),
        );
        return;
      }
      case "gap": {
        const sequence = BigInt(decoded.sequence);
        if (sequence <= 0n) {
          this.enterFatal(`gap frame carried invalid sequence ${decoded.sequence}`, frameFence);
          return;
        }
        // A hole is a fact about the stream, not a consumable business frame:
        // report it even while the business gate is closed or a backlog exists.
        if (this.streamState !== "unverified") {
          this.streamState = "incomplete";
        }
        if (sequence <= this.consumed || sequence <= this.resumeAfter() || this.gapPositions.has(sequence)) {
          this.log("info", `ignored duplicate gap sequence ${sequence.toString()}`);
          return;
        }
        if (this.gapPositions.size >= this.maxBufferedEvents) {
          this.log("error", "gap backlog exceeded; dropping the socket to replay");
          this.failCurrent("gap backlog exceeded");
          return;
        }
        this.gapPositions.add(sequence);
        try {
          this.options.onGap?.(
            {
              sequence,
              afterSequence: decoded.afterSequence,
              lostCount: decoded.lostCount,
            },
            this.transactionFence(),
          );
        } catch (error) {
          this.enterFatal(`gap callback failed at sequence ${sequence.toString()}: ${String(error)}`, frameFence);
          return;
        }
        void this.drain();
        return;
      }
      case "event": {
        // Consumption is gated on `open`: a frame that arrives while the
        // channel is refusing or rebuilding must not reach the application,
        // whose state is by definition not consistent with it.
        if (this.state !== "open") {
          this.log("warn", `dropped a frame received while ${this.state}`);
          return;
        }
        const sequence = BigInt(decoded.sequence);
        if (sequence <= 0n) {
          this.enterFatal(
            `event frame carried invalid sequence ${decoded.sequence}`,
            frameFence,
          );
          return;
        }
        // Already part of the applied prefix, or already waiting: a duplicate
        // must not run the business callback twice.
        if (
          sequence <= this.consumed ||
          sequence <= this.resumeAfter() ||
          this.gapPositions.has(sequence) ||
          this.pending.has(sequence)
        ) {
          this.log("info", `ignored duplicate event sequence ${sequence.toString()}`);
          return;
        }
        // Browsers cannot pause the TCP stream, so the honest degradation is
        // to drop this socket and replay from the last applied position once
        // the consumer catches up. The queue itself is never unbounded.
        if (this.pending.size >= this.maxBufferedEvents) {
          this.log(
            "error",
            `application backlog reached ${this.maxBufferedEvents} event(s); dropping the socket to replay from ${this.resumeAfter().toString()}`,
          );
          this.failCurrent("application backlog exceeded");
          return;
        }
        if (sequence > this.received) {
          this.received = sequence;
        }
        this.pending.set(sequence, { event: decoded.event, fence: frameFence });
        // The drain is single-flight, but this call is deliberately not
        // awaited: a synchronous callback must apply before this frame returns,
        // and an asynchronous one is sequenced by the loop itself.
        void this.drain();
        return;
      }
      case "ignore":
        return;
    }
  }

  /** Position a resume request may honestly ask for. */
  private resumeAfter(): bigint {
    return this.applied > this.retentionFloor ? this.applied : this.retentionFloor;
  }

  /** Clears watermarks that belong to one epoch/stream. */
  private resetPositions(): void {
    this.received = 0n;
    this.applied = 0n;
    this.retentionFloor = 0n;
    this.consumed = 0n;
    this.gapPositions.clear();
    this.streamState = "unverified";
    this.historyComplete = false;
  }

  /**
   * Drops queued frames and invalidates every drain that may still be running.
   *
   * The token check is what prevents an old asynchronous callback or its
   * `finally` from touching a newer stream.
   */
  private resetDrain(): void {
    this.pending.clear();
    // A hole seen on a socket that is going away is replayed on the next one
    // from the applied prefix, so the local cursor restarts there too.
    this.gapPositions.clear();
    this.consumed = this.applied;
    this.drainToken += 1;
    this.draining = false;
    this.received = this.applied;
  }

  /** Clears both the queued events and every position for a new stream. */
  private resetStreamState(): void {
    this.resetPositions();
    this.resetDrain();
  }

  /**
   * Lets the upper layer retry a pending event without waiting for a new frame.
   *
   * This is the recovery edge for `canConsume` turning true: the callback
   * returned `false` earlier, so the frame is still in the bounded queue.
   */
  public resumeDrain(): void {
    if (this.draining || (this.pending.size === 0 && this.gapPositions.size === 0)) {
      return;
    }
    void this.drain();
  }

  /**
   * Applies the continuous prefix, one event at a time.
   *
   * Only the sequence directly after `resumeAfter()` may run. A hole stops the
   * loop; a callback returning `false` leaves its frame pending; a throw is
   * fatal and never advances the prefix.
   */
  private async drain(): Promise<void> {
    if (this.draining) {
      return;
    }
    this.draining = true;
    const token = this.drainToken;
    try {
      for (;;) {
        if (token !== this.drainToken) {
          return;
        }
        const next = this.consumed + 1n;
        // A Fresh connection may have been told that everything before the
        // eviction floor is gone. Stepping the cursor to the floor is not an
        // application: nothing is reported as applied and the applied watermark
        // stays where it was.
        if (next <= this.retentionFloor) {
          this.consumed = this.retentionFloor;
          continue;
        }
        // A Gap is a recorded hole at a real Journal position. Stepping over it
        // keeps the prefix moving without ever running the business callback or
        // moving `applied`.
        if (this.gapPositions.delete(next)) {
          this.consumed = next;
          continue;
        }
        const entry = this.pending.get(next);
        if (entry === undefined) {
          return;
        }
        let outcome: boolean | void;
        try {
          const result = this.options.onEvent?.(entry.event, entry.fence);
          if (typeof result === "object" && result !== null) {
            outcome = await result;
          } else {
            outcome = result;
          }
        } catch (error) {
          if (token !== this.drainToken) {
            return;
          }
          this.log(
            "error",
            `application rejected event ${next.toString()}: ${String(error)}`,
          );
          this.enterFatal(
            `event application failed at sequence ${next.toString()}`,
            entry.fence,
          );
          return;
        }
        if (token !== this.drainToken) {
          return;
        }
        if (outcome === false) {
          // Not accepted yet. The frame stays pending and the next resumeDrain
          // (or a later frame) retries from the same sequence.
          return;
        }
        this.pending.delete(next);
        this.consumed = next;
        if (next > this.applied) {
          this.applied = next;
        }
      }
    } finally {
      // A stale drain must not clear the flag for the generation that
      // replaced it; resetDrain already cleared it for that generation.
      if (token === this.drainToken) {
        this.draining = false;
      }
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

  /** Drops the current socket without deciding what happens next. */
  private discardSocket(reason = "leaving session"): void {
    // Even if the socket was already cleared, queued frames and an in-flight
    // drain belong to the stream that is ending.
    this.resetDrain();
    const socket = this.socket;
    this.socket = null;
    if (socket === null) {
      return;
    }
    detach(socket);
    try {
      socket.close(1011, reason);
    } catch {
      // Already closed.
    }
  }

  /**
   * Enters `resync_required` and stops retrying.
   *
   * Idempotent on purpose: `Welcome` and `GoingAway` describe one refusal, and
   * only the first of them may reach the upper layer.
   */
  private enterResyncRequired(
    request: ResyncRequest,
    fence: StreamFence = this.frameFence(),
  ): void {
    if (this.state === "resync_required") {
      this.log("info", "resynchronisation already required; ignoring the repeat");
      return;
    }
    this.resyncAttempts += 1;
    // A rebuild that the server refuses again must not be repeatable forever:
    // past the bound, the channel stops and reports, leaving recovery to a
    // human rather than to another round trip.
    if (this.resyncAttempts > this.maxResyncAttempts) {
      this.enterFatal(
        `the server refused recovery ${this.resyncAttempts} times in a row`,
        fence,
      );
      return;
    }
    this.discardSocket();
    // The refusal invalidates the position it mentions. The request was built
    // before this point and is what the upper layer receives.
    this.resetPositions();
    this.clearTimers();
    this.setState("resync_required");
    this.log(
      "warn",
      `recovery refused via ${request.source}; automatic retry stopped`,
    );
    if (!this.resyncNotified) {
      this.resyncNotified = true;
      this.options.onResynchronisationRequired?.(request, fence);
    }
  }

  /** Enters `failed`: retrying cannot fix the reported condition. */
  private enterFatal(detail: string, fence: StreamFence = this.frameFence()): void {
    this.discardSocket();
    this.clearTimers();
    this.setState("failed");
    this.log("error", `fatal: ${detail}; not retrying`);
    this.options.onFatal?.(detail, fence);
  }

  /**
   * Ends a ticket-bound Fresh attempt without scheduling another one.
   *
   * Returns false when no Fresh attempt is in flight, so ordinary reconnect
   * failures keep their normal backoff behaviour.
   */
  private failFresh(reason: string): boolean {
    const ticket = this.freshTicket;
    if (ticket === null) {
      return false;
    }
    const fence: TransactionFence = {
      streamGen: this.streamGen,
      batch: ticket.batch,
      attempt: ticket.attempt,
    };
    this.freshTicket = null;
    this.stopped = true;
    this.clearTimers();
    this.discardSocket(reason);
    this.setState("closed");
    this.log("warn", `Fresh connection failed before Welcome: ${reason}; not retrying`);
    this.options.onFreshFailure?.(reason, fence);
    return true;
  }

  /** Closes the current attempt and schedules the next one. */
  private failCurrent(reason: string, overrideDelayMs?: number): void {
    // Failures during a ticket-bound Fresh attempt are reported upwards and stop
    // the channel; scheduling the normal retry would re-offer the refused
    // position (or reopen Fresh) without the human's authorisation.
    if (this.failFresh(reason)) {
      return;
    }
    this.clearTimers();
    this.discardSocket(reason);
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
