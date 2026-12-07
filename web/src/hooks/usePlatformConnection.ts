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
import { Channel } from "../gen/quant/v1/events_pb";
import type {
  ComponentHealth,
  Echo,
  Handshake,
  HealthEvent,
  HealthReport,
  PushEvent,
  PushState,
  ServerInfo,
  TransportLogEntry,
} from "../models";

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
}

/** Actions the dashboard can trigger. */
export interface ConnectionActions {
  refresh(): void;
  runEcho(): void;
  startStream(): void;
  stopStream(): void;
  reconnectPush(): void;
  disconnectPush(): void;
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

/** Wires the two transports into one view. */
export function usePlatformConnection(baseUrl = ""): {
  view: ConnectionView;
  actions: ConnectionActions;
} {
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

  // Build the push channel once; it supervises itself from then on.
  useEffect(() => {
    const channel = new PushChannel({
      clientId: CLIENT_ID,
      channels: [Channel.HEALTH, Channel.LOG, Channel.SYSTEM],
      onLog: appendLog,
      onStateChange: setPushState,
      onEvent: (event) => {
        setPushEvents((current) => pushCapped(current, [event], 50));
        if (event.kind === "health") {
          setFrames((current) => pushCapped(current, [{ sequence: event.sequence, status: event.health.status, components: [event.health] }], 50));
        }
      },
    });
    channelRef.current = channel;
    channel.connect();
    return () => {
      channel.close();
      channelRef.current = null;
    };
  }, [appendLog]);

  /** Runs the unary probe set: version, handshake, health. */
  const refresh = useCallback(() => {
    setBusy(true);
    setError(null);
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
      } catch (failure) {
        setError(String(failure));
      } finally {
        setBusy(false);
      }
    })();
  }, [api]);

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
    channel.close();
    channel.connect();
  }, []);

  /** Closes the push channel without tearing down the app. */
  const disconnectPush = useCallback(() => {
    channelRef.current?.close();
  }, []);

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
  };

  const actions: ConnectionActions = {
    refresh,
    runEcho,
    startStream,
    stopStream,
    reconnectPush,
    disconnectPush,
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
