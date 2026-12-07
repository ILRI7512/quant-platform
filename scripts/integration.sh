#!/usr/bin/env bash
#
# One-button integration run for M0.
#
# Boots a real engine process, runs the three test suites against it, then
# stops it. Nothing here mocks a transport: the point is to prove that Rust,
# Python and the browser's wire protocols actually talk to each other.
#
#     ./scripts/integration.sh              # full run
#     ./scripts/integration.sh --rust-only  # skip the other two suites
#
# Exit status is non-zero if any stage fails, so CI can gate on it directly.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CONFIG="${QUANT_CONFIG:-config/dev.toml}"
GRPC_PORT="${QUANT_GRPC_PORT:-50051}"
PUSH_PORT="${QUANT_PUSH_PORT:-50052}"
ENGINE_URL="http://127.0.0.1:${GRPC_PORT}"
PUSH_URL="ws://127.0.0.1:${PUSH_PORT}/ws"
LOG_FILE="${TMPDIR:-/tmp}/quant-engine-integration.log"

RUST_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --rust-only) RUST_ONLY=1 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

say() { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }
fail() { printf '\033[31mFAILED: %s\033[0m\n' "$*" >&2; exit 1; }

ENGINE_PID=""

cleanup() {
  if [[ -n "$ENGINE_PID" ]] && kill -0 "$ENGINE_PID" 2>/dev/null; then
    kill "$ENGINE_PID" 2>/dev/null || true
    wait "$ENGINE_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

# Waits until the engine answers on both ports, or fails after a timeout.
wait_for_engine() {
  local deadline=$((SECONDS + 60))
  while (( SECONDS < deadline )); do
    if [[ -n "$ENGINE_PID" ]] && ! kill -0 "$ENGINE_PID" 2>/dev/null; then
      echo "engine exited early; last log lines:" >&2
      tail -30 "$LOG_FILE" >&2 || true
      return 1
    fi
    # A gRPC endpoint returns 400/415 to a plain GET; any HTTP answer means the
    # listener is up, which is all this probe needs to know.
    if curl -s -o /dev/null --max-time 1 "$ENGINE_URL/" \
       && (exec 3<>"/dev/tcp/127.0.0.1/${PUSH_PORT}") 2>/dev/null; then
      return 0
    fi
    sleep 0.25
  done
  echo "engine did not become ready within 60s" >&2
  tail -30 "$LOG_FILE" >&2 || true
  return 1
}

# Starts the engine in the background and waits for readiness.
start_engine() {
  : > "$LOG_FILE"
  ./target/debug/quant-engine --config "$CONFIG" >>"$LOG_FILE" 2>&1 &
  ENGINE_PID=$!
  wait_for_engine || fail "engine failed to start"
}

# Stops the engine and waits for the port to be released.
stop_engine() {
  [[ -n "$ENGINE_PID" ]] || return 0
  kill "$ENGINE_PID" 2>/dev/null || true
  wait "$ENGINE_PID" 2>/dev/null || true
  ENGINE_PID=""
  sleep 0.5
}

say "Building Rust workspace"
cargo build --workspace

say "Rust unit and integration tests (no network)"
# The real-process suite is part of this run: it spawns its own engine children
# on ephemeral ports, so it neither needs nor disturbs the fixed ports below.
cargo test --workspace

if (( RUST_ONLY )); then
  say "Rust-only run complete"
  exit 0
fi

say "Starting engine"
start_engine
echo "engine pid $ENGINE_PID, log $LOG_FILE"

say "Python runtime against a live engine"
(
  cd python/quant_runtime
  QUANT_GRPC_ENDPOINT="127.0.0.1:${GRPC_PORT}" python -m pytest tests -q
) || fail "Python suite"

say "Web transports against a live engine"
(
  cd web
  QUANT_ENGINE_URL="$ENGINE_URL" QUANT_PUSH_URL="$PUSH_URL" npx vitest run
) || fail "Web suite"

# ---------------------------------------------------------------------------
# Crash and recovery
#
# A server that cannot be restarted cleanly leaves every browser holding a
# dead socket, so restart is an acceptance criterion rather than an
# operational nicety. This kills the process hard (no graceful shutdown) and
# checks that a fresh process serves again and that a client resuming from a
# pre-restart sequence is told to resynchronise instead of being silently
# trusted.
# ---------------------------------------------------------------------------
say "Server crash and recovery"
kill -9 "$ENGINE_PID" 2>/dev/null || true
wait "$ENGINE_PID" 2>/dev/null || true
ENGINE_PID=""

start_engine
echo "engine restarted as pid $ENGINE_PID"

curl -s -o /dev/null --max-time 2 "$ENGINE_URL/" \
  || fail "restarted engine does not answer"

(
  cd web
  QUANT_ENGINE_URL="$ENGINE_URL" QUANT_PUSH_URL="$PUSH_URL" \
    npx vitest run src/api/live.test.ts
) || fail "post-restart Web suite"

say "All integration stages passed"
