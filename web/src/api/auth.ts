/**
 * The control-plane credential, held in exactly one place.
 *
 * The token is a shared secret: the engine refuses every non-exempt RPC and
 * every WebSocket handshake without it (ADR-0013). Keeping it in a single
 * module means there is one place to audit for "where does the secret live",
 * rather than a `sessionStorage` read scattered across transports.
 *
 * Why `sessionStorage` and not `localStorage`: the credential should not
 * outlive the tab. A stale token left in a shared browser profile is a worse
 * failure than the operator pasting it again. This is a local-first trade-off
 * and it is documented as one in SECURITY.md — any browser-held secret is
 * readable by same-origin script.
 *
 * The alternative, preferred for development, keeps the secret out of the page
 * entirely: the Vite dev proxy injects the header and the browser never holds a
 * token. Both paths are supported; this module simply returns nothing when no
 * token is stored, and every transport then behaves as an unauthenticated peer.
 */

/** Storage key. Namespaced so it cannot collide with unrelated app state. */
export const TOKEN_STORAGE_KEY = "quant.auth.token";

/**
 * In-memory fallback for when `sessionStorage` is unavailable or refuses.
 *
 * Two real cases: a browser that disables storage by policy, and the Node test
 * environment, which has no `sessionStorage` at all. Falling back to a module
 * variable keeps the token usable for the life of the page or process instead
 * of silently losing it — an authentication failure is much harder to diagnose
 * than "the credential lives in memory this session".
 *
 * `undefined` means "nothing stored"; `null` means "storage works, nothing
 * here" — the distinction lets a clear actually clear.
 */
let memoryToken: string | undefined;

/** The working storage, or `undefined` when the browser refuses it. */
function store(): Storage | undefined {
  try {
    return globalThis.sessionStorage ?? undefined;
  } catch {
    // Access itself can throw when disabled by policy.
    return undefined;
  }
}

/**
 * Returns the stored token, or `undefined` when none is configured.
 *
 * An empty string is normalised to `undefined`: a blank value is a mistake in
 * the UI, not a credential, and passing it on would turn "not configured" into
 * "configured with the empty string" — which reads as an authentication
 * failure rather than as the setup problem it is.
 */
export function loadToken(): string | undefined {
  try {
    const raw = store()?.getItem(TOKEN_STORAGE_KEY) ?? memoryToken;
    const trimmed = raw?.trim();
    return trimmed ? trimmed : undefined;
  } catch {
    // A read that throws is "no token", not a crash on module import.
    return memoryToken?.trim() || undefined;
  }
}

/** Stores a token, or clears it when given nothing. */
export function saveToken(token: string | undefined): void {
  const trimmed = token?.trim();
  memoryToken = trimmed ? trimmed : undefined;
  try {
    const backing = store();
    if (!backing) {
      return;
    }
    if (trimmed) {
      backing.setItem(TOKEN_STORAGE_KEY, trimmed);
    } else {
      backing.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // The memory copy, set above, is the fallback: a browser that refuses
    // storage must not take the UI down with it.
  }
}

/**
 * Hex-encodes a token for the WebSocket subprotocol.
 *
 * The subprotocol must be an RFC 7230 `token`, whose `tchar` set excludes `=`,
 * `+`, `/` and `"` — so a base64 or raw secret would be an invalid subprotocol
 * that a strict client refuses to send. Hex is pure `[0-9a-f]`.
 *
 * `TextEncoder` rather than `btoa` so a non-ASCII token (a passphrase, say)
 * encodes to UTF-8 bytes instead of throwing.
 */
export function hexEncode(token: string): string {
  const bytes = new TextEncoder().encode(token);
  let out = "";
  for (const byte of bytes) {
    out += byte.toString(16).padStart(2, "0");
  }
  return out;
}

/** Subprotocol offering the token; the matching constant is in `pushChannel`. */
export const TOKEN_PROTOCOL_PREFIX = "quant.token.";
