import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { RecoveryState, TransactionFence } from "../models";
import {
  applyProbeOutcome,
  beginRecovery,
  createRecoveryState,
  retryRecovery,
} from "../state/recoveryController";
import { ProbeRequestGate, applyProbeTicket } from "./usePlatformConnection";

const EPOCH = "epoch-alpha";

function steadyState(): RecoveryState {
  return createRecoveryState({
    phase: "steady",
    transportState: "open",
    streamGen: 7,
    observedEpoch: EPOCH,
    epochVerified: true,
    finalTicketVerified: true,
    freshChannels: "verified",
    businessState: { kind: "valid", epoch: EPOCH, source: "memory", since: null, proof: null },
    integrity: {
      kind: "verified",
      epoch: EPOCH,
      gaps: [],
      source: "welcome",
      recordedAtStreamGen: 7,
    },
  });
}

function fenceOf(state: RecoveryState): TransactionFence {
  return { streamGen: state.streamGen, batch: state.batch, attempt: state.attempt };
}

function rebuilding(): RecoveryState {
  return beginRecovery(steadyState());
}

/** A request whose completion the test releases explicitly. */
function deferred(): { promise: Promise<void>; resolve: () => void; reject: (reason: Error) => void } {
  let resolve!: () => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<void>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

/** Mirrors the hook: a deadline settles only through the request identity. */
function timeoutHandler(
  getState: () => RecoveryState,
  setState: (next: RecoveryState) => void,
  fired: TransactionFence[],
) {
  return (fence: TransactionFence): void => {
    fired.push(fence);
    setState(applyProbeOutcome(getState(), fence, "timeout"));
  };
}

describe("probe request identity isolation", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("P-01: a late success from the previous attempt cannot settle the new one", async () => {
    const gate = new ProbeRequestGate();
    let state = rebuilding();
    const fired: TransactionFence[] = [];
    const fenceA = fenceOf(state);
    const requestA = deferred();
    const ticketA = gate.start(
      fenceA,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );
    expect(ticketA).not.toBeNull();

    vi.advanceTimersByTime(1_000);
    expect(fired).toEqual([fenceA]);
    expect(state.phase).toBe("rebuildFailed");

    const retryFence = fenceOf(state);
    state = retryRecovery(state, retryFence);
    expect(state.phase).toBe("rebuilding");
    // beginRecovery starts at attempt 1; the explicit retry is attempt 2.
    expect(state.attempt).toBe(2);

    const fenceB = fenceOf(state);
    const ticketB = gate.start(
      fenceB,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );
    expect(ticketB).not.toBeNull();

    const before = state;
    requestA.resolve();
    const late = await requestA.promise.then(() => applyProbeTicket(gate, ticketA!, state, "success"));
    expect(late.settled).toBe(false);
    expect(late.state).toBe(before);
    expect(state).toBe(before);
    expect(gate.isCurrent(ticketB!)).toBe(true);
    expect(gate.currentFence()).toEqual(fenceB);

    // The old request must not have cleared the new request deadline.
    vi.advanceTimersByTime(999);
    expect(fired).toEqual([fenceA]);
    vi.advanceTimersByTime(1);
    expect(fired).toEqual([fenceA, fenceB]);
    expect(state.phase).toBe("rebuildFailed");
  });

  it("P-02: a late failure from the previous attempt cannot fail the new one", async () => {
    const gate = new ProbeRequestGate();
    let state = rebuilding();
    const fired: TransactionFence[] = [];
    const fenceA = fenceOf(state);
    const requestA = deferred();
    const ticketA = gate.start(
      fenceA,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );

    vi.advanceTimersByTime(1_000);
    state = retryRecovery(state, fenceOf(state));
    const fenceB = fenceOf(state);
    const ticketB = gate.start(
      fenceB,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );

    const before = state;
    requestA.reject(new Error("late failure"));
    let late: ReturnType<typeof applyProbeTicket> | null = null;
    try {
      await requestA.promise;
    } catch {
      late = applyProbeTicket(gate, ticketA!, state, "failure");
    }
    expect(late).not.toBeNull();
    expect(late!.settled).toBe(false);
    expect(late!.state).toBe(before);
    expect(state).toBe(before);
    expect(state.phase).toBe("rebuilding");
    expect(gate.isCurrent(ticketB!)).toBe(true);

    const current = applyProbeTicket(gate, ticketB!, state, "failure");
    expect(current.settled).toBe(true);
    expect(current.state.phase).toBe("rebuildFailed");
  });

  it("P-03: a superseded request inside the same attempt cannot settle its replacement", () => {
    const gate = new ProbeRequestGate();
    let state = rebuilding();
    const fired: TransactionFence[] = [];
    const fence = fenceOf(state);
    const probeA = gate.start(
      fence,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );
    const probeB = gate.start(
      fence,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );
    expect(probeA).not.toBeNull();
    expect(probeB).not.toBeNull();
    expect(probeB!.id).toBeGreaterThan(probeA!.id);

    const before = state;
    const late = applyProbeTicket(gate, probeA!, state, "success");
    expect(late.settled).toBe(false);
    expect(late.state).toBe(before);
    expect(gate.isCurrent(probeB!)).toBe(true);

    // Probe B still owns the only live deadline.
    vi.advanceTimersByTime(999);
    expect(fired).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(fired).toEqual([fence]);

    const replaced = gate.start(
      fence,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );
    const current = applyProbeTicket(gate, replaced!, state, "success");
    expect(current.settled).toBe(true);
    expect(gate.currentFence()).toBeNull();
    vi.advanceTimersByTime(5_000);
    expect(fired).toEqual([fence]);
  });

  it("P-04: an expired request deadline cannot fire against its replacement", () => {
    const gate = new ProbeRequestGate();
    let state = rebuilding();
    const fired: TransactionFence[] = [];
    const fenceA = fenceOf(state);
    const ticketA = gate.start(
      fenceA,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );

    vi.advanceTimersByTime(1_000);
    expect(fired).toEqual([fenceA]);
    expect(gate.isCurrent(ticketA!)).toBe(false);

    state = retryRecovery(state, fenceOf(state));
    const fenceB = fenceOf(state);
    const ticketB = gate.start(
      fenceB,
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );

    // Replaying the old expiry is a no-op and must not touch B.
    expect(gate.expire(ticketA!)).toBe(false);
    expect(gate.isCurrent(ticketB!)).toBe(true);
    expect(fired).toEqual([fenceA]);

    const before = state;
    vi.advanceTimersByTime(999);
    expect(fired).toEqual([fenceA]);
    expect(state).toBe(before);
  });

  it("P-05: a request settled after component disposal cannot change recovery state", async () => {
    const gate = new ProbeRequestGate();
    let state = rebuilding();
    const fired: TransactionFence[] = [];
    const request = deferred();
    const ticket = gate.start(
      fenceOf(state),
      1_000,
      timeoutHandler(() => state, (next) => { state = next; }, fired),
    );

    gate.dispose();
    const before = state;
    request.resolve();
    const late = await request.promise.then(() => applyProbeTicket(gate, ticket!, state, "success"));
    expect(late.settled).toBe(false);
    expect(late.state).toBe(before);
    expect(gate.start(fenceOf(state), 1_000, () => {})).toBeNull();

    vi.advanceTimersByTime(10_000);
    expect(fired).toEqual([]);
    expect(state).toBe(before);
  });

  it("resumes after a StrictMode disposal without reviving the old request", () => {
    const gate = new ProbeRequestGate();
    const state = rebuilding();
    const ticket = gate.start(fenceOf(state), 1_000, () => {});

    gate.dispose();
    gate.resume();

    expect(applyProbeTicket(gate, ticket!, state, "success").settled).toBe(false);
    expect(gate.start(fenceOf(state), 1_000, () => {})).not.toBeNull();
  });
});
