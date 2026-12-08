/**
 * gRPC-Web transport.
 *
 * This is the only module that imports `@connectrpc/*`. Everything above deals
 * in `models.ts` values, so swapping the transport later (another proxy, an
 * in-process mock) touches this file alone.
 *
 * Why gRPC-Web rather than REST: unary calls and server streaming share one
 * contract with the Python runtime and the Rust engine, generated from the same
 * `.proto` files. The browser adds no second protocol definition.
 */

import {
  createClient,
  type Client,
  type Interceptor,
  type Transport,
} from "@connectrpc/connect";
import { createGrpcWebTransport } from "@connectrpc/connect-web";
import { timestampDate } from "@bufbuild/protobuf/wkt";

import {
  HealthStatus,
  type HealthStatus as HealthStatusValue,
} from "../gen/quant/v1/common_pb";
import { SystemService } from "../gen/quant/v1/system_pb";

import type {
  ComponentHealth,
  Echo,
  Handshake,
  HealthEvent,
  HealthReport,
  HealthStatusName,
  ProtocolError as ProtocolErrorType,
  ServerInfo,
  TransportLogEntry,
} from "../models";
import { ProtocolError } from "../models";

import { loadToken } from "./auth";

/** Protocol revision this client speaks; mirrors `proto/` and the Rust crate. */
export const PROTOCOL_MAJOR = 1;
export const PROTOCOL_MINOR = 0;

/** Client identity sent with every call, for the engine's audit trail. */
export const CLIENT_ID = "web-ui/0.1.0";

/** Display names indexed by `HealthStatus` numeric value. */
const HEALTH_NAMES: readonly HealthStatusName[] = [
  "UNSPECIFIED",
  "SERVING",
  "DEGRADED",
  "DOWN",
];

/** Maps the generated enum onto a display name. */
function healthName(value: HealthStatusValue): HealthStatusName {
  return HEALTH_NAMES[value] ?? "UNSPECIFIED";
}

/**
 * Wraps a connect failure into the platform error type.
 *
 * connect rejects with a `ConnectError` carrying a `Code` string; anything else
 * (a thrown `TypeError` from fetch, say) becomes `internal`.
 */
function toProtocolError(error: unknown): ProtocolErrorType {
  if (error instanceof ProtocolError) {
    return error;
  }
  const candidate = error as {
    code?: unknown;
    rawMessage?: unknown;
    message?: unknown;
  };
  const code =
    typeof candidate.code === "string" && candidate.code.length > 0
      ? candidate.code
      : "internal";
  const message =
    typeof candidate.rawMessage === "string" && candidate.rawMessage.length > 0
      ? candidate.rawMessage
      : typeof candidate.message === "string" && candidate.message.length > 0
        ? candidate.message
        : "request failed";
  return new ProtocolError(code, message);
}

/** Options for building a transport. */
export interface TransportOptions {
  /**
   * gRPC-Web endpoint URL. Empty means "same origin", which lets the dev proxy
   * (and later a reverse proxy) own routing without any CORS allow-list.
   */
  readonly baseUrl?: string;
  /**
   * Credential to present on every call. Omitted means "read the stored token",
   * which is what the app does; passing `null` explicitly forces an
   * unauthenticated transport, which the tests use to prove the refusal path
   * without touching browser storage.
   */
  readonly token?: string | null;
}

/** Header carrying the credential; mirrors the Rust `AUTH_HEADER` constant. */
export const AUTH_HEADER = "x-quant-token";

/**
 * Attaches the control-plane credential to every request.
 *
 * A connect interceptor rather than a header fixed on the transport: the token
 * can be replaced at runtime (the operator pastes a new one), so it is read per
 * call and a replacement takes effect without rebuilding the transport.
 */
function authInterceptor(read: () => string | undefined): Interceptor {
  return (next) => async (request) => {
    const token = read();
    if (token) {
      request.header.set(AUTH_HEADER, token);
    }
    return next(request);
  };
}

/** Builds a gRPC-Web transport. */
export function createTransport(options: TransportOptions = {}): Transport {
  // An explicit `undefined` cannot be distinguished from an absent property, so
  // the "force open" case is spelled `null` — deliberate and greppable.
  const explicit = options.token !== undefined;
  const readToken = () => (explicit ? (options.token ?? undefined) : loadToken());
  return createGrpcWebTransport({
    baseUrl: options.baseUrl ?? "",
    // Binary framing: the browser decodes protobuf natively and the messages
    // are small, so base64 would only add bytes.
    useBinaryFormat: true,
    interceptors: [authInterceptor(readToken)],
  });
}

/** Builds the request envelope. An empty request id asks the server to mint one. */
function context(requestId: string) {
  return {
    $typeName: "quant.v1.common.RequestContext" as const,
    requestId,
    client: CLIENT_ID,
    deadlineUnixMs: 0n,
    labels: {},
  };
}

/** Typed wrapper over `quant.v1.system.SystemService`. */
export class SystemApi {
  private readonly client: Client<typeof SystemService>;

