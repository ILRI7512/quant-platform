/**
 * Pure recovery-controller primitives for D-33.
 *
 * This module owns the authoritative recovery phase, the four-valued
 * integrity record, gap normalization and archive, and the single consumption
 * predicate. It has no transport, DOM, timer, or randomness dependency: every
 * transition is an immutable function of its inputs.
 */

import type {
  BusinessEventFrame,
  BusinessStateRecord,
  GapInterval,
  IntegrityArchive,
  IntegrityRecord,
  IntegrityRecordInput,
  IntegrityUnverifiedReason,
  RecoveryState,
  RecoveryTicket,
  TransactionFence,
  WelcomeObservation,
} from "../models";

/** Largest protocol sequence number (uint64 maximum). */
export const UINT64_MAX = 18446744073709551615n;

export const REQUIRED_FRESH_CHANNELS: readonly string[] = ["SYSTEM", "HEALTH"];
export const OPTIONAL_FRESH_CHANNELS: readonly string[] = ["LOG"];

export interface EpochReadSuccess {
  readonly ok: true;
  readonly epoch: string;
}

export interface EpochReadFailure {
  readonly ok: false;
  readonly reason: IntegrityUnverifiedReason;
}

export type EpochRead = EpochReadSuccess | EpochReadFailure;

/** Read the raw Welcome epoch without inventing a default. */
export function readEpoch(raw: unknown): EpochRead {
  if (raw === null || raw === undefined) {
    return { ok: false, reason: "missing" };
  }
  if (typeof raw !== "string") {
    return { ok: false, reason: "decode_error" };
  }
  if (raw.length === 0) {
    return { ok: false, reason: "empty" };
  }
  return { ok: true, epoch: raw };
}

export interface GapNormalizationSuccess {
  readonly ok: true;
  readonly gaps: readonly GapInterval[];
}

export interface GapNormalizationFailure {
  readonly ok: false;
  /** Index of the first invalid interval, or 0 when the batch itself is invalid. */
  readonly index: number;
}

export type GapNormalization = GapNormalizationSuccess | GapNormalizationFailure;

function isValidGapInterval(gap: unknown): boolean {
  if (typeof gap !== "object" || gap === null || Array.isArray(gap)) {
    return false;
  }
  const candidate = gap as { readonly fromSequence?: unknown; readonly toSequence?: unknown };
  const { fromSequence, toSequence } = candidate;
  return (
    typeof fromSequence === "bigint" &&
    typeof toSequence === "bigint" &&
    fromSequence >= 0n &&
    fromSequence < toSequence &&
    toSequence <= UINT64_MAX
  );
}

/**
 * Normalize a whole batch of gap intervals. Any invalid interval rejects the
 * entire batch, so a caller can never partially write a malformed report.
 */
export function normalizeGaps(input: readonly GapInterval[]): GapNormalization {
  if (!Array.isArray(input)) {
    return { ok: false, index: 0 };
  }
  for (const [index, gap] of input.entries()) {
    if (!isValidGapInterval(gap)) {
      return { ok: false, index };
    }
  }

  const sorted = [...input].sort((left, right) => {
    if (left.fromSequence !== right.fromSequence) {
      return left.fromSequence < right.fromSequence ? -1 : 1;
    }
    if (left.toSequence !== right.toSequence) {
      return left.toSequence < right.toSequence ? -1 : 1;
    }
    return 0;
  });

  const merged: GapInterval[] = [];
  for (const gap of sorted) {
    const current = merged[merged.length - 1];
    if (current === undefined) {
      merged.push(gap);
      continue;
    }
    if (gap.fromSequence <= current.toSequence) {
      if (gap.toSequence > current.toSequence) {
        merged[merged.length - 1] = {
          fromSequence: current.fromSequence,
          toSequence: gap.toSequence,
        };
      }
      continue;
    }
    merged.push(gap);
  }
  return { ok: true, gaps: merged };
}

/**
 * G-1..G-4: the gap a refused position proves when the server says it has
 * evicted everything before `firstAvailableSequence`.
 *
 * The interval is `[resumeAfter + 1, firstAvailableSequence)`. A missing or
 * non-positive bound, or a request that starts at zero, proves nothing: an
 * eviction notice is not evidence about a Fresh request or a cross-epoch
 * refusal. The upper bound stays a uint64 value; the model cannot describe an
 * interval containing 2^64-1 (N-2a).
 */
export function evictionGap(
  resumeAfter: bigint,
  firstAvailableSequence: bigint | null | undefined,
): GapInterval | null {
  if (resumeAfter <= 0n) {
    return null;
  }
  if (firstAvailableSequence === null || firstAvailableSequence === undefined) {
    return null;
  }
  const fromSequence = resumeAfter + 1n;
  if (fromSequence > UINT64_MAX) {
    return null;
  }
  if (firstAvailableSequence <= 0n || firstAvailableSequence > UINT64_MAX) {
    return null;
  }
  if (fromSequence >= firstAvailableSequence) {
    return null;
  }
  return { fromSequence, toSequence: firstAvailableSequence };
}

/**
 * Add one proven interval to the current epoch's record. The record keeps its
 * provenance and stream generation; only its gap set grows. An unverified
 * record cannot absorb a gap (R-3), and an epoch mismatch is left untouched.
 */
