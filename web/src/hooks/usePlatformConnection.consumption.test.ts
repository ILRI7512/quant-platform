// @vitest-environment happy-dom

/**
 * B-6 / D-34: the consumption settlement is ordered. A Gap observed before the
 * recovery snapshot became steady must start its resync before any pending
 * business frame is retried; otherwise resumeDrain would step over the hole
 * and apply the next event, advancing the applied prefix across it.
 */

import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { GapObservation, PushChannel, PushChannelOptions } from "../api/pushChannel";
import type {
  PushEvent,
  RecoveryState,
  StreamFence,
  TransactionFence,
  WelcomeObservation,
} from "../models";
import {
  settleRecoveryConsumption,
  usePlatformConnection,
  type PlatformConnectionOptions,
} from "./usePlatformConnection";

declare global {
  // React 19 only enables act() when this flag is set by the test harness.
  var IS_REACT_ACT_ENVIRONMENT: boolean;
}

const E1 = "epoch-alpha";

class FakeChannel {
  public currentStreamGen = 0;
  public currentStreamState = "unverified";
  public currentState = "idle";
  public options: PushChannelOptions | null = null;
  public resumeDrains = 0;
  public connects = 0;

  public connect(): void {
    this.connects += 1;
  }

  public close(): void {}

  public reset(): void {}

  public resumeConsumption(): void {}

  public resumeDrain(): void {
    this.resumeDrains += 1;
  }
}

function welcome(overrides: Partial<WelcomeObservation> = {}): WelcomeObservation {
  return {
    streamGen: 1,
    epoch: E1,
    resumeAfter: 0n,
    resyncRequired: false,
    channels: ["SYSTEM", "HEALTH", "LOG"],
    historyComplete: true,
    features: ["gap-frames"],
    ...overrides,
  };
}

function fence(streamGen: number, batch = 0, attempt = 0): TransactionFence {
  return { streamGen, batch, attempt };
}

function gap(afterSequence: bigint, lostCount = 1n): GapObservation {
  return { sequence: afterSequence + lostCount, afterSequence, lostCount };
}

const event = { kind: "log", entry: {} } as unknown as PushEvent;

interface Harness {
  readonly channel: FakeChannel;
  readonly options: PushChannelOptions;
  readonly root: Root;
  current(): { view: ReturnType<typeof usePlatformConnection>["view"] };
}

const roots: Root[] = [];

function render(): Harness {
  const channel = new FakeChannel();
  let captured: PushChannelOptions | null = null;
  let latest: ReturnType<typeof usePlatformConnection> | null = null;
  const options: PlatformConnectionOptions = {
    channelFactory: (channelOptions) => {
      captured = channelOptions;
      channel.options = channelOptions;
      return channel as unknown as PushChannel;
    },
  };
  function Probe() {
    latest = usePlatformConnection("", options);
    return null;
  }
  const container = document.createElement("div");
  const root = createRoot(container);
  roots.push(root);
  act(() => {
    root.render(createElement(Probe));
  });
  if (captured === null) {
    throw new Error("the hook did not construct its channel");
  }
  return {
    channel,
    options: captured,
    root,
    current: () => {
      if (latest === null) {
        throw new Error("the hook has not rendered");
      }
      return { view: latest.view };
    },
  };
}

function streamOpen(h: Harness, streamGen: number): void {
  act(() => {
    h.options.onStreamOpen?.({ streamGen });
    h.channel.currentStreamGen = streamGen;
  });
}

beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
});

afterEach(() => {
  for (const root of roots.splice(0)) {
    act(() => root.unmount());
  }
});

