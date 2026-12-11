import { describe, expect, it } from "vitest";

import { applyFatalCallback, applyWelcomeCallback } from "../hooks/usePlatformConnection";
import type { GapInterval, IntegrityRecord, RecoveryState, TransactionFence } from "../models";
import {
  UINT64_MAX,
  applyGapReport,
  applyHistoryComplete,
  applyInitialWelcome,
  applyOrdinaryWelcome,
  applyProbeOutcome,
  beginRecovery,
  canConfirm,
  canConsume,
  canOpenFresh,
  commitFreshWelcome,
  completeRecoveryEvidence,
  confirmRecovery,
  failFreshAttempt,
  createIntegrityRecord,
  createRecoveryState,
  evictionGap,
  hasRecoveryEvidence,
  isCurrentCallback,
  isValidIntegrityRecord,
  normalizeGaps,
  requestResync,
  retryArchiveForEpoch,
  retryRecovery,
  stopRecovery,
  switchObservedEpoch,
} from "./recoveryController";

const E1 = "epoch-alpha";
const E2 = "epoch-beta";

function interval(fromSequence: bigint, toSequence: bigint): GapInterval {
  return { fromSequence, toSequence };
}

function normalizedGaps(result: ReturnType<typeof normalizeGaps>): readonly GapInterval[] {
  if (!result.ok) {
    throw new Error(`expected a valid batch, rejected at index ${result.index}`);
  }
  return result.gaps;
}

