import type { JSX, ReactNode } from "react";

import { summarizeComponents, usePlatformConnection } from "./hooks/usePlatformConnection";
import type {
  ComponentHealth,
  HealthEvent,
  HealthStatusName,
  PushEvent,
  PushState,
  TransportLogEntry,
} from "./models";

/**
 * The M0 dashboard.
 *
 * Its job is to make both transports observable: a reviewer should be able to
 * see a unary call succeed, a server stream deliver frames, the push channel
 * connect, and — by stopping the engine — both recover on their own.
 */
export function App(): JSX.Element {
  const { view, actions } = usePlatformConnection("");

  return (
    <main className="app">
      <header className="app__header">
        <div>
          <h1>Quant Platform</h1>
          <p className="app__subtitle">
            M0 — transport and contract verification
          </p>
        </div>
        <div className="app__actions">
          <button type="button" onClick={actions.refresh} disabled={view.busy}>
            {view.busy ? "Working…" : "Refresh"}
          </button>
          <button type="button" onClick={actions.runEcho} disabled={view.busy}>
            Echo
          </button>
        </div>
      </header>

      {view.error === null ? null : (
        <div className="banner banner--error" role="alert">
          {view.error}
        </div>
      )}
      {view.handshake !== null && !view.handshake.compatible ? (
        <div className="banner banner--warn" role="alert">
          Protocol mismatch: client speaks {view.handshake.protocol}
          {view.handshake.error === "" ? "" : ` — ${view.handshake.error}`}
        </div>
      ) : null}

      <section className="grid">
        <Card title="Engine" subtitle="gRPC-Web unary">
          {view.server === null ? (
            <p className="muted">Press Refresh to query the engine.</p>
          ) : (
            <dl className="kv">
              <dt>Version</dt>
              <dd>{view.server.version}</dd>
              <dt>Protocol</dt>
              <dd>{view.server.protocol}</dd>
              <dt>Platform</dt>
              <dd>{view.server.platform}</dd>
              <dt>Edition</dt>
              <dd>{view.server.edition}</dd>
              <dt>Started</dt>
              <dd>{formatTime(view.server.startedAt)}</dd>
            </dl>
          )}
        </Card>

        <Card title="Health" subtitle="gRPC-Web unary">
          {view.health === null ? (
            <p className="muted">No snapshot yet.</p>
          ) : (
            <>
              <StatusPill status={view.health.status} />
              <Summary components={view.health.components} />
              <ComponentTable components={view.health.components} />
            </>
          )}
        </Card>

        <Card title="Echo" subtitle="Request id round-trip">
          {view.echo === null ? (
            <p className="muted">No echo yet.</p>
          ) : (
            <dl className="kv">
              <dt>Payload</dt>
              <dd className="mono">{view.echo.payload}</dd>
              <dt>Request id</dt>
              <dd className="mono">{view.echo.requestId}</dd>
              <dt>Processing</dt>
              <dd>{view.echo.processingMicros} µs</dd>
              <dt>Server</dt>
              <dd className="mono">{view.echo.serverVersion}</dd>
            </dl>
          )}
        </Card>

        <Card title="Health stream" subtitle="gRPC-Web server streaming">
          <div className="row">
            <button type="button" onClick={actions.startStream}>
              Start
            </button>
            <button type="button" onClick={actions.stopStream}>
              Stop
            </button>
            <span className="muted">{view.frames.length} frame(s)</span>
          </div>
          <FrameList frames={view.frames} />
        </Card>

        <Card title="Push channel" subtitle="WebSocket">
          <div className="row">
            <PushBadge state={view.pushState} />
            <button type="button" onClick={actions.reconnectPush}>
              Reconnect
            </button>
            <button type="button" onClick={actions.disconnectPush}>
              Disconnect
            </button>
          </div>
          {view.resyncRequired ? (
            <div className="notice notice--warn">
              <p>
                The server refused to resume from the previous position, so this view was
                rebuilt from scratch. Consumption stays paused until the rebuild is
                confirmed.
              </p>
              <button type="button" onClick={actions.resumeConsumption}>
                Confirm state rebuilt
              </button>
            </div>
          ) : null}
          {view.historyIncomplete ? (
            <p className="notice notice--warn">
              Part of the history before this session was no longer retained; what is
              shown is complete only from the earliest available sequence.
            </p>
          ) : null}
          <ul className="events">
            {view.pushEvents.length === 0 ? (
              <li className="muted">No pushed events yet.</li>
            ) : (
              view.pushEvents.slice(0, 8).map((event, index) => (
                <li key={`${index}-${event.kind}`}>{describePushEvent(event)}</li>
              ))
            )}
          </ul>
        </Card>

        <Card title="Transport log" subtitle="Both transports">
          <LogList entries={view.log} />
        </Card>
      </section>
    </main>
  );
}

