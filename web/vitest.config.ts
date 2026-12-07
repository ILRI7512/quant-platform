import { defineConfig } from "vitest/config";

/**
 * Test configuration, kept out of `vite.config.ts` so the build config stays
 * free of test-only types.
 *
 * `node` environment: the unit tests drive the transport through injected
 * fakes (a fake scheduler and a fake socket), so they need no DOM.
 *
 * `src/api/live.test.ts` also runs here: it speaks real gRPC-Web and WebSocket
 * to a running engine rather than a fake, which needs no DOM either but does
 * need Node 22+ for a native `WebSocket`. It skips itself unless
 * `QUANT_ENGINE_URL` and `QUANT_PUSH_URL` are set, so a plain `npm test`
 * stays hermetic; `scripts/integration.*` sets both.
 */
export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
    reporters: ["default"],
  },
});