function mergeEvictionGap(
  record: IntegrityRecord | null,
  epoch: string,
  gap: GapInterval | null,
): IntegrityRecord | null {
  if (gap === null || record === null) {
    return record;
  }
  if (record.kind === "epoch_unverified" || record.epoch !== epoch) {
    return record;
  }
  const existing = record.kind === "local_gap" ? record.gaps : [];
  const union = normalizeGaps([...existing, gap]);
  if (!union.ok || union.gaps.length === 0) {
    return record;
  }
  return createIntegrityRecord({
    kind: "local_gap",
    epoch,
    gaps: union.gaps,
    source: record.source,
    recordedAtStreamGen: record.recordedAtStreamGen,
  });
}

function nonEmptyGaps(gaps: readonly GapInterval[]): readonly [GapInterval, ...GapInterval[]] {
  const first = gaps[0];
  if (first === undefined) {
    throw new Error("a local_gap record requires at least one interval");
  }
  return [first, ...gaps.slice(1)];
}

function unverifiedRecord(
  reason: IntegrityUnverifiedReason,
  source: IntegrityRecord["source"],
  recordedAtStreamGen: number,
): IntegrityRecord {
  return {
    kind: "epoch_unverified",
    epoch: null,
    reason,
    gaps: [],
    source,
    recordedAtStreamGen,
  };
}

/**
 * Construct an integrity record. Empty or non-string epochs can never become a
 * normal record: they become epoch_unverified with a machine reason. A valid
 * gap report always makes the record local_gap, even if the caller passed
 * unproven/verified.
 */
export function createIntegrityRecord(input: IntegrityRecordInput): IntegrityRecord {
  if (input.kind === "epoch_unverified") {
    return unverifiedRecord(input.reason, input.source, input.recordedAtStreamGen);
  }

  const epoch = readEpoch(input.epoch);
  if (!epoch.ok) {
    return unverifiedRecord(epoch.reason, input.source, input.recordedAtStreamGen);
  }

  const normalized = normalizeGaps(input.gaps ?? []);
  if (!normalized.ok) {
    throw new RangeError(`invalid gap interval at index ${normalized.index}`);
  }
  if (normalized.gaps.length === 0) {
    return {
      kind: input.kind === "verified" ? "verified" : "unproven",
      epoch: epoch.epoch,
      gaps: [],
      source: input.source,
      recordedAtStreamGen: input.recordedAtStreamGen,
    };
  }
  return {
    kind: "local_gap",
    epoch: epoch.epoch,
    gaps: nonEmptyGaps(normalized.gaps),
    source: input.source,
    recordedAtStreamGen: input.recordedAtStreamGen,
  };
}

function sameGaps(left: readonly GapInterval[], right: readonly GapInterval[]): boolean {
  if (left.length !== right.length) {
    return false;
  }
  return left.every((gap, index) => {
    const other = right[index];
    return (
      other !== undefined &&
      gap.fromSequence === other.fromSequence &&
      gap.toSequence === other.toSequence
    );
  });
}

const INTEGRITY_REASONS: readonly IntegrityUnverifiedReason[] = [
  "missing",
  "empty",
  "decode_error",
  "mismatch",
  "archive_failed",
];

/** Structural validator, including the legality of every kind/field pair. */
export function isValidIntegrityRecord(value: unknown): boolean {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const record = value as {
    kind?: unknown;
    epoch?: unknown;
    gaps?: unknown;
    source?: unknown;
    recordedAtStreamGen?: unknown;
    reason?: unknown;
  };
  if (typeof record.recordedAtStreamGen !== "number" || !Number.isInteger(record.recordedAtStreamGen)) {
    return false;
  }
  if (
    record.source !== "fresh" &&
    record.source !== "welcome" &&
    record.source !== "replay_complete"
  ) {
    return false;
  }
  if (!Array.isArray(record.gaps)) {
    return false;
  }
  const normalized = normalizeGaps(record.gaps as readonly GapInterval[]);
  if (!normalized.ok || !sameGaps(normalized.gaps, record.gaps as readonly GapInterval[])) {
    return false;
  }

  if (record.kind === "epoch_unverified") {
    return (
      record.epoch === null &&
      record.gaps.length === 0 &&
      INTEGRITY_REASONS.includes(record.reason as IntegrityUnverifiedReason)
    );
  }
  if (typeof record.epoch !== "string" || record.epoch.length === 0) {
    return false;
  }
  if (record.kind === "unproven" || record.kind === "verified") {
    return record.gaps.length === 0;
  }
  if (record.kind === "local_gap") {
    return record.gaps.length > 0;
  }
  return false;
}
const NO_BUSINESS_STATE: BusinessStateRecord = {
  kind: "none",
  epoch: null,
  source: "none",
  since: null,
  proof: "N-1",
};

/**
 * N-1 is the only local proof that no business state exists. A zero cursor
 * is not proof, so a bare kind:none record without the N-1 marker still rebuilds.
 */
function hasProvenNoBusinessState(state: RecoveryState): boolean {
  return (
    state.businessState.kind === "none" &&
    state.businessState.source === "none" &&
    state.businessState.proof === "N-1"
  );
}

