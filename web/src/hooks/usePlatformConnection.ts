/**
 * One hook that owns the connection lifecycle for the whole app.
 *
 * Components stay presentational: they receive plain view data and callbacks.
 * Everything that can fail — the transport, the socket, the retry loop — is
 * confined here, so there is exactly one place where a connection is opened and
 * exactly one place that closes it.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { CLIENT_ID, SystemApi, createTransport } from "../api/grpcWeb";
import { PushChannel } from "../api/pushChannel";
import type { GapObservation, PushChannelOptions, ReplayCompleteInfo } from "../api/pushChannel";
import { Channel } from "../gen/quant/v1/events_pb";
import type {
  ComponentHealth,
  Echo,
  GapInterval,
  Handshake,
  HealthEvent,
  HealthReport,
  PushEvent,
  PushState,
  RecoveryState,
  ServerInfo,
  StreamFence,
  TransactionFence,
  TransportLogEntry,
  WelcomeObservation,
} from "../models";
import {
  applyGapReport,
  applyHistoryComplete,
  applyInitialWelcome,
  type IntegrityUpdateResult,
  applyOrdinaryWelcome,
  applyProbeOutcome,
  type ProbeOutcome,
  canConfirm,
  canConsume,
  canProbe,
  commitFreshWelcome,
  completeRecoveryEvidence,
  confirmRecovery,
  createRecoveryState,
  failFreshAttempt,
  failRebuildEvidence,
  guardIntegrityBinding,
  isCurrentCallback,
  isFreshFrame,
  requestResync,
  retryRecovery,
  stopRecovery,
} from "../state/recoveryController";
import {
  enqueuePendingGaps,
  type PendingGapBatch,
  resolvePendingGaps,
} from "../state/pendingGapQueue";
import { projectDimensions, type ConnectionDimensions } from "../state/recoveryDimensions";

/** Everything the dashboard renders. */
export interface ConnectionView {
  readonly server: ServerInfo | null;
  readonly handshake: Handshake | null;
  readonly health: HealthReport | null;
  readonly echo: Echo | null;
  readonly frames: readonly HealthEvent[];
  readonly pushState: PushState;
  readonly pushEvents: readonly PushEvent[];
  readonly log: readonly TransportLogEntry[];
  readonly busy: boolean;
  readonly error: string | null;
  /** True while the server has refused recovery and the app must rebuild. */
  readonly resyncRequired: boolean;
  /** True when the last recovery was honoured over a history with a hole. */
  readonly historyIncomplete: boolean;
  /** The authoritative recovery snapshot; components only render it. */
  readonly recovery: RecoveryState;
  /** B-6: stream, application and transport as three separate facts. */
  readonly dimensions: ConnectionDimensions;
  /** Whether the human confirmation action is currently legal. */
  readonly canConfirmRecovery: boolean;
  /** Why the last rebuild attempt failed; never part of the phase decision. */
  readonly recoveryFailure: RecoveryFailure | null;
  /** A user-visible epoch transition, if one happened in this session. */
  readonly epochChange: EpochChangeNotice | null;
}

/** The reason a rebuild stopped before it could ask for confirmation. */
export interface RecoveryFailure {
  readonly kind: "probe_failed" | "probe_timeout" | "evidence_incomplete" | "fresh_failed";
  readonly detail: string;
}

/** An observed epoch transition. Epochs stay opaque strings. */
export interface EpochChangeNotice {
  readonly from: string;
  readonly to: string;
}

/** The default probe budget from the design; callers may override it. */
export const DEFAULT_PROBE_TIMEOUT_MS = 10_000;

export interface PlatformConnectionOptions {
  readonly probeTimeoutMs?: number;
  /**
   * Test seam: constructs the push channel instead of opening a real socket.
   * Production never sets this, so the hook still owns exactly one transport.
   */
  readonly channelFactory?: (options: PushChannelOptions) => PushChannel;
}

/**
 * One unary probe request. The ticket is the request identity: two probes in
 * the same stream/batch/attempt still have different tickets, so an older one
 * can never settle the newer one.
 */
export interface ProbeTicket {
  readonly id: number;
  readonly fence: TransactionFence;
}

interface ActiveProbe {
  readonly ticket: ProbeTicket;
  readonly timer: ReturnType<typeof setTimeout>;
  readonly onTimeout: (fence: TransactionFence) => void;
}

/**
 * Owns the single in-flight unary probe. Every mutation checks ticket identity
 * first, so a late success, failure or timeout from a superseded request is a
 * no-op. It never schedules a retry of its own.
 */
export class ProbeRequestGate {
  private nextId = 0;
  private active: ActiveProbe | null = null;
  private disposed = false;

