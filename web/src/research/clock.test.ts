import { expect, it } from "vitest";
import { bounded, formatUTC, parseUTC, step } from "./clock";

const start = Date.UTC(2026, 10, 30, 23, 59);
const end = start + 6 * 60_000;

it("moves by elapsed minutes through missing bars and clamps both ends", () => {
  expect(step(start, -1, start, end)).toBe(start);
  expect(step(start, 1, start, end)).toBe(Date.UTC(2026,11,1));
  expect(step(end, 1, start, end)).toBe(end);
  expect(bounded(end + 1, start, end)).toBe(end);
});

it("treats local form dates as UTC even across a month boundary", () => {
  expect(formatUTC(start)).toBe("2026-11-30 23:59");
  expect(parseUTC("2026-12-01T00:00")).toBe(start + 60_000);
  for (const bad of ["", "2026-11-31T00:00", "2026-11-30T24:22", "invalid"]) {
    expect(parseUTC(bad)).toBeNull();
  }
});