/** A bordered section with a heading. */
function Card(props: {
  title: string;
  subtitle: string;
  children: ReactNode;
}): JSX.Element {
  return (
    <section className="card">
      <header className="card__header">
        <h2>{props.title}</h2>
        <span className="card__subtitle">{props.subtitle}</span>
      </header>
      <div className="card__body">{props.children}</div>
    </section>
  );
}

/** Coloured status pill. */
function StatusPill({ status }: { status: HealthStatusName }): JSX.Element {
  return <span className={`pill pill--${status.toLowerCase()}`}>{status}</span>;
}

/** Push channel state badge. */
function PushBadge({ state }: { state: PushState }): JSX.Element {
  return <span className={`pill pill--${state}`}>{state}</span>;
}

/** One-line component tally. */
function Summary({ components }: { components: readonly ComponentHealth[] }): JSX.Element {
  const counts = summarizeComponents(components);
  return (
    <p className="muted">
      {counts.total} component(s): {counts.serving} serving, {counts.degraded} degraded,{" "}
      {counts.down} down
    </p>
  );
}

/** Component health table. */
function ComponentTable({
  components,
}: {
  components: readonly ComponentHealth[];
}): JSX.Element {
  if (components.length === 0) {
    return <p className="muted">No component reported.</p>;
  }
  return (
    <table className="table">
      <thead>
        <tr>
          <th>Component</th>
          <th>Status</th>
          <th>Detail</th>
        </tr>
      </thead>
      <tbody>
        {components.map((item) => (
          <tr key={item.component}>
            <td className="mono">{item.component}</td>
            <td>
              <StatusPill status={item.status} />
            </td>
            <td>{item.detail}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Latest stream frames. */
function FrameList({ frames }: { frames: readonly HealthEvent[] }): JSX.Element {
  if (frames.length === 0) {
    return <p className="muted">No frames yet.</p>;
  }
  return (
    <ol className="events">
      {frames.slice(0, 8).map((frame) => (
        <li key={frame.sequence}>
          #{frame.sequence} {frame.status} — {frame.components.length} component(s)
        </li>
      ))}
    </ol>
  );
}

/** Transport log, newest first. */
function LogList({ entries }: { entries: readonly TransportLogEntry[] }): JSX.Element {
  if (entries.length === 0) {
    return <p className="muted">Nothing logged yet.</p>;
  }
  return (
    <ul className="log">
      {entries.slice(0, 40).map((entry, index) => (
        <li key={`${index}-${entry.at.toISOString()}`} className={`log__line log__line--${entry.level}`}>
          <span className="log__time">{formatTime(entry.at.toISOString())}</span>
          <span className="log__source">{entry.source}</span>
          <span>{entry.message}</span>
          {entry.requestId === undefined ? null : (
            <span className="log__id">{entry.requestId}</span>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Renders one pushed event. */
function describePushEvent(event: PushEvent): string {
  switch (event.kind) {
    case "log":
      return event.entry.message;
    case "health":
      return `health #${event.sequence}: ${event.health.component} = ${event.health.status}`;
    case "lifecycle":
      return `lifecycle: ${event.status} ${event.reason}`;
  }
}

/** Renders an ISO timestamp as a local time, or a dash when absent. */
function formatTime(iso: string): string {
  if (iso === "") {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleTimeString();
}