/** Build a controller snapshot; callers may supply a history-bearing fixture. */
export function createRecoveryState(overrides: Partial<RecoveryState> = {}): RecoveryState {
  const base: RecoveryState = {
    phase: "idle",
    transportState: "closed",
    businessState: NO_BUSINESS_STATE,
    integrity: null,
    integrityHistory: [],
    integrityDiagnosticSnapshot: null,
    batch: 0,
    attempt: 0,
    gen: 0,
    streamGen: 0,
    observedEpoch: null,
    epochVerified: false,
    finalTicketVerified: false,
    pendingRecoveryTxn: false,
    freshChannels: "unverified",
    txnTicket: null,
  };
  return { ...base, ...overrides };
}

function hasAllChannels(actual: readonly string[], required: readonly string[]): boolean {
  return required.every((channel) => actual.includes(channel));
}

function channelsFor(actual: readonly string[]): "verified" | "degraded" | "missingRequired" {
  if (!hasAllChannels(actual, REQUIRED_FRESH_CHANNELS)) {
    return "missingRequired";
  }
  return hasAllChannels(actual, OPTIONAL_FRESH_CHANNELS) ? "verified" : "degraded";
}

/** The full fencing key for a transport frame (stream generation only). */
export function isFreshFrame(state: RecoveryState, fence: { readonly streamGen: number }): boolean {
  return fence.streamGen === state.streamGen;
}

/** The fencing key for a recovery-transaction callback. */
export function isCurrentCallback(state: RecoveryState, fence: TransactionFence): boolean {
  return (
    isFreshFrame(state, fence) &&
    fence.batch === state.batch &&
    fence.attempt === state.attempt
  );
}

/** The fencing key for a committed business result. */
export function isCurrentBusiness(state: RecoveryState, fence: { readonly streamGen: number; readonly gen: number }): boolean {
  return isFreshFrame(state, fence) && fence.gen === state.gen;
}

/**
 * The single consumption predicate. Every consumer and every UI gate must call
 * this function; no second copy of these conditions may exist.
 */
export function canConsume(state: RecoveryState, frame: BusinessEventFrame): boolean {
  const integrity = state.integrity;
  const integrityEpoch = integrity === null ? null : integrity.epoch;
  return (
    state.phase === "steady" &&
    state.transportState === "open" &&
    frame.streamGen === state.streamGen &&
    state.epochVerified &&
    state.finalTicketVerified &&
    state.businessState.kind === "valid" &&
    state.businessState.epoch !== null &&
    state.businessState.epoch === state.observedEpoch &&
    integrity !== null &&
    integrityEpoch !== null &&
    integrityEpoch === state.observedEpoch &&
    integrity.kind !== "epoch_unverified" &&
    (state.freshChannels === "verified" || state.freshChannels === "degraded") &&
    !state.pendingRecoveryTxn
  );
}

/**
 * D-09 / F-17: a steady controller whose integrity record is not bound to the
 * observed epoch is an implementation defect, not a usable state. The first
 * business frame proves the mismatch and must fail closed: the old record is
 * isolated for diagnosis and the epoch becomes unverified.
 */
function fatalIntegrityState(
  state: RecoveryState,
  integrity: IntegrityRecord,
  snapshot: IntegrityRecord | null,
): RecoveryState {
  return {
    ...state,
    phase: "fatal",
    transportState: "closed",
    epochVerified: false,
    finalTicketVerified: false,
    pendingRecoveryTxn: false,
    freshChannels: "unverified",
    txnTicket: null,
    integrity,
    integrityDiagnosticSnapshot: snapshot,
  };
}

export function guardIntegrityBinding(state: RecoveryState): RecoveryState {
  if (state.phase !== "steady") {
    return state;
  }
  const integrity = state.integrity;
  // R-9: steady without a record is an implementation defect. There is no old
  // record to preserve, so the snapshot stays null rather than inventing one.
  if (integrity === null) {
    return fatalIntegrityState(
      state,
      unverifiedRecord("mismatch", "welcome", state.streamGen),
      null,
    );
  }
  // R-3 / E-18: an unverified record can never be repaired in place. Keep the
  // original diagnostic (and its reason) instead of rewriting it as mismatch.
  if (integrity.kind === "epoch_unverified") {
    return fatalIntegrityState(
      state,
      integrity,
      state.integrityDiagnosticSnapshot ?? integrity,
    );
  }
  if (state.observedEpoch !== null && integrity.epoch === state.observedEpoch) {
    return state;
  }
  return fatalIntegrityState(
    state,
    unverifiedRecord("mismatch", "welcome", state.streamGen),
    integrity,
  );
}

export function canProbe(state: RecoveryState): boolean {
  return state.phase === "rebuilding" || state.phase === "rebuildFailed";
}

export function canConfirm(state: RecoveryState, fence: TransactionFence): boolean {
  return state.phase === "awaitingConfirmation" && isCurrentCallback(state, fence);
}

export function canOpenFresh(state: RecoveryState, ticket: RecoveryTicket): boolean {
  return (
    state.phase === "freshConnecting" &&
    state.pendingRecoveryTxn &&
    ticket.batch === state.batch &&
    ticket.attempt === state.attempt &&
    ticket.epoch === state.observedEpoch &&
    ticket.epoch.length > 0
  );
}

