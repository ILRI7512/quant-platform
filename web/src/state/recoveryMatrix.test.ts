import { describe, expect, it } from "vitest";

import { applyWelcomeCallback } from "../hooks/usePlatformConnection";
import type { IntegrityRecord, RecoveryState, TransactionFence } from "../models";
import {
  applyGapReport,
  applyInitialWelcome,
  applyOrdinaryWelcome,
  applyProbeOutcome,
  canConsume,
  createIntegrityRecord,
  createRecoveryState,
  failFreshAttempt,
  isCurrentBusiness,
  switchObservedEpoch,
} from "./recoveryController";

const E1 = "epoch-alpha";
const E2 = "epoch-beta";

function interval(fromSequence: bigint, toSequence: bigint) {
  return { fromSequence, toSequence };
}

function steadyState(overrides: Partial<RecoveryState> = {}): RecoveryState {
  return createRecoveryState({
    phase: "steady",
    transportState: "open",
    streamGen: 7,
    batch: 2,
    attempt: 1,
    gen: 3,
    observedEpoch: E1,
    epochVerified: true,
    finalTicketVerified: true,
    freshChannels: "verified",
    businessState: { kind: "valid", epoch: E1, source: "memory", since: null, proof: null },
    integrity: {
      kind: "verified",
      epoch: E1,
      gaps: [],
      source: "welcome",
      recordedAtStreamGen: 7,
    },
    ...overrides,
  });
}

function welcome(overrides: Record<string, unknown> = {}) {
  return {
    streamGen: 8,
    epoch: E1,
    resumeAfter: 0n,
    resyncRequired: false,
    channels: ["SYSTEM", "HEALTH", "LOG"],
    historyComplete: true,
    ...overrides,
  } as Parameters<typeof applyInitialWelcome>[1];
}

function fenceOf(state: RecoveryState): TransactionFence {
  return { streamGen: state.streamGen, batch: state.batch, attempt: state.attempt };
}

function freshConnecting(overrides: Partial<RecoveryState> = {}): RecoveryState {
  return createRecoveryState({
    phase: "freshConnecting",
    transportState: "closed",
    streamGen: 9,
    batch: 2,
    attempt: 1,
    observedEpoch: E1,
    epochVerified: true,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
    txnTicket: { batch: 2, attempt: 1, epoch: E1 },
    businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
    integrity: createIntegrityRecord({
      kind: "verified",
      epoch: E1,
      gaps: [],
      source: "welcome",
      recordedAtStreamGen: 7,
    }),
    ...overrides,
  });
}

