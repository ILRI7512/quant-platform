/**
 * B-6: the three dimensions of connection state, projected read-only from the
 * authoritative sources. Nothing here mutates state or decides anything: it is
 * a view over the recovery controller, the push channel's stream verdict and
 * the transport state, so the UI and the tests can tell them apart.
 */

import type { StreamState } from "../api/pushChannel";
import type { PushState, RecoveryState } from "../models";

/** Data completeness of the server stream. */
export type StreamDimension = StreamState;

/**
 * What the application layer is allowed to do. `ready` is the only consumable
 * value; every other value closes the business gate.
 *
 * It is derived from the recovery phase, never from Transport being connected:
 * a rebuilding transaction, a Fresh confirmation gate and a failed rebuild all
 * keep the application closed while the socket may be open.
 */
export type ApplicationDimension =
  | "idle"
  | "ready"
  | "rebuilding"
  | "awaiting_confirmation"
  | "failed"
  | "stopped";

/** Transport liveness, projected from the push channel's public state. */
export type TransportDimension =
  | "idle"
  | "connecting"
  | "connected"
  | "retrying"
  | "rejected"
  | "closed"
  | "failed";

export interface ConnectionDimensions {
  readonly stream: StreamDimension;
  readonly application: ApplicationDimension;
  readonly transport: TransportDimension;
}

export function projectApplication(state: RecoveryState): ApplicationDimension {
  switch (state.phase) {
    case "idle":
      return "idle";
    case "steady":
      return "ready";
    case "rebuilding":
    case "freshConnecting":
      return "rebuilding";
    case "awaitingConfirmation":
      return "awaiting_confirmation";
    case "rebuildFailed":
    case "fatal":
      return "failed";
    case "stopped":
      return "stopped";
  }
}

export function projectTransport(state: PushState): TransportDimension {
  switch (state) {
    case "idle":
      return "idle";
    case "connecting":
      return "connecting";
    case "open":
      return "connected";
    case "recovering":
    case "reconnecting":
    case "resyncing":
      return "retrying";
    case "resync_required":
      return "rejected";
    case "closed":
      return "closed";
    case "failed":
      return "failed";
    default:
      return "failed";
  }
}

export function projectDimensions(
  recovery: RecoveryState,
  pushState: PushState,
  streamState: StreamState,
): ConnectionDimensions {
  return {
    stream: streamState,
    application: projectApplication(recovery),
    transport: projectTransport(pushState),
  };
}
