import { describe, expect, it } from "vitest";

import {
  MAX_PENDING_GAP_INTERVALS,
  enqueuePendingGaps,
} from "./pendingGapQueue";
import type { GapInterval } from "../models";

function hole(from: number, to: number): GapInterval {
  return { fromSequence: BigInt(from), toSequence: BigInt(to) };
}

describe("B-6 / D-35 pending Gap evidence", () => {
  it("merges adjacent intervals instead of keeping duplicates", () => {
    const first = enqueuePendingGaps(null, 1, [hole(1, 3)]);
    const second = enqueuePendingGaps(first.batch, 1, [hole(3, 5)]);
    expect(second.collapsed).toBe(false);
    expect(second.batch.gaps).toEqual([hole(1, 5)]);
  });

  it("keeps disjoint intervals separate under the bound", () => {
    const first = enqueuePendingGaps(null, 1, [hole(1, 3)]);
    const second = enqueuePendingGaps(first.batch, 1, [hole(10, 12)]);
    expect(second.collapsed).toBe(false);
    expect(second.batch.gaps).toEqual([hole(1, 3), hole(10, 12)]);
  });

  it("never silently drops evidence past the interval bound", () => {
    let batch = enqueuePendingGaps(null, 1, [hole(1, 2)]);
    for (let index = 1; index < MAX_PENDING_GAP_INTERVALS + 1; index += 1) {
      batch = enqueuePendingGaps(batch.batch, 1, [hole(index * 2 + 1, index * 2 + 2)]);
    }
    expect(batch.collapsed).toBe(true);
    expect(batch.batch.gaps).toHaveLength(1);
    const only = batch.batch.gaps[0];
    expect(only?.fromSequence).toBe(1n);
    expect(only?.toSequence).toBe(BigInt(MAX_PENDING_GAP_INTERVALS * 2 + 2));
  });

  it("replaces a batch from a superseded stream generation", () => {
    const old = enqueuePendingGaps(null, 1, [hole(1, 3)]);
    const next = enqueuePendingGaps(old.batch, 2, [hole(7, 9)]);
    expect(next.batch.streamGen).toBe(2);
    expect(next.batch.gaps).toEqual([hole(7, 9)]);
  });

  it("keeps one bounded batch no matter how many observations arrive", () => {
    let batch = enqueuePendingGaps(null, 1, [hole(1, 2)]);
    for (let index = 0; index < 200; index += 1) {
      batch = enqueuePendingGaps(batch.batch, 1, [hole(index * 2 + 3, index * 2 + 4)]);
    }
    expect(batch.batch.gaps).toHaveLength(1);
    expect(batch.batch.gaps[0]?.toSequence).toBe(402n);
  });
});
