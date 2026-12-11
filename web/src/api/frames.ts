/**
 * Frame conversion for the push channel.
 *
 * Encoding and decoding are pure functions over protobuf, with no socket in
 * sight, so the wire mapping can be tested directly and the connection logic
 * never has to reason about field numbers.
 */

import { create, fromBinary, toBinary } from "@bufbuild/protobuf";

import { ProtocolVersionSchema } from "../gen/quant/v1/common_pb";
import {
  Channel,
  ClientMessageSchema,
  CloseReason,
  ServerMessageSchema,
  type ClientMessage,
  type Hello,
  type ServerMessage,
} from "../gen/quant/v1/events_pb";

import type { ComponentHealth, HealthStatusName, PushEvent } from "../models";

/** Protocol revision announced in `Hello`. */
export const PROTOCOL_MAJOR = 1;
export const PROTOCOL_MINOR = 0;

/** Builds the mandatory opening frame. */
export function encodeHello(options: {
  readonly client: string;
  readonly channels: readonly Channel[];
  readonly resumeAfter: bigint;
  readonly epoch: string;
  readonly requestId: string;
  /**
   * Channels granted on the connection being resumed — the previous Welcome's
   * normalized set, not what this client is asking for now. Omitted by a fresh
   * session, and by callers that cannot prove the older scope; the server then
   * reports `history_complete = false` instead of assuming it.
   */
  readonly resumeScope?: readonly Channel[];
}): ClientMessage {
  const hello: Hello = {
    $typeName: "quant.v1.events.Hello",
    protocol: create(ProtocolVersionSchema, {
      major: PROTOCOL_MAJOR,
      minor: PROTOCOL_MINOR,
    }),
    client: options.client,
    subscribe: [...options.channels],
    resumeAfter: options.resumeAfter,
    epoch: options.epoch,
    resumeScope: [...(options.resumeScope ?? [])],
    // B-4: a new client always states the capabilities it can honour. An old
    // server ignores the unknown field and answers with an empty
    // Welcome.features, which is deliberately read as "unverified" rather than
    // as agreement.
    features: {
      $typeName: "quant.v1.events.Features",
      supported: ["gap-frames"],
    },
  };
  return create(ClientMessageSchema, {
    requestId: options.requestId,
    body: { case: "hello", value: hello },
  });
}

/** Builds a `Subscribe` frame. */
export function encodeSubscribe(
  channels: readonly Channel[],
  requestId: string,
): ClientMessage {
  return create(ClientMessageSchema, {
    requestId,
    body: {
      case: "subscribe",
      value: { $typeName: "quant.v1.events.Subscribe", channels: [...channels] },
    },
  });
}

/** Builds an `Unsubscribe` frame. */
export function encodeUnsubscribe(
  channels: readonly Channel[],
  requestId: string,
): ClientMessage {
  return create(ClientMessageSchema, {
    requestId,
    body: {
      case: "unsubscribe",
      value: { $typeName: "quant.v1.events.Unsubscribe", channels: [...channels] },
    },
  });
}

/** Builds an application-level keepalive frame. */
export function encodePing(requestId: string): ClientMessage {
  return create(ClientMessageSchema, {
    requestId,
    body: { case: "ping", value: { $typeName: "quant.v1.events.Ping" } },
  });
}

/** Serialises a client message to the bytes of one binary frame. */
export function toFrame(message: ClientMessage): Uint8Array {
  return toBinary(ClientMessageSchema, message);
}

/** Decodes one binary frame. Throws when the bytes are not valid protobuf. */
export function fromFrame(bytes: Uint8Array): ServerMessage {
  return fromBinary(ServerMessageSchema, bytes);
}

/**
 * Normalises whatever a WebSocket hands back into bytes.
 *
 * `MessageEvent.data` is typed `any`; in practice it is an `ArrayBuffer` with
 * `binaryType = "arraybuffer"`, but a test double or a future transport may hand
 * over a view, so both are accepted. Returns `null` for anything else — a text
 * frame means the peer is speaking the wrong protocol.
 */
export function toBytes(data: unknown): Uint8Array | null {
  if (data instanceof ArrayBuffer) {
    return new Uint8Array(data);
  }
  if (ArrayBuffer.isView(data)) {
    return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  }
  return null;
}

/**
 * What a decoded frame means to the connection state machine.
 *
 * `sequence` is carried on every variant that the client has actually
 * processed, because resumption depends on the highest one seen: a connection
 * that drops after a log frame must resume after that log frame, not after the
 * last health frame.
 */
