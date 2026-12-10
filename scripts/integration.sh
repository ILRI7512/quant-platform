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
# Remember what the caller asked for. Dedicated stages below switch the
# configuration and must return to this value, not to a hard-coded default.
ORIGINAL_CONFIG="$CONFIG"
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
  # `npx vitest` bypasses the npm `pretest` hook, so on a fresh checkout the
  # generated protocol bindings do not exist yet and every test file fails to
  # resolve its imports. Generate them here, idempotently.
  node scripts/gen-proto.mjs --if-needed || fail "Web protocol generation"
  QUANT_ENGINE_URL="$ENGINE_URL" QUANT_PUSH_URL="$PUSH_URL" npx vitest run
) || fail "Web suite"

# ---------------------------------------------------------------------------
# Journal eviction and scope expansion (D-30-D C-27/C-28)
#
# A dedicated engine with a four-frame journal is the only deterministic way
# to force eviction. The normal engine is stopped first and the caller's
# configuration is restored afterwards, whether the stage passes or fails, so
# this test-only config cannot leak into the crash recovery or authentication
# stages below.
# ---------------------------------------------------------------------------
say "Web journal eviction and scope expansion"
stop_engine

CONFIG="config/journal-small.toml"
export QUANT_JOURNAL_TEST=1
start_engine
echo "journal-eviction engine pid $ENGINE_PID, log $LOG_FILE"

journal_status=0
(
  cd web
  QUANT_ENGINE_URL="$ENGINE_URL" QUANT_PUSH_URL="$PUSH_URL" \
    npx vitest run src/api/liveJournal.test.ts
) || journal_status=$?

unset QUANT_JOURNAL_TEST
stop_engine
CONFIG="$ORIGINAL_CONFIG"
if (( journal_status != 0 )); then
  fail "Web journal suite"
fi

start_engine
echo "restored the configured engine as pid $ENGINE_PID"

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

# ---------------------------------------------------------------------------
# Authentication
#
# A second engine, identical to the first except that the shared-secret gate is
# on. This is not a duplicate run: the question is whether a caller *without* a
# credential is refused and a caller *with* one is admitted, and only a process
# that has the gate enabled can answer it. The suites skip this block unless
# QUANT_AUTH_TOKEN is exported, so the open-policy stages above stay untouched.
# ---------------------------------------------------------------------------
say "Authentication gate (enforcing engine)"
stop_engine

AUTH_TOKEN="integration-test-token-0123456789"
export QUANT_AUTH_TOKEN="$AUTH_TOKEN"

# Restart on the same ports with the enforcing configuration. start_engine
# clears the log first, so a failure below shows this process's output only.
# NOTE: an env assignment does NOT reach inside a function; `start_engine`
# reads the global CONFIG, so the global has to change.
CONFIG="config/auth.toml"
start_engine
echo "authenticated engine pid $ENGINE_PID, log $LOG_FILE"

# A refusal must come from the gate, not from a listener that never came up.
# gRPC-Web reports the outcome in the `grpc-status` trailer/header while the
# HTTP status stays 200 (the envelope succeeded; the call did not), so asserting
# on the HTTP status here would pass a server that refused nobody.
# An empty body is *not* a valid gRPC-Web request: the protocol prefixes every
# message with a 5-byte header (1 flag + 4 big-endian length). Posting zero
# bytes gets as far as the server's decoder and dies there with INTERNAL (13),
# which would pass for a broken gate as readily as for a working one. Both
# probes therefore send a real, empty, uncompressed frame.
FRAME_FILE="$ROOT/target/quant-empty-frame.bin"
mkdir -p "$ROOT/target"
printf '\x00\x00\x00\x00\x00' > "$FRAME_FILE"
# curl here may be the native Windows build, which does not resolve MSYS paths
# such as /d/...; hand it a Windows path when the tool to do so exists.
if command -v cygpath >/dev/null 2>&1; then
  FRAME_FILE="$(cygpath -w "$FRAME_FILE")"
fi

# Reads the gRPC status of a call. A gRPC-Web call answers HTTP 200 even when
# it fails, so the status must be dug out of the envelope — and it lives in one
# of two places depending on the outcome:
#
#   * refused before the handler runs (our auth gate): the server emits a
#     trailers-only response, so `grpc-status` sits in the HTTP headers;
#   * succeeded: the headers carry no status, and the trailer block arrives as a
#     length-prefixed frame at the end of the body, after the message frame.
#
# Checking only the headers would read a working call as "no status", and
# checking only the body would read a refusal as "no status". Both are read and
# the body wins when present, because that one is the actual trailer.
probe_grpc_status() {
  local method="$1"
  shift
  local out status_file
  out="$(mktemp)"
  status_file="$(mktemp)"
  curl -s -D "$status_file" -o "$out" --max-time 2 \
    -X POST "$ENGINE_URL/quant.v1.system.SystemService/${method}" \
    -H 'content-type: application/grpc-web+proto' \
    -H 'x-grpc-web: 1' \
    "$@" --data-binary "@$FRAME_FILE" >/dev/null 2>&1 || true

  local from_body from_header
  # The trailer frame embeds literal `grpc-status: N` text (protocol trailer
  # encoding is unframed HTTP/1 header text inside one frame), so a byte scan is
  # exact and avoids writing a protobuf decoder into a shell script.
  from_body="$(tr -d '\r' < "$out" | grep -ao 'grpc-status: *[0-9]\+' | head -1 | grep -o '[0-9]\+$')"
  from_header="$(tr -d '\r' < "$status_file" | awk -F': ' 'tolower($1)=="grpc-status"{print $2}' | head -1)"
  rm -f "$out" "$status_file"

  if [[ -n "$from_body" ]]; then
    printf '%s\n' "$from_body"
  else
    printf '%s\n' "$from_header"
  fi
}

denied="$(probe_grpc_status GetHealth)"
[[ "$denied" == "16" ]] \
  || fail "an unauthenticated call should be refused with grpc-status 16, got ${denied:-none}"

allowed="$(probe_grpc_status GetHealth -H "x-quant-token: $AUTH_TOKEN")"
[[ "$allowed" == "0" ]] \
  || fail "a credentialed call should succeed with grpc-status 0, got ${allowed:-none}"

# The liveness probe stays open by design: a readiness check cannot hold a
# secret, so a policy that closed Ping would break every orchestrator.
alive="$(probe_grpc_status Ping)"
[[ "$alive" == "0" ]] \
  || fail "the exempt liveness probe should answer without a token, got ${alive:-none}"

(
  cd python/quant_runtime
  QUANT_GRPC_ENDPOINT="127.0.0.1:${GRPC_PORT}" python -m pytest tests -q -m integration
) || fail "Python authenticated suite"

(
  cd web
  QUANT_ENGINE_URL="$ENGINE_URL" QUANT_PUSH_URL="$PUSH_URL" \
    npx vitest run src/api/live.test.ts
) || fail "Web authenticated suite"

unset QUANT_AUTH_TOKEN
stop_engine
CONFIG="$ORIGINAL_CONFIG" start_engine
echo "restored the configured engine as pid $ENGINE_PID"

say "All integration stages passed"