  public constructor(
    transport: Transport,
    private readonly onLog?: (entry: TransportLogEntry) => void,
  ) {
    this.client = createClient(SystemService, transport);
  }

  /** Records one call so the UI can show what the browser actually did. */
  private log(
    level: "info" | "warn" | "error",
    message: string,
    requestId?: string,
  ): void {
    if (this.onLog === undefined) {
      return;
    }
    this.onLog({
      at: new Date(),
      level,
      source: "grpc-web",
      message,
      ...(requestId === undefined ? {} : { requestId }),
    });
  }

  /** Fetches the engine's identity. */
  public async getVersion(): Promise<ServerInfo> {
    try {
      const response = await this.client.getVersion({});
      const server = response.server;
      if (server === undefined) {
        throw new ProtocolError("internal", "engine returned no server info");
      }
      this.log("info", "GetVersion ok");
      const version = server.version;
      const protocol = server.protocol;
      return {
        version: `${version?.major ?? 0}.${version?.minor ?? 0}.${version?.patch ?? 0}`,
        protocol: `${protocol?.major ?? 0}.${protocol?.minor ?? 0}`,
        platform: server.platform,
        edition: server.edition,
        startedAt:
          server.startedAt === undefined
            ? ""
            : timestampDate(server.startedAt).toISOString(),
      };
    } catch (error) {
      const wrapped = toProtocolError(error);
      this.log("error", `GetVersion failed: ${wrapped.message}`);
      throw wrapped;
    }
  }

  /** Negotiates the protocol revision. */
  public async negotiate(requestId: string): Promise<Handshake> {
    try {
      const response = await this.client.negotiate({
        protocol: {
          $typeName: "quant.v1.common.ProtocolVersion",
          major: PROTOCOL_MAJOR,
          minor: PROTOCOL_MINOR,
        },
        client: CLIENT_ID,
        context: context(requestId),
      });
      const protocol = response.protocol;
      const handshake: Handshake = {
        compatible: response.compatible,
        protocol: `${protocol?.major ?? 0}.${protocol?.minor ?? 0}`,
        error:
          response.error === undefined
            ? ""
            : `[${response.error.code}] ${response.error.message}`,
      };
      this.log(
        handshake.compatible ? "info" : "warn",
        `Negotiate ${handshake.compatible ? "compatible" : "MISMATCH"} (${handshake.protocol})`,
        requestId,
      );
      return handshake;
    } catch (error) {
      const wrapped = toProtocolError(error);
      this.log("error", `Negotiate failed: ${wrapped.message}`, requestId);
      throw wrapped;
    }
  }

  /** Fetches a health snapshot. */
  public async getHealth(): Promise<HealthReport> {
    try {
      const response = await this.client.getHealth({});
      this.log("info", `GetHealth ${healthName(response.status)}`);
      return {
        status: healthName(response.status),
        components: response.components.map(toComponent),
      };
    } catch (error) {
      const wrapped = toProtocolError(error);
      this.log("error", `GetHealth failed: ${wrapped.message}`);
      throw wrapped;
    }
  }

  /** Round-trips a payload and reports the engine's echo. */
  public async echo(payload: string, requestId: string): Promise<Echo> {
    try {
      const response = await this.client.echo({
        context: context(requestId),
        payload,
      });
      this.log("info", "Echo ok", response.requestId);
      return {
        payload: response.payload,
        requestId: response.requestId,
        processingMicros: Number(response.processingMicros),
        serverVersion: response.serverVersion,
      };
    } catch (error) {
      const wrapped = toProtocolError(error);
      this.log("error", `Echo failed: ${wrapped.message}`, requestId);
      throw wrapped;
    }
  }

  /**
   * Streams health frames.
   *
   * An async iterator lets the caller stop by breaking out; the underlying HTTP
   * stream is then aborted, which the engine observes as a cancelled stream.
   */
  public async *streamHealth(
    options: { readonly maxEvents?: number; readonly intervalMs?: number } = {},
    requestId = "",
  ): AsyncGenerator<HealthEvent> {
    try {
      const frames = this.client.streamHealth({
        context: context(requestId),
        maxEvents: options.maxEvents ?? 3,
        intervalMs: options.intervalMs ?? 50,
      });
      for await (const frame of frames) {
        yield {
          sequence: Number(frame.sequence),
          status: healthName(frame.status),
          components: frame.components.map(toComponent),
        };
      }
      this.log("info", "StreamHealth completed", requestId);
    } catch (error) {
      const wrapped = toProtocolError(error);
      this.log("error", `StreamHealth failed: ${wrapped.message}`, requestId);
      throw wrapped;
    }
  }
}

/** Converts one generated component record into a view model. */
function toComponent(item: {
  readonly component: string;
  readonly status: HealthStatusValue;
  readonly detail: string;
}): ComponentHealth {
  return {
    component: item.component,
    status: healthName(item.status),
    detail: item.detail,
  };
}

/** Re-exported so callers can compare against the enum without importing gen. */
export { HealthStatus };