  /** Starts one request, superseding any older one. Null after disposal. */
  start(
    fence: TransactionFence,
    timeoutMs: number,
    onTimeout: (fence: TransactionFence) => void,
  ): ProbeTicket | null {
    this.cancel();
    if (this.disposed) {
      return null;
    }
    const ticket: ProbeTicket = { id: (this.nextId += 1), fence };
    const timer = setTimeout(() => {
      this.expire(ticket);
    }, timeoutMs);
    this.active = { ticket, timer, onTimeout };
    return ticket;
  }

  /** True only for the one request that may still settle. */
  isCurrent(ticket: ProbeTicket): boolean {
    return !this.disposed && this.active !== null && this.active.ticket === ticket;
  }

  /** The fence of the live request, if any. */
  currentFence(): TransactionFence | null {
    return this.disposed || this.active === null ? null : this.active.ticket.fence;
  }

  /**
   * Atomically proves the ticket is still current and releases its timer.
   * Returns the fence to apply, or null when the request is stale.
   */
  take(ticket: ProbeTicket): TransactionFence | null {
    if (!this.isCurrent(ticket)) {
      return null;
    }
    this.clearActive();
    return ticket.fence;
  }

  /** Fires a deadline only when it still belongs to the live request. */
  expire(ticket: ProbeTicket): boolean {
    if (!this.isCurrent(ticket)) {
      return false;
    }
    const active = this.active;
    this.clearActive();
    if (active !== null) {
      active.onTimeout(ticket.fence);
    }
    return true;
  }

  /** Drops the live request and its timer; a later result is stale. */
  cancel(): void {
    this.clearActive();
  }

  /** Component teardown: no late result may settle or fire a deadline. */
  dispose(): void {
    this.disposed = true;
    this.clearActive();
  }

  /** React StrictMode runs cleanup and setup again on the same instance. */
  resume(): void {
    this.disposed = false;
  }

  private clearActive(): void {
    if (this.active !== null) {
      clearTimeout(this.active.timer);
      this.active = null;
    }
  }
}

/** Applies a probe result only when its ticket is still the live request. */
export function applyProbeTicket(
  gate: ProbeRequestGate,
  ticket: ProbeTicket,
  state: RecoveryState,
  outcome: ProbeOutcome,
): { readonly state: RecoveryState; readonly settled: boolean } {
  const fence = gate.take(ticket);
  if (fence === null) {
    return { state, settled: false };
  }
  return { state: applyProbeOutcome(state, fence, outcome), settled: true };
}

/** Actions the dashboard can trigger. */
export interface ConnectionActions {
  refresh(): void;
  runEcho(): void;
  startStream(): void;
  stopStream(): void;
  reconnectPush(): void;
  disconnectPush(): void;
  /**
   * Confirms that the application has rebuilt its state, letting the channel
   * reconnect from scratch. This is the only confirmation path.
   */
  resumeConsumption(): void;
  /** An explicit user retry after rebuildFailed; never automatic. */
  retryRecovery(): void;
}

/** Bounded log, so a long-running session cannot grow without limit. */
const MAX_LOG = 200;

/** Prepends entries and trims, keeping the newest. */
function pushCapped<T>(current: readonly T[], added: readonly T[], cap = MAX_LOG): T[] {
  return [...added, ...current].slice(0, cap);
}

/** Generates a correlation id for a browser-initiated call. */
function requestId(prefix: string): string {
  return `web-${prefix}-${Math.random().toString(16).slice(2, 10)}`;
}

/**
 * D-01: a unary probe result may only become evidence while the transaction
 * that started it is still current. The fence is the one captured when the
 * probe began, never one re-read from the live state on return.
 */
export function applyProbeEvidence(
  state: RecoveryState,
  fence: TransactionFence,
): RecoveryState {
  if (state.phase !== "rebuilding" || !isCurrentCallback(state, fence)) {
    return state;
  }
  return completeRecoveryEvidence(state, fence);
}

/**
 * H-15: every replay-complete report enters through the same integrity gate.
 * A report from a superseded stream, batch or attempt is discarded before any
 * gap is normalized or merged, and the archive history is never touched here.
 */
export function applyReplayCompleteReport(
  state: RecoveryState,
  report: {
    readonly epoch: string;
    readonly gaps: readonly GapInterval[];
    readonly fence: TransactionFence;
  },
): IntegrityUpdateResult {
  return applyGapReport(state, {
    epoch: report.epoch,
    gaps: report.gaps,
    fence: report.fence,
  });
}

/**
 * A transport-fatal callback is terminal. A stale one is ignored entirely, so
 * an old socket cannot stop the live generation.
 */
export function applyFatalCallback(
  state: RecoveryState,
  fence: StreamFence,
): RecoveryState {
  // A user stop and a fatal are both terminal: neither may be replaced by a
  // callback that arrives later, even on the live stream.
  if (state.phase === "stopped" || state.phase === "fatal") {
    return state;
  }
  if (!isFreshFrame(state, fence)) {
    return state;
  }
  return { ...stopRecovery(state), phase: "fatal" };
}

