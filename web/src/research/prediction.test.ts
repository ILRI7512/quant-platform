import { describe, expect, it } from "vitest";
import { asOf, score, type Prediction } from "./prediction";

function forecast(changes: Partial<Prediction> = {}): Prediction {
  return {
    time_ms: 60_000, due_ms: 360_000, fold: 0,
    p_up: 0.8, raw_p: 0.7, p10: -0.01, p50: 0.01, p90: 0.03,
    base_p: 0.5, base_p10: -0.02, base_p90: 0.02,
    status: "settled", actual: 0.03, reason: null,
    fallback: false, calibrated: true, purged: false, ...changes,
  };
}

describe("asOf", () => {
  it("includes both decision boundaries and reveals the outcome at maturity, even after rewinding", () => {
    const rows = [
      forecast({ time_ms: 0, due_ms: 300_000 }),
      forecast({ purged: true }),
      forecast({ time_ms: 360_000, due_ms: 660_000, fold: 1 }),
      forecast({ time_ms: 420_000, due_ms: 720_000, fold: 1 }),
    ];
    const atMaturity = asOf(rows, 360_000, 60_000);
    expect(atMaturity).toEqual([
      forecast({ purged: true }),
      forecast({ time_ms: 360_000, due_ms: 660_000, fold: 1, actual: null, status: "pending", reason: "pending" }),
    ]);
    expect(asOf(rows, 359_999, 60_000)).toEqual([
      forecast({ purged: true, actual: null, status: "pending", reason: "pending" }),
    ]);
    expect(asOf(rows, 360_000, 60_000)).toEqual(atMaturity);
  });

  it("keeps pending, future gaps and future outcomes indistinguishable, including extra fields", () => {
    const gap = { ...forecast({ status: "gap", reason: "future_gap", actual: null }), gap_ms: 180_000 };
    const settled = { ...forecast(), future_close: 2200 };
    const pending = forecast({ status: "pending", reason: "pending", actual: null });
    expect(asOf([gap, settled, pending], 359_999, 0)).toStrictEqual([pending, pending, pending]);
    expect(asOf([gap], 360_000, 0)).toStrictEqual([
      forecast({ status: "gap", reason: "future_gap", actual: null }),
    ]);
  });

  it("preserves known exclusions at issuance and hides any supplied non-settled return", () => {
    const warmup = forecast({ status: "unavailable", reason: "warmup", actual: null });
    expect(asOf([warmup], 60_000, 0)).toEqual([warmup]);
    const rows = [warmup, forecast({ status: "pending" }), forecast({ status: "gap" })];
    expect(asOf(rows, 360_000, 0).map(row => row.actual)).toEqual([null, null, null]);
  });

  it.each([[NaN, 0], [Infinity, 0], [360_000, -Infinity], [360_000, 420_000]])(
    "does not reveal outcomes for invalid clock %s or start %s", (clock, start) => {
      expect(asOf([forecast()], clock, start)).toEqual([]);
    },
  );
});

describe("score", () => {
  it("uses paired predictions, inclusive intervals and strict upward moves, including at p=0.5", () => {
    const result = score([
      forecast(),
      forecast({ p_up: 0.5, base_p: 0.8, actual: 0, p90: 0.06 }),
      forecast({ p_up: 0.7, base_p: 0.2, actual: -0.01 }),
    ]);
    expect(result).toMatchObject({ total: 3, scored: 3, flat: 1 });
    expect(result.model.brier).toBeCloseTo(0.26);
    expect(result.baseline.brier).toBeCloseTo(0.31);
    expect(result.model.coverage).toBe(1);
    expect(result.baseline.coverage).toBeCloseTo(2 / 3);
    expect(result.model.width).toBeCloseTo(0.05);
    expect(result.baseline.width).toBeCloseTo(0.04);
    expect(result.model.accuracy).toBeCloseTo(2 / 3);
    expect(result.baseline.accuracy).toBeCloseTo(1 / 3);
  });

  it("excludes each unscored decision exactly once and counts fallbacks only within scored rows", () => {
    const rows = [
      forecast({ fallback: true }),
      forecast({ status: "gap", reason: "future_gap", purged: true, actual: null }),
      forecast({ status: "unavailable", reason: "warmup", actual: null }),
      forecast({ purged: true, actual: 0, fallback: true }),
      forecast({ status: "settled", base_p: null }),
      forecast({ due_ms: 420_000, time_ms: 120_000, purged: true, status: "gap", reason: "future_gap" }),
    ];
    const result = score(asOf(rows, 360_000, 0));
    expect(result).toMatchObject({
      total: 6, scored: 1, fallback: 1, flat: 0, pending: 1, gap: 1, unavailable: 1, purged: 1, invalid: 1,
    });
    expect(result.model.brier).toBeCloseTo(0.04);
    expect(result.baseline.brier).toBeCloseTo(0.25);
    expect(result.model.bins.map(bin => bin.count)).toEqual([0, 0, 0, 0, 1]);
  });

  it("assigns exact boundaries to the upper bin, including probability one in the last bin", () => {
    const rows = [0, 0.2, 0.4, 0.6, 0.8, 1].map(p_up => forecast({ p_up, actual: p_up === 1 ? 0 : 0.01 }));
    const { model, baseline } = score(rows);
    expect(model.bins.map(bin => bin.count)).toEqual([1, 1, 1, 1, 2]);
    expect(model.bins[0]).toEqual({ lo: 0, hi: 0.2, count: 1, meanP: 0, frequency: 1 });
    expect(model.bins[4]).toEqual({ lo: 0.8, hi: 1, count: 2, meanP: 0.9, frequency: 0.5 });
    expect(baseline.bins.map(bin => bin.count)).toEqual([0, 0, 6, 0, 0]);
    expect(baseline.bins[2]!.meanP).toBe(0.5);
    expect(baseline.bins[2]!.frequency).toBeCloseTo(5 / 6);
  });

  it("distinguishes missing data from real zeroes for scores and reliability bins", () => {
    const empty = score([]);
    expect(empty).toMatchObject({ total: 0, scored: 0 });
    for (const metrics of [empty.model, empty.baseline]) {
      expect(metrics).toMatchObject({ brier: null, width: null, coverage: null, accuracy: null });
      expect(metrics.bins).toHaveLength(5);
      for (const bin of metrics.bins) expect(bin).toMatchObject({ count: 0, meanP: null, frequency: null });
    }
    const result = score([forecast({ p_up: 0, actual: 0, p10: 0, p50: 0, p90: 0 })]);
    expect(result.model).toMatchObject({ brier: 0, width: 0, coverage: 1, accuracy: 1 });
    expect(result.model.bins[0]).toMatchObject({ meanP: 0, frequency: 0 });
  });

  it.each([
    { actual: null }, { actual: NaN }, { actual: Infinity }, { p_up: null }, { p_up: -0.01 },
    { raw_p: NaN }, { base_p: 1.01 }, { p10: null }, { p50: 0.04 }, { p90: Infinity },
    { base_p90: null }, { base_p10: 0.03 },
  ])("rejects invalid settled inputs in both samples %#", changes => {
    expect(score([forecast(changes)])).toMatchObject({
      scored: 0, invalid: 1, model: { brier: null }, baseline: { brier: null },
    });
  });
});