export function canApplyHealth(state: RecoveryState, frame: BusinessEventFrame): boolean {
  return (
    state.phase === "steady" &&
    state.transportState === "open" &&
    isFreshFrame(state, frame) &&
    state.epochVerified &&
    state.observedEpoch !== null
  );
}

function staleBusinessState(state: RecoveryState): BusinessStateRecord {
  if (state.businessState.kind === "valid") {
    return {
      kind: "stale",
      epoch: state.businessState.epoch,
      source: state.businessState.source,
      since: state.businessState.since,
      proof: null,
    };
  }
  return state.businessState;
}

function enterRebuilding(state: RecoveryState, streamGen: number, epoch: string, batch: number): RecoveryState {
  return {
    ...state,
    phase: "rebuilding",
    transportState: "closed",
    streamGen,
    observedEpoch: epoch,
    epochVerified: true,
    businessState: staleBusinessState(state),
    batch,
    attempt: 1,
    finalTicketVerified: false,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
    txnTicket: null,
  };
}

/** T1/T2/T17: classify the first Welcome of a page or a fresh socket. */
export function applyInitialWelcome(state: RecoveryState, welcome: WelcomeObservation): RecoveryState {
  const epoch = readEpoch(welcome.epoch);
  if (!epoch.ok) {
    return {
      ...state,
      phase: "fatal",
      transportState: "closed",
      streamGen: welcome.streamGen,
      observedEpoch: null,
      epochVerified: false,
      finalTicketVerified: false,
      pendingRecoveryTxn: false,
      freshChannels: "unverified",
      integrity: unverifiedRecord(epoch.reason, "welcome", welcome.streamGen),
    };
  }

  const channels = channelsFor(welcome.channels);
  if (channels === "missingRequired") {
    return {
      ...state,
      phase: "fatal",
      transportState: "closed",
      streamGen: welcome.streamGen,
      observedEpoch: epoch.epoch,
      epochVerified: true,
      finalTicketVerified: false,
      pendingRecoveryTxn: false,
      freshChannels: "missingRequired",
    };
  }

  if (welcome.resumeAfter === 0n && hasProvenNoBusinessState(state)) {
    return {
      ...state,
      phase: "steady",
      transportState: "open",
      streamGen: welcome.streamGen,
      observedEpoch: epoch.epoch,
      epochVerified: true,
      finalTicketVerified: true,
      pendingRecoveryTxn: false,
      freshChannels: channels,
      businessState: {
        kind: "valid",
        epoch: epoch.epoch,
        source: "memory",
        since: null,
        proof: null,
      },
      integrity: createIntegrityRecord({
        kind: welcome.historyComplete ? "verified" : "unproven",
        epoch: epoch.epoch,
        gaps: [],
        source: "welcome",
        recordedAtStreamGen: welcome.streamGen,
      }),
    };
  }

  return enterRebuilding(state, welcome.streamGen, epoch.epoch, state.batch + 1);
}

export interface WelcomeApplyOptions {
  readonly archiveSink?: (history: readonly IntegrityArchive[]) => void;
}

/** T3/T5/T14: process a Welcome on an already-live controller. */
export function applyOrdinaryWelcome(
  state: RecoveryState,
  welcome: WelcomeObservation,
  options: WelcomeApplyOptions = {},
): RecoveryState {
  if (state.phase !== "steady") {
    return state;
  }
  // D-07: a second Welcome on the stream that is already committed is a repeat,
  // not a new transaction. It may not reset integrity, advance gen or start a
  // rebuild.
  if (welcome.streamGen === state.streamGen) {
    return state;
  }
  const epoch = readEpoch(welcome.epoch);
  if (!epoch.ok) {
    return {
      ...state,
      phase: "fatal",
      transportState: "closed",
      streamGen: welcome.streamGen,
      observedEpoch: null,
      epochVerified: false,
      finalTicketVerified: false,
      pendingRecoveryTxn: false,
      freshChannels: "unverified",
      integrity: unverifiedRecord(epoch.reason, "welcome", welcome.streamGen),
    };
  }

  if (state.observedEpoch !== null && state.observedEpoch !== epoch.epoch) {
    return switchObservedEpoch({ ...state, streamGen: welcome.streamGen }, {
      nextEpoch: epoch.epoch,
      streamGen: welcome.streamGen,
      historyComplete: welcome.historyComplete,
      ...(options.archiveSink === undefined ? {} : { archiveSink: options.archiveSink }),
    }).state;
  }

  const advanced: RecoveryState = {
    ...state,
    streamGen: welcome.streamGen,
    transportState: "open",
    observedEpoch: epoch.epoch,
    epochVerified: true,
  };

  if (welcome.resyncRequired) {
    const rebuilding = requestResync(
      advanced,
      { streamGen: welcome.streamGen, batch: state.batch, attempt: state.attempt },
      "welcome_resync_required",
    );
    // E-07/G-1..G-4: the Welcome that refuses the requested position carries
    // both bounds, so the eviction gap is decided here, inside the same
    // transition that leaves steady. It is never inferred from the business
    // rollback and never generated for an epoch change (that branch returned
    // above) or a Fresh request (resumeAfter is zero).
    const gap = evictionGap(welcome.resumeAfter, welcome.firstAvailableSequence);
    return { ...rebuilding, integrity: mergeEvictionGap(advanced.integrity, epoch.epoch, gap) };
  }

  const integrity = advanced.integrity;
  if (
    welcome.resumeAfter > 0n &&
    advanced.businessState.kind === "valid" &&
    advanced.businessState.epoch === epoch.epoch &&
    integrity !== null &&
    integrity.epoch === epoch.epoch
  ) {
    const upgraded: IntegrityRecord =
      welcome.historyComplete && integrity.kind === "unproven"
        ? {
            kind: "verified",
            epoch: integrity.epoch,
            gaps: [],
            source: integrity.source,
            recordedAtStreamGen: welcome.streamGen,
          }
        : integrity;
    return {
      ...advanced,
      phase: "steady",
      integrity: upgraded,
      finalTicketVerified: true,
      pendingRecoveryTxn: false,
    };
  }

  return enterRebuilding(advanced, welcome.streamGen, epoch.epoch, state.batch + 1);
}
export interface EpochSwitchRequest {
  readonly nextEpoch: string;
  readonly streamGen: number;
  readonly historyComplete: boolean;
  /** Test/DI seam: throwing here simulates a failed archive write (F-19). */
  readonly archiveSink?: (history: readonly IntegrityArchive[]) => void;
}

