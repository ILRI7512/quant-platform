/**
 * Plain view types for the UI.
 *
 * Nothing here imports protobuf: components render these, and the adapters in
 * `api/` map wire messages onto them. That keeps a protocol change from
 * rippling through the render tree, and lets the UI be tested without a wire.
 */

export type HealthStatusName = "UNSPECIFIED" | "SERVING" | "DEGRADED" | "DOWN";

export interface ComponentHealth {
  readonly component: string;
  readonly status: HealthStatusName;
  readonly detail: string;
}

export interface HealthReport {
  readonly status: HealthStatusName;
  readonly components: readonly ComponentHealth[];
}

export interface ServerInfo {
  readonly version: string;
  readonly protocol: string;
  readonly platform: string;
  readonly edition: string;
  readonly startedAt: string;
}

export interface Handshake {
  readonly compatible: boolean;
  readonly protocol: string;
  readonly error: string;
}

export interface Echo {
  readonly payload: string;
  readonly requestId: string;
  readonly processingMicros: number;
  readonly serverVersion: string;
}

export interface HealthEvent {
  readonly sequence: number;
  readonly status: HealthStatusName;
  readonly components: readonly ComponentHealth[];
}

/** One record in the connection log the UI shows. */
export interface TransportLogEntry {
  readonly at: Date;
  readonly level: "info" | "warn" | "error";
  readonly source: "grpc-web" | "websocket";
  readonly message: string;
  readonly requestId?: string;
}

/** State of the push channel, as the UI needs to display it. */
export type PushState =
  | "idle"
  | "connecting"
  | "recovering"
  | "open"
  | "reconnecting"
  | "resync_required"
  | "resyncing"
  | "closed"
  | "failed";

/**
 * Why the channel is asking the upper layer to rebuild its state.
 *
 * The protocol does not carry a fine-grained refusal cause: `Welcome` has one
 * boolean and `GoingAway` has one enum value, neither of which says *which*
 * condition failed. `source` records where the refusal was observed — a fact —
 * and `cause` stays `unknown` until a field exists to carry more. The engine's
 * human-readable `message` is deliberately not parsed for a cause.
 */
export interface ResyncRequest {
  /** Where the refusal was observed. */
  readonly source: "welcome" | "going-away";
  /** Machine cause; `unknown` until the protocol carries one. */
  readonly cause: "unknown";
  /** Non-authoritative diagnostic text, for the log only. */
  readonly detail: string;
  /** Position that was refused; 0n when the client asked for a fresh start. */
  readonly resumeAfter: bigint;
  /** Lowest sequence the server said it can still replay, when it said so. */
  readonly firstAvailableSequence: bigint | null;
  /** Advisory delay the server suggested, when it suggested one. */
  readonly retryAfterMs: number | null;
}

/**
 * A recovery that succeeded but whose history is incomplete.
 *
 * `history_complete = false` with `resync_required = false` means the replay was
 * honoured over a window that has a hole in front of it. That is neither a
 * refusal nor a complete history, so it is reported separately and the upper
 * layer decides whether a full refresh is warranted.
 */
export interface HistoryIncomplete {
  /** Position the replay started from. */
  readonly resumeAfter: bigint;
  /** Lowest sequence the server can still replay. */
  readonly firstAvailableSequence: bigint;
  /** Always false; present so the value is carried, not inferred. */
  readonly historyComplete: false;
}

/** A frame received on the push channel, already decoded. */
export type PushEvent =
  | { readonly kind: "log"; readonly entry: TransportLogEntry }
  | { readonly kind: "health"; readonly health: ComponentHealth; readonly sequence: number }
  | {
      readonly kind: "lifecycle";
      readonly status: string;
      readonly reason: string;
      readonly retryAfterMs: number;
    };

/**
 * Recovery state machine and integrity model from the D-33 boundary design.
 *
 * D33-A deliberately stops at plain data and pure transitions: nothing here
 * opens a socket, renders a component, or mutates the live application.
 */

/** The eight recovery phases. steady is the only consuming phase. */
export type RecoveryPhase =
  | "idle"
  | "steady"
  | "rebuilding"
  | "rebuildFailed"
  | "awaitingConfirmation"
  | "freshConnecting"
  | "fatal"
  | "stopped";

/** The four, and only four, conclusions a Fresh Welcome can produce. */
export type FreshChannelState = "unverified" | "verified" | "degraded" | "missingRequired";

/** Sequence numbers are protocol uint64 values, held as bigint. */
export type Sequence = bigint;

/**
 * A half-open interval [fromSequence, toSequence) of sequences the client can
 * prove it did not receive. The upper bound is excluded and may not exceed
 * 2^64-1, which means the model cannot describe a gap containing 2^64-1.
 */
export interface GapInterval {
  readonly fromSequence: Sequence;
  readonly toSequence: Sequence;
}

export type IntegrityUnverifiedReason =
  | "missing"
  | "empty"
  | "decode_error"
  | "mismatch"
  | "archive_failed";

export type IntegritySource = "fresh" | "welcome" | "replay_complete";