function steadyState(overrides: Partial<RecoveryState> = {}): RecoveryState {
  return createRecoveryState({
    phase: "steady",
    transportState: "open",
    streamGen: 7,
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

function fenceOf(state: RecoveryState): TransactionFence {
  return { streamGen: state.streamGen, batch: state.batch, attempt: state.attempt };
}

function welcome(overrides: Partial<Parameters<typeof applyInitialWelcome>[1]> = {}) {
  return {
    streamGen: 1,
    epoch: E1,
    resumeAfter: 0n,
    resyncRequired: false,
    channels: ["SYSTEM", "HEALTH", "LOG"],
    historyComplete: true,
    ...overrides,
  };
}

describe("gap normalization (N-1..N-7)", () => {
  it("keeps a single half-open interval unchanged", () => {
    expect(normalizedGaps(normalizeGaps([interval(10n, 20n)]))).toEqual([interval(10n, 20n)]);
  });

  it("retains discontinuous intervals instead of merging across a hole", () => {
    expect(normalizedGaps(normalizeGaps([interval(30n, 40n), interval(10n, 20n)]))).toEqual([
      interval(10n, 20n),
      interval(30n, 40n),
    ]);
  });

  it("merges overlapping, adjacent and duplicate intervals", () => {
    const result = normalizeGaps([
      interval(15n, 25n),
      interval(25n, 30n),
      interval(10n, 20n),
      interval(10n, 20n),
    ]);
    expect(normalizedGaps(result)).toEqual([interval(10n, 30n)]);
  });

  it("is deterministic and idempotent regardless of input order", () => {
    const first = normalizedGaps(normalizeGaps([interval(50n, 60n), interval(10n, 20n), interval(30n, 40n)]));
    const second = normalizedGaps(normalizeGaps([interval(30n, 40n), interval(50n, 60n), interval(10n, 20n)]));
    expect(first).toEqual(second);
    expect(normalizedGaps(normalizeGaps(first))).toEqual(first);
  });

  it("accepts uint64 boundaries and rejects intervals containing 2^64-1", () => {
    expect(normalizedGaps(normalizeGaps([interval(0n, 1n)]))).toEqual([interval(0n, 1n)]);
    expect(normalizedGaps(normalizeGaps([interval(UINT64_MAX - 1n, UINT64_MAX)]))).toEqual([
      interval(UINT64_MAX - 1n, UINT64_MAX),
    ]);
    expect(normalizeGaps([interval(UINT64_MAX, UINT64_MAX + 1n)]).ok).toBe(false);
    expect(normalizeGaps([interval(UINT64_MAX, UINT64_MAX)]).ok).toBe(false);
    expect(normalizeGaps([interval(-1n, 5n)]).ok).toBe(false);
  });

  it("rejects an entire batch when one interval is invalid", () => {
    const result = normalizeGaps([interval(40n, 50n), interval(20n, 20n)]);
    expect(result).toEqual({ ok: false, index: 1 });
  });
});

describe("gap normalization top-level input defense", () => {
  /** Test-only bridge for runtime values TypeScript cannot spell as GapInterval[]. */
  function runtimeBatch(value: unknown): readonly GapInterval[] {
    return value as readonly GapInterval[];
  }

  it("rejects non-array top-level input without throwing", () => {
    const cases: readonly [string, unknown][] = [
      ["null", null],
      ["undefined", undefined],
      ["number", 1],
      ["string", "not an array"],
      ["plain object", {}],
    ];
    for (const [label, value] of cases) {
      const call = () => normalizeGaps(runtimeBatch(value));
      expect(call, label).not.toThrow();
      expect(call(), label).toEqual({ ok: false, index: 0 });
    }
  });

  it("preserves legal empty, single-interval and multi-interval arrays", () => {
    const empty: readonly GapInterval[] = [];
    expect(normalizeGaps(empty)).toEqual({ ok: true, gaps: [] });
    expect(empty).toEqual([]);

    const single = [interval(10n, 20n)];
    const singleBefore = [...single];
    expect(normalizeGaps(single)).toEqual({ ok: true, gaps: [interval(10n, 20n)] });
    expect(single).toEqual(singleBefore);

    const multiple = [interval(30n, 40n), interval(10n, 20n)];
    const multipleBefore = [...multiple];
    expect(normalizeGaps(multiple)).toEqual({
      ok: true,
      gaps: [interval(10n, 20n), interval(30n, 40n)],
    });
    expect(multiple).toEqual(multipleBefore);
  });
});

describe("IntegrityRecord (R-1..R-9)", () => {
  it("constructs all four legal kinds", () => {
    const records: readonly IntegrityRecord[] = [
      createIntegrityRecord({ kind: "unproven", epoch: E1, gaps: [], source: "welcome", recordedAtStreamGen: 1 }),
      createIntegrityRecord({ kind: "verified", epoch: E1, gaps: [], source: "welcome", recordedAtStreamGen: 1 }),
      createIntegrityRecord({
        kind: "local_gap",
        epoch: E1,
        gaps: [interval(10n, 20n)],
        source: "replay_complete",
        recordedAtStreamGen: 2,
      }),
      createIntegrityRecord({
        kind: "epoch_unverified",
        reason: "missing",
        source: "welcome",
        recordedAtStreamGen: 3,
      }),
    ];
    expect(records.map((record) => record.kind)).toEqual([
      "unproven",
      "verified",
      "local_gap",
      "epoch_unverified",
    ]);
    for (const record of records) {
      expect(isValidIntegrityRecord(record)).toBe(true);
    }
  });

  it("rejects illegal kind/epoch/gaps combinations", () => {
    const common = { source: "welcome", recordedAtStreamGen: 1 };
    expect(
      isValidIntegrityRecord({ ...common, kind: "unproven", epoch: E1, gaps: [interval(1n, 2n)] }),
    ).toBe(false);
    expect(isValidIntegrityRecord({ ...common, kind: "local_gap", epoch: E1, gaps: [] })).toBe(false);
    expect(
      isValidIntegrityRecord({ ...common, kind: "epoch_unverified", epoch: E1, reason: "empty", gaps: [] }),
    ).toBe(false);
    expect(isValidIntegrityRecord({ ...common, kind: "unproven", epoch: "", gaps: [] })).toBe(false);
  });

  it("rejects malformed gap elements without throwing", () => {
    const common = { kind: "verified", epoch: E1, source: "welcome", recordedAtStreamGen: 1 };
    const cases: readonly [string, unknown][] = [
      ["null element", { ...common, gaps: [null] }],
      ["undefined element", { ...common, gaps: [undefined] }],
      ["numeric element", { ...common, gaps: [1] }],
      ["string element", { ...common, gaps: ["invalid"] }],
      ["missing fromSequence", { ...common, gaps: [{ toSequence: 2n }] }],
      ["missing toSequence", { ...common, gaps: [{ fromSequence: 1n }] }],
      ["non-bigint fromSequence", { ...common, gaps: [{ fromSequence: "1", toSequence: 2n }] }],
      ["non-bigint toSequence", { ...common, gaps: [{ fromSequence: 1n, toSequence: 2 }] }],
      ["empty interval", { ...common, gaps: [{ fromSequence: 1n, toSequence: 1n }] }],
      ["negative lower bound", { ...common, gaps: [{ fromSequence: -1n, toSequence: 2n }] }],
      ["upper bound above uint64", { ...common, gaps: [{ fromSequence: 0n, toSequence: UINT64_MAX + 1n }] }],
      [
        "mixed legal and illegal intervals",
        { ...common, gaps: [{ fromSequence: 10n, toSequence: 20n }, null] },
      ],
    ];
    for (const [label, candidate] of cases) {
      expect(isValidIntegrityRecord(candidate), label).toBe(false);
    }
  });

  it("accepts a canonical multi-interval record without changing it", () => {
    const gaps = [interval(10n, 20n), interval(30n, 40n)];
    const record = {
      kind: "local_gap",
      epoch: E1,
      gaps,
      source: "replay_complete",
      recordedAtStreamGen: 2,
    };
    expect(isValidIntegrityRecord(record)).toBe(true);
    expect(record.gaps).toEqual([interval(10n, 20n), interval(30n, 40n)]);
  });

  it("never accepts an empty epoch as a normal record (E-17)", () => {
    const record = createIntegrityRecord({
      kind: "unproven",
      epoch: "",
      gaps: [],
      source: "welcome",
      recordedAtStreamGen: 4,
    });
    expect(record).toMatchObject({ kind: "epoch_unverified", epoch: null, reason: "empty" });
  });

  it("does not silently recover epoch_unverified (E-18)", () => {
    const state = steadyState({
      observedEpoch: E1,
      integrity: createIntegrityRecord({
        kind: "epoch_unverified",
        reason: "empty",
        source: "welcome",
        recordedAtStreamGen: 7,
      }),
      phase: "fatal",
      transportState: "closed",
    });
    const result = applyHistoryComplete(state, E1, true, fenceOf(state));
    expect(result.status).toBe("not_steady");
    expect(result.state).toBe(state);
    expect(result.state.integrity).toEqual(state.integrity);
  });
});

describe("gap reports and archive (H-06..H-16)", () => {
  it("appends a second discontinuous interval (H-06)", () => {
    const state = steadyState({
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch: E1,
        gaps: [interval(10n, 20n)],
        source: "replay_complete",
        recordedAtStreamGen: 7,
      }),
    });
    const result = applyGapReport(state, { epoch: E1, gaps: [interval(30n, 40n)], fence: fenceOf(state) });
    expect(result.status).toBe("applied");
    expect(result.state.integrity?.gaps).toEqual([interval(10n, 20n), interval(30n, 40n)]);
  });

  it("unions overlap/adjacent reports and is idempotent (H-07)", () => {
    const state = steadyState({
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch: E1,
        gaps: [interval(10n, 20n)],
        source: "replay_complete",
        recordedAtStreamGen: 7,
      }),
    });
    const report = {
      epoch: E1,
      gaps: [interval(15n, 25n), interval(25n, 30n), interval(10n, 20n)],
      fence: fenceOf(state),
    };
    const once = applyGapReport(state, report).state;
    const twice = applyGapReport(once, report).state;
    expect(once.integrity?.gaps).toEqual([interval(10n, 30n)]);
    expect(twice.integrity).toEqual(once.integrity);
  });

  it("sorts an unordered report into three separate intervals (H-08)", () => {
    const state = steadyState();
    const result = applyGapReport(state, {
      epoch: E1,
      gaps: [interval(50n, 60n), interval(10n, 20n), interval(30n, 40n)],
      fence: fenceOf(state),
    });
    expect(result.state.integrity?.kind).toBe("local_gap");
    expect(result.state.integrity?.gaps).toEqual([
      interval(10n, 20n),
      interval(30n, 40n),
      interval(50n, 60n),
    ]);
  });

  it("rejects the whole report when one interval is invalid (H-09)", () => {
    const state = steadyState({
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch: E1,
        gaps: [interval(10n, 20n)],
        source: "replay_complete",
        recordedAtStreamGen: 7,
      }),
    });
    const result = applyGapReport(state, {
      epoch: E1,
      gaps: [interval(40n, 50n), interval(20n, 20n)],
      fence: fenceOf(state),
    });
    expect(result.status).toBe("invalid_report");
    expect(result.state).toBe(state);
  });

  it("enforces uint64 bounds without partial writes (H-10)", () => {
    const state = steadyState();
    const rejected = applyGapReport(state, {
      epoch: E1,
      gaps: [interval(0n, 1n), interval(UINT64_MAX - 1n, UINT64_MAX), interval(UINT64_MAX, UINT64_MAX + 1n)],
      fence: fenceOf(state),
    });
    expect(rejected.status).toBe("invalid_report");
    expect(rejected.state.integrity?.gaps).toEqual([]);

    const accepted = applyGapReport(state, {
      epoch: E1,
      gaps: [interval(0n, 1n), interval(UINT64_MAX - 1n, UINT64_MAX)],
      fence: fenceOf(state),
    });
    expect(accepted.state.integrity?.gaps).toEqual([
      interval(0n, 1n),
      interval(UINT64_MAX - 1n, UINT64_MAX),
    ]);
  });

  it("archives all old-epoch gaps and starts the new epoch clean (H-11/H-12)", () => {
    const state = steadyState({
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch: E1,
        gaps: [interval(10n, 20n), interval(30n, 40n)],
        source: "replay_complete",
        recordedAtStreamGen: 7,
      }),
    });
    const switched = switchObservedEpoch(state, { nextEpoch: E2, streamGen: 8, historyComplete: false });
    expect(switched.status).toBe("switched");
    expect(switched.state.phase).toBe("rebuilding");
    expect(switched.state.observedEpoch).toBe(E2);
    expect(switched.state.integrity).toMatchObject({ kind: "unproven", epoch: E2, gaps: [] });
    expect(switched.state.integrityHistory).toEqual([
      { epoch: E1, gaps: [interval(10n, 20n), interval(30n, 40n)], archivedAtStreamGen: 7 },
    ]);
    expect(switched.state.businessState.kind).toBe("stale");
  });

  it("does not clear or shrink old archives on a new epoch (H-13)", () => {
    const archived = { epoch: E1, gaps: [interval(10n, 20n)], archivedAtStreamGen: 5 };
    const state = steadyState({
      observedEpoch: E2,
      integrityHistory: [archived],
      integrity: createIntegrityRecord({
        kind: "verified",
        epoch: E2,
        gaps: [],
        source: "welcome",
        recordedAtStreamGen: 7,
      }),
      businessState: { kind: "valid", epoch: E2, source: "memory", since: null, proof: null },
    });
    const result = applyHistoryComplete(state, E2, true, fenceOf(state));
    expect(result.status).toBe("unchanged");
    expect(result.state.integrityHistory).toEqual([archived]);
  });

  it("performs one idempotent archive retry without moving the current epoch (H-14)", () => {
    const archived = { epoch: E1, gaps: [interval(10n, 20n), interval(30n, 40n)], archivedAtStreamGen: 7 };
    const state = createRecoveryState({
      phase: "rebuilding",
      transportState: "closed",
      streamGen: 8,
      batch: 1,
      attempt: 1,
      observedEpoch: E2,
      epochVerified: true,
      pendingRecoveryTxn: true,
      businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
      integrityHistory: [archived],
      integrity: createIntegrityRecord({
        kind: "unproven",
        epoch: E2,
        gaps: [],
        source: "welcome",
        recordedAtStreamGen: 8,
      }),
    });
    const request = {
      targetEpoch: E1,
      gaps: [interval(25n, 35n)],
      fence: fenceOf(state),
      origin: "controller" as const,
    };
    const first = retryArchiveForEpoch(state, request);
    const second = retryArchiveForEpoch(first.state, request);
    expect(first.status).toBe("archived");
    expect(first.state.integrityHistory).toHaveLength(1);
    expect(first.state.integrityHistory[0]?.gaps).toEqual([interval(10n, 20n), interval(25n, 40n)]);
    expect(first.state.phase).toBe("rebuilding");
    expect(first.state.observedEpoch).toBe(E2);
    expect(first.state.integrity).toEqual(state.integrity);
    expect(second.state.integrityHistory).toEqual(first.state.integrityHistory);
  });

  it("keeps the old epoch and fatal on an archive write failure (H-16)", () => {
    const old = createIntegrityRecord({
      kind: "local_gap",
      epoch: E1,
      gaps: [interval(10n, 20n)],
      source: "replay_complete",
      recordedAtStreamGen: 7,
    });
    const state = steadyState({ integrity: old });
    const result = switchObservedEpoch(state, {
      nextEpoch: E2,
      streamGen: 8,
      historyComplete: false,
      archiveSink: () => {
        throw new Error("injected archive failure");
      },
    });
    expect(result.status).toBe("archive_failed");
    expect(result.state.observedEpoch).toBe(E1);
    expect(result.state.phase).toBe("fatal");
    expect(result.state.integrity).toMatchObject({
      kind: "epoch_unverified",
      epoch: null,
      reason: "archive_failed",
    });
    expect(result.state.integrityHistory).toEqual([]);
    expect(result.state.integrityDiagnosticSnapshot).toEqual(old);
    expect(canConsume(result.state, { streamGen: 8 })).toBe(false);
  });

  it("drops callbacks whose fencing key is stale", () => {
    const state = steadyState({ streamGen: 7, batch: 2, attempt: 2 });
    const stale = { streamGen: 6, batch: 2, attempt: 2 };
    expect(isCurrentCallback(state, stale)).toBe(false);
    const result = applyGapReport(state, { epoch: E1, gaps: [interval(10n, 20n)], fence: stale });
    expect(result.status).toBe("stale_fence");
    expect(result.state).toBe(state);
  });
});

