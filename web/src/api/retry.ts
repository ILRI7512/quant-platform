/**
 * Retry policy and timer injection.
 *
 * Kept apart from the connection logic for two reasons: backoff is the only
 * part of reconnect that is pure arithmetic, so it is the part worth testing
 * exhaustively; and the timers have to be injectable, or every reconnect test
 * would have to wait in real time.
 */

/** A cancellable timer handle. */
export type Cancel = () => void;

/** Anything that can schedule a one-shot callback. */
export interface Scheduler {
  schedule(callback: () => void, delayMs: number): Cancel;
}

/** The default scheduler, backed by `setTimeout`. */
export const realScheduler: Scheduler = {
  schedule(callback, delayMs) {
    const handle = setTimeout(callback, delayMs);
    // `unref` keeps a Node test process from hanging on a pending reconnect.
    (handle as unknown as { unref?: () => void }).unref?.();
    return () => {
      clearTimeout(handle);
    };
  },
};

/** How hard to retry, and how long to keep trying. */
export interface BackoffConfig {
  /** Delay before the first retry. */
  readonly initialMs: number;
  /** Multiplier applied to each successive attempt. */
  readonly factor: number;
  /** Ceiling for the computed delay, before jitter. */
  readonly maxMs: number;
  /** Uniform random extra, so many clients do not reconnect in lockstep. */
  readonly jitterMs: number;
}

/**
 * Defaults tuned for a local engine that may be restarted.
 *
 * Starting at 250 ms keeps a restart imperceptible; capping at 30 s means a
 * stopped engine costs a request per half minute rather than a busy loop.
 */
export const DEFAULT_BACKOFF: BackoffConfig = {
  initialMs: 250,
  factor: 2,
  maxMs: 30_000,
  jitterMs: 250,
};

/**
 * Delay before retry number `attempt` (1-based).
 *
 * Exponentially growing, clamped at `maxMs`, then jittered upward. Jitter is
 * added rather than subtracted so the returned value is never below the honest
 * backoff for a server that is genuinely overloaded.
 */
export function backoffDelay(
  attempt: number,
  config: BackoffConfig,
  random: () => number = Math.random,
): number {
  const exponent = Math.max(0, attempt - 1);
  const base = Math.min(config.initialMs * config.factor ** exponent, config.maxMs);
  const jitter = Math.floor(random() * config.jitterMs);
  return base + jitter;
}
