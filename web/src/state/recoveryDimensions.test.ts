import { describe, expect, it } from "vitest";

import { createRecoveryState } from "./recoveryController";
import {
  projectApplication,
  projectDimensions,
  projectTransport,
} from "./recoveryDimensions";

describe("B-6 three-dimensional projection", () => {
  it("keeps transport connected from implying application ready (C-02)", () => {
    const rebuilding = {
      ...createRecoveryState(),
      phase: "rebuilding" as const,
      transportState: "open" as const,
    };
    const dimensions = projectDimensions(rebuilding, "open", "complete");
    expect(dimensions.transport).toBe("connected");
    expect(dimensions.stream).toBe("complete");
    expect(dimensions.application).toBe("rebuilding");
  });

  it("keeps stream complete from implying application ready (C-03)", () => {
    const awaiting = {
      ...createRecoveryState(),
      phase: "awaitingConfirmation" as const,
      transportState: "open" as const,
    };
    const dimensions = projectDimensions(awaiting, "open", "complete");
    expect(dimensions.stream).toBe("complete");
    expect(dimensions.application).toBe("awaiting_confirmation");
  });

  it("maps every recovery phase to a distinct application verdict", () => {
    expect(projectApplication({ ...createRecoveryState(), phase: "steady" })).toBe("ready");
    expect(projectApplication({ ...createRecoveryState(), phase: "rebuilding" })).toBe("rebuilding");
    expect(projectApplication({ ...createRecoveryState(), phase: "freshConnecting" })).toBe("rebuilding");
    expect(projectApplication({ ...createRecoveryState(), phase: "awaitingConfirmation" })).toBe(
      "awaiting_confirmation",
    );
    expect(projectApplication({ ...createRecoveryState(), phase: "rebuildFailed" })).toBe("failed");
    expect(projectApplication({ ...createRecoveryState(), phase: "fatal" })).toBe("failed");
    expect(projectApplication({ ...createRecoveryState(), phase: "stopped" })).toBe("stopped");
    expect(projectApplication(createRecoveryState())).toBe("idle");
  });

  it("maps every transport state without inventing a connection", () => {
    expect(projectTransport("idle")).toBe("idle");
    expect(projectTransport("connecting")).toBe("connecting");
    expect(projectTransport("open")).toBe("connected");
    expect(projectTransport("recovering")).toBe("retrying");
    expect(projectTransport("reconnecting")).toBe("retrying");
    expect(projectTransport("resyncing")).toBe("retrying");
    expect(projectTransport("resync_required")).toBe("rejected");
    expect(projectTransport("closed")).toBe("closed");
    expect(projectTransport("failed")).toBe("failed");
  });
});