describe("unified resync entry (B-6 F-07..F-10)", () => {
  it("leaves steady for a new transaction and never auto-confirms (F-07)", () => {
    const state = steadyState();
    const next = requestResync(state, fenceOf(state), "gap");

    expect(next.phase).toBe("rebuilding");
    expect(next.batch).toBe(state.batch + 1);
    expect(next.attempt).toBe(1);
    expect(next.pendingRecoveryTxn).toBe(true);
    expect(next.txnTicket).toBeNull();
    expect(next.finalTicketVerified).toBe(false);
    expect(next.streamGen).toBe(state.streamGen);
    expect(next.observedEpoch).toBe(E1);
    // No automatic confirmation, and no consumption while a new transaction is
    // open: three-dimension readiness is not implied by the socket being open.
    expect(canConfirm(next, { streamGen: next.streamGen, batch: next.batch, attempt: next.attempt })).toBe(false);
    expect(canConsume(next, { streamGen: next.streamGen })).toBe(false);
  });

  it("is idempotent while a transaction is already open (F-08)", () => {
    const open = steadyState({ phase: "rebuilding" });
    expect(requestResync(open, fenceOf(open), "gap")).toBe(open);
  });

  it("ignores a superseded transaction fence (F-09)", () => {
    const state = steadyState();
    const stale = { streamGen: state.streamGen, batch: state.batch - 1, attempt: state.attempt };
    expect(requestResync(state, stale, "gap")).toBe(state);
  });

  it("ignores a callback before an epoch is observed (F-10)", () => {
    const state = steadyState({ observedEpoch: null });
    expect(requestResync(state, fenceOf(state), "gap")).toBe(state);
  });
});

describe("gap requires a confirmed rebuild before consumption (D-34)", () => {
  it("keeps consumption closed from the Gap through the Fresh confirmation", () => {
    let state = steadyState();
    const recorded = applyGapReport(state, {
      epoch: E1,
      gaps: [interval(5n, 7n)],
      fence: fenceOf(state),
    });
    expect(recorded.status).toBe("applied");
    state = requestResync(recorded.state, fenceOf(recorded.state), "gap");
    expect(canConsume(state, { streamGen: state.streamGen })).toBe(false);

    state = completeRecoveryEvidence(state, fenceOf(state));
    expect(state.phase).toBe("awaitingConfirmation");
    expect(canConsume(state, { streamGen: state.streamGen })).toBe(false);

    state = confirmRecovery(state, fenceOf(state));
    expect(state.phase).toBe("freshConnecting");
    expect(canConsume(state, { streamGen: state.streamGen })).toBe(false);

    const committed = commitFreshWelcome(
      state,
      welcome({ streamGen: state.streamGen, epoch: E1, resumeAfter: 0n, historyComplete: true }),
    );
    expect(committed.status).toBe("committed");
    expect(committed.state.phase).toBe("steady");
    expect(canConsume(committed.state, { streamGen: committed.state.streamGen })).toBe(true);
  });
});

describe("history complete (H-13)", () => {
  function unprovenState(): RecoveryState {
    return steadyState({
      integrity: createIntegrityRecord({
        kind: "unproven",
        epoch: E1,
        gaps: [],
        source: "welcome",
        recordedAtStreamGen: 7,
      }),
    });
  }

  it("promotes a same-epoch gap-free unproven record in steady", () => {
    const state = unprovenState();
    const result = applyHistoryComplete(state, E1, true, fenceOf(state));
    expect(result.status).toBe("applied");
    expect(result.state).not.toBe(state);
    expect(result.state.integrity).toEqual({
      kind: "verified",
      epoch: E1,
      gaps: [],
      source: "welcome",
      recordedAtStreamGen: 7,
    });
  });

  it("leaves the record untouched outside steady", () => {
    const phases = [
      "idle",
      "rebuilding",
      "rebuildFailed",
      "awaitingConfirmation",
      "freshConnecting",
      "fatal",
      "stopped",
    ] as const;
    for (const phase of phases) {
      const state = steadyState({ phase, integrity: unprovenState().integrity });
      const result = applyHistoryComplete(state, E1, true, fenceOf(state));
      expect(result.status).toBe("not_steady");
      expect(result.state).toBe(state);
      expect(result.state.integrity).toEqual(state.integrity);
    }
  });

  it("does not repair epoch_unverified even in steady", () => {
    const state = steadyState({
      integrity: createIntegrityRecord({
        kind: "epoch_unverified",
        reason: "empty",
        source: "welcome",
        recordedAtStreamGen: 7,
      }),
    });
    const result = applyHistoryComplete(state, E1, true, fenceOf(state));
    expect(result.status).toBe("epoch_unverified");
    expect(result.state).toBe(state);
  });

  it("rejects a late callback after evidence is frozen", () => {
    const state = steadyState({
      phase: "awaitingConfirmation",
      pendingRecoveryTxn: true,
      integrity: unprovenState().integrity,
    });
    const result = applyHistoryComplete(state, E1, true, fenceOf(state));
    expect(result.status).toBe("not_steady");
    expect(result.state).toBe(state);
    expect(result.state.integrity?.kind).toBe("unproven");
  });

  it("rejects stale fencing without a partial update", () => {
    const state = unprovenState();
    const stale = { streamGen: state.streamGen - 1, batch: state.batch, attempt: state.attempt };
    const result = applyHistoryComplete(state, E1, true, stale);
    expect(result.status).toBe("stale_fence");
    expect(result.state).toBe(state);
  });

  it("rejects an epoch mismatch without a partial update", () => {
    const state = unprovenState();
    const result = applyHistoryComplete(state, E2, true, fenceOf(state));
    expect(result.status).toBe("epoch_mismatch");
    expect(result.state).toBe(state);
  });
});

describe("consumption predicate (§5.5)", () => {
  it("allows exactly the fully satisfied steady state", () => {
    const state = steadyState();
    expect(canConsume(state, { streamGen: 7 })).toBe(true);
  });

  it("rejects every missing condition", () => {
    const cases: readonly { readonly state: RecoveryState; readonly frame: { readonly streamGen: number } }[] = [
      { state: steadyState({ phase: "rebuilding" }), frame: { streamGen: 7 } },
      { state: steadyState({ transportState: "closed" }), frame: { streamGen: 7 } },
      { state: steadyState(), frame: { streamGen: 6 } },
      { state: steadyState({ epochVerified: false }), frame: { streamGen: 7 } },
      { state: steadyState({ finalTicketVerified: false }), frame: { streamGen: 7 } },
      { state: steadyState({ businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null } }), frame: { streamGen: 7 } },
      { state: steadyState({ observedEpoch: E2 }), frame: { streamGen: 7 } },
      { state: steadyState({ integrity: null }), frame: { streamGen: 7 } },
      { state: steadyState({ integrity: createIntegrityRecord({ kind: "epoch_unverified", reason: "missing", source: "welcome", recordedAtStreamGen: 7 }) }), frame: { streamGen: 7 } },
      { state: steadyState({ freshChannels: "unverified" }), frame: { streamGen: 7 } },
      { state: steadyState({ freshChannels: "missingRequired" }), frame: { streamGen: 7 } },
      { state: steadyState({ pendingRecoveryTxn: true }), frame: { streamGen: 7 } },
    ];
    for (const item of cases) {
      expect(canConsume(item.state, item.frame)).toBe(false);
    }
  });
});