describe("B-6 / D-34 pending Gap settlement order", () => {
  it("T1 refuses a business event after a Gap while rebuilding", () => {
    const h = render();
    streamOpen(h, 1);
    act(() => {
      // resume_after > 0 forces a rebuild rather than a steady snapshot.
      h.options.onWelcome?.(welcome({ resumeAfter: 5n }), fence(1));
    });
    expect(h.current().view.recovery.phase).toBe("rebuilding");
    const rebuilding = h.current().view.recovery;
    act(() => {
      h.options.onGap?.(gap(2n), fence(1, rebuilding.batch, rebuilding.attempt));
    });
    let accepted = true;
    act(() => {
      accepted = (h.options.onEvent?.(event, { streamGen: 1 } as StreamFence) ?? false) === true;
    });
    expect(accepted).toBe(false);
    expect(h.current().view.recovery.phase).toBe("rebuilding");
    expect(h.channel.resumeDrains).toBe(0);
  });

  it("T2 processes a queued Gap before resumeDrain when steady is reached", () => {
    const h = render();
    streamOpen(h, 1);
    act(() => {
      h.options.onGap?.(gap(2n), fence(1));
    });
    let accepted = true;
    act(() => {
      // The initial Welcome proves a steady, consumable snapshot. In the same
      // tick, an event must still be refused because the queued hole is
      // unresolved; only the settlement may decide otherwise.
      h.options.onWelcome?.(welcome(), fence(1));
      accepted = (h.options.onEvent?.(event, { streamGen: 1 } as StreamFence) ?? false) === true;
    });
    expect(accepted).toBe(false);
    const recovery: RecoveryState = h.current().view.recovery;
    expect(recovery.phase).toBe("rebuilding");
    expect(recovery.batch).toBe(1);
    expect(h.channel.resumeDrains).toBe(0);
  });

  it("T3 discards a Gap from a superseded stream generation without blocking", () => {
    const h = render();
    streamOpen(h, 1);
    act(() => {
      h.options.onGap?.(gap(2n), fence(1));
    });
    act(() => {
      h.options.onWelcome?.(welcome({ streamGen: 2 }), fence(2));
      h.channel.currentStreamGen = 2;
    });
    const recovery = h.current().view.recovery;
    expect(recovery.phase).toBe("steady");
    expect(recovery.streamGen).toBe(2);
    expect(h.channel.resumeDrains).toBe(1);
  });

  it("T4 drains normally when no Gap is pending", () => {
    const h = render();
    streamOpen(h, 1);
    act(() => {
      h.options.onWelcome?.(welcome(), fence(1));
    });
    expect(h.current().view.recovery.phase).toBe("steady");
    expect(h.channel.resumeDrains).toBe(1);
  });

  it("T5 collapses duplicate observations into one recovery transaction", () => {
    const h = render();
    streamOpen(h, 1);
    act(() => {
      h.options.onGap?.(gap(2n), fence(1));
      h.options.onGap?.(gap(2n), fence(1));
      h.options.onWelcome?.(welcome(), fence(1));
    });
    const recovery = h.current().view.recovery;
    expect(recovery.phase).toBe("rebuilding");
    expect(recovery.batch).toBe(1);
    expect(h.channel.resumeDrains).toBe(0);
  });
});

describe("settleRecoveryConsumption", () => {
  it("never drains when a current-generation Gap is queued", () => {
    const drained: number[] = [];
    const recovery: RecoveryState = {
      phase: "steady",
      transportState: "open",
      businessState: { kind: "valid", epoch: E1, source: "memory", since: null, proof: null },
      integrity: { kind: "verified", epoch: E1, gaps: [], source: "welcome", recordedAtStreamGen: 1 },
      integrityHistory: [],
      integrityDiagnosticSnapshot: null,
      batch: 0,
      attempt: 1,
      gen: 0,
      streamGen: 1,
      observedEpoch: E1,
      epochVerified: true,
      finalTicketVerified: true,
      pendingRecoveryTxn: false,
      freshChannels: "verified",
      txnTicket: null,
    };
    const action = settleRecoveryConsumption({
      recovery,
      channel: {
        currentStreamGen: 1,
        resumeDrain: () => {
          drained.push(1);
        },
      },
      pendingGap: { streamGen: 1, gaps: [{ fromSequence: 3n, toSequence: 4n }] },
      publishRecovery: () => {},
      requestProbe: () => {},
      warn: () => {},
    });
    expect(action).toBe("gap_resync");
    expect(drained).toEqual([]);
  });
});
