export const MINUTE = 60_000;

export function bounded(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value));
}

export function step(cursor: number, direction: number, start: number, end: number) {
  return bounded(cursor + direction * MINUTE, start, end);
}

export function formatUTC(ms: number) {
  return new Date(ms).toISOString().slice(0, 16).replace("T", " ");
}

// A datetime-local control carries civil time. Never apply the workstation time zone.
export function parseUTC(raw: string) {
  const ms = Date.parse(raw + "Z");
  return Number.isFinite(ms) && formatUTC(ms).replace(" ", "T") === raw ? ms : null;
}