export type EpochSwitchStatus =
  | "switched"
  | "unchanged"
  | "archive_failed"
  | "epoch_unverified"
  | "invalid_epoch";

export interface EpochSwitchResult {
  readonly state: RecoveryState;
  readonly status: EpochSwitchStatus;
}

function upsertArchive(
  history: readonly IntegrityArchive[],
  epoch: string,
  gaps: readonly GapInterval[],
  streamGen: number,
): readonly IntegrityArchive[] {
  const index = history.findIndex((entry) => entry.epoch === epoch);
  if (index < 0) {
    return [...history, { epoch, gaps, archivedAtStreamGen: streamGen }];
  }
  const existing = history[index];
  if (existing === undefined) {
    return history;
  }
  const union = normalizeGaps([...existing.gaps, ...gaps]);
  if (!union.ok) {
    return history;
  }
  const next = [...history];
  next[index] = { ...existing, gaps: union.gaps };
  return next;
}

/**
 * A-1/A-3/A-4/A-7: archive the old epoch, write the new record and switch in
 * one pure transition. A failed archive leaves the old observation in place.
 */
export function switchObservedEpoch(
  state: RecoveryState,
  request: EpochSwitchRequest,
): EpochSwitchResult {
  const nextEpoch = readEpoch(request.nextEpoch);
  if (!nextEpoch.ok) {
    return { state, status: "invalid_epoch" };
  }
  if (state.integrity?.kind === "epoch_unverified") {
    return { state, status: "epoch_unverified" };
  }
  if (state.observedEpoch === nextEpoch.epoch) {
    return { state, status: "unchanged" };
  }

  // T5 starts a new batch; T6 (an epoch change observed while already
  // rebuilding) keeps the batch and invalidates evidence by advancing attempt.
  // A rebuild has no new socket of its own, so its stream generation stays put.
  const recovering = state.phase === "rebuilding";
  const streamGen = recovering ? state.streamGen : request.streamGen;
  const nextBatch = recovering ? state.batch : state.batch + 1;
  const nextAttempt = recovering ? state.attempt + 1 : 1;

  const old = state.integrity;
  const history =
    old !== null && old.epoch !== null
      ? upsertArchive(state.integrityHistory, old.epoch, old.gaps, state.streamGen)
      : state.integrityHistory;

  try {
    request.archiveSink?.(history);
  } catch {
    return {
      status: "archive_failed",
      state: {
        ...state,
        phase: "fatal",
        transportState: "closed",
        streamGen,
        epochVerified: false,
        finalTicketVerified: false,
        pendingRecoveryTxn: false,
        freshChannels: "unverified",
        txnTicket: null,
        integrity: unverifiedRecord("archive_failed", "welcome", streamGen),
        integrityDiagnosticSnapshot: old,
      },
    };
  }

  const record = createIntegrityRecord({
    kind: request.historyComplete ? "verified" : "unproven",
    epoch: nextEpoch.epoch,
    gaps: [],
    source: "welcome",
    recordedAtStreamGen: streamGen,
  });
  const observed: RecoveryState = {
    ...state,
    observedEpoch: nextEpoch.epoch,
    epochVerified: true,
    integrityHistory: history,
    integrity: record,
    integrityDiagnosticSnapshot: null,
  };
  return {
    status: "switched",
    state: {
      ...enterRebuilding(observed, streamGen, nextEpoch.epoch, nextBatch),
      attempt: nextAttempt,
    },
  };
}

export interface GapReport {
  readonly epoch: string;
  readonly gaps: readonly GapInterval[];
  readonly fence: TransactionFence;
}

export type IntegrityUpdateStatus =
  | "applied"
  | "unchanged"
  | "stale_fence"
  | "not_steady"
  | "missing_record"
  | "epoch_unverified"
  | "epoch_mismatch"
  | "invalid_report";

export interface IntegrityUpdateResult {
  readonly state: RecoveryState;
  readonly status: IntegrityUpdateStatus;
}

