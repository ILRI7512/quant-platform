/**
 * B-6 / D-35: bounded storage for Gap evidence that arrives before the
 * recovery snapshot is steady enough to record it.
 *
 * The queue never drops an interval. Multiple observations are merged into one
 * normalized batch; when the merge would exceed the bound, the batch is
 * widened to the hull of every observed interval. Widening can only over-report
 * missing history, which is safe: it never lets the client resume past a hole
 * it failed to remember. The representation stays bounded at one batch.
 */

import type { GapInterval } from "../models";
import { normalizeGaps } from "./recoveryController";

/** Most disjoint intervals kept before the batch is collapsed to a hull. */
export const MAX_PENDING_GAP_INTERVALS = 32;

export interface PendingGapBatch {
  readonly streamGen: number;
  readonly gaps: readonly GapInterval[];
  /** True once the batch is a conservative hull of every observation. */
  readonly collapsed?: boolean;
}

export interface PendingGapUpdate {
  readonly batch: PendingGapBatch;
  /** True when the bounded representation had to widen to the hull. */
  readonly collapsed: boolean;
}

/**
 * Adds one observation to the pending batch. A batch from another stream
 * generation is replaced rather than merged: a hole from a superseded stream
 * says nothing about the live one.
 */
/**
 * D-34: the evidence that still forbids consumption for this stream, if any.
 * A batch from a superseded generation is not evidence about the live one, so
 * it resolves to null and the caller may proceed. Read-only; clearing stays at
 * the single settlement point.
 */
export function resolvePendingGaps(
  queued: PendingGapBatch | null,
  streamGen: number,
): PendingGapBatch | null {
  if (queued === null || queued.gaps.length === 0 || queued.streamGen !== streamGen) {
    return null;
  }
  return queued;
}

export function enqueuePendingGaps(
  current: PendingGapBatch | null,
  streamGen: number,
  gaps: readonly GapInterval[],
): PendingGapUpdate {
  const sameGen = current !== null && current.streamGen === streamGen;
  if (sameGen && current.collapsed === true) {
    // A collapsed batch is already a conservative hull. Widening it keeps the
    // single-interval representation and never re-expands into many intervals,
    // so repeated collapses cannot churn the bound.
    const merged = normalizeGaps([...current.gaps, ...gaps]);
    if (!merged.ok || merged.gaps.length === 0) {
      return { batch: current, collapsed: false };
    }
    const first = merged.gaps[0];
    const last = merged.gaps[merged.gaps.length - 1];
    if (first === undefined || last === undefined) {
      return { batch: current, collapsed: false };
    }
    return {
      batch: {
        streamGen,
        gaps: [{ fromSequence: first.fromSequence, toSequence: last.toSequence }],
        collapsed: true,
      },
      collapsed: true,
    };
  }
  const base = sameGen ? current.gaps : [];
  const normalized = normalizeGaps([...base, ...gaps]);
  if (!normalized.ok || normalized.gaps.length === 0) {
    // Invalid input cannot happen for an interval built from the protocol; a
    // batch that normalizes to nothing keeps the existing evidence rather than
    // inventing a hole.
    return {
      batch: current !== null && current.streamGen === streamGen
        ? current
        : { streamGen, gaps: [] },
      collapsed: false,
    };
  }
  if (normalized.gaps.length <= MAX_PENDING_GAP_INTERVALS) {
    return { batch: { streamGen, gaps: normalized.gaps }, collapsed: false };
  }
  const first = normalized.gaps[0];
  const last = normalized.gaps[normalized.gaps.length - 1];
  if (first === undefined || last === undefined) {
    return { batch: { streamGen, gaps: [] }, collapsed: false };
  }
  return {
    batch: {
      streamGen,
      gaps: [{ fromSequence: first.fromSequence, toSequence: last.toSequence }],
      collapsed: true,
    },
    collapsed: true,
  };
}
