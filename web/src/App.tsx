import type { JSX, ReactNode } from "react";

import { summarizeComponents, usePlatformConnection } from "./hooks/usePlatformConnection";
import type {
  BusinessStateRecord,
  ComponentHealth,
  GapInterval,
  HealthEvent,
  HealthStatusName,
  IntegrityRecord,
  PushEvent,
  PushState,
  RecoveryState,
  TransportLogEntry,
} from "./models";
import type { EpochChangeNotice, RecoveryFailure } from "./hooks/usePlatformConnection";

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
          <RecoveryPanel
            recovery={view.recovery}
            failure={view.recoveryFailure}
            epochChange={view.epochChange}
            canConfirm={view.canConfirmRecovery}
            onConfirm={actions.resumeConsumption}
            onRetry={actions.retryRecovery}
          />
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

/**
 * D33-C recovery surface. It is presentational: every decision (canConfirm,
 * phase, evidence) comes from the controller snapshot, and the only mutation
 * is the explicit confirmation or retry callback.
 */
function RecoveryPanel(props: {
  recovery: RecoveryState;
  failure: RecoveryFailure | null;
  epochChange: EpochChangeNotice | null;
  canConfirm: boolean;
  onConfirm: () => void;
  onRetry: () => void;
}): JSX.Element | null {
  const { recovery, failure, epochChange, canConfirm } = props;
  if (recovery.phase === "idle") {
    return null;
  }
  if (recovery.phase === "steady") {
    const hasGap = recovery.integrity?.kind === "local_gap";
    const hasArchivedHistory = recovery.integrityHistory.length > 0;
    if (recovery.freshChannels !== "degraded" && !hasGap && !hasArchivedHistory) {
      return null;
    }
    return (
      <div className="notice notice--warn" role="status">
        {recovery.freshChannels === "degraded" ? (
          <p>
            The channel is usable, but the optional LOG channel is missing. Some
            non-essential data may be unavailable; history completeness is unchanged.
          </p>
        ) : null}
        {hasGap ? (
          <p>
            <strong>Part of the history is no longer retained.</strong> The channel is
            usable; only the sequences listed below cannot be recovered.
          </p>
        ) : null}
        {hasArchivedHistory ? (
          <p className="muted">
            Integrity records from earlier epochs are archived. They are closed and do
            not describe the current epoch.
          </p>
        ) : null}
        <RecoverySummary recovery={recovery} />
      </div>
    );
  }

  const reason =
    epochChange !== null
      ? `The client observed a different engine epoch: ${epochChange.from} → ${epochChange.to}. The saved position and business state belong to the old epoch. A different epoch string alone does not prove data loss.`
      : recovery.businessState.kind === "unknown"
        ? "No epoch change was observed. The client cannot prove its previous business state is usable, so it is treated conservatively and rebuilt before any authorisation."
        : recovery.businessState.kind === "stale"
          ? "No epoch change was observed. The previous business state cannot be proven usable for the current epoch, so it has been isolated and is being rebuilt. This is not by itself evidence that the engine was replaced."
          : "No epoch change was observed. The client is rebuilding recovery state before it can ask for authorisation. This is not a recovery yet.";

  return (
    <div className="notice notice--warn" role="status">
      {recovery.phase === "rebuilding" ? (
        <>
          <p>
            <strong>Rebuilding local state.</strong> {reason}
          </p>
          <p>
            Collecting rebuild evidence (E1–E5). Consumption is paused; this is not a
            recovery yet.
          </p>
          <RecoverySummary recovery={recovery} />
        </>
      ) : null}

      {recovery.phase === "rebuildFailed" ? (
        <>
          <p>
            <strong>The rebuild did not complete.</strong>
          </p>
          <p>
            {failure === null
              ? "The rebuild stopped before its evidence was complete."
              : failure.detail}
          </p>
          <p>
            Nothing is retried automatically. Consumption remains paused until you
            explicitly retry. A retry starts a new attempt in the same batch and
            discards the previous attempt's evidence.
          </p>
          <RecoverySummary recovery={recovery} />
          <button type="button" onClick={props.onRetry}>
            Retry rebuild
          </button>
        </>
      ) : null}

      {recovery.phase === "awaitingConfirmation" ? (
        <>
          <p>
            <strong>Local business state rebuilt — waiting for your authorisation.</strong>
          </p>
          <p>Rebuild evidence E1–E5 is complete for this transaction.</p>
          <p>{reason}</p>
          <RecoverySummary recovery={recovery} />
          <p>
            Confirming authorises one Fresh connection. It does not mean the Fresh
            channel is already valid, that the epoch changed, or that history is
            complete.
          </p>
          <p>
            The Fresh channel remains unverified until its handshake is validated.
            Consumption stays paused, and the app is not recovered before that.
          </p>
          <button type="button" onClick={props.onConfirm} disabled={!canConfirm}>
            Authorise Fresh connection
          </button>
        </>
      ) : null}

      {recovery.phase === "freshConnecting" ? (
        <>
          <p>
            <strong>A Fresh connection has been authorised and is in progress.</strong>
          </p>
          <p>
            The Fresh channel is still unverified. Consumption remains paused until the
            handshake is validated; the app is not recovered yet.
          </p>
          <RecoverySummary recovery={recovery} />
        </>
      ) : null}

      {recovery.phase === "fatal" ? (
        <>
          <p>
            <strong>Recovery stopped in a fatal state.</strong> Consumption is not
            available and will not be confirmed automatically.
          </p>
          {recovery.integrity !== null && recovery.integrity.kind === "epoch_unverified" ? (
            <p>
              The epoch could not be established ({recovery.integrity.reason}); the client
              cannot tell which business state is safe to use.
            </p>
          ) : null}
          <RecoverySummary recovery={recovery} />
        </>
      ) : null}

      {recovery.phase === "stopped" ? (
        <>
          <p>
            <strong>Recovery is stopped.</strong> Consumption is closed and the retained
            business state is preserved; stopping does not prove there is none.
          </p>
          <RecoverySummary recovery={recovery} />
        </>
      ) : null}
    </div>
  );
}