/** The outcome of one Welcome at the application boundary. */
export interface WelcomeCallbackResult {
  readonly state: RecoveryState;
  readonly action: "applied" | "committed" | "dropped";
  /** Whether the transport may open on this Welcome. */
  readonly accept: boolean;
  /** Whether the rebuild now needs the unary probe. */
  readonly probe: boolean;
}

/**
 * The single Welcome gate. It is used by the hook and by the D33-B tests, so
 * there is one place where stream, batch and attempt are compared.
 */
export function applyWelcomeCallback(
  state: RecoveryState,
  welcome: WelcomeObservation,
  fence: TransactionFence,
): WelcomeCallbackResult {
  if (state.phase === "idle") {
    const next = applyInitialWelcome(state, welcome);
    return {
      state: next,
      action: "applied",
      accept: next.phase !== "fatal",
      probe: canProbe(next),
    };
  }
  if (state.phase === "steady") {
    if (!isCurrentCallback(state, fence)) {
      return { state, action: "dropped", accept: false, probe: false };
    }
    const next = applyOrdinaryWelcome(state, welcome);
    return { state: next, action: "applied", accept: true, probe: canProbe(next) };
  }
  if (state.phase === "freshConnecting") {
    if (!isCurrentCallback(state, fence)) {
      return { state, action: "dropped", accept: false, probe: false };
    }
    const result = commitFreshWelcome(state, welcome);
    const committed = result.status === "committed";
    return {
      state: result.state,
      action: committed ? "committed" : "applied",
      accept: committed,
      probe: canProbe(result.state),
    };
  }
  // S7: a recovery transaction, a stop or a fatal state ignores an ordinary
  // Welcome. The probe may still be refreshed against the new stream.
  return { state, action: "dropped", accept: false, probe: canProbe(state) };
}

/** Wires the two transports into one view. */
/** The outcome of the one ordered consumption settlement. */
export type ConsumptionAction = "gap_resync" | "gap_blocked" | "drained" | "idle";

export interface ConsumptionSettlement {
  readonly recovery: RecoveryState;
  /** Only the two members settlement uses; tests can pass a spy. */
  readonly channel: Pick<PushChannel, "currentStreamGen" | "resumeDrain">;
  readonly pendingGap: PendingGapBatch | null;
  readonly publishRecovery: (next: RecoveryState) => void;
  readonly requestProbe: () => void;
  readonly warn: (message: string) => void;
}

/**
 * B-6 / D-34: settle consumption in exactly one order.
 *
 * Reaching `steady` proves the *recovery* state, not the *stream*. A Gap that
 * was observed while the snapshot was rebuilding is still an unresolved hole.
 * The queued evidence must therefore force the unified resync before any
 * pending business frame is retried: `resumeDrain` skips a hole's position but
 * then applies the next business event, which would let `applied` cross a gap
 * we never resolved.
 *
 * Gap evidence from a superseded stream generation says nothing about the live
 * stream, so it is discarded and the normal gate applies.
 */
export function settleRecoveryConsumption(ctx: ConsumptionSettlement): ConsumptionAction {
  const queued = resolvePendingGaps(ctx.pendingGap, ctx.recovery.streamGen);
  if (queued !== null && ctx.recovery.phase === "steady" && ctx.recovery.observedEpoch !== null) {
    const fence: TransactionFence = {
      streamGen: ctx.recovery.streamGen,
      batch: ctx.recovery.batch,
      attempt: ctx.recovery.attempt,
    };
    const result = applyGapReport(ctx.recovery, {
      epoch: ctx.recovery.observedEpoch,
      gaps: queued.gaps,
      fence,
    });
    const recorded = result.status === "applied" ? result.state : ctx.recovery;
    if (result.status === "applied") {
      ctx.publishRecovery(recorded);
    }
    const next = requestResync(recorded, fence, "queued_gap");
    if (next !== recorded) {
      ctx.publishRecovery(next);
      ctx.warn("a previously observed stream gap still requires a resync");
      ctx.requestProbe();
      return "gap_resync";
    }
    // A steady snapshot with a current fence always leaves through the line
    // above. Blocking here rather than draining keeps the gate closed if that
    // invariant is ever broken; it never invents a business event.
    ctx.warn("a queued stream gap could not start a resync; consumption stays closed");
    return "gap_blocked";
  }
  if (ctx.recovery.phase !== "steady") {
    return "idle";
  }
  if (canConsume(guardIntegrityBinding(ctx.recovery), { streamGen: ctx.channel.currentStreamGen })) {
    ctx.channel.resumeDrain();
    return "drained";
  }
  return "idle";
}