interface IntegrityRecordMetadata {
  readonly source: IntegritySource;
  readonly recordedAtStreamGen: number;
}

/**
 * Integrity is a discriminated union. A non-empty epoch is legal only for the
 * three epoch-bound kinds; epoch_unverified is the sole place null is allowed,
 * and it is the sole kind that blocks consumption.
 */
export type IntegrityRecord =
  | (IntegrityRecordMetadata & {
      readonly kind: "unproven";
      readonly epoch: string;
      readonly gaps: readonly [];
    })
  | (IntegrityRecordMetadata & {
      readonly kind: "verified";
      readonly epoch: string;
      readonly gaps: readonly [];
    })
  | (IntegrityRecordMetadata & {
      readonly kind: "local_gap";
      readonly epoch: string;
      readonly gaps: readonly [GapInterval, ...GapInterval[]];
    })
  | (IntegrityRecordMetadata & {
      readonly kind: "epoch_unverified";
      readonly epoch: null;
      readonly reason: IntegrityUnverifiedReason;
      readonly gaps: readonly [];
    });

/** Input accepted by the integrity constructor; kind and gaps may be corrected. */
export type IntegrityRecordInput =
  | (IntegrityRecordMetadata & {
      readonly kind: "unproven" | "verified";
      readonly epoch: string;
      readonly gaps?: readonly GapInterval[];
    })
  | (IntegrityRecordMetadata & {
      readonly kind: "local_gap";
      readonly epoch: string;
      readonly gaps: readonly GapInterval[];
    })
  | (IntegrityRecordMetadata & {
      readonly kind: "epoch_unverified";
      readonly reason: IntegrityUnverifiedReason;
    });

/** One archived epoch, retaining every gap interval that epoch ever proved. */
export interface IntegrityArchive {
  readonly epoch: string;
  readonly gaps: readonly GapInterval[];
  readonly archivedAtStreamGen: number;
}

/** Whether the client holds business state, and which epoch it belongs to. */
export interface BusinessStateRecord {
  readonly kind: "none" | "valid" | "stale" | "unknown";
  /** Required for valid; the old epoch for stale; null otherwise. */
  readonly epoch: string | null;
  readonly source: "memory" | "persisted" | "none";
  /** Client timestamp, diagnostic only. */
  readonly since: number | null;
  /** Proof identifier for kind=none (N-1..N-4). */
  readonly proof: string | null;
}

/** The ticket frozen when the user authorises one Fresh connection. */
export interface RecoveryTicket {
  readonly batch: number;
  readonly attempt: number;
  readonly epoch: string;
}

export interface StreamFence {
  readonly streamGen: number;
}

export interface TransactionFence extends StreamFence {
  readonly batch: number;
  readonly attempt: number;
}

export interface BusinessFence extends StreamFence {
  readonly gen: number;
}

/** A transport frame that can be tested against the current stream. */
export interface BusinessEventFrame {
  readonly streamGen: number;
}

/** A decoded Welcome, with epoch left raw so decoding failures stay visible. */
export interface WelcomeObservation {
  readonly streamGen: number;
  readonly epoch: unknown;
  readonly resumeAfter: bigint;
  readonly resyncRequired: boolean;
  readonly channels: readonly string[];
  readonly historyComplete: boolean;
  /**
   * Lowest sequence the server still retains, when the Welcome carries it.
   * Together with `resumeAfter` it is the only evidence a same-epoch eviction
   * gap (G-1..G-4) may use. Optional so fixtures that do not exercise
   * eviction stay explicit about carrying no bound.
   */
  readonly firstAvailableSequence?: bigint | null;
  /**
   * Capabilities declared by the server's Welcome. Empty means the server
   * speaks the pre-negotiation contract; the client must then treat stream
   * completeness as unverified rather than assume Gap frames will arrive.
   */
  readonly features?: readonly string[];
  /** Convenience mirror of the gap-frames feature bit. */
  readonly gapFrames?: boolean;
}

/** The authoritative recovery controller snapshot. */
export interface RecoveryState {
  readonly phase: RecoveryPhase;
  readonly transportState: "open" | "closed";
  readonly businessState: BusinessStateRecord;
  readonly integrity: IntegrityRecord | null;
  readonly integrityHistory: readonly IntegrityArchive[];
  /** F-19 only: the record that could not be archived. */
  readonly integrityDiagnosticSnapshot: IntegrityRecord | null;
  readonly batch: number;
  readonly attempt: number;
  readonly gen: number;
  readonly streamGen: number;
  readonly observedEpoch: string | null;
  readonly epochVerified: boolean;
  readonly finalTicketVerified: boolean;
  readonly pendingRecoveryTxn: boolean;
  readonly freshChannels: FreshChannelState;
  readonly txnTicket: RecoveryTicket | null;
}

/** A protocol error carrying a stable code, mirroring `common.ErrorCode`. */
export class ProtocolError extends Error {
  public constructor(
    public readonly code: string,
    message: string,
    public readonly requestId = "",
  ) {
    super(message);
    this.name = "ProtocolError";
  }
}