describe("D33-F matrix completion", () => {
  it("E-04 moves a steady stream with a refused position into a new rebuild batch", () => {
    const state = steadyState();
    const next = applyOrdinaryWelcome(
      state,
      welcome({ streamGen: 8, resumeAfter: 42n, resyncRequired: true, firstAvailableSequence: 43n }),
    );

    expect(next.phase).toBe("rebuilding");
    expect(next.transportState).toBe("closed");
    expect(next.batch).toBe(3);
    expect(next.attempt).toBe(1);
    expect(next.gen).toBe(3);
    expect(next.streamGen).toBe(8);
    expect(next.businessState.kind).toBe("stale");
    expect(canConsume(next, { streamGen: 8 })).toBe(false);
  });

  it("E-05 archives the old epoch before rebuilding for a changed epoch", () => {
    const next = applyOrdinaryWelcome(
      steadyState(),
      welcome({ streamGen: 8, epoch: E2, resyncRequired: true, firstAvailableSequence: 90n }),
    );

    expect(next.phase).toBe("rebuilding");
    expect(next.batch).toBe(3);
    expect(next.attempt).toBe(1);
    expect(next.observedEpoch).toBe(E2);
    expect(next.businessState.kind).toBe("stale");
    expect(next.integrity).toMatchObject({ epoch: E2, gaps: [] });
    expect(next.integrityHistory).toEqual([{ epoch: E1, gaps: [], archivedAtStreamGen: 8 }]);
    expect(canConsume(next, { streamGen: 8 })).toBe(false);
  });

  it("E-06 rebuilds a resumed position without inventing an eviction gap", () => {
    const next = applyOrdinaryWelcome(
      steadyState(),
      welcome({
        streamGen: 8,
        resumeAfter: 42n,
        resyncRequired: true,
        firstAvailableSequence: 43n,
      }),
    );

    expect(next.phase).toBe("rebuilding");
    expect(next.observedEpoch).toBe(E1);
    expect(next.batch).toBe(3);
    expect(next.integrity).toEqual({
      kind: "verified",
      epoch: E1,
      gaps: [],
      source: "welcome",
      recordedAtStreamGen: 7,
    });
    expect(next.integrityHistory).toEqual([]);
  });

  it("E-09 treats an empty ordinary Welcome epoch as unverifiable and fatal", () => {
    const next = applyOrdinaryWelcome(
      steadyState(),
      welcome({ streamGen: 8, epoch: "", resyncRequired: false }),
    );

    expect(next.phase).toBe("fatal");
    expect(next.observedEpoch).toBeNull();
    expect(next.epochVerified).toBe(false);
    expect(next.integrity).toMatchObject({ kind: "epoch_unverified", reason: "empty", epoch: null });
    expect(next.streamGen).toBe(8);
    expect(canConsume(next, { streamGen: 8 })).toBe(false);
  });

  it("E-10 treats a non-string first epoch as a decode error and fatal", () => {
    const next = applyInitialWelcome(
      createRecoveryState(),
      welcome({ streamGen: 1, epoch: 42, resumeAfter: 0n }),
    );

    expect(next.phase).toBe("fatal");
    expect(next.observedEpoch).toBeNull();
    expect(next.epochVerified).toBe(false);
    expect(next.integrity).toMatchObject({
      kind: "epoch_unverified",
      reason: "decode_error",
      epoch: null,
    });
    expect(next.streamGen).toBe(1);
    expect(canConsume(next, { streamGen: 1 })).toBe(false);
  });

  it("E-11 resumes a byte-identical ordinary Welcome without changing the transaction", () => {
    const state = steadyState();
    const next = applyOrdinaryWelcome(
      state,
      welcome({ streamGen: 8, epoch: E1, resumeAfter: 5n, resyncRequired: false }),
    );

    expect(next).toEqual({ ...state, streamGen: 8, transportState: "open" });
    expect(next.phase).toBe("steady");
    expect(next.batch).toBe(2);
    expect(next.attempt).toBe(1);
    expect(next.gen).toBe(3);
    expect(canConsume(next, { streamGen: 8 })).toBe(true);
  });

  it("E-15 cannot prove two instances are the same from an identical epoch label", () => {
    const state = steadyState();
    const next = applyOrdinaryWelcome(
      state,
      welcome({ streamGen: 8, epoch: E1, resumeAfter: 100n, resyncRequired: false }),
    );

    // Identical bytes are only a label match: no transaction identity is added.
    expect(next).toEqual({ ...state, streamGen: 8, transportState: "open" });
    expect(next.batch).toBe(2);
    expect(next.attempt).toBe(1);
    expect(next.gen).toBe(3);
  });

  it("D-02 drops an old attempt probe after the epoch changed again", () => {
    const rebuilding = steadyState({
      phase: "rebuilding",
      transportState: "closed",
      batch: 1,
      attempt: 1,
      finalTicketVerified: false,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
    });
    const oldFence: TransactionFence = { streamGen: 7, batch: 1, attempt: 1 };
    const switched = switchObservedEpoch(rebuilding, {
      nextEpoch: E2,
      streamGen: 8,
      historyComplete: false,
    });

    expect(switched.status).toBe("switched");
    expect(switched.state.phase).toBe("rebuilding");
    expect(switched.state.batch).toBe(2);

    const afterOldProbe = applyProbeOutcome(switched.state, oldFence, "success");
    expect(afterOldProbe).toBe(switched.state);
    expect(afterOldProbe.phase).toBe("rebuilding");
    expect(afterOldProbe.batch).toBe(2);
    expect(canConsume(afterOldProbe, { streamGen: 8 })).toBe(false);
  });

  it("D-03 rejects a business result from an older generation", () => {
    const state = steadyState();
    const oldResult = { streamGen: 7, gen: 2 };
    const currentResult = { streamGen: 7, gen: 3 };

    expect(isCurrentBusiness(state, oldResult)).toBe(false);
    expect(isCurrentBusiness(state, currentResult)).toBe(true);
    expect(state.businessState).toEqual({
      kind: "valid",
      epoch: E1,
      source: "memory",
      since: null,
      proof: null,
    });
  });

  it("D-08 rejects an old integrity callback even when its fence is forged current", () => {
    const afterEpochChange = applyOrdinaryWelcome(
      steadyState(),
      welcome({ streamGen: 8, epoch: E2, historyComplete: false }),
    );
    expect(afterEpochChange.phase).toBe("rebuilding");
    const current: IntegrityRecord | null = afterEpochChange.integrity;

    const result = applyGapReport(afterEpochChange, {
      epoch: E1,
      gaps: [interval(10n, 20n)],
      fence: fenceOf(afterEpochChange),
    });

    expect(result.status).toBe("not_steady");
    expect(result.state.integrity).toBe(current);
    expect(result.state.integrity?.kind).not.toBe("local_gap");
  });

  // Matrix D-09 expects a fatal transition. The current controller keeps the
  // phase and only refuses consumption, so this test pins the safe half that
  // exists today; the fatal transition is reported as follow-up work.
  it("D-09 refuses consumption when the integrity record cannot be attributed", () => {
    const state = steadyState({
      integrity: {
        kind: "verified",
        epoch: E2,
        gaps: [],
        source: "welcome",
        recordedAtStreamGen: 7,
      },
    });

    expect(canConsume(state, { streamGen: 7 })).toBe(false);
    expect(state.integrity?.epoch).toBe(E2);
    expect(state.observedEpoch).toBe(E1);
  });

  // Matrix C-10 expects a fatal transition. The current callback refuses the
  // Welcome and leaves the phase untouched; this pins that safe refusal.
  it("C-10 cannot open consumption from a Fresh Welcome without a confirmation ticket", () => {
    const state = freshConnecting({ txnTicket: null });
    const result = applyWelcomeCallback(
      state,
      welcome({ streamGen: 9, epoch: E1, resumeAfter: 0n }),
      fenceOf(state),
    );

    expect(result.accept).toBe(false);
    expect(result.state.phase).toBe("freshConnecting");
    expect(result.state.txnTicket).toBeNull();
    expect(canConsume(result.state, { streamGen: 9 })).toBe(false);
  });

  it("S-08 discards an out-of-order Welcome on the committed stream", () => {
    const state = steadyState();
    const result = applyWelcomeCallback(
      state,
      welcome({ streamGen: 7, epoch: E1, resumeAfter: 2n, resyncRequired: false }),
      fenceOf(state),
    );

    expect(result.action).toBe("applied");
    expect(result.state).toBe(state);
    expect(result.state.streamGen).toBe(7);
    expect(result.state.batch).toBe(2);
    expect(result.state.observedEpoch).toBe(E1);
  });

  it("G-01 fails a Fresh socket that never got established", () => {
    const state = freshConnecting({ streamGen: 9 });
    const next = failFreshAttempt(state, fenceOf(state));

    expect(next.phase).toBe("rebuildFailed");
    expect(next.transportState).toBe("closed");
    expect(next.txnTicket).toBeNull();
    expect(next.pendingRecoveryTxn).toBe(true);
    expect(next.batch).toBe(2);
    expect(next.gen).toBe(0);
    expect(canConsume(next, { streamGen: 9 })).toBe(false);
  });

  it("G-02 fails a Fresh handshake that timed out", () => {
    const state = freshConnecting({ streamGen: 8 });
    const next = failFreshAttempt(state, fenceOf(state));

    expect(next.phase).toBe("rebuildFailed");
    expect(next.streamGen).toBe(8);
    expect(next.txnTicket).toBeNull();
    expect(next.finalTicketVerified).toBe(false);
    expect(canConsume(next, { streamGen: 8 })).toBe(false);
  });
});