/** H-06/H-08: append a normalized gap set under the current epoch. */
export function applyGapReport(state: RecoveryState, report: GapReport): IntegrityUpdateResult {
  if (state.phase !== "steady") {
    return { state, status: "not_steady" };
  }
  if (!isCurrentCallback(state, report.fence)) {
    return { state, status: "stale_fence" };
  }
  const integrity = state.integrity;
  if (integrity === null) {
    return { state, status: "missing_record" };
  }
  if (integrity.kind === "epoch_unverified") {
    return { state, status: "epoch_unverified" };
  }
  if (report.epoch !== integrity.epoch || report.epoch !== state.observedEpoch) {
    return { state, status: "epoch_mismatch" };
  }
  const normalized = normalizeGaps(report.gaps);
  if (!normalized.ok) {
    return { state, status: "invalid_report" };
  }
  if (normalized.gaps.length === 0) {
    return { state, status: "unchanged" };
  }
  const existing = integrity.kind === "local_gap" ? integrity.gaps : [];
  const union = normalizeGaps([...existing, ...normalized.gaps]);
  if (!union.ok) {
    return { state, status: "invalid_report" };
  }
  return {
    status: "applied",
    state: {
      ...state,
      integrity: createIntegrityRecord({
        kind: "local_gap",
        epoch: integrity.epoch,
        gaps: union.gaps,
        source: integrity.source,
        recordedAtStreamGen: integrity.recordedAtStreamGen,
      }),
    },
  };
}

/** H-13: only a same-epoch, gap-free unproven record can become verified. */
export function applyHistoryComplete(
  state: RecoveryState,
  epoch: string,
  historyComplete: boolean,
  fence: TransactionFence,
): IntegrityUpdateResult {
  if (state.phase !== "steady") {
    return { state, status: "not_steady" };
  }
  if (!isCurrentCallback(state, fence)) {
    return { state, status: "stale_fence" };
  }
  const integrity = state.integrity;
  if (integrity === null) {
    return { state, status: "missing_record" };
  }
  if (integrity.kind === "epoch_unverified") {
    return { state, status: "epoch_unverified" };
  }
  if (epoch !== integrity.epoch || epoch !== state.observedEpoch) {
    return { state, status: "epoch_mismatch" };
  }
  if (!historyComplete || integrity.kind !== "unproven") {
    return { state, status: "unchanged" };
  }
  return {
    status: "applied",
    state: {
      ...state,
      integrity: {
        kind: "verified",
        epoch: integrity.epoch,
        gaps: [],
        source: integrity.source,
        recordedAtStreamGen: integrity.recordedAtStreamGen,
      },
    },
  };
}

export interface ArchiveRetryRequest {
  readonly targetEpoch: string;
  readonly gaps: readonly GapInterval[];
  readonly fence: TransactionFence;
  readonly origin: "controller" | "callback";
  readonly archiveSink?: (history: readonly IntegrityArchive[]) => void;
}

export type ArchiveRetryStatus =
  | "archived"
  | "not_controller"
  | "stale_fence"
  | "no_existing_archive"
  | "invalid_report"
  | "archive_failed";

export interface ArchiveRetryResult {
  readonly state: RecoveryState;
  readonly status: ArchiveRetryStatus;
}

/** A-8: an idempotent archive retry must not move the current record or phase. */
export function retryArchiveForEpoch(
  state: RecoveryState,
  request: ArchiveRetryRequest,
): ArchiveRetryResult {
  if (request.origin !== "controller") {
    return { state, status: "not_controller" };
  }
  if (!isCurrentCallback(state, request.fence)) {
    return { state, status: "stale_fence" };
  }
  if (!state.integrityHistory.some((entry) => entry.epoch === request.targetEpoch)) {
    return { state, status: "no_existing_archive" };
  }
  const normalized = normalizeGaps(request.gaps);
  if (!normalized.ok || normalized.gaps.length === 0) {
    return { state, status: "invalid_report" };
  }
  const history = upsertArchive(
    state.integrityHistory,
    request.targetEpoch,
    normalized.gaps,
    state.streamGen,
  );
  try {
    request.archiveSink?.(history);
  } catch {
    return { state, status: "archive_failed" };
  }
  return { state: { ...state, integrityHistory: history }, status: "archived" };
}

export type FreshCommitStatus =
  | "committed"
  | "ignored_phase"
  | "unauthorized_fresh"
  | "ticket_mismatch"
  | "resume_after_mismatch"
  | "invalid_epoch"
  | "epoch_changed"
  | "resync_rejected"
  | "required_channels_missing";

export interface FreshCommitResult {
  readonly state: RecoveryState;
  readonly status: FreshCommitStatus;
}