export type DecodedFrame =
  | {
      readonly kind: "welcome";
      readonly sequence: number;
      readonly client: string;
      readonly connectionId: string;
      readonly channels: number;
      /** Channels actually granted, echoed back as `Hello.resume_scope`. */
      readonly grantedChannels: readonly Channel[];
      /** Lowest sequence the server can still replay. */
      readonly firstAvailableSequence: bigint;
      /** False when the history in front of the resumed position has a hole. */
      readonly historyComplete: boolean;
      readonly resyncRequired: boolean;
      readonly epoch: string;
      /** Capabilities the server declared; empty means a pre-negotiation server. */
      readonly features: readonly string[];
    }
  | { readonly kind: "error"; readonly sequence: number; readonly code: number; readonly message: string }
  | {
      readonly kind: "goingAway";
      readonly sequence: number;
      readonly reason: CloseReason;
      readonly message: string;
      readonly retryAfterMs: number;
    }
  | {
      /**
       * End of a successful recovery window. Carries `sequence == 0`: it
       * describes the replay, it does not take a position in the stream.
       */
      readonly kind: "replayComplete";
      readonly through: bigint;
      readonly replayed: bigint;
      readonly containsGap: boolean;
    }
  | {
      /**
       * A recorded hole in the stream. It takes a positive Journal position of
       * its own, but it is not a business event: consuming it must never count
       * as applying one.
       */
      readonly kind: "gap";
      readonly sequence: number;
      readonly afterSequence: bigint;
      readonly lostCount: bigint;
    }
  | { readonly kind: "event"; readonly sequence: number; readonly event: PushEvent }
  | { readonly kind: "ignore" };

/** Maps one server frame onto the state machine's vocabulary. */
export function classify(message: ServerMessage): DecodedFrame {
  const sequence = Number(message.sequence);
  const body = message.body;
  switch (body.case) {
    case "welcome":
      return {
        kind: "welcome",
        sequence,
        client: body.value.client,
        connectionId: body.value.connectionId,
        channels: body.value.channels.length,
        grantedChannels: body.value.channels.slice(),
        firstAvailableSequence: body.value.firstAvailableSequence,
        historyComplete: body.value.historyComplete,
        resyncRequired: body.value.resyncRequired,
        epoch: body.value.epoch,
        features: body.value.features?.supported.slice() ?? [],
      };
    case "error":
      return {
        kind: "error",
        sequence,
        code: body.value.code,
        message: body.value.message,
      };
    case "goingAway":
      return {
        kind: "goingAway",
        sequence,
        reason: body.value.reason,
        message: body.value.message,
        retryAfterMs: Number(body.value.retryAfterMs),
      };
    case "log":
      return {
        kind: "event",
        sequence,
        event: {
          kind: "log",
          entry: {
            at:
              body.value.at === undefined
                ? new Date()
                : new Date(Number(body.value.at.seconds) * 1000),
            level:
              body.value.level === "ERROR"
                ? "error"
                : body.value.level === "WARN"
                  ? "warn"
                  : "info",
            source: "websocket",
            message: `${body.value.target}: ${body.value.message}`,
          },
        },
      };
    case "health":
      return {
        kind: "event",
        sequence,
        event: {
          kind: "health",
          health: toHealth(body.value),
          sequence,
        },
      };
    case "gap":
      return {
        kind: "gap",
        sequence,
        afterSequence: body.value.afterSequence,
        lostCount: body.value.lostCount,
      };
    case "pong":
    case "ack":
      return { kind: "ignore" };
    case "marketTick":
    case "orderStatus":
      // The shapes exist so the contract is stable, but nothing produces them
      // in M0: no market feed, no order path.
      return { kind: "ignore" };
    case "replayComplete":
      return {
        kind: "replayComplete",
        through: body.value.through,
        replayed: body.value.replayed,
        containsGap: body.value.containsGap,
      };
    default:
      return { kind: "ignore" };
  }
}

/** Display names indexed by `HealthStatus`. */
const HEALTH_NAMES: readonly HealthStatusName[] = [
  "UNSPECIFIED",
  "SERVING",
  "DEGRADED",
  "DOWN",
];

/** Converts one generated health record into a view model. */
function toHealth(value: {
  readonly component: string;
  readonly status: number;
  readonly detail: string;
}): ComponentHealth {
  return {
    component: value.component,
    status: HEALTH_NAMES[value.status] ?? "UNSPECIFIED",
    detail: value.detail,
  };
}
