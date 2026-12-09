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
  /** True while the server has refused recovery and the app must rebuild. */
  readonly resyncRequired: boolean;
  /** True when the last recovery was honoured over a history with a hole. */
  readonly historyIncomplete: boolean;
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
   * reconnect from scratch.
   */
  resumeConsumption(): void;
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
  const [resyncRequired, setResyncRequired] = useState(false);
  const [historyIncomplete, setHistoryIncomplete] = useState(false);

  /**
   * Set while a resynchronisation is waiting for the application to reload its
   * state. The channel will not reconnect until this clears, so everything the
   * app shows has to be rebuilt before consumption resumes.
   */
  const resyncPending = useRef(false);
  /** Lets the channel's refusal callback reload without a dependency cycle. */
  const refreshRef = useRef<() => void>(() => {});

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
      onHistoryIncomplete: (info) => {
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
      onResynchronisationRequired: (request) => {
        // Nothing derived from the old stream survives: the application rebuilds
        // from scratch and confirms when it is done.
        setResyncRequired(true);
        setPushEvents([]);
        setFrames([]);
        appendLog({
          at: new Date(),
          level: "warn",
          source: "websocket",
          message: `server refused the recovery (${request.source}); rebuilding application state`,
        });
        resyncPending.current = true;
        refreshRef.current();
      },
      onFatal: (detail) => {
        setError(detail);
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
        // The rebuild is only "done" once this call has landed: only then may
        // the channel reconnect from a fresh position.
        if (resyncPending.current) {
          resyncPending.current = false;
          setResyncRequired(false);
          channelRef.current?.resumeConsumption();
          appendLog({
            at: new Date(),
            level: "info",
            source: "websocket",
            message: "application state rebuilt; resuming consumption from scratch",
          });
        }
      } catch (failure) {
        setError(String(failure));
      } finally {
        setBusy(false);
      }
    })();
  }, [api, appendLog]);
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
    if (resyncPending.current) {
      // A refusal is waiting on the application, not on the transport: pressing
      // the button means "retry the rebuild", never "reuse the old position".
      refreshRef.current();
      return;
    }
    if (channel.currentState === "resync_required") {
      channel.reset();
      return;
    }
    channel.close();
    channel.connect();
  }, []);

  /** Closes the push channel without tearing down the app. */
  const disconnectPush = useCallback(() => {
    channelRef.current?.close();
  }, []);

  /**
   * Called by the application once it has rebuilt its state: only from here may
   * the channel reconnect, and it does so from a fresh position.
   */
  const resumeConsumption = useCallback(() => {
    const channel = channelRef.current;
    if (channel === null) {
      return;
    }
    if (channel.currentState === "resync_required") {
      channel.resumeConsumption();
      return;
    }
    // The rebuild is still in flight; reload and let `refresh` resume.
    resyncPending.current = true;
    setResyncRequired(true);
    refreshRef.current();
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
    resyncRequired,
    historyIncomplete,
  };

  const actions: ConnectionActions = {
    refresh,
    runEcho,
    startStream,
    stopStream,
    reconnectPush,
    disconnectPush,
    resumeConsumption,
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
