export type Prediction = {
  time_ms: number;
  due_ms: number;
  fold: number;
  p_up: number | null;
  raw_p: number | null;
  p10: number | null;
  p50: number | null;
  p90: number | null;
  base_p: number | null;
  base_p10: number | null;
  base_p90: number | null;
  actual: number | null;
  status: "settled" | "gap" | "pending" | "unavailable";
  reason: string | null;
  fallback: boolean;
  calibrated: boolean;
  purged: boolean;
};

export function asOf(predictions: Prediction[], time: number, from: number): Prediction[] {
  if (!Number.isFinite(time) || !Number.isFinite(from)) return [];
  return predictions.filter(row => row.time_ms >= from && row.time_ms <= time).map(row => {
    // Project only known fields. A future gap, including its reason, is an outcome.
    const status = row.status === "unavailable" || row.due_ms <= time ? row.status : "pending";
    return {
      time_ms: row.time_ms, due_ms: row.due_ms, fold: row.fold,
      p_up: row.p_up, raw_p: row.raw_p, p10: row.p10, p50: row.p50, p90: row.p90,
      base_p: row.base_p, base_p10: row.base_p10, base_p90: row.base_p90,
      fallback: row.fallback, calibrated: row.calibrated, purged: row.purged,
      status, reason: status === "pending" ? "pending" : row.reason,
      actual: status === "settled" ? row.actual : null,
    };
  });
}

export type ReliabilityBin = {
  lo: number;
  hi: number;
  count: number;
  meanP: number | null;
  frequency: number | null;
};

export type PredictionMetrics = {
  brier: number | null;
  coverage: number | null;
  width: number | null;
  accuracy: number | null;
  bins: ReliabilityBin[];
};

export type PredictionScore = {
  total: number;
  scored: number;
  pending: number;
  gap: number;
  unavailable: number;
  purged: number;
  invalid: number;
  flat: number;
  fallback: number;
  model: PredictionMetrics;
  baseline: PredictionMetrics;
};

function metrics() {
  const bins = Array.from({ length: 5 }, () => ({ count: 0, sumP: 0, up: 0 }));
  let squaredError = 0;
  let covered = 0;
  let width = 0;
  let correct = 0;
  return {
    add(p: number, lo: number, hi: number, actual: number) {
      // A flat return is a non-rise. A 50% forecast also predicts a non-rise.
      const up = Number(actual > 0);
      squaredError += (p - up) ** 2;
      covered += Number(lo <= actual && actual <= hi);
      width += hi - lo;
      correct += Number((p > 0.5) === (actual > 0));
      const bin = bins[Math.min(4, Math.floor(p * 5))]!;
      bin.count++;
      bin.sumP += p;
      bin.up += up;
    },
    finish(n: number): PredictionMetrics {
      return {
        brier: n ? squaredError / n : null,
        coverage: n ? covered / n : null,
        width: n ? width / n : null,
        accuracy: n ? correct / n : null,
        bins: bins.map(({ count, sumP, up }, i) => ({
          lo: i / 5, hi: (i + 1) / 5, count,
          meanP: count ? sumP / count : null,
          frequency: count ? up / count : null,
        })),
      };
    },
  };
}

function finite(value: number | null): value is number {
  return Number.isFinite(value);
}

function probability(value: number | null): value is number {
  return finite(value) && value >= 0 && value <= 1;
}

/** Score the visible rows returned by asOf. Both models use the same settled sample. */
export function score(predictions: Prediction[]): PredictionScore {
  const counts = {
    total: predictions.length, scored: 0, pending: 0, gap: 0, unavailable: 0,
    purged: 0, invalid: 0, flat: 0, fallback: 0,
  };
  const model = metrics();
  const baseline = metrics();
  for (const row of predictions) {
    if (row.status !== "settled") {
      counts[row.status]++;
      continue;
    }
    if (row.purged) {
      counts.purged++;
      continue;
    }
    const { actual, p_up, raw_p, p10, p50, p90, base_p, base_p10, base_p90 } = row;
    if (!finite(actual) || !probability(p_up) || !probability(raw_p) || !probability(base_p) ||
        !finite(p10) || !finite(p50) || !finite(p90) || p10 > p50 || p50 > p90 ||
        !finite(base_p10) || !finite(base_p90) || base_p10 > base_p90) {
      counts.invalid++;
      continue;
    }
    counts.scored++;
    if (actual === 0) counts.flat++;
    if (row.fallback) counts.fallback++;
    model.add(p_up, p10, p90, actual);
    baseline.add(base_p, base_p10, base_p90, actual);
  }
  return { ...counts, model: model.finish(counts.scored), baseline: baseline.finish(counts.scored) };
}
