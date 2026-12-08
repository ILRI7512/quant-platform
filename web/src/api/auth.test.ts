/**
 * Credential plumbing on the Web client (ADR-0013).
 *
 * These cover the two things a browser can get wrong: storing the token, and
 * presenting it on a transport that has no header channel.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  TOKEN_PROTOCOL_PREFIX,
  TOKEN_STORAGE_KEY,
  hexEncode,
  loadToken,
  saveToken,
} from "./auth";
import { AUTH_HEADER, createTransport } from "./grpcWeb";
import { WS_PROTOCOL, socketProtocols } from "./pushChannel";

afterEach(() => {
  // `saveToken(undefined)` clears both the backing store and the in-memory
  // fallback, which is what keeps these tests independent in the Node runner
  // (where there is no `sessionStorage` at all).
  saveToken(undefined);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("token storage", () => {
  it("round-trips a token", () => {
    saveToken("s3cret-value");
    expect(loadToken()).toBe("s3cret-value");
  });

  it("writes through to sessionStorage when one is available", () => {
    // The browser is the real target; the memory fallback exists for browsers
    // that refuse it. Both are exercised here.
    const backing = new Map<string, string>();
    vi.stubGlobal("sessionStorage", {
      getItem: (key: string) => backing.get(key) ?? null,
      setItem: (key: string, value: string) => void backing.set(key, value),
      removeItem: (key: string) => void backing.delete(key),
      clear: () => backing.clear(),
    });
    saveToken("s3cret-value");
    expect(backing.get(TOKEN_STORAGE_KEY)).toBe("s3cret-value");
    expect(loadToken()).toBe("s3cret-value");
  });

  it("keeps working when storage refuses, instead of losing the token", () => {
    // A private-browsing mode makes sessionStorage throw. The credential must
    // stay usable for this session — losing it would surface as a confusing
    // authentication failure rather than as a storage quirk.
    const hostile = {
      getItem: () => {
        throw new Error("denied");
      },
      setItem: () => {
        throw new Error("denied");
      },
      removeItem: () => {
        throw new Error("denied");
      },
    };
    vi.stubGlobal("sessionStorage", hostile);
    expect(() => saveToken("still-usable")).not.toThrow();
    expect(loadToken()).toBe("still-usable");
  });

  it("treats a blank token as no token", () => {
    saveToken("   ");
    expect(loadToken()).toBeUndefined();
  });

  it("trims surrounding whitespace, which a paste always adds", () => {
    saveToken("  padded-token\n");
    expect(loadToken()).toBe("padded-token");
  });

  it("clears the stored token when given nothing", () => {
    saveToken("first");
    saveToken(undefined);
    expect(loadToken()).toBeUndefined();
  });
});

describe("subprotocol encoding", () => {
  it("hex-encodes the token so it is a valid RFC 7230 token", () => {
    // "a b" has a space; base64 of it would end in "=" which tchar forbids.
    expect(hexEncode("a b")).toBe("612062");
    for (const char of hexEncode("token with spaces/and+symbols=")) {
      expect(char).toMatch(/[0-9a-f]/u);
    }
  });

  it("encodes non-ASCII to UTF-8 bytes rather than throwing", () => {
    // A passphrase is allowed to be non-ASCII; btoa would throw here.
    expect(hexEncode("密钥")).toBe("e5af86e992a5");
  });

  it("offers the constant protocol plus the token when one is stored", () => {
    const protocols = socketProtocols("s3cret");
    expect(protocols[0]).toBe(WS_PROTOCOL);
    expect(protocols).toHaveLength(2);
    expect(protocols[1]).toBe(`${TOKEN_PROTOCOL_PREFIX}${hexEncode("s3cret")}`);
  });

  it("offers only the constant protocol when no token is stored", () => {
    // An empty offer would be a protocol-less handshake; a strict server may
    // reject that, so the constant is always present.
    expect(socketProtocols(undefined)).toEqual([WS_PROTOCOL]);
  });

  it("reads the stored token when none is passed explicitly", () => {
    saveToken("from-storage");
    expect(socketProtocols()).toContain(
      `${TOKEN_PROTOCOL_PREFIX}${hexEncode("from-storage")}`,
    );
  });
});

describe("gRPC-Web transport", () => {
  it("exposes the header the Rust engine reads", () => {
    expect(AUTH_HEADER).toBe("x-quant-token");
  });

  it("builds a transport whether or not a token is available", () => {
    // The transport itself must never throw: an unauthenticated client is a
    // valid state whose calls are refused by the server, not a construction
    // error that would leave the UI with no client at all.
    expect(() => createTransport()).not.toThrow();
    expect(() => createTransport({ token: "explicit" })).not.toThrow();
    expect(() => createTransport({ token: null })).not.toThrow();
  });

  it("sends the stored token on every request", async () => {
    saveToken("stored-token");
    const seen: (string | null)[] = [];
    const fetchStub = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      seen.push(headers.get(AUTH_HEADER));
      // An empty, well-formed gRPC-Web response is not needed: the call is
      // expected to fail decoding, and only the outgoing header matters here.
      return new Response(new Uint8Array(), {
        status: 200,
        headers: { "content-type": "application/grpc-web+proto" },
      });
    });
    vi.stubGlobal("fetch", fetchStub);

    const transport = createTransport({ baseUrl: "http://127.0.0.1:50051" });
    const { SystemService } = await import("../gen/quant/v1/system_pb");
    const { createClient } = await import("@connectrpc/connect");
    const client = createClient(SystemService, transport);
    await expect(client.ping({})).rejects.toBeDefined();

    expect(seen).toContain("stored-token");
  });

  it("sends no credential when the transport was built open", async () => {
    saveToken("must-not-be-sent");
    const seen: (string | null)[] = [];
    const fetchStub = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      seen.push(new Headers(init?.headers).get(AUTH_HEADER));
      return new Response(new Uint8Array(), {
        status: 200,
        headers: { "content-type": "application/grpc-web+proto" },
      });
    });
    vi.stubGlobal("fetch", fetchStub);

    const transport = createTransport({ baseUrl: "http://127.0.0.1:50051", token: null });
    const { SystemService } = await import("../gen/quant/v1/system_pb");
    const { createClient } = await import("@connectrpc/connect");
    const client = createClient(SystemService, transport);
    await expect(client.ping({})).rejects.toBeDefined();

    expect(seen).toContain(null);
    expect(seen).not.toContain("must-not-be-sent");
  });
});
