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
