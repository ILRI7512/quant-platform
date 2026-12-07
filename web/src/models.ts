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
  | "open"
  | "reconnecting"
  | "closed";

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
