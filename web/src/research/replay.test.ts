import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { decodeSnapshot, gaps, visibleBars } from "./replay";

const start = Date.UTC(2026, 10, 30, 20);
const minute = 60_000;
const november = "v1/2026/2026-11.g0001.parquet";
const december = "v1/2026/2026-12.g10000.parquet";

function row(offset: number, index: number, path = november): unknown[] {
  return [start + offset * minute, 2201, 2204, 2199, 2203, 10, path, index];
}

function fixture() {
  return {
    version: 1, symbol: "XAUUSDm", kind: "demo", from: start, to: start + 245 * minute,
    series: {
      M1: { revision: 2, rows: [row(1, 10), row(4, 11), row(240, 0, december)] },
      M5: { revision: 1, rows: [row(0, 0), row(10, 1)] },
      M15: { revision: 1, rows: [row(0, 0)] },
      H1: { revision: 1, rows: [] as unknown[][] },
      H4: { revision: 1, rows: [row(0, 0)] },
    },
  };
}

function pack(payload: string) {
  return JSON.stringify({ payload, sha256: createHash("sha256").update(payload, "utf8").digest("hex") });
}

function load(data = fixture()) {
  return decodeSnapshot(pack(JSON.stringify(data, null, 2)));
}

describe("offline snapshot decoding", () => {
  it.each(["demo", "snapshot"])("preserves %s rows, partition offsets and raw payload digest", async (kind) => {
    const payload = JSON.stringify({ ...fixture(), kind }, null, 2);
    const snapshot = await decodeSnapshot(pack(payload));
    expect(snapshot.kind).toBe(kind);
    expect(snapshot.sha256).toBe(createHash("sha256").update(payload).digest("hex"));
    expect(snapshot.series.M1.revision).toBe(2);
    expect(snapshot.series.M1.rows[0]).toEqual({
      time: start + minute, open: 2201, high: 2204, low: 2199, close: 2203,
      volume: 10, path: november, index: 10,
    });
    expect(snapshot.series.M1.rows[2]).toMatchObject({ path: december, index: 0 });
    expect(snapshot.series.H1.rows).toEqual([]);
  });

  it("rejects a truncated file, malformed payload or altered payload", async () => {
    const valid = pack(JSON.stringify(fixture()));
    await expect(decodeSnapshot(valid.slice(0, -1))).rejects.toThrow(/JSON|截断/);
    await expect(decodeSnapshot(pack("{"))).rejects.toThrow(/JSON|截断/);
    await expect(decodeSnapshot(valid.replace("2201", "2202"))).rejects.toThrow(/摘要|SHA-256/);
    await expect(decodeSnapshot('{"payload": "{}"}')).rejects.toThrow(/格式|摘要/);
  });

  it.each([
    { version: 2 }, { symbol: "XAUUSD" }, { kind: "live" }, { from: start + 1 },
    { to: start }, { to: start + 31 * 86_400_000 + minute }, { to: null },
    { series: null }, { series: { ...fixture().series, M15: undefined } },
    { series: { ...fixture().series, H2: { revision: 1, rows: [] } } },
    { series: { ...fixture().series, M1: { revision: 1, rows: [] } } },
    { series: { ...fixture().series, H1: { revision: 0, rows: [] } } },
    { series: { ...fixture().series, H4: { revision: 1, rows: null } } },
  ])("rejects unsupported metadata or malformed series %#", async (patch) => {
    await expect(decodeSnapshot(pack(JSON.stringify({ ...fixture(), ...patch })))).rejects.toThrow(/[\u4e00-\u9fff]/);
  });

  it.each([
    [0, start + 1], [0, start - minute], [0, start + 245 * minute],
    [1, "2201"], [1, 2205], [2, 2202], [3, 2202], [3, 0], [4, null], [4, 2198],
    [5, -1], [5, 1.5], [5, 2 ** 53], [6, "../" + november], [6, december],
    [6, november.replace("g0001", "g0000")], [7, -1], [7, 0.5], [7, 2 ** 53],
  ] as const)("rejects an invalid M1 column %d value %s", async (column, value) => {
    const data = fixture();
    data.series.M1.rows[0]![column] = value;
    await expect(load(data)).rejects.toThrow(/M1/);
  });

  it.each([
    [row(1, 0), row(1, 1)], [row(1, 0), row(0, 1)], [row(1, 0), row(2, 0)],
    [row(1, 0), row(3, 2)], [row(1, 0), row(2, 1, november.replace("0001", "0002"))],
    [row(1, 0).slice(0, -1)],
  ])("rejects duplicate times, disorder or broken source positions %#", async (...rows) => {
    const data = fixture();
    data.series.M1.rows = rows;
    await expect(load(data)).rejects.toThrow(/M1/);
  });

  it("rejects a higher frame row that closes outside the window", async () => {
    const data = fixture();
    data.series.H1.rows = [row(240, 0, december)];
    await expect(load(data)).rejects.toThrow(/H1/);
  });

  it("requires index zero on entering a new month even if its first minute is absent", async () => {
    const data = fixture();
    data.series.M1.rows[2] = row(241, 1, december);
    await expect(load(data)).rejects.toThrow(/M1/);
    data.series.M1.rows[2] = row(241, 0, december);
    expect((await load(data)).series.M1.rows.at(-1)?.index).toBe(0);
  });
});