/** V1 -> V2 -> V4 -> V3, then one atomic commit (T12/T13/T16). */
export function commitFreshWelcome(
  state: RecoveryState,
  welcome: WelcomeObservation,
): FreshCommitResult {
  const ticket = state.txnTicket;
  if (state.phase !== "freshConnecting") {
    return { state, status: "ignored_phase" };
  }
  // C-10 / P-2: a W4-equivalent Fresh Welcome without the confirmation ticket
  // is a protocol violation. Refusing it silently is not enough: the phase is
  // terminal, no consumption opens, and no epoch, channel or integrity field is
  // committed. The ticket itself and the existing record stay untouched.
  if (ticket === null || !state.pendingRecoveryTxn) {
    return {
      status: "unauthorized_fresh",
      state: {
        ...state,
        phase: "fatal",
        transportState: "closed",
        finalTicketVerified: false,
        pendingRecoveryTxn: false,
        freshChannels: "unverified",
        txnTicket: null,
      },
    };
  }
  if (
    welcome.streamGen !== state.streamGen ||
    ticket.batch !== state.batch ||
    ticket.attempt !== state.attempt
  ) {
    return { state, status: "ticket_mismatch" };
  }
  // V1: a Fresh connection is only valid if the server also treated it as
  // fresh. A non-zero resume_after means this Welcome answers a resumption we
  // never requested; it must not be committed as the rebuild's result.
  if (welcome.resumeAfter !== 0n) {
    return { state, status: "resume_after_mismatch" };
  }

  const epoch = readEpoch(welcome.epoch);
  if (!epoch.ok) {
    return {
      status: "invalid_epoch",
      state: {
        ...state,
        phase: "fatal",
        transportState: "closed",
        observedEpoch: null,
        epochVerified: false,
        finalTicketVerified: false,
        pendingRecoveryTxn: false,
        freshChannels: "unverified",
        txnTicket: null,
        integrity: unverifiedRecord(epoch.reason, "fresh", welcome.streamGen),
      },
    };
  }
  if (epoch.epoch !== ticket.epoch || epoch.epoch !== state.observedEpoch) {
    // V2 refuses the commit: this Welcome answers a new epoch, so the ticket
    // belongs to a transaction that no longer exists. D33-E still has to keep
    // the old epoch's gaps: they are archived before the record is rebound to
    // the new epoch, otherwise the next Fresh commit would silently drop them
    // (A-1/A-3/A-7, R-5).
    const archivable =
      state.integrity !== null &&
      state.integrity.epoch !== null &&
      state.integrity.epoch !== epoch.epoch;
    const history = archivable
      ? upsertArchive(
          state.integrityHistory,
          state.integrity.epoch,
          state.integrity.gaps,
          state.streamGen,
        )
      : state.integrityHistory;
    const rebound = archivable
      ? createIntegrityRecord({
          kind: welcome.historyComplete ? "verified" : "unproven",
          epoch: epoch.epoch,
          gaps: [],
          source: "welcome",
          recordedAtStreamGen: welcome.streamGen,
        })
      : state.integrity;
    return {
      status: "epoch_changed",
      state: {
        ...enterRebuilding(state, welcome.streamGen, epoch.epoch, state.batch),
        attempt: state.attempt + 1,
        finalTicketVerified: false,
        pendingRecoveryTxn: true,
        freshChannels: "unverified",
        txnTicket: null,
        ...(archivable
          ? { integrityHistory: history, integrity: rebound, integrityDiagnosticSnapshot: null }
          : {}),
      },
    };
  }
  if (welcome.resyncRequired) {
    return {
      status: "resync_rejected",
      state: {
        ...state,
        phase: "rebuildFailed",
        transportState: "closed",
        finalTicketVerified: false,
        pendingRecoveryTxn: true,
        freshChannels: "unverified",
        txnTicket: null,
      },
    };
  }

  const channels = channelsFor(welcome.channels);
  if (channels === "missingRequired") {
    return {
      status: "required_channels_missing",
      state: {
        ...state,
        phase: "fatal",
        transportState: "closed",
        finalTicketVerified: false,
        pendingRecoveryTxn: false,
        freshChannels: "missingRequired",
        txnTicket: null,
      },
    };
  }

  const preservedGaps =
    state.integrity !== null &&
    state.integrity.kind === "local_gap" &&
    state.integrity.epoch === epoch.epoch
      ? state.integrity.gaps
      : [];
  const integrity = createIntegrityRecord({
    kind: welcome.historyComplete ? "verified" : "unproven",
    epoch: epoch.epoch,
    gaps: preservedGaps,
    source: "fresh",
    recordedAtStreamGen: welcome.streamGen,
  });
  return {
    status: "committed",
    state: {
      ...state,
      phase: "steady",
      transportState: "open",
      streamGen: welcome.streamGen,
      observedEpoch: epoch.epoch,
      epochVerified: true,
      finalTicketVerified: true,
      pendingRecoveryTxn: false,
      freshChannels: channels,
      txnTicket: null,
      businessState: {
        kind: "valid",
        epoch: epoch.epoch,
        source: "memory",
        since: null,
        proof: null,
      },
      integrity,
      gen: state.gen + 1,
    },
  };
}

/** T4/T5/T17: create one new recovery transaction (batch +1, attempt = 1). */
export function beginRecovery(state: RecoveryState): RecoveryState {
  const epoch = state.observedEpoch;
  if (epoch === null) {
    return state;
  }
  return enterRebuilding(state, state.streamGen, epoch, state.batch + 1);
}

/**
 * B-6: the single mustResync decision.
 *
 * Gap, ReplayComplete, Welcome.resync_required and a server GoingAway all call
 * this one primitive. It starts a new transaction only from a steady snapshot
 * whose callback still belongs to the current stream/batch/attempt; every
 * other phase is already closed to business consumption, so it is left alone
 * rather than starting a second, competing transaction. It never confirms a
 * Fresh attempt, never advances a watermark and never opens consumption.
 */
