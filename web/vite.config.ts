import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/**
 * Dev-time wiring.
 *
 * The browser never talks to the engine directly: both the gRPC-Web endpoint
 * and the WebSocket are proxied through Vite. That keeps the engine's CORS
 * allow-list empty (its safe default) and means the origin the browser sees is
 * always the page's own — no `Access-Control-Allow-Origin: *` anywhere.
 */
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      // gRPC-Web: unary and server-streaming calls.
      "/quant.v1": {
        target: "http://127.0.0.1:50051",
        changeOrigin: false,
        ws: false,
      },
      // Push channel: live events, order state, logs.
      "/ws": {
        target: "ws://127.0.0.1:50052",
        ws: true,
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: true,
  },
});