describe("replay clock boundaries", () => {
  it.each([
    ["M1", 2], ["M5", 5], ["M15", 15], ["H1", 60], ["H4", 240],
  ] as const)("never reveals a %s candle until its exact close", async (frame, offset) => {
    const data = fixture();
    data.series.H1.rows = [row(0, 1)];
    const snapshot = await load(data);
    const close = start + offset * minute;
    expect(visibleBars(snapshot, frame, close - 1)).toEqual([]);
    expect(visibleBars(snapshot, frame, close)).toEqual([snapshot.series[frame].rows[0]]);
    expect(visibleBars(snapshot, frame, close - 1)).toEqual([]);
  });

  it("counts only completed clock slots at the head, between bars and after the last close", async () => {
    const snapshot = await load();
    expect(gaps(snapshot, "M1", start + minute - 1)).toEqual([]);
    const first = { from: start, to: start + minute, count: 1 };
    expect(gaps(snapshot, "M1", start + minute)).toEqual([first]);
    expect(gaps(snapshot, "M1", start + 4 * minute - 1)).toEqual([
      first, { from: start + 2 * minute, to: start + 3 * minute, count: 1 },
    ]);
    expect(gaps(snapshot, "M1", start + 6 * minute)).toEqual([
      first, { from: start + 2 * minute, to: start + 4 * minute, count: 2 },
      { from: start + 5 * minute, to: start + 6 * minute, count: 1 },
    ]);
    expect(visibleBars(snapshot, "M1", start + 5 * minute).map((bar) => bar.time))
      .toEqual([start + minute, start + 4 * minute]);
  });

  it("excludes partial higher periods at both edges and clamps elapsed time to the window", async () => {
    const data = fixture();
    data.from += minute;
    data.series.M5.rows = [row(10, 1)];
    data.series.M15.rows = [];
    data.series.H4.rows = [];
    const snapshot = await load(data);
    expect(gaps(snapshot, "M5", start + 20 * minute - 1)).toEqual([
      { from: start + 5 * minute, to: start + 10 * minute, count: 1 },
    ]);
    expect(gaps(snapshot, "H1", snapshot.to + 60 * minute)).toEqual([
      { from: start + 60 * minute, to: start + 240 * minute, count: 3 },
    ]);
    expect(gaps(snapshot, "H4", snapshot.to)).toEqual([]);
    expect(visibleBars(snapshot, "M1", snapshot.to + minute)).toHaveLength(3);
  });

  it.each([start - minute, NaN, Infinity])("does not expose data or gaps for clock %s", async (asOf) => {
    const snapshot = await load();
    expect(visibleBars(snapshot, "M1", asOf)).toEqual([]);
    expect(gaps(snapshot, "M1", asOf)).toEqual([]);
  });
});