export function requestResync(
  state: RecoveryState,
  fence: TransactionFence,
  _reason: string,
): RecoveryState {
  if (state.phase !== "steady" || !isCurrentCallback(state, fence)) {
    return state;
  }
  if (state.observedEpoch === null) {
    return state;
  }
  return enterRebuilding(state, state.streamGen, state.observedEpoch, state.batch + 1);
}

/**
 * E1/E3/E4/E5: the structural evidence a rebuild must hold before the user is
 * asked to confirm. E2 (the unary probe) is supplied by the caller through
 * applyProbeOutcome; it cannot be inferred from any field in the snapshot.
 *
 * E1: the observed epoch was recorded by the current Welcome on this stream.
 * E3: the previous business state is no longer valid, so the local rebuild has
 *     isolated it instead of silently reusing it for the new epoch.
 * E4: exactly this transaction is pending and no Fresh ticket exists yet.
 * E5: the callback belongs to the current stream, and no old Fresh ticket or
 *     final-ticket mark survives.
 */
export function hasRecoveryEvidence(state: RecoveryState, fence: TransactionFence): boolean {
  return (
    state.phase === "rebuilding" &&
    isCurrentCallback(state, fence) &&
    state.observedEpoch !== null &&
    state.epochVerified &&
    state.businessState.kind !== "valid" &&
    state.pendingRecoveryTxn &&
    state.txnTicket === null &&
    !state.finalTicketVerified &&
    state.freshChannels === "unverified"
  );
}

/** T7: all pre-confirmation evidence is frozen. */
export function completeRecoveryEvidence(state: RecoveryState, fence: TransactionFence): RecoveryState {
  if (!hasRecoveryEvidence(state, fence)) {
    return state;
  }
  return {
    ...state,
    phase: "awaitingConfirmation",
    finalTicketVerified: false,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
  };
}

/** The three outcomes of the unary probe; only success can freeze evidence. */
export type ProbeOutcome = "success" | "failure" | "timeout";

/**
 * T7/T8: the unary probe is evidence, never authorisation. A current success
 * freezes the transaction at awaitingConfirmation; a current failure or
 * timeout records rebuildFailed without retrying by itself.
 */
export function applyProbeOutcome(
  state: RecoveryState,
  fence: TransactionFence,
  outcome: ProbeOutcome,
): RecoveryState {
  if (state.phase !== "rebuilding" || !isCurrentCallback(state, fence)) {
    return state;
  }
  if (outcome === "success") {
    return completeRecoveryEvidence(state, fence);
  }
  return failRebuildEvidence(state, fence);
}

/**
 * T8: a rebuild that cannot complete its evidence fails closed. It keeps the
 * batch and attempt so an explicit retry is the only way to start again.
 */
export function failRebuildEvidence(state: RecoveryState, fence: TransactionFence): RecoveryState {
  if (state.phase !== "rebuilding" || !isCurrentCallback(state, fence)) {
    return state;
  }
  return {
    ...state,
    phase: "rebuildFailed",
    transportState: "closed",
    finalTicketVerified: false,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
    txnTicket: null,
  };
}

/**
 * §7.4: a Fresh attempt that fails before its Welcome is committed (socket
 * lost, handshake timeout, protocol failure) fails closed.
 *
 * It is retryable only through the explicit user action that starts a new
 * attempt; nothing here schedules a retry, and consumption stays impossible.
 */
export function failFreshAttempt(
  state: RecoveryState,
  fence: TransactionFence,
): RecoveryState {
  if (state.phase !== "freshConnecting" || !isCurrentCallback(state, fence)) {
    return state;
  }
  return {
    ...state,
    phase: "rebuildFailed",
    transportState: "closed",
    finalTicketVerified: false,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
    txnTicket: null,
  };
}

/** T9/T10: retry inside the same batch, invalidating the old evidence. */
export function retryRecovery(state: RecoveryState, fence: TransactionFence): RecoveryState {
  if (
    (state.phase !== "rebuildFailed" && state.phase !== "awaitingConfirmation") ||
    !isCurrentCallback(state, fence)
  ) {
    return state;
  }
  return {
    ...state,
    phase: "rebuilding",
    attempt: state.attempt + 1,
    finalTicketVerified: false,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
    txnTicket: null,
  };
}

/** T11: confirmation opens exactly one Fresh connection; it proves no channel. */
export function confirmRecovery(
  state: RecoveryState,
  fence: TransactionFence,
): RecoveryState {
  const epoch = state.observedEpoch;
  if (!canConfirm(state, fence) || epoch === null) {
    return state;
  }
  return {
    ...state,
    phase: "freshConnecting",
    transportState: "closed",
    finalTicketVerified: false,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
    txnTicket: { batch: state.batch, attempt: state.attempt, epoch },
  };
}

/** F-15: user stop isolates the controller without deleting business state. */
export function stopRecovery(state: RecoveryState): RecoveryState {
  return {
    ...state,
    phase: "stopped",
    transportState: "closed",
    finalTicketVerified: false,
    pendingRecoveryTxn: false,
    freshChannels: "unverified",
    txnTicket: null,
  };
}
