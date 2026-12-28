import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  apiFetch,
  CSRF_HEADER_NAME,
  getCsrfToken,
  readCsrfCookie,
  setCsrfToken,
} from "../lib/api";

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers(headers),
    json: async () => body,
  } as unknown as Response;
}

function clearCookies() {
  for (const part of document.cookie.split(";")) {
    const name = part.split("=")[0]?.trim();
    if (name) document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/`;
  }
}

function lastInit(): RequestInit {
  const calls = fetchMock.mock.calls;
  return calls[calls.length - 1][1] as RequestInit;
}

function lastHeaders(): Record<string, string> {
  return (lastInit().headers ?? {}) as Record<string, string>;
}

function headerValue(name: string): string | undefined {
  const headers = lastHeaders();
  const key = Object.keys(headers).find((k) => k.toLowerCase() === name.toLowerCase());
  return key ? headers[key] : undefined;
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockResolvedValue(jsonResponse(200, { data: { ok: true }, meta: {}, error: null }));
  vi.stubGlobal("fetch", fetchMock);
  clearCookies();
  setCsrfToken(null);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  clearCookies();
  setCsrfToken(null);
});

describe("readCsrfCookie", () => {
  it("reads sigma_csrf out of a cookie string", () => {
    expect(readCsrfCookie("foo=1; sigma_csrf=tok-123; bar=2")).toBe("tok-123");
  });

  it("returns null when the cookie is missing or empty", () => {
    expect(readCsrfCookie("foo=1")).toBeNull();
    expect(readCsrfCookie("sigma_csrf=")).toBeNull();
    expect(readCsrfCookie("")).toBeNull();
  });

  it("falls back to document.cookie", () => {
    document.cookie = "sigma_csrf=from-document";
    expect(readCsrfCookie()).toBe("from-document");
  });
});

describe("setCsrfToken / getCsrfToken", () => {
  it("keeps the token in memory only", () => {
    setCsrfToken("in-memory");
    expect(getCsrfToken()).toBe("in-memory");
    setCsrfToken(null);
    expect(getCsrfToken()).toBeNull();
  });
});

describe("apiFetch CSRF handling", () => {
  it.each(["POST", "PUT", "PATCH", "DELETE"])(
    "attaches X-CSRF-Token from the sigma_csrf cookie on %s",
    async (method) => {
      document.cookie = "sigma_csrf=cookie-token";
      await apiFetch("/api/v1/platform/widgets", { method, body: JSON.stringify({}) });
      expect(headerValue(CSRF_HEADER_NAME)).toBe("cookie-token");
    },
  );

  it("falls back to the in-memory token when no cookie is present", async () => {
    setCsrfToken("memory-token");
    await apiFetch("/api/v1/platform/auth/logout", { method: "POST" });
    expect(headerValue(CSRF_HEADER_NAME)).toBe("memory-token");
  });

  it("prefers the cookie over the in-memory token", async () => {
    setCsrfToken("memory-token");
    document.cookie = "sigma_csrf=cookie-token";
    await apiFetch("/api/v1/platform/auth/logout", { method: "POST" });
    expect(headerValue(CSRF_HEADER_NAME)).toBe("cookie-token");
  });

  it.each(["GET", "HEAD", "OPTIONS"])("omits X-CSRF-Token on %s", async (method) => {
    document.cookie = "sigma_csrf=cookie-token";
    await apiFetch("/api/v1/platform/auth/session", { method });
    expect(headerValue(CSRF_HEADER_NAME)).toBeUndefined();
  });

  it("omits X-CSRF-Token when skipCsrf is set", async () => {
    document.cookie = "sigma_csrf=cookie-token";
    await apiFetch("/api/v1/platform/auth/login", {
      method: "POST",
      body: "{}",
      skipCsrf: true,
    });
    expect(headerValue(CSRF_HEADER_NAME)).toBeUndefined();
  });
});

describe("apiFetch request shape", () => {
  it("never sends an Authorization header, even when the caller supplies one", async () => {
    document.cookie = "sigma_csrf=cookie-token";
    await apiFetch("/api/v1/platform/auth/session", {
      headers: { Authorization: "Bearer leaked-token", "X-Trace": "keep-me" },
    });
    expect(headerValue("authorization")).toBeUndefined();
    expect(headerValue("x-trace")).toBe("keep-me");
  });

  it("strips a lowercase authorization header too", async () => {
    await apiFetch("/api/v1/platform/auth/session", {
      headers: new Headers({ authorization: "Bearer leaked-token" }),
    });
    expect(headerValue("authorization")).toBeUndefined();
  });

  it('always sets credentials: "include"', async () => {
    await apiFetch("/api/v1/platform/auth/session");
    expect(lastInit().credentials).toBe("include");

    await apiFetch("/api/v1/platform/auth/logout", { method: "POST" });
    expect(lastInit().credentials).toBe("include");
  });

  it("sets a JSON content type when a body is sent", async () => {
    await apiFetch("/api/v1/platform/auth/login", { method: "POST", body: "{}" });
    expect(headerValue("content-type")).toBe("application/json");
  });
});

describe("apiFetch envelope unwrapping", () => {
  it("returns data and meta from the { data, meta, error } envelope", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(200, {
        data: { username: "leo", role: "admin" },
        meta: { request_id: "req-7" },
        error: null,
      }),
    );

    const result = await apiFetch<{ username: string; role: string }>(
      "/api/v1/platform/auth/session",
    );

    expect(result.data).toEqual({ username: "leo", role: "admin" });
    expect(result.meta).toEqual({ request_id: "req-7" });
  });

  it("returns an empty meta object unchanged", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { data: { ok: true }, meta: {}, error: null }));
    const result = await apiFetch<{ ok: boolean }>("/api/v1/platform/auth/session");
    expect(result.data).toEqual({ ok: true });
    expect(result.meta).toEqual({});
  });

  it("rejects a success envelope that omits meta", async () => {
    // The contract is `{ data, meta, error }` and the backend always sends a
    // `meta` object (`meta: dict = {}` on the Envelope model), so a body
    // without one is not a Sigma success response.
    fetchMock.mockResolvedValue(jsonResponse(200, { data: { ok: true }, error: null }));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("malformed_response");
  });

  it("throws when a 200 envelope carries an error", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(200, {
        data: null,
        meta: null,
        error: { code: "bad_state", message: "Session is stale." },
      }),
    );

    await expect(apiFetch("/api/v1/platform/auth/session")).rejects.toMatchObject({
      name: "ApiError",
      code: "bad_state",
      message: "Session is stale.",
    });
  });
});

describe("apiFetch error handling", () => {
  it("raises ApiError for a 403 missing-CSRF envelope", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        403,
        { data: null, meta: null, error: { code: "csrf_missing", message: "CSRF token missing." } },
        { "x-request-id": "req-403" },
      ),
    );

    const error = await apiFetch("/api/v1/platform/auth/logout", { method: "POST" }).catch(
      (caught) => caught,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(403);
    expect(error.code).toBe("csrf_missing");
    expect(error.requestId).toBe("req-403");
  });

  it("raises ApiError for a 429 rate limit", async () => {
    fetchMock.mockResolvedValue(jsonResponse(429, { detail: "Too many login attempts" }));

    const error = await apiFetch("/api/v1/platform/auth/login", {
      method: "POST",
      body: "{}",
    }).catch((caught) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(429);
    expect(error.code).toBe("rate_limited");
    expect(error.rawDetail).toBe("Too many login attempts");
  });

  it("raises ApiError for a 401", async () => {
    fetchMock.mockResolvedValue(jsonResponse(401, { detail: "Not authenticated" }));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(401);
    expect(error.code).toBe("unauthenticated");
  });

  it("parses a plain-string error field", async () => {
    fetchMock.mockResolvedValue(jsonResponse(400, { error: "Bad request" }));
    const error = await apiFetch("/api/v1/platform/x", { method: "POST" }).catch((c) => c);
    expect(error.message).toBe("Bad request");
    expect(error.code).toBe("bad_request");
  });

  it("survives an unparseable body", async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 500,
      headers: new Headers(),
      json: async () => {
        throw new SyntaxError("Unexpected token <");
      },
    } as unknown as Response);

    const error = await apiFetch("/api/v1/platform/x").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(500);
    expect(error.code).toBe("server_error");
  });

  it("survives a FastAPI validation detail array", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(422, { detail: [{ loc: ["body", "username"], msg: "field required" }] }),
    );
    const error = await apiFetch("/api/v1/platform/auth/login", {
      method: "POST",
      body: "{}",
    }).catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(422);
    expect(typeof error.message).toBe("string");
  });

  it("reports an unreachable backend as status 0 / network_error", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(0);
    expect(error.code).toBe("network_error");
  });
});

describe("browser storage", () => {
  it("never writes an auth token to localStorage or sessionStorage", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");

    fetchMock.mockResolvedValue(
      jsonResponse(200, {
        data: { username: "leo", csrf_token: "tok-1" },
        meta: {},
        error: null,
      }),
    );

    await apiFetch("/api/v1/platform/auth/login", {
      method: "POST",
      body: JSON.stringify({ username: "leo", password: "pw" }),
    });
    setCsrfToken("tok-1");
    await apiFetch("/api/v1/platform/auth/session");

    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});

describe("apiFetch malformed 2xx responses", () => {
  function unparseable(status: number, headers: Record<string, string> = {}) {
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: new Headers(headers),
      json: async () => {
        throw new SyntaxError("Unexpected token <");
      },
    } as unknown as Response;
  }

  it("throws instead of returning { data: null } for a 200 HTML page", async () => {
    fetchMock.mockResolvedValue(unparseable(200, { "content-type": "text/html; charset=utf-8" }));

    const error = await apiFetch("/api/v1/platform/auth/logout", { method: "POST" }).catch(
      (caught) => caught,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("malformed_response");
  });

  it("throws for a 200 with a JSON content type but an unparseable body", async () => {
    fetchMock.mockResolvedValue(unparseable(200, { "content-type": "application/json" }));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("malformed_response");
  });

  it.each(["text/html", "text/plain", "text/html; charset=utf-8", "application/octet-stream"])(
    "throws for a 200 whose content-type is %s even when the body parses",
    async (contentType) => {
      fetchMock.mockResolvedValue(
        jsonResponse(200, { data: { ok: true }, meta: {}, error: null }, {
          "content-type": contentType,
        }),
      );
      const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
      expect(error).toBeInstanceOf(ApiError);
      expect(error.code).toBe("malformed_response");
    },
  );

  it.each([
    ["an array", [1, 2, 3]],
    ["a bare string", "logged out"],
    ["null", null],
    ["an object with no data key", { logged_out: true }],
    ["an object with only meta", { meta: { request_id: "req-1" } }],
  ])("throws for a 200 whose body is %s", async (_label, body) => {
    fetchMock.mockResolvedValue(jsonResponse(200, body));
    const error = await apiFetch("/api/v1/platform/auth/logout", { method: "POST" }).catch(
      (caught) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("malformed_response");
  });

  it('rejects {"data":{"logged_out":true}} — a 2xx that omits "error" entirely', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(200, { data: { logged_out: true } }, { "content-type": "application/json" }),
    );

    const error = await apiFetch("/api/v1/platform/auth/logout", { method: "POST" }).catch(
      (caught) => caught,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("malformed_response");
    expect(error.status).toBe(200);
  });

  it.each([
    // `meta` is a valid object in each case, so the only defect under test is
    // the missing or falsy `error` key.
    ["omits error", { data: { ok: true }, meta: {} }],
    ["sends error: undefined", { data: { ok: true }, meta: {}, error: undefined }],
    ["sends error: false", { data: { ok: true }, meta: {}, error: false }],
    ["sends error: 0", { data: { ok: true }, meta: {}, error: 0 }],
    ["sends error: ''", { data: { ok: true }, meta: {}, error: "" }],
  ])("throws for a 200 whose envelope %s", async (_label, body) => {
    fetchMock.mockResolvedValue(jsonResponse(200, body));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("malformed_response");
  });

  it("accepts a 200 with no content-type header but a valid envelope", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { data: { ok: true }, meta: {}, error: null }));
    const result = await apiFetch<{ ok: boolean }>("/api/v1/platform/auth/session");
    expect(result.data).toEqual({ ok: true });
  });

  it.each(["application/json", "application/json; charset=utf-8", "application/vnd.sigma+json"])(
    "accepts a 200 sent as %s",
    async (contentType) => {
      fetchMock.mockResolvedValue(
        jsonResponse(200, { data: { ok: true }, meta: {}, error: null }, {
          "content-type": contentType,
        }),
      );
      const result = await apiFetch<{ ok: boolean }>("/api/v1/platform/auth/session");
      expect(result.data).toEqual({ ok: true });
    },
  );

  it("accepts the real logout envelope", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        200,
        { data: { logged_out: true }, meta: { request_id: "req-9" }, error: null },
        { "content-type": "application/json" },
      ),
    );
    const result = await apiFetch<{ logged_out: boolean }>("/api/v1/platform/auth/logout", {
      method: "POST",
    });
    expect(result.data).toEqual({ logged_out: true });
    expect(result.meta).toEqual({ request_id: "req-9" });
  });
});

describe("apiFetch strict meta validation", () => {
  /**
   * The envelope contract is `{ data, meta, error }` with `meta` an object:
   * the backend's `Envelope` model declares `meta: dict[str, Any]` defaulting
   * to `{}`, and `ok()` always passes `meta or {}`. A 2xx body whose `meta` is
   * missing, null, an array or a scalar therefore did not come from a Sigma
   * endpoint (a proxy, a partial write, a different service), so it must not
   * be read as a successful call.
   */
  const BAD_META: ReadonlyArray<[string, (data: unknown) => Record<string, unknown>]> = [
    ["omits meta", (data) => ({ data, error: null })],
    ["sends meta: null", (data) => ({ data, meta: null, error: null })],
    ["sends meta: 42", (data) => ({ data, meta: 42, error: null })],
    ["sends meta: []", (data) => ({ data, meta: [], error: null })],
    ["sends meta: a string", (data) => ({ data, meta: "req-1", error: null })],
    ["sends meta: true", (data) => ({ data, meta: true, error: null })],
  ];

  const AUTH_CALLS = [
    {
      label: "login",
      path: "/api/v1/platform/auth/login",
      init: { method: "POST", body: "{}", skipCsrf: true },
      data: { username: "leo", role: "admin", csrf_token: "tok-1" },
    },
    {
      label: "session",
      path: "/api/v1/platform/auth/session",
      init: {},
      data: { username: "leo", role: "admin" },
    },
    {
      label: "logout",
      path: "/api/v1/platform/auth/logout",
      init: { method: "POST" },
      data: { logged_out: true },
    },
  ] as const;

  for (const { label, path, init, data } of AUTH_CALLS) {
    it.each(BAD_META)(`rejects a 200 ${label} envelope that %s`, async (_caseLabel, build) => {
      fetchMock.mockResolvedValue(
        jsonResponse(200, build(data), { "content-type": "application/json" }),
      );

      const error = await apiFetch(path, init).catch((caught) => caught);

      expect(error).toBeInstanceOf(ApiError);
      expect(error.code).toBe("malformed_response");
      expect(error.status).toBe(200);
    });

    it(`accepts the real ${label} envelope, meta object and all`, async () => {
      fetchMock.mockResolvedValue(
        jsonResponse(
          200,
          { data, meta: { request_id: `req-${label}` }, error: null },
          { "content-type": "application/json" },
        ),
      );

      const result = await apiFetch(path, init);

      expect(result.data).toEqual(data);
      expect(result.meta).toEqual({ request_id: `req-${label}` });
    });
  }

  it("still reports a 4xx/5xx error whose envelope carries a malformed meta", async () => {
    // Error bodies stay forgiving: a broken `meta` must not mask the real code.
    fetchMock.mockResolvedValue(
      jsonResponse(500, {
        data: null,
        meta: 42,
        error: { code: "server_error", message: "Boom." },
      }),
    );

    const error = await apiFetch("/api/v1/platform/auth/logout", { method: "POST" }).catch(
      (caught) => caught,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(500);
    expect(error.code).toBe("server_error");
    expect(error.message).toBe("Boom.");
  });

  it("still reports a 200 envelope that carries an error, even with a malformed meta", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(200, {
        data: null,
        meta: [],
        error: { code: "bad_state", message: "Session is stale." },
      }),
    );

    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("bad_state");
    expect(error.message).toBe("Session is stale.");
  });

  it("still reports an error response with no body at all", async () => {
    fetchMock.mockResolvedValue(jsonResponse(401, null));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(401);
    expect(error.code).toBe("unauthenticated");
  });
});

describe("apiFetch review regressions", () => {
  it("overwrites caller-supplied lowercase x-csrf-token without creating duplicate headers", async () => {
    setCsrfToken("fresh-csrf-token");
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ data: { ok: true }, meta: {}, error: null }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/api/v1/platform/auth/logout", {
      method: "POST",
      headers: { "x-csrf-token": "stale-token" },
    });

    const sentHeaders = fetchMock.mock.calls[0][1].headers as Record<string, string>;
    const csrfKeys = Object.keys(sentHeaders).filter((k) => k.toLowerCase() === "x-csrf-token");
    expect(csrfKeys).toEqual(["X-CSRF-Token"]);
    expect(sentHeaders["X-CSRF-Token"]).toBe("fresh-csrf-token");
  });
});

/**
 * Codex Sigma Check: a 401, 403 or 404 is a complete answer by the time the
 * status line arrives, but the body behind it can stall — a hung proxy, a
 * half-closed connection — and `await response.json()` made the refusal wait on
 * a body that may never come. Callers that act on the status alone opt in; every
 * other caller still parses the error body for its code, message and detail.
 */
describe("apiFetch eagerErrorStatuses", () => {
  const EAGER = [401, 403, 404] as const;

  /** Headers arrived, the body never will. */
  function stalledResponse(status: number, headers: Record<string, string> = {}) {
    const cancel = vi.fn(async () => undefined);
    const response = {
      ok: status >= 200 && status < 300,
      status,
      headers: new Headers(headers),
      body: { cancel },
      json: () => new Promise<never>(() => {}),
      text: () => new Promise<never>(() => {}),
    } as unknown as Response;
    return { response, cancel };
  }

  /** Give the transport every microtask it could want, then look. */
  async function settle(promise: Promise<unknown>) {
    let outcome: "pending" | "resolved" | "rejected" = "pending";
    let value: unknown;
    promise.then(
      (v) => {
        outcome = "resolved";
        value = v;
      },
      (e) => {
        outcome = "rejected";
        value = e;
      },
    );
    await new Promise((resolve) => setTimeout(resolve, 0));
    return { outcome, value };
  }

  it.each(EAGER)("rejects on %i without waiting for the body", async (status) => {
    const { response } = stalledResponse(status, { "x-request-id": "req-stalled" });
    fetchMock.mockResolvedValue(response);

    const { outcome, value } = await settle(
      apiFetch("/api/v1/platform/home", { eagerErrorStatuses: EAGER }),
    );

    expect(outcome).toBe("rejected");
    expect(value).toBeInstanceOf(ApiError);
    expect((value as ApiError).status).toBe(status);
    expect((value as ApiError).requestId).toBe("req-stalled");
  });

  it.each([
    [401, "unauthenticated"],
    [403, "forbidden"],
    [404, "not_found"],
  ] as const)("codes a stalled %i as %s from the status alone", async (status, code) => {
    fetchMock.mockResolvedValue(stalledResponse(status).response);
    const error = await apiFetch("/api/v1/platform/home", {
      eagerErrorStatuses: EAGER,
    }).catch((caught) => caught);
    expect(error.code).toBe(code);
  });

  it.each(EAGER)("releases the unread %i body instead of leaking it", async (status) => {
    const { response, cancel } = stalledResponse(status);
    fetchMock.mockResolvedValue(response);

    await apiFetch("/api/v1/platform/home", { eagerErrorStatuses: EAGER }).catch(() => undefined);

    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it("never reads an eager status body, even one that would parse", async () => {
    const json = vi.fn(async () => ({
      data: null,
      meta: {},
      error: { code: "csrf_missing", message: "CSRF token missing." },
    }));
    fetchMock.mockResolvedValue({
      ok: false,
      status: 403,
      headers: new Headers(),
      json,
    } as unknown as Response);

    const error = await apiFetch("/api/v1/platform/home", {
      eagerErrorStatuses: EAGER,
    }).catch((caught) => caught);

    expect(json).not.toHaveBeenCalled();
    expect(error.status).toBe(403);
    expect(error.code).toBe("forbidden");
  });

  it("leaves statuses outside the list waiting on their body", async () => {
    fetchMock.mockResolvedValue(stalledResponse(500).response);
    const pending = apiFetch("/api/v1/platform/home", { eagerErrorStatuses: EAGER });
    const { outcome } = await settle(pending.catch(() => undefined));
    expect(outcome).toBe("pending");
  });

  it("does not disturb a 2xx", async () => {
    // `toMatchObject`, not `toEqual`: a successful call now also hands back a
    // read-only `headers` accessor, because the delivery routes publish `ETag`
    // and `Idempotency-Replayed` there. `data` and `meta` are unchanged.
    await expect(
      apiFetch("/api/v1/platform/home", { eagerErrorStatuses: EAGER }),
    ).resolves.toMatchObject({ data: { ok: true }, meta: {} });
    expect(lastInit()).not.toHaveProperty("eagerErrorStatuses");
  });

  it.each(EAGER)("still parses a %i error body for every other caller", async (status) => {
    fetchMock.mockResolvedValue(
      jsonResponse(status, {
        data: null,
        meta: null,
        error: { code: "csrf_missing", message: "CSRF token missing." },
      }),
    );

    // No opt-in: login, session, logout and Team keep the parsed code and message.
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);

    expect(error.status).toBe(status);
    expect(error.code).toBe("csrf_missing");
    expect(error.message).toBe("CSRF token missing.");
  });

  it("still parses a FastAPI detail on a 401 for every other caller", async () => {
    fetchMock.mockResolvedValue(jsonResponse(401, { detail: "Not authenticated" }));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error.code).toBe("unauthenticated");
    expect(error.rawDetail).toBe("Not authenticated");
    expect(error.message).toBe("Not authenticated");
  });
});