describe("recovery transitions", () => {
  it("E-01 commits a first Fresh Welcome atomically (T1/B-02)", () => {
    const state = applyInitialWelcome(createRecoveryState(), welcome());
    expect(state.phase).toBe("steady");
    expect(state.gen).toBe(0);
    expect(state.batch).toBe(0);
    expect(state.attempt).toBe(0);
    expect(state.freshChannels).toBe("verified");
    expect(state.integrity?.kind).toBe("verified");
    expect(canConsume(state, { streamGen: 1 })).toBe(true);
  });

  it("requires confirmation when old business state may survive (B-01/T2)", () => {
    const state = applyInitialWelcome(
      createRecoveryState({
        businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
      }),
      welcome(),
    );
    expect(state.phase).toBe("rebuilding");
    expect(state.batch).toBe(1);
    expect(state.attempt).toBe(1);
    expect(canConsume(state, { streamGen: 1 })).toBe(false);
  });

  it("resumes a same-epoch Welcome without rebuilding (T3/E-03)", () => {
    const state = steadyState({ integrity: createIntegrityRecord({ kind: "unproven", epoch: E1, gaps: [], source: "welcome", recordedAtStreamGen: 3 }) });
    const resumed = applyOrdinaryWelcome(state, welcome({ streamGen: 8, resumeAfter: 42n }));
    expect(resumed.phase).toBe("steady");
    expect(resumed.streamGen).toBe(8);
    expect(resumed.integrity?.kind).toBe("verified");
    expect(canConsume(resumed, { streamGen: 8 })).toBe(true);
  });

  it("freezes evidence and waits for explicit confirmation (C-01/T7)", () => {
    const state = createRecoveryState({
      phase: "rebuilding",
      streamGen: 8,
      batch: 1,
      attempt: 1,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
    });
    const awaiting = completeRecoveryEvidence(state, fenceOf(state));
    expect(awaiting.phase).toBe("awaitingConfirmation");
    expect(canConfirm(awaiting, fenceOf(awaiting))).toBe(true);
    expect(canConsume(awaiting, { streamGen: 8 })).toBe(false);
  });

  it("opens exactly one Fresh connection on confirmation (T11)", () => {
    const state = createRecoveryState({
      phase: "awaitingConfirmation",
      streamGen: 8,
      batch: 2,
      attempt: 3,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
    });
    const fresh = confirmRecovery(state, fenceOf(state));
    expect(fresh.phase).toBe("freshConnecting");
    expect(fresh.gen).toBe(state.gen);
    expect(fresh.freshChannels).toBe("unverified");
    expect(fresh.txnTicket).toEqual({ batch: 2, attempt: 3, epoch: E1 });
    expect(fresh.txnTicket === null ? false : canOpenFresh(fresh, fresh.txnTicket)).toBe(true);
    expect(confirmRecovery(fresh, fenceOf(fresh))).toBe(fresh);
  });

  it("commits a bound Fresh Welcome in one step (T12/C-03)", () => {
    const state = createRecoveryState({
      phase: "freshConnecting",
      streamGen: 9,
      batch: 2,
      attempt: 3,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 2, attempt: 3, epoch: E1 },
      businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
    });
    const result = commitFreshWelcome(state, welcome({ streamGen: 9, channels: ["SYSTEM", "HEALTH"] }));
    expect(result.status).toBe("committed");
    expect(result.state.phase).toBe("steady");
    expect(result.state.gen).toBe(1);
    expect(result.state.freshChannels).toBe("degraded");
    expect(result.state.businessState).toMatchObject({ kind: "valid", epoch: E1 });
    expect(result.state.txnTicket).toBeNull();
    expect(canConsume(result.state, { streamGen: 9 })).toBe(true);

    const duplicate = commitFreshWelcome(result.state, welcome({ streamGen: 9 }));
    expect(duplicate.status).toBe("ignored_phase");
    expect(duplicate.state.gen).toBe(1);
  });

  it("does not commit a Fresh Welcome with missing required channels (T13)", () => {
    const state = createRecoveryState({
      phase: "freshConnecting",
      streamGen: 9,
      batch: 1,
      attempt: 1,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      txnTicket: { batch: 1, attempt: 1, epoch: E1 },
      businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
    });
    const result = commitFreshWelcome(state, welcome({ streamGen: 9, channels: ["SYSTEM"] }));
    expect(result.status).toBe("required_channels_missing");
    expect(result.state.phase).toBe("fatal");
    expect(result.state.gen).toBe(0);
    expect(result.state.businessState.kind).toBe("stale");
  });

  it("leaves state untouched on a ticket mismatch (T16)", () => {
    const state = createRecoveryState({
      phase: "freshConnecting",
      streamGen: 9,
      batch: 1,
      attempt: 1,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      txnTicket: { batch: 1, attempt: 1, epoch: E1 },
    });
    const result = commitFreshWelcome(state, welcome({ streamGen: 10 }));
    expect(result.status).toBe("ticket_mismatch");
    expect(result.state).toBe(state);
  });

  it("retries inside the same batch and stops cleanly (T9/F-15)", () => {
    const state = createRecoveryState({
      phase: "rebuildFailed",
      streamGen: 8,
      batch: 2,
      attempt: 1,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
    });
    const retried = retryRecovery(state, fenceOf(state));
    expect(retried.phase).toBe("rebuilding");
    expect(retried.batch).toBe(2);
    expect(retried.attempt).toBe(2);
    const stopped = stopRecovery(retried);
    expect(stopped.phase).toBe("stopped");
    expect(canConsume(stopped, { streamGen: 8 })).toBe(false);
  });

  it("never rebuilds without an observed epoch", () => {
    const state = createRecoveryState({ phase: "steady", transportState: "open" });
    expect(beginRecovery(state)).toBe(state);
  });
});


