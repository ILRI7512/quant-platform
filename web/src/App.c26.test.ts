import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import type { ConnectionView } from "./hooks/usePlatformConnection";
import type { RecoveryState } from "./models";
import { createRecoveryState } from "./state/recoveryController";

const mocked = vi.hoisted(() => ({ view: {} as Record<string, unknown> }));

vi.mock("./hooks/usePlatformConnection", () => ({
  usePlatformConnection: () => ({
    view: mocked.view,
    actions: {
      refresh: () => undefined,
      runEcho: () => undefined,
      startStream: () => undefined,
      stopStream: () => undefined,
      reconnectPush: () => undefined,
      disconnectPush: () => undefined,
      resumeConsumption: () => undefined,
      retryRecovery: () => undefined,
    },
  }),
  summarizeComponents: () => ({ total: 0, serving: 0, degraded: 0, down: 0 }),
}));

import { App } from "./App";

function viewFor(recovery: RecoveryState): ConnectionView {
  return {
    server: null,
    handshake: null,
    health: null,
    echo: null,
    frames: [],
    pushState: "open",
    pushEvents: [],
    log: [],
    busy: false,
    error: null,
    resyncRequired: false,
    historyIncomplete: false,
    recovery,
    canConfirmRecovery: false,
    recoveryFailure: null,
    epochChange: null,
  };
}

function render(recovery: RecoveryState): string {
  mocked.view = viewFor(recovery) as unknown as Record<string, unknown>;
  return renderToStaticMarkup(createElement(App));
}

function rebuilding(overrides: Partial<RecoveryState> = {}): RecoveryState {
  return createRecoveryState({
    phase: "rebuilding",
    transportState: "closed",
    streamGen: 8,
    batch: 3,
    attempt: 1,
    observedEpoch: "epoch-old",
    epochVerified: true,
    pendingRecoveryTxn: true,
    freshChannels: "unverified",
    integrity: {
      kind: "verified",
      epoch: "epoch-old",
      gaps: [],
      source: "welcome",
      recordedAtStreamGen: 7,
    },
    ...overrides,
  });
}

describe("C-26 old business state is never presented as continuous", () => {
  it("labels a retained old-epoch business state as stale while rebuilding", () => {
    const markup = render(
      rebuilding({
        businessState: {
          kind: "stale",
          epoch: "epoch-old",
          source: "memory",
          since: null,
          proof: null,
        },
      }),
    );

    expect(markup).toContain("Rebuilding local state.");
    expect(markup).toContain("Stale — it belonged to epoch epoch-old");
    expect(markup).not.toContain("Valid for epoch");
    expect(markup).not.toContain("continuous");
  });

  it("does not upgrade an unknown business state into a usable one", () => {
    const markup = render(
      rebuilding({
        businessState: {
          kind: "unknown",
          epoch: null,
          source: "none",
          since: null,
          proof: null,
        },
      }),
    );

    expect(markup).toContain("Unknown — the client cannot prove it is usable");
    expect(markup).not.toContain("Valid for epoch");
  });
});