/** The facts every recovery surface shares. */
function RecoverySummary({ recovery }: { recovery: RecoveryState }): JSX.Element {
  return (
    <dl className="kv">
      <dt>Business state</dt>
      <dd>{describeBusinessState(recovery.businessState)}</dd>
      <dt>Transaction</dt>
      <dd>
        batch {recovery.batch}, attempt {recovery.attempt}, stream generation{" "}
        {recovery.streamGen}
      </dd>
      <dt>Fresh channel</dt>
      <dd>{describeFreshChannels(recovery.freshChannels)}</dd>
      <dt>Integrity</dt>
      <dd>{describeIntegrity(recovery.integrity)}</dd>
      {recovery.integrityHistory.length === 0 ? null : (
        <>
          <dt>Archived integrity</dt>
          <dd>
            <ul className="kv__list">
              {recovery.integrityHistory.map((archive) => (
                <li key={archive.epoch}>
                  epoch {archive.epoch}:{" "}
                  {archive.gaps.length === 0
                    ? "no recorded gaps"
                    : archive.gaps.map(formatGap).join(", ")}
                </li>
              ))}
            </ul>
          </dd>
        </>
      )}
      {recovery.integrityDiagnosticSnapshot === null ? null : (
        <>
          <dt>Retained for diagnosis</dt>
          <dd>{describeIntegrity(recovery.integrityDiagnosticSnapshot)}</dd>
        </>
      )}
    </dl>
  );
}

/** Half-open interval, formatted without inventing a lost-record count. */
function formatGap(gap: GapInterval): string {
  return `[${gap.fromSequence}, ${gap.toSequence})`;
}

/** Describes the four-valued integrity record; only intervals, never a count. */
function describeIntegrity(record: IntegrityRecord | null): string {
  if (record === null) {
    return "Not established.";
  }
  switch (record.kind) {
    case "unproven":
      return `Unproven for epoch ${record.epoch ?? "unknown"}; this does not prove a gap.`;
    case "verified":
      return `Verified complete for epoch ${record.epoch}.`;
    case "local_gap":
      return `Partially recoverable for epoch ${record.epoch}: ${record.gaps
        .map(formatGap)
        .join(", ")}.`;
    case "epoch_unverified":
      return `Unverified (${record.reason}); consumption is closed.`;
  }
}

/** Describes the four-valued business state without claiming more than it proves. */
function describeBusinessState(record: BusinessStateRecord): string {
  switch (record.kind) {
    case "none":
      return `None — proven locally (${record.proof ?? "N-1"}).`;
    case "valid":
      return `Valid for epoch ${record.epoch ?? "unknown"}.`;
    case "stale":
      return `Stale — it belonged to epoch ${record.epoch ?? "unknown"} and is isolated from the current epoch.`;
    case "unknown":
      return "Unknown — the client cannot prove it is usable, so it is treated conservatively.";
  }
}

/** Describes the Fresh-channel state; only the handshake can validate it. */
function describeFreshChannels(state: RecoveryState["freshChannels"]): string {
  switch (state) {
    case "unverified":
      return "Unverified — no validated Fresh handshake yet.";
    case "verified":
      return "Verified.";
    case "degraded":
      return "Degraded — the required channels are present, but the optional LOG channel is missing.";
    case "missingRequired":
      return "Missing a required channel.";
  }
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