describe("D33-C rebuild evidence, business state and confirmation (C/B/S)", () => {
  function rebuildingState(): RecoveryState {
    return beginRecovery(steadyState());
  }

  it("C-01 freezes E1/E3/E4/E5 evidence and waits for confirmation", () => {
    const state = rebuildingState();
    const fence = fenceOf(state);
    expect(state.phase).toBe("rebuilding");
    expect(state.businessState.kind).toBe("stale");
    expect(hasRecoveryEvidence(state, fence)).toBe(true);

    const awaiting = applyProbeOutcome(state, fence, "success");
    expect(awaiting.phase).toBe("awaitingConfirmation");
    expect(awaiting.batch).toBe(state.batch);
    expect(awaiting.attempt).toBe(state.attempt);
    expect(awaiting.gen).toBe(state.gen);
    expect(awaiting.streamGen).toBe(state.streamGen);
    expect(canConfirm(awaiting, fence)).toBe(true);
    expect(canConsume(awaiting, { streamGen: awaiting.streamGen })).toBe(false);
  });

  it("C-02 probe success is evidence, never authorisation", () => {
    const state = rebuildingState();
    const fence = fenceOf(state);
    expect(confirmRecovery(state, fence)).toBe(state);

    const awaiting = applyProbeOutcome(state, fence, "success");
    expect(awaiting.phase).toBe("awaitingConfirmation");
    expect(state.phase).toBe("rebuilding");
    expect(canConsume(awaiting, { streamGen: awaiting.streamGen })).toBe(false);
  });

  it("C-03 drops a probe result from a superseded stream", () => {
    const state = rebuildingState();
    const fence = fenceOf(state);
    const stale = { ...fence, streamGen: fence.streamGen - 1 };
    expect(applyProbeOutcome(state, stale, "success")).toBe(state);
    expect(applyProbeOutcome(state, stale, "failure")).toBe(state);
  });

  it("C-04 drops a probe result from a superseded attempt", () => {
    const state = rebuildingState();
    const fence = fenceOf(state);
    const stale = { ...fence, attempt: fence.attempt + 1 };
    expect(applyProbeOutcome(state, stale, "success")).toBe(state);
    expect(completeRecoveryEvidence(state, stale)).toBe(state);
  });

  it("C-05 a successful probe cannot replace missing transaction evidence", () => {
    const state = {
      ...rebuildingState(),
      txnTicket: { batch: 1, attempt: 1, epoch: E1 },
    };
    const fence = fenceOf(state);
    expect(applyProbeOutcome(state, fence, "success")).toBe(state);
    expect(state.phase).toBe("rebuilding");
  });

  it("C-06 probe failure enters rebuildFailed without retrying", () => {
    const state = rebuildingState();
    const failed = applyProbeOutcome(state, fenceOf(state), "failure");
    expect(failed.phase).toBe("rebuildFailed");
    expect(failed.batch).toBe(state.batch);
    expect(failed.attempt).toBe(state.attempt);
    expect(failed.gen).toBe(state.gen);
    expect(canConfirm(failed, fenceOf(failed))).toBe(false);
    expect(canConsume(failed, { streamGen: failed.streamGen })).toBe(false);
    expect(applyProbeOutcome(failed, fenceOf(failed), "success")).toBe(failed);
  });

  it("C-07 probe timeout enters rebuildFailed without retrying", () => {
    const state = rebuildingState();
    const failed = applyProbeOutcome(state, fenceOf(state), "timeout");
    expect(failed.phase).toBe("rebuildFailed");
    expect(failed.batch).toBe(state.batch);
    expect(failed.attempt).toBe(state.attempt);
    expect(canConsume(failed, { streamGen: failed.streamGen })).toBe(false);
  });

  it("C-08 retry increments attempt and invalidates the old evidence", () => {
    const failed = applyProbeOutcome(rebuildingState(), fenceOf(rebuildingState()), "failure");
    const oldFence = fenceOf(failed);
    const retried = retryRecovery(failed, oldFence);
    expect(retried.phase).toBe("rebuilding");
    expect(retried.batch).toBe(failed.batch);
    expect(retried.attempt).toBe(failed.attempt + 1);
    expect(retried.gen).toBe(failed.gen);
    expect(canConsume(retried, { streamGen: retried.streamGen })).toBe(false);
    expect(applyProbeOutcome(retried, oldFence, "success")).toBe(retried);

    const fresh = applyProbeOutcome(retried, fenceOf(retried), "success");
    expect(fresh.phase).toBe("awaitingConfirmation");
    expect(fresh.attempt).toBe(retried.attempt);
  });

  it("C-09 confirmation opens freshConnecting, never steady", () => {
    const state = rebuildingState();
    const awaiting = applyProbeOutcome(state, fenceOf(state), "success");
    const fresh = confirmRecovery(awaiting, fenceOf(awaiting));
    expect(fresh.phase).toBe("freshConnecting");
    expect(fresh.gen).toBe(awaiting.gen);
    expect(fresh.batch).toBe(awaiting.batch);
    expect(fresh.attempt).toBe(awaiting.attempt);
    expect(fresh.freshChannels).toBe("unverified");
    expect(canConsume(fresh, { streamGen: fresh.streamGen })).toBe(false);
    if (fresh.txnTicket === null) {
      throw new Error("confirmation must freeze a ticket");
    }
    expect(fresh.txnTicket).toEqual({ batch: fresh.batch, attempt: fresh.attempt, epoch: E1 });
    expect(canOpenFresh(fresh, fresh.txnTicket)).toBe(true);
  });

  it("C-20 confirmation is one explicit action with no second prompt", () => {
    const state = rebuildingState();
    const awaiting = applyProbeOutcome(state, fenceOf(state), "success");
    expect(awaiting.phase).toBe("awaitingConfirmation");
    expect(confirmRecovery(rebuildingState(), fenceOf(rebuildingState()))).not.toMatchObject({
      phase: "freshConnecting",
    });

    const fresh = confirmRecovery(awaiting, fenceOf(awaiting));
    expect(fresh.phase).toBe("freshConnecting");
    expect(confirmRecovery(fresh, fenceOf(fresh))).toBe(fresh);
    expect(canConsume(fresh, { streamGen: fresh.streamGen })).toBe(false);
  });

  it("E1 refuses evidence when no epoch was recorded by the current Welcome", () => {
    const state: RecoveryState = { ...rebuildingState(), observedEpoch: null };
    expect(hasRecoveryEvidence(state, fenceOf(state))).toBe(false);
    expect(completeRecoveryEvidence(state, fenceOf(state))).toBe(state);
    expect(applyProbeOutcome(state, fenceOf(state), "success")).toBe(state);
  });

  it("E3 refuses evidence while the old business state is still valid", () => {
    const state: RecoveryState = {
      ...rebuildingState(),
      businessState: { kind: "valid", epoch: E1, source: "memory", since: null, proof: null },
    };
    expect(hasRecoveryEvidence(state, fenceOf(state))).toBe(false);
    expect(completeRecoveryEvidence(state, fenceOf(state))).toBe(state);
    expect(applyProbeOutcome(state, fenceOf(state), "success")).toBe(state);
  });

  it("B-01 keeps old page-memory business state out of steady when resume is zero", () => {
    const state = applyInitialWelcome(
      createRecoveryState({
        businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
      }),
      welcome(),
    );
    expect(state.phase).toBe("rebuilding");
    expect(state.batch).toBe(1);
    expect(state.attempt).toBe(1);
    expect(state.businessState.kind).toBe("stale");
    expect(canConsume(state, { streamGen: 1 })).toBe(false);
  });

  it("B-02 proves no business state locally and enters steady on a first connection", () => {
    const state = applyInitialWelcome(createRecoveryState(), welcome());
    expect(state.phase).toBe("steady");
    expect(state.businessState).toMatchObject({ kind: "valid", epoch: E1 });
    expect(state.batch).toBe(0);
    expect(state.attempt).toBe(0);
    expect(state.gen).toBe(0);
    expect(canConsume(state, { streamGen: 1 })).toBe(true);
  });

  it("B-03 invalidates valid business state when the epoch changes", () => {
    const state = applyOrdinaryWelcome(
      steadyState(),
      welcome({ streamGen: 8, epoch: E2, resumeAfter: 42n }),
    );
    expect(state.phase).toBe("rebuilding");
    expect(state.observedEpoch).toBe(E2);
    expect(state.businessState).toMatchObject({ kind: "stale", epoch: E1 });
    expect(state.batch).toBe(1);
    expect(state.attempt).toBe(1);
    expect(state.gen).toBe(0);
    expect(canConsume(state, { streamGen: 8 })).toBe(false);
  });

  it("B-04 treats an unknown business state as untrusted, not as empty", () => {
    const state = applyInitialWelcome(
      createRecoveryState({
        businessState: { kind: "unknown", epoch: null, source: "memory", since: null, proof: null },
      }),
      welcome(),
    );
    expect(state.phase).toBe("rebuilding");
    expect(state.businessState.kind).toBe("unknown");
    expect(state.batch).toBe(1);
    expect(state.attempt).toBe(1);
    expect(canConsume(state, { streamGen: 1 })).toBe(false);
  });

  it("B-05 turns valid business state stale when a same-epoch position is refused", () => {
    const state = applyOrdinaryWelcome(
      steadyState(),
      welcome({ streamGen: 8, resumeAfter: 42n, resyncRequired: true }),
    );
    expect(state.phase).toBe("rebuilding");
    expect(state.businessState).toMatchObject({ kind: "stale", epoch: E1 });
    expect(state.batch).toBe(1);
    expect(state.attempt).toBe(1);
    expect(canConsume(state, { streamGen: 8 })).toBe(false);
  });

  it("S4a does not treat resume_after=0 as proof that business state is empty", () => {
    const state = applyInitialWelcome(
      createRecoveryState({
        businessState: { kind: "valid", epoch: E1, source: "memory", since: null, proof: null },
      }),
      welcome({ resumeAfter: 0n }),
    );
    expect(state.phase).toBe("rebuilding");
    expect(state.businessState.kind).toBe("stale");
    expect(state.batch).toBe(1);
    expect(canConsume(state, { streamGen: 1 })).toBe(false);
  });

  it("S4b enters steady only when no business state is proven", () => {
    const state = applyInitialWelcome(
      createRecoveryState({
        businessState: {
          kind: "none",
          epoch: null,
          source: "none",
          since: null,
          proof: "N-1",
        },
      }),
      welcome({ resumeAfter: 0n }),
    );
    expect(state.phase).toBe("steady");
    expect(state.batch).toBe(0);
    expect(state.attempt).toBe(0);
    expect(canConsume(state, { streamGen: 1 })).toBe(true);
  });

  it("B-02b rejects a bare none record that lacks the N-1 proof", () => {
    const state = applyInitialWelcome(
      createRecoveryState({
        businessState: {
          kind: "none",
          epoch: null,
          source: "none",
          since: null,
          proof: null,
        },
      }),
      welcome({ resumeAfter: 0n }),
    );
    expect(state.phase).toBe("rebuilding");
    expect(state.batch).toBe(1);
    expect(canConsume(state, { streamGen: 1 })).toBe(false);
  });

  it("S-01 does not migrate on an ordinary Welcome during rebuilding", () => {
    const state = rebuildingState();
    const fence = fenceOf(state);
    const result = applyWelcomeCallback(
      state,
      welcome({ streamGen: state.streamGen, epoch: E1, resumeAfter: 0n }),
      fence,
    );
    expect(result.action).toBe("dropped");
    expect(result.accept).toBe(false);
    expect(result.state).toBe(state);
    expect(result.state.batch).toBe(state.batch);
    expect(result.state.attempt).toBe(state.attempt);
    expect(result.state.gen).toBe(state.gen);
    expect(canConsume(result.state, { streamGen: state.streamGen })).toBe(false);
  });

  it("S-02 retries a failed rebuild inside the same batch", () => {
    const failed = applyProbeOutcome(rebuildingState(), fenceOf(rebuildingState()), "timeout");
    const retried = retryRecovery(failed, fenceOf(failed));
    expect(retried.phase).toBe("rebuilding");
    expect(retried.batch).toBe(failed.batch);
    expect(retried.attempt).toBe(failed.attempt + 1);
    expect(retried.gen).toBe(failed.gen);
    expect(canConsume(retried, { streamGen: retried.streamGen })).toBe(false);
  });

  it("S-03 lets the user restart a frozen confirmation inside the same batch", () => {
    const state = rebuildingState();
    const awaiting = applyProbeOutcome(state, fenceOf(state), "success");
    const retried = retryRecovery(awaiting, fenceOf(awaiting));
    expect(retried.phase).toBe("rebuilding");
    expect(retried.batch).toBe(awaiting.batch);
    expect(retried.attempt).toBe(awaiting.attempt + 1);
    expect(canConfirm(retried, fenceOf(retried))).toBe(false);
  });

  it("S-04 makes a transport fatal after the refusal bound terminal", () => {
    const state = rebuildingState();
    const fatal = applyFatalCallback(state, { streamGen: state.streamGen });
    expect(fatal.phase).toBe("fatal");
    expect(canConsume(fatal, { streamGen: fatal.streamGen })).toBe(false);
    expect(applyFatalCallback(fatal, { streamGen: fatal.streamGen })).toBe(fatal);
  });

  it("S-05 ignores late Welcome and fatal callbacks after the user stops", () => {
    const stopped = stopRecovery(rebuildingState());
    const result = applyWelcomeCallback(
      stopped,
      welcome({ streamGen: stopped.streamGen + 1 }),
      { ...fenceOf(stopped), streamGen: stopped.streamGen + 1 },
    );
    expect(result.action).toBe("dropped");
    expect(result.state).toBe(stopped);
    expect(applyFatalCallback(stopped, { streamGen: stopped.streamGen + 1 })).toBe(stopped);
    expect(stopped.businessState.kind).toBe("stale");
    expect(canConsume(stopped, { streamGen: stopped.streamGen })).toBe(false);
  });

  it("S-06 ignores late Welcome and duplicate fatal callbacks in a fatal state", () => {
    const state = rebuildingState();
    const fatal = applyFatalCallback(state, { streamGen: state.streamGen });
    const result = applyWelcomeCallback(
      fatal,
      welcome({ streamGen: fatal.streamGen + 1 }),
      { ...fenceOf(fatal), streamGen: fatal.streamGen + 1 },
    );
    expect(result.action).toBe("dropped");
    expect(result.state).toBe(fatal);
    expect(applyFatalCallback(fatal, { streamGen: fatal.streamGen + 1 })).toBe(fatal);
    expect(canConsume(fatal, { streamGen: fatal.streamGen })).toBe(false);
  });

  it("S-07 keeps batch, attempt and gen fixed across a transaction-time reconnect", () => {
    const state = rebuildingState();
    const reopened: RecoveryState = { ...state, streamGen: state.streamGen + 1 };
    const result = applyWelcomeCallback(
      reopened,
      welcome({ streamGen: reopened.streamGen, epoch: E1, resumeAfter: 0n }),
      fenceOf(reopened),
    );
    expect(result.action).toBe("dropped");
    expect(result.state).toBe(reopened);
    expect(result.state.batch).toBe(state.batch);
    expect(result.state.attempt).toBe(state.attempt);
    expect(result.state.gen).toBe(state.gen);
    expect(result.state.businessState.kind).toBe("stale");
    expect(canConsume(result.state, { streamGen: reopened.streamGen })).toBe(false);
  });
});