export function usePlatformConnection(
  baseUrl = "",
  options: PlatformConnectionOptions = {},
): {
  view: ConnectionView;
  actions: ConnectionActions;
} {
  const probeTimeoutMs = options.probeTimeoutMs ?? DEFAULT_PROBE_TIMEOUT_MS;
  const channelFactory = options.channelFactory;
  const [server, setServer] = useState<ServerInfo | null>(null);
  const [handshake, setHandshake] = useState<Handshake | null>(null);
  const [health, setHealth] = useState<HealthReport | null>(null);
  const [echo, setEcho] = useState<Echo | null>(null);
  const [frames, setFrames] = useState<readonly HealthEvent[]>([]);
  const [pushState, setPushState] = useState<PushState>("idle");
  const [pushEvents, setPushEvents] = useState<readonly PushEvent[]>([]);
  const [log, setLog] = useState<readonly TransportLogEntry[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [resyncRequired, setResyncRequired] = useState(false);
  const [historyIncomplete, setHistoryIncomplete] = useState(false);
  const [recovery, setRecovery] = useState<RecoveryState>(() => createRecoveryState());
  const [recoveryFailure, setRecoveryFailure] = useState<RecoveryFailure | null>(null);
  const [epochChange, setEpochChange] = useState<EpochChangeNotice | null>(null);

  /** Lets the channel's refusal callback reload without a dependency cycle. */
  const refreshRef = useRef<() => void>(() => {});
  /** Orders unary refreshes so a stale completion cannot clear a new one's busy. */
  const refreshSeq = useRef(0);

  /** The authoritative recovery snapshot; components never mutate it. */
  const recoveryRef = useRef<RecoveryState>(recovery);
  /**
   * The one live unary probe. Request identity lives in the gate, not in a
   * shared fence ref: a late result can only settle the ticket it was issued.
   */
  const probeGateRef = useRef<ProbeRequestGate | null>(null);
  if (probeGateRef.current === null) {
    probeGateRef.current = new ProbeRequestGate();
  }
  const probeGate = probeGateRef.current;

  // Component teardown invalidates any in-flight request and its deadline.
  useEffect(() => {
    probeGate.resume();
    return () => {
      probeGate.dispose();
    };
  }, [probeGate]);

  const publishRecovery = useCallback((next: RecoveryState) => {
    const previous = recoveryRef.current;
    recoveryRef.current = next;
    setRecovery(next);
    // Entering a recovery transaction isolates the old business view: the
    // previous epoch's events must not stay on screen behind a paused gate.
    // A stop or a fatal keeps them, because those states prove nothing about
    // the business state itself (§5.6).
    const transactional =
      next.phase === "rebuilding" ||
      next.phase === "rebuildFailed" ||
      next.phase === "awaitingConfirmation" ||
      next.phase === "freshConnecting";
    if (transactional && previous.phase !== next.phase) {
      setPushEvents([]);
      setFrames([]);
    }
    if (
      previous.observedEpoch !== null &&
      next.observedEpoch !== null &&
      previous.observedEpoch !== next.observedEpoch
    ) {
      setEpochChange({ from: previous.observedEpoch, to: next.observedEpoch });
    }
    if (next.phase === "steady") {
      // The transaction is over; a historical epoch change must not keep
      // presenting itself as the current recovery state.
      setEpochChange(null);
    }
    setResyncRequired(
      next.phase === "rebuilding" ||
        next.phase === "rebuildFailed" ||
        next.phase === "awaitingConfirmation" ||
        next.phase === "freshConnecting",
    );
  }, []);

  /**
   * Starts the unary probe only while a rebuild is actually waiting for it.
   * The fence is captured before the request leaves, so a late result from an
   * older stream or attempt can never be promoted into evidence.
   */
  const requestProbe = useCallback(() => {
    const state = recoveryRef.current;
    // Only a live rebuild can turn a probe into evidence. `rebuildFailed` is
    // deliberately excluded: retrying it needs an explicit user action, not a
    // silent probe loop.
    if (state.phase !== "rebuilding") {
      return;
    }
    const active = probeGate.currentFence();
    if (active !== null) {
      if (
        active.streamGen === state.streamGen &&
        active.batch === state.batch &&
        active.attempt === state.attempt
      ) {
        return;
      }
      // The transaction moved on: the older request may still be in flight,
      // but it can no longer settle anything.
      probeGate.cancel();
    }
    refreshRef.current();
  }, [probeGate]);

  /**
   * Retries a rebuild whose Fresh attempt was refused. This is only reachable
   * from a user action and never opens consumption; it starts one new attempt
   * and asks for fresh evidence.
   */
  const retryRebuild = useCallback((): boolean => {
    const channel = channelRef.current;
    const state = recoveryRef.current;
    if (channel === null || state.phase !== "rebuildFailed") {
      return false;
    }
    const fence: TransactionFence = {
      streamGen: channel.currentStreamGen,
      batch: state.batch,
      attempt: state.attempt,
    };
    const next = retryRecovery(state, fence);
    if (next === state) {
      return false;
    }
    probeGate.cancel();
    setRecoveryFailure(null);
    publishRecovery(next);
    requestProbe();
    return true;
  }, [probeGate, publishRecovery, requestProbe]);

  const appendLog = useCallback((entry: TransportLogEntry) => {
    setLog((current) => pushCapped(current, [entry]));
  }, []);

  // One API instance for the app's lifetime. Rebuilding it per render would
  // recreate the transport (and its fetch plumbing) on every state change.
  const api = useMemo(
    () => new SystemApi(createTransport({ baseUrl }), appendLog),
    [baseUrl, appendLog],
  );

  const channelRef = useRef<PushChannel | null>(null);
  const streamAbort = useRef<{ cancelled: boolean } | null>(null);
  /**
   * Gap frames seen while the recovery snapshot was not steady yet.
   *
   * A hole in the stream is a fact, not a business event: the transport reports
   * it even when consumption is closed, so dropping it here would lose the one
   * signal that says the stream is not continuous. The queue is tiny and bounded
   * because a server emits one Gap per pump lag, not per lost event.
   */
  const pendingGaps = useRef<PendingGapBatch | null>(null);

  // Build the push channel once; it supervises itself from then on.
  useEffect(() => {
    const channelOptions: PushChannelOptions = {
      clientId: CLIENT_ID,
      channels: [Channel.HEALTH, Channel.LOG, Channel.SYSTEM],
      onLog: appendLog,
      readRecoveryState: () => recoveryRef.current,
      onStateChange: (next) => {
        setPushState(next);
        if (next !== "open" && recoveryRef.current.transportState !== "closed") {
          recoveryRef.current = { ...recoveryRef.current, transportState: "closed" };
        }
      },
      onStreamOpen: (fence: StreamFence) => {
        // One new socket is one new generation. Keeping the captured value
        // here, rather than reading it later, is what makes every callback
        // below testable against the stream that produced it. Publishing it
        // keeps the view's canConfirm fence aligned with the live socket, so a
        // user action after a reconnect is not rejected as stale.
        const next = { ...recoveryRef.current, streamGen: fence.streamGen };
        if (next.streamGen !== recoveryRef.current.streamGen) {
          // D-35: a hole recorded against the previous generation cannot be
          // attributed to this one. A hole on the new socket arrives after
          // this point and is recorded against the new generation.
          pendingGaps.current = null;
          publishRecovery(next);
          // A probe issued on the old stream can never describe the new one.
          // Replacing it is not a retry loop: it is one probe per generation.
          if (next.phase === "rebuilding") {
            requestProbe();
          }
        }
      },
      onEvent: (event, fence) => {
        // D-09: a business frame is the point where an integrity record that
        // cannot be attributed to the observed epoch becomes observable. Fail
        // closed before the consumption gate so the stale record is never used.
        const guarded = guardIntegrityBinding(recoveryRef.current);
        if (guarded !== recoveryRef.current) {
          publishRecovery(guarded);
        }
        // D-34: an unresolved hole in this generation forbids consumption even
        // if a recovery snapshot just became steady. The transport may call
        // this synchronously from a frame that beats the settlement effect, so
        // the check must live here rather than only in the effect order.
        if (resolvePendingGaps(pendingGaps.current, fence.streamGen) !== null) {
          return false;
        }
        // D-04: an event from a superseded stream is not allowed to advance
        // the sequence or the business view. canConsume is the only gate.
        if (!canConsume(guarded, fence)) {
          // D-30-A: the transport keeps this frame pending. Returning false is
          // not a failure: the consumption gate opens later and resumeDrain
          // retries this exact sequence without needing a new server frame.
          return false;
        }
        setPushEvents((current) => pushCapped(current, [event], 50));
        if (event.kind === "health") {
          setFrames((current) => pushCapped(current, [{ sequence: event.sequence, status: event.health.status, components: [event.health] }], 50));
        }
        return true;
      },
      onGap: (gap: GapObservation, fence: TransactionFence) => {
        // Gap.after_sequence is the last recorded anchor, not the first lost
        // sequence, and lost_count is the number of events after it. The
        // integrity record uses a half-open interval, so the missing business
        // events are [anchor + 1, anchor + lost + 1).
        if (gap.lostCount <= 0n) {
          return;
        }
        const interval: GapInterval = {
          fromSequence: gap.afterSequence + 1n,
          toSequence: gap.afterSequence + gap.lostCount + 1n,
        };
        const state = recoveryRef.current;
        if (state.phase !== "steady" || state.observedEpoch === null) {
          const previous = pendingGaps.current;
          const queued = enqueuePendingGaps(previous, fence.streamGen, [interval]);
          pendingGaps.current = queued.batch;
          if (queued.collapsed && previous?.collapsed !== true) {
            appendLog({
              at: new Date(),
              level: "warn",
              source: "websocket",
              message: "pending Gap evidence exceeded its interval bound; widened to one conservative interval instead of dropping any",
            });
          }
          return;
        }
        const result = applyGapReport(state, {
          epoch: state.observedEpoch,
          gaps: [interval],
          fence,
        });
        const recorded = result.status === "applied" ? result.state : state;
        // B-6 / D-34: a Gap is never a business event. Record the evidence and
        // leave steady through the one mustResync entry; the channel's applied
        // prefix now stops before the hole, and every later event is refused by
        // canConsume until a confirmed Fresh rebuild has completed.
        const next = requestResync(recorded, fence, "gap");
        if (next !== state) {
          publishRecovery(next);
          appendLog({
            at: new Date(),
            level: "warn",
            source: "websocket",
            message: "stream gap proved a missing interval; a resync is required before business consumption",
          });
          requestProbe();
        } else if (result.status !== "unchanged" && result.status !== "stale_fence") {
          const queued = enqueuePendingGaps(pendingGaps.current, fence.streamGen, [interval]);
          pendingGaps.current = queued.batch;
        }
      },
      onWelcome: (welcome: WelcomeObservation, fence: TransactionFence) => {
        const result = applyWelcomeCallback(recoveryRef.current, welcome, fence);
        if (result.action === "dropped") {
          appendLog({
            at: new Date(),
            level: "warn",
            source: "websocket",
            message: "discarded a Welcome from a superseded generation or phase",
          });
          if (result.probe) {
            requestProbe();
          }
          return false;
        }
        publishRecovery(result.state);
        if (result.probe) {
          requestProbe();
        }
        if (result.action === "committed") {
          appendLog({
            at: new Date(),
            level: "info",
            source: "websocket",
            message: "Fresh Welcome committed; consumption resumed on the new generation",
          });
        }
        return result.accept;
      },
      onHistoryIncomplete: (info, fence) => {
        if (!isFreshFrame(recoveryRef.current, fence)) {
          return;
        }
        // Not a failure: the connection is usable, but the hole has to be
        // visible so nobody reads the partial history as the whole story.
        setHistoryIncomplete(true);
        appendLog({
          at: new Date(),
          level: "warn",
          source: "websocket",
          message: `history before sequence ${info.firstAvailableSequence.toString()} is no longer retained`,
        });
      },
      onReplayComplete: (info: ReplayCompleteInfo, fence: TransactionFence) => {
        const state = recoveryRef.current;
        if (!isFreshFrame(state, fence) || state.observedEpoch === null) {
          return;
        }
        // B-6 / D-37: the replay terminator is evidence about the window, not
        // an authorisation. A window that contains a Gap or that starts after
        // an evicted prefix proves the stream is incomplete; it must leave
        // steady through the same mustResync entry as a Gap frame. `through`
        // and `replayed` describe server writes, never business applications.
        const incomplete = channelRef.current?.currentStreamState === "incomplete";
        if (info.containsGap || incomplete) {
          const next = requestResync(state, fence, "replay_complete_incomplete");
          if (next !== state) {
            publishRecovery(next);
            requestProbe();
          }
          appendLog({
            at: new Date(),
            level: "warn",
            source: "websocket",
            message: `replay window is incomplete (contains_gap=${String(info.containsGap)}); a resync is required`,
          });
          return;
        }
        // H-13: only now may a gap-free, complete history upgrade an unproven
        // record to verified. It changes evidence, not the consumption phase.
        const result = applyHistoryComplete(state, state.observedEpoch, true, fence);
        if (result.status === "applied") {
          publishRecovery(result.state);
        }
      },
      onResynchronisationRequired: (request, fence) => {
        const state = recoveryRef.current;
        if (!isFreshFrame(state, fence)) {
          appendLog({
            at: new Date(),
            level: "warn",
            source: "websocket",
            message: "discarded a recovery refusal from a superseded stream",
          });
          return;
        }
        // Nothing derived from the old stream survives: the application rebuilds
        // from scratch. A steady controller starts one new transaction through
        // the identical mustResync entry; one already rebuilding keeps its
        // current transaction rather than opening a competing one.
        const next = requestResync(
          state,
          { streamGen: fence.streamGen, batch: state.batch, attempt: state.attempt },
          "server_resync_required",
        );
        publishRecovery(next);
        setPushEvents([]);
        setFrames([]);
        appendLog({
          at: new Date(),
          level: "warn",
          source: "websocket",
          message: `server refused the recovery (${request.source}); rebuilding application state`,
        });
        requestProbe();
      },
      onFreshFailure: (detail, fence) => {
        const next = failFreshAttempt(recoveryRef.current, fence);
        if (next === recoveryRef.current) {
          return;
        }
        probeGate.cancel();
        setRecoveryFailure({ kind: "fresh_failed", detail });
        publishRecovery(next);
        appendLog({
          at: new Date(),
          level: "warn",
          source: "websocket",
          message: `Fresh connection failed before Welcome: ${detail}`,
        });
      },
      onFatal: (detail, fence) => {
        const next = applyFatalCallback(recoveryRef.current, fence);
        if (next === recoveryRef.current) {
          return;
        }
        // A fatal ends the transaction; its probe must not fire later.
        probeGate.cancel();
        publishRecovery(next);
        setError(detail);
      },
    };
    const channel = channelFactory === undefined ? new PushChannel(channelOptions) : channelFactory(channelOptions);
    channelRef.current = channel;
    channel.connect();
    return () => {
      channel.close();
      channelRef.current = null;
    };
  }, [appendLog, channelFactory, probeGate, publishRecovery, requestProbe]);

  // B-6 / D-34: one settlement orders queued Gap evidence before the drain.
  // Two independent effects lost this race: while they were declared in this
  // order, reaching steady retried pending business frames before the queued
  // hole started its resync. Both decisions now happen in one function.
  useEffect(() => {
    const channel = channelRef.current;
    if (channel === null) {
      return;
    }
    if (recovery.phase !== "steady" || recovery.observedEpoch === null) {
      return;
    }
    // The queue is cleared only at the settlement point, and only when the
    // snapshot is steady: a non-steady render must not forget the evidence.
    const queued = pendingGaps.current;
    pendingGaps.current = null;
    settleRecoveryConsumption({
      recovery,
      channel,
      pendingGap: queued,
      publishRecovery,
      requestProbe,
      warn: (message) => {
        appendLog({ at: new Date(), level: "warn", source: "websocket", message });
      },
    });
  }, [recovery, pushState, publishRecovery, requestProbe, appendLog]);

  /** Runs the unary probe set: version, handshake, health. */
  const refresh = useCallback(() => {
    setBusy(true);
    setError(null);
    const seq = (refreshSeq.current += 1);
    // A probe belongs to the transaction that was current when the request
    // left. The ticket is captured here and is the only thing its callbacks
    // may use; `probeGate.currentFence()` is never re-read after an await.
    let request: ProbeTicket | null = null;
    if (recoveryRef.current.phase === "rebuilding" && probeGate.currentFence() === null) {
      const fence: TransactionFence = {
        streamGen: recoveryRef.current.streamGen,
        batch: recoveryRef.current.batch,
        attempt: recoveryRef.current.attempt,
      };
      request = probeGate.start(fence, probeTimeoutMs, (timedFence) => {
        const next = applyProbeOutcome(recoveryRef.current, timedFence, "timeout");
        if (next !== recoveryRef.current) {
          setRecoveryFailure({
            kind: "probe_timeout",
            detail: `the unary probe did not finish within ${probeTimeoutMs} ms`,
          });
          publishRecovery(next);
        }
      });
    }
    void (async () => {
      try {
        const [version, negotiated, report] = await Promise.all([
          api.getVersion(),
          api.negotiate(requestId("neg")),
          api.getHealth(),
        ]);
        setServer(version);
        setHandshake(negotiated);
        setHealth(report);
        if (request !== null) {
          // A stale ticket proves this response belongs to a request that was
          // superseded, timed out or cancelled. It may not touch the live one.
          const result = applyProbeTicket(probeGate, request, recoveryRef.current, "success");
          if (!result.settled) {
            return;
          }
          if (result.state !== recoveryRef.current) {
            // A probe is evidence and nothing more. It never confirms, never
            // advances gen, and never resumes consumption on its own.
            setRecoveryFailure(null);
            publishRecovery(result.state);
          } else if (
            recoveryRef.current.phase === "rebuilding" &&
            isCurrentCallback(recoveryRef.current, request.fence)
          ) {
            // The unary probe succeeded but the transaction still lacks one of
            // E1/E3/E4/E5. Re-probing would loop forever, so fail closed and
            // leave the explicit retry to the user.
            setRecoveryFailure({
              kind: "evidence_incomplete",
              detail:
                "the rebuild evidence is incomplete for this transaction; nothing is retried automatically",
            });
            publishRecovery(failRebuildEvidence(recoveryRef.current, request.fence));
          }
        }
      } catch (failure) {
        if (request !== null) {
          const result = applyProbeTicket(probeGate, request, recoveryRef.current, "failure");
          if (!result.settled) {
            return;
          }
          if (result.state !== recoveryRef.current) {
            setRecoveryFailure({
              kind: "probe_failed",
              detail: String(failure),
            });
            publishRecovery(result.state);
          }
        }
        setError(String(failure));
      } finally {
        if (refreshSeq.current === seq) {
          setBusy(false);
        }
      }
    })();
  }, [api, probeGate, probeTimeoutMs, publishRecovery]);
  refreshRef.current = refresh;

  /** Round-trips a payload, proving request/response and correlation ids. */
  const runEcho = useCallback(() => {
    setBusy(true);
    setError(null);
    void (async () => {
      try {
        setEcho(await api.echo(`hello at ${new Date().toISOString()}`, requestId("echo")));
      } catch (failure) {
        setError(String(failure));
      } finally {
        setBusy(false);
      }
    })();
  }, [api]);

  /** Consumes the server stream until it ends or is cancelled. */
  const startStream = useCallback(() => {
    streamAbort.current = { cancelled: false };
    const token = streamAbort.current;
    setFrames([]);
    setError(null);
    void (async () => {
      try {
        for await (const frame of api.streamHealth(
          { maxEvents: 10, intervalMs: 200 },
          requestId("stream"),
        )) {
          if (token.cancelled) {
            break;
          }
          setFrames((current) => pushCapped(current, [frame], 50));
        }
      } catch (failure) {
        if (!token.cancelled) {
          setError(String(failure));
        }
      }
    })();
  }, [api]);

  /** Stops the stream by flagging the loop; the iterator then aborts. */
  const stopStream = useCallback(() => {
    if (streamAbort.current !== null) {
      streamAbort.current.cancelled = true;
      streamAbort.current = null;
    }
  }, []);

  /** Forces a fresh socket, exercising the retry path on demand. */
  const reconnectPush = useCallback(() => {
    const channel = channelRef.current;
    if (channel === null) {
      return;
    }
    const state = recoveryRef.current;
    if (state.phase === "rebuildFailed") {
      retryRebuild();
      return;
    }
    if (state.phase === "rebuilding") {
      // A rebuild is waiting on evidence, not on a socket: retry the probe and
      // never reuse the refused position.
      requestProbe();
      return;
    }
    if (
      state.phase === "awaitingConfirmation" ||
      state.phase === "freshConnecting" ||
      state.phase === "stopped" ||
      state.phase === "fatal"
    ) {
      // Confirmation is the only way forward; reconnect must not imply it.
      return;
    }
    if (channel.currentState === "resync_required") {
      channel.reset();
      return;
    }
    channel.close();
    channel.connect();
  }, [requestProbe, retryRebuild]);

  /** Closes the push channel without tearing down the app. */
  const disconnectPush = useCallback(() => {
    probeGate.cancel();
    setRecoveryFailure(null);
    publishRecovery(stopRecovery(recoveryRef.current));
    channelRef.current?.close();
  }, [probeGate, publishRecovery]);

  /**
   * Called by the application once it has rebuilt its state. This is the only
   * path that may confirm a recovery and open a Fresh connection.
   */
  const resumeConsumption = useCallback(() => {
    const channel = channelRef.current;
    if (channel === null) {
      return;
    }
    const state = recoveryRef.current;
    const fence: TransactionFence = {
      streamGen: channel.currentStreamGen,
      batch: state.batch,
      attempt: state.attempt,
    };
    if (!canConfirm(state, fence)) {
      // Without awaitingConfirmation there is nothing to confirm. A failed
      // Fresh attempt starts one new attempt; a live rebuild only re-probes.
      if (state.phase === "rebuildFailed") {
        retryRebuild();
      } else if (state.phase === "rebuilding") {
        requestProbe();
      }
      return;
    }
    probeGate.cancel();
    setRecoveryFailure(null);
    publishRecovery(confirmRecovery(state, fence));
    channel.resumeConsumption();
  }, [probeGate, publishRecovery, requestProbe, retryRebuild]);

  // Only an explicit user retry may leave rebuildFailed; this action adds no
  // retry loop of its own.
  const retryRecoveryAction = useCallback(() => {
    retryRebuild();
  }, [retryRebuild]);

  const currentStreamGen =
    channelRef.current === null ? recovery.streamGen : channelRef.current.currentStreamGen;
  const canConfirmRecovery =
    currentStreamGen === recovery.streamGen &&
    canConfirm(recovery, {
      streamGen: recovery.streamGen,
      batch: recovery.batch,
      attempt: recovery.attempt,
    });

  // B-6: the three facts are projected separately. Transport connectivity and
  // stream completeness are inputs, never a substitute for application
  // readiness, which only a completed confirmation can produce.
  const dimensions: ConnectionDimensions = projectDimensions(
    recovery,
    pushState,
    channelRef.current?.currentStreamState ?? "unverified",
  );

  const view: ConnectionView = {
    server,
    handshake,
    health,
    echo,
    frames,
    pushState,
    pushEvents,
    log,
    busy,
    error,
    resyncRequired,
    historyIncomplete,
    recovery,
    dimensions,
    canConfirmRecovery,
    recoveryFailure,
    epochChange,
  };

  const actions: ConnectionActions = {
    refresh,
    runEcho,
    startStream,
    stopStream,
    reconnectPush,
    disconnectPush,
    resumeConsumption,
    retryRecovery: retryRecoveryAction,
  };

  return { view, actions };
}

/** Groups component health by status, for the summary strip. */
export function summarizeComponents(
  components: readonly ComponentHealth[],
): { total: number; serving: number; degraded: number; down: number } {
  return {
    total: components.length,
    serving: components.filter((item) => item.status === "SERVING").length,
    degraded: components.filter((item) => item.status === "DEGRADED").length,
    down: components.filter((item) => item.status === "DOWN").length,
  };
}
