import { describe, expect, it } from "vitest";

import { DEFAULT_BACKOFF, backoffDelay } from "./retry";
import { FakeClock } from "./testing";

describe("backoffDelay", () => {
  const noJitter = { ...DEFAULT_BACKOFF, jitterMs: 0 };

  it("starts at the configured initial delay", () => {
    expect(backoffDelay(1, noJitter)).toBe(250);
  });

  it("grows geometrically with each attempt", () => {
    expect(backoffDelay(2, noJitter)).toBe(500);
    expect(backoffDelay(3, noJitter)).toBe(1_000);
    expect(backoffDelay(4, noJitter)).toBe(2_000);
  });

  it("clamps at the ceiling rather than growing without bound", () => {
    // 250 * 2^20 is far past 30 s; the cap must hold, or a long outage would
    // turn into an unbounded sleep that never retries.
    expect(backoffDelay(21, noJitter)).toBe(30_000);
    expect(backoffDelay(200, noJitter)).toBe(30_000);
  });

  it("treats attempt zero and negatives as the first attempt", () => {
    expect(backoffDelay(0, noJitter)).toBe(250);
    expect(backoffDelay(-3, noJitter)).toBe(250);
  });

  it("adds jitter without ever going below the base delay", () => {
    const withJitter = { ...DEFAULT_BACKOFF, jitterMs: 100 };
    const values = Array.from({ length: 50 }, () => backoffDelay(1, withJitter));
    for (const value of values) {
      expect(value).toBeGreaterThanOrEqual(250);
      expect(value).toBeLessThanOrEqual(350);
    }
  });

  it("spreads clients apart so they do not reconnect in lockstep", () => {
    const withJitter = { ...DEFAULT_BACKOFF, jitterMs: 100 };
    const distinct = new Set(
      Array.from({ length: 20 }, (_, index) =>
        backoffDelay(1, withJitter, () => index / 20),
      ),
    );
    expect(distinct.size).toBeGreaterThan(1);
  });
});

describe("FakeClock", () => {
  it("runs a due timer exactly once when time reaches it", () => {
    const clock = new FakeClock();
    let fired = 0;
    clock.schedule(() => {
      fired += 1;
    }, 100);

    clock.advance(99);
    expect(fired).toBe(0);
    clock.advance(1);
    expect(fired).toBe(1);
    clock.advance(1_000);
    expect(fired).toBe(1);
  });

  it("cancels a timer through the returned handle", () => {
    const clock = new FakeClock();
    let fired = 0;
    const cancel = clock.schedule(() => {
      fired += 1;
    }, 100);
    cancel();
    clock.advance(1_000);
    expect(fired).toBe(0);
    expect(clock.pending).toBe(0);
  });

  it("runs a timer scheduled by a timer within the same advance", () => {
    const clock = new FakeClock();
    const order: string[] = [];
    clock.schedule(() => {
      order.push("first");
      clock.schedule(() => {
        order.push("second");
      }, 50);
    }, 100);
    clock.advance(200);
    expect(order).toEqual(["first", "second"]);
  });
});