describe("D33-D Fresh handshake and channel validation (C/E/D/G)", () => {
  function freshState(overrides: Partial<RecoveryState> = {}): RecoveryState {
    return createRecoveryState({
      phase: "freshConnecting",
      transportState: "closed",
      batch: 1,
      attempt: 1,
      gen: 3,
      streamGen: 5,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 1, attempt: 1, epoch: E1 },
      businessState: { kind: "stale", epoch: E1, source: "memory", since: null, proof: null },
      ...overrides,
    });
  }

  it("E-12 treats a first, complete Welcome as a steady connection", () => {
    const result = applyInitialWelcome(createRecoveryState(), welcome());
    expect(result.phase).toBe("steady");
    expect(result.finalTicketVerified).toBe(true);
    expect(result.freshChannels).toBe("verified");
    expect(result.gen).toBe(0);
    expect(canConsume(result, { streamGen: result.streamGen })).toBe(true);
  });

  it("E-13 makes a first Welcome without an epoch fatal", () => {
    const result = applyInitialWelcome(createRecoveryState(), welcome({ epoch: "" }));
    expect(result.phase).toBe("fatal");
    expect(result.epochVerified).toBe(false);
    expect(result.integrity?.kind).toBe("epoch_unverified");
    expect(canConsume(result, { streamGen: result.streamGen })).toBe(false);
  });

  it("E-14 makes a first Welcome without HEALTH fatal and advances no generation", () => {
    const result = applyInitialWelcome(
      createRecoveryState(),
      welcome({ channels: ["SYSTEM", "LOG"] }),
    );
    expect(result.phase).toBe("fatal");
    expect(result.freshChannels).toBe("missingRequired");
    expect(result.finalTicketVerified).toBe(false);
    expect(result.gen).toBe(0);
    expect(canConsume(result, { streamGen: result.streamGen })).toBe(false);
  });

  it("E-16 accepts a first Welcome without the optional LOG channel as degraded", () => {
    const result = applyInitialWelcome(
      createRecoveryState(),
      welcome({ channels: ["SYSTEM", "HEALTH"] }),
    );
    expect(result.phase).toBe("steady");
    expect(result.freshChannels).toBe("degraded");
    expect(canConsume(result, { streamGen: result.streamGen })).toBe(true);
  });

  it("C-03 commits a Fresh Welcome with a matching ticket, required channels and no resync", () => {
    const state = freshState();
    const result = commitFreshWelcome(state, welcome({ streamGen: 5, epoch: E1 }));
    expect(result.status).toBe("committed");
    expect(result.state.phase).toBe("steady");
    expect(result.state.gen).toBe(state.gen + 1);
    expect(result.state.freshChannels).toBe("verified");
    expect(result.state.txnTicket).toBeNull();
    expect(canConsume(result.state, { streamGen: 5 })).toBe(true);
  });

  it("C-04 keeps a Fresh Welcome without HEALTH fatal, stale and unconsumable", () => {
    const state = freshState();
    const result = commitFreshWelcome(
      state,
      welcome({ streamGen: 5, epoch: E1, channels: ["SYSTEM", "LOG"] }),
    );
    expect(result.status).toBe("required_channels_missing");
    expect(result.state.phase).toBe("fatal");
    expect(result.state.freshChannels).toBe("missingRequired");
    expect(result.state.gen).toBe(state.gen);
    expect(result.state.pendingRecoveryTxn).toBe(false);
    expect(canConsume(result.state, { streamGen: 5 })).toBe(false);
  });

  it("C-05 commits a Fresh Welcome without LOG as degraded and consumable", () => {
    const state = freshState();
    const result = commitFreshWelcome(
      state,
      welcome({ streamGen: 5, epoch: E1, channels: ["SYSTEM", "HEALTH"] }),
    );
    expect(result.status).toBe("committed");
    expect(result.state.phase).toBe("steady");
    expect(result.state.freshChannels).toBe("degraded");
    expect(result.state.gen).toBe(state.gen + 1);
    expect(canConsume(result.state, { streamGen: 5 })).toBe(true);
  });

  it("V1 rejects a Fresh Welcome that resumed rather than starting fresh", () => {
    const state = freshState();
    const result = commitFreshWelcome(state, welcome({ streamGen: 5, epoch: E1, resumeAfter: 9n }));
    expect(result.status).toBe("resume_after_mismatch");
    expect(result.state).toBe(state);
    expect(canConsume(result.state, { streamGen: 5 })).toBe(false);
  });

  it("V4 turns a Fresh Welcome that demands a resync into rebuildFailed", () => {
    const state = freshState();
    const result = commitFreshWelcome(
      state,
      welcome({ streamGen: 5, epoch: E1, resyncRequired: true }),
    );
    expect(result.status).toBe("resync_rejected");
    expect(result.state.phase).toBe("rebuildFailed");
    expect(result.state.pendingRecoveryTxn).toBe(true);
    expect(result.state.txnTicket).toBeNull();
    expect(canConsume(result.state, { streamGen: 5 })).toBe(false);
  });

  it("D-07 ignores a repeated Welcome on the stream that is already committed", () => {
    const steady = steadyState();
    const repeated = applyOrdinaryWelcome(
      steady,
      welcome({ streamGen: steady.streamGen, epoch: E1, resumeAfter: 0n }),
    );
    expect(repeated).toBe(steady);
    expect(repeated.gen).toBe(steady.gen);
    expect(repeated.phase).toBe("steady");
    expect(repeated.integrity).toBe(steady.integrity);

    const viaCallback = applyWelcomeCallback(
      steady,
      welcome({ streamGen: steady.streamGen, epoch: E1, resumeAfter: 0n }),
      fenceOf(steady),
    );
    expect(viaCallback.state.phase).toBe("steady");
    expect(viaCallback.state.gen).toBe(steady.gen);
  });

  it("G-03 drops a Fresh Welcome from an older attempt and keeps the ticket check honest", () => {
    const older = freshState();
    const newer: RecoveryState = {
      ...older,
      attempt: 2,
      txnTicket: { batch: 1, attempt: 2, epoch: E1 },
    };
    const viaCallback = applyWelcomeCallback(
      newer,
      welcome({ streamGen: 5, epoch: E1 }),
      fenceOf(older),
    );
    expect(viaCallback.action).toBe("dropped");
    expect(viaCallback.state).toBe(newer);
    expect(viaCallback.state.phase).toBe("freshConnecting");

    const mismatched = commitFreshWelcome(
      { ...newer, txnTicket: { batch: 1, attempt: 1, epoch: E1 } },
      welcome({ streamGen: 5, epoch: E1 }),
    );
    expect(mismatched.status).toBe("ticket_mismatch");
    expect(mismatched.state.phase).toBe("freshConnecting");
  });

  it("failFreshAttempt freezes a retryable failure and ignores an older attempt", () => {
    const state = freshState();
    const failed = failFreshAttempt(state, fenceOf(state));
    expect(failed.phase).toBe("rebuildFailed");
    expect(failed.attempt).toBe(state.attempt);
    expect(failed.pendingRecoveryTxn).toBe(true);
    expect(failed.txnTicket).toBeNull();
    expect(canConsume(failed, { streamGen: 5 })).toBe(false);

    const newer: RecoveryState = { ...state, attempt: 2 };
    expect(failFreshAttempt(newer, fenceOf(state))).toBe(newer);
  });

  it("C-19 keeps consumption closed between confirmation and the Fresh commit", () => {
    const steady = steadyState();
    const rebuilding = beginRecovery(steady);
    const fence = fenceOf(rebuilding);
    const awaiting = applyProbeOutcome(rebuilding, fence, "success");
    const freshConnecting = confirmRecovery(awaiting, fence);
    expect(freshConnecting.phase).toBe("freshConnecting");
    expect(canConsume(freshConnecting, { streamGen: freshConnecting.streamGen })).toBe(false);

    const committed = commitFreshWelcome(
      { ...freshConnecting, streamGen: 8 },
      welcome({ streamGen: 8, epoch: E1 }),
    );
    expect(committed.status).toBe("committed");
    expect(canConsume(committed.state, { streamGen: 8 })).toBe(true);
  });
});

describe("D33-E runtime integrity records and archive (E-02/E-07/E-08/H-01..H-05)", () => {
  function steadyWithGap(gaps: readonly GapInterval[] = [interval(10n, 20n)], epoch = E1): RecoveryState {
    return steadyState({
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch,
        gaps,
        source: "welcome",
        recordedAtStreamGen: 7,
      }),
    });
  }

  it("E-07 records the same-epoch eviction interval when the position is refused", () => {
    const next = applyOrdinaryWelcome(
      steadyState(),
      welcome({
        streamGen: 8,
        resumeAfter: 42n,
        resyncRequired: true,
        historyComplete: true,
        firstAvailableSequence: 45n,
      }),
    );
    expect(next.phase).toBe("rebuilding");
    expect(next.observedEpoch).toBe(E1);
    expect(next.integrity).toMatchObject({
      kind: "local_gap",
      epoch: E1,
      gaps: [interval(43n, 45n)],
    });
    expect(next.integrityHistory).toEqual([]);
    expect(canConsume(next, { streamGen: 8 })).toBe(false);
  });

  it("H-03 records nothing when the server still retains resume_after + 1", () => {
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
    expect(next.integrity?.kind).toBe("verified");
    expect(next.integrity?.gaps).toEqual([]);
  });

  it("E-08 never derives a gap from a cross-epoch refusal", () => {
    const next = applyOrdinaryWelcome(
      steadyState(),
      welcome({
        streamGen: 8,
        epoch: E2,
        resumeAfter: 42n,
        resyncRequired: true,
        firstAvailableSequence: 45n,
      }),
    );
    expect(next.phase).toBe("rebuilding");
    expect(next.observedEpoch).toBe(E2);
    expect(next.integrity).toMatchObject({ kind: "verified", epoch: E2, gaps: [] });
  });

  it("E-02 treats history_complete=false as unproven, not as a gap", () => {
    const next = applyInitialWelcome(
      createRecoveryState(),
      welcome({ streamGen: 1, historyComplete: false }),
    );
    expect(next.phase).toBe("steady");
    expect(next.integrity).toMatchObject({ kind: "unproven", epoch: E1, gaps: [] });
    expect(canConsume(next, { streamGen: 1 })).toBe(true);
  });

  it("H-01 keeps an existing gap across a same-epoch reconnect that claims complete history", () => {
    const next = applyOrdinaryWelcome(
      steadyWithGap(),
      welcome({ streamGen: 8, resumeAfter: 25n, firstAvailableSequence: 30n, historyComplete: true }),
    );
    expect(next.phase).toBe("steady");
    expect(next.integrity).toMatchObject({
      kind: "local_gap",
      epoch: E1,
      gaps: [interval(10n, 20n)],
    });
    expect(canConsume(next, { streamGen: 8 })).toBe(true);
  });

  it("H-05 never derives a new gap from history_complete=false and never clears the old one", () => {
    const next = applyOrdinaryWelcome(
      steadyWithGap(),
      welcome({ streamGen: 8, resumeAfter: 25n, firstAvailableSequence: 26n, historyComplete: false }),
    );
    expect(next.phase).toBe("steady");
    expect(next.integrity).toMatchObject({
      kind: "local_gap",
      epoch: E1,
      gaps: [interval(10n, 20n)],
    });
    expect(next.integrityHistory).toEqual([]);
  });

  it("unions a second eviction interval into the existing record without collapsing provenance", () => {
    const next = applyOrdinaryWelcome(
      steadyWithGap(),
      welcome({
        streamGen: 8,
        resumeAfter: 42n,
        resyncRequired: true,
        firstAvailableSequence: 45n,
      }),
    );
    expect(next.integrity).toMatchObject({
      kind: "local_gap",
      epoch: E1,
      source: "welcome",
      recordedAtStreamGen: 7,
      gaps: [interval(10n, 20n), interval(43n, 45n)],
    });
  });

  it("H-04 archives the old epoch's gaps and starts the new epoch empty", () => {
    const next = applyOrdinaryWelcome(
      steadyWithGap(),
      welcome({ streamGen: 8, epoch: E2, resumeAfter: 0n, historyComplete: true }),
    );
    expect(next.phase).toBe("rebuilding");
    expect(next.observedEpoch).toBe(E2);
    expect(next.integrityHistory).toEqual([
      { epoch: E1, gaps: [interval(10n, 20n)], archivedAtStreamGen: 8 },
    ]);
    expect(next.integrity).toMatchObject({ kind: "verified", epoch: E2, gaps: [] });
    expect(canConsume(next, { streamGen: 8 })).toBe(false);
  });

  it("archives exactly once when the observed epoch is switched repeatedly", () => {
    const once = switchObservedEpoch(steadyWithGap(), {
      nextEpoch: E2,
      streamGen: 8,
      historyComplete: true,
    });
    expect(once.status).toBe("switched");
    const twice = switchObservedEpoch(once.state, {
      nextEpoch: E2,
      streamGen: 9,
      historyComplete: true,
    });
    expect(twice.status).toBe("unchanged");
    expect(twice.state.integrityHistory).toHaveLength(1);
  });

  it("F-19 fails closed and keeps the unarchived record for diagnosis", () => {
    const state = steadyWithGap();
    const failed = applyOrdinaryWelcome(
      state,
      welcome({ streamGen: 8, epoch: E2, resumeAfter: 0n, historyComplete: true }),
      {
        archiveSink: () => {
          throw new Error("archive unavailable");
        },
      },
    );
    expect(failed.phase).toBe("fatal");
    expect(failed.observedEpoch).toBe(E1);
    expect(failed.integrity).toMatchObject({
      kind: "epoch_unverified",
      epoch: null,
      reason: "archive_failed",
      gaps: [],
    });
    expect(failed.integrityHistory).toEqual(state.integrityHistory);
    expect(failed.integrityDiagnosticSnapshot).toMatchObject({
      kind: "local_gap",
      epoch: E1,
      gaps: [interval(10n, 20n)],
    });
    expect(canConsume(failed, { streamGen: 8 })).toBe(false);
  });


  it("archives the old epoch's gaps when V2 refuses a Fresh commit for a new epoch", () => {
    const gap = createIntegrityRecord({
      kind: "local_gap",
      epoch: E1,
      gaps: [interval(10n, 20n)],
      source: "welcome",
      recordedAtStreamGen: 7,
    });
    const fresh = createRecoveryState({
      phase: "freshConnecting",
      streamGen: 7,
      batch: 2,
      attempt: 1,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 2, attempt: 1, epoch: E1 },
      integrity: gap,
    });
    const result = commitFreshWelcome(
      fresh,
      welcome({ streamGen: 7, epoch: E2, resumeAfter: 0n }),
    );
    expect(result.status).toBe("epoch_changed");
    expect(result.state.phase).toBe("rebuilding");
    expect(result.state.observedEpoch).toBe(E2);
    expect(result.state.integrityHistory).toEqual([
      { epoch: E1, gaps: [interval(10n, 20n)], archivedAtStreamGen: 7 },
    ]);
    expect(result.state.integrity).toMatchObject({ kind: "verified", epoch: E2, gaps: [] });
    expect(result.state.integrityDiagnosticSnapshot).toBeNull();
    expect(canConsume(result.state, { streamGen: 7 })).toBe(false);
  });


  it("bounds eviction gaps to the legal half-open uint64 range", () => {
    expect(evictionGap(0n, 45n)).toBeNull();
    expect(evictionGap(42n, null)).toBeNull();
    expect(evictionGap(42n, 0n)).toBeNull();
    expect(evictionGap(42n, 43n)).toBeNull();
    expect(evictionGap(UINT64_MAX, UINT64_MAX)).toBeNull();
    expect(evictionGap(UINT64_MAX - 2n, UINT64_MAX)).toEqual({
      fromSequence: UINT64_MAX - 1n,
      toSequence: UINT64_MAX,
    });
  });

  it("H-02 refuses a changed-epoch Fresh commit while keeping the gap archived (V2 wins)", () => {
    const fresh = createRecoveryState({
      phase: "freshConnecting",
      streamGen: 7,
      batch: 2,
      attempt: 1,
      observedEpoch: E1,
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 2, attempt: 1, epoch: E1 },
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch: E1,
        gaps: [interval(10n, 20n)],
        source: "welcome",
        recordedAtStreamGen: 7,
      }),
    });
    const result = commitFreshWelcome(
      fresh,
      welcome({ streamGen: 7, epoch: E2, resumeAfter: 0n, historyComplete: true }),
    );
    expect(result.status).toBe("epoch_changed");
    expect(result.state.phase).toBe("rebuilding");
    expect(result.state.integrityHistory).toEqual([
      { epoch: E1, gaps: [interval(10n, 20n)], archivedAtStreamGen: 7 },
    ]);
    expect(result.state.integrity).toMatchObject({ kind: "verified", epoch: E2, gaps: [] });
    expect(canConsume(result.state, { streamGen: 7 })).toBe(false);
  });
  it("H-02 keeps an archived gap as history across the Fresh commit instead of reporting it repaired", () => {
    const fresh = createRecoveryState({
      phase: "freshConnecting",
      streamGen: 8,
      batch: 2,
      attempt: 1,
      observedEpoch: E2,
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 2, attempt: 1, epoch: E2 },
      integrity: createIntegrityRecord({
        kind: "unproven",
        epoch: E2,
        gaps: [],
        source: "welcome",
        recordedAtStreamGen: 8,
      }),
      integrityHistory: [
        { epoch: E1, gaps: [interval(10n, 20n)], archivedAtStreamGen: 7 },
      ],
    });
    const result = commitFreshWelcome(
      fresh,
      welcome({ streamGen: 8, epoch: E2, resumeAfter: 0n, historyComplete: true }),
    );
    expect(result.status).toBe("committed");
    expect(result.state.phase).toBe("steady");
    expect(result.state.integrity).toMatchObject({ kind: "verified", epoch: E2, gaps: [] });
    expect(result.state.integrityHistory).toEqual([
      { epoch: E1, gaps: [interval(10n, 20n)], archivedAtStreamGen: 7 },
    ]);
    expect(canConsume(result.state, { streamGen: 8 })).toBe(true);
  });
  it("same-epoch Fresh commit preserves a current local_gap without reporting it repaired", () => {
    const fresh = createRecoveryState({
      phase: "freshConnecting",
      streamGen: 8,
      batch: 3,
      attempt: 1,
      observedEpoch: E2,
      epochVerified: true,
      pendingRecoveryTxn: true,
      freshChannels: "unverified",
      txnTicket: { batch: 3, attempt: 1, epoch: E2 },
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch: E2,
        gaps: [interval(10n, 20n)],
        source: "welcome",
        recordedAtStreamGen: 7,
      }),
      integrityHistory: [
        { epoch: E1, gaps: [interval(30n, 40n)], archivedAtStreamGen: 6 },
      ],
    });
    const result = commitFreshWelcome(
      fresh,
      welcome({ streamGen: 8, epoch: E2, resumeAfter: 0n, historyComplete: true }),
    );
    expect(result.status).toBe("committed");
    expect(result.state.phase).toBe("steady");
    expect(result.state.integrity).toMatchObject({
      kind: "local_gap",
      epoch: E2,
      gaps: [interval(10n, 20n)],
      source: "fresh",
      recordedAtStreamGen: 8,
    });
    expect(result.state.integrityHistory).toEqual([
      { epoch: E1, gaps: [interval(30n, 40n)], archivedAtStreamGen: 6 },
    ]);
    expect(canConsume(result.state, { streamGen: 8 })).toBe(true);
  });
  it("does not infer an eviction gap when the Welcome carries no firstAvailableSequence", () => {
    const next = applyOrdinaryWelcome(
      steadyState(),
      welcome({
        streamGen: 8,
        resumeAfter: 42n,
        resyncRequired: true,
        historyComplete: true,
      }),
    );
    expect(next.phase).toBe("rebuilding");
    expect(next.integrity).toMatchObject({ kind: "verified", epoch: E1, gaps: [] });
    expect(next.integrityHistory).toEqual([]);
  });
  it("a stale Welcome fence cannot write a gap into the current transaction", () => {
    const state: RecoveryState = steadyState({ streamGen: 7, batch: 2, attempt: 3 });
    const staleFence: TransactionFence = { streamGen: 6, batch: 2, attempt: 3 };
    const result = applyWelcomeCallback(
      state,
      welcome({
        streamGen: 8,
        resumeAfter: 42n,
        resyncRequired: true,
        firstAvailableSequence: 45n,
      }),
      staleFence,
    );
    expect(result.action).toBe("dropped");
    expect(result.state).toBe(state);
    expect(state.integrity?.kind).toBe("verified");
  });
});
