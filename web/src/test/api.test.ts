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
  fetchMock.mockResolvedValue(jsonResponse(200, { data: { ok: true }, meta: null, error: null }));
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

  it("returns null meta when the envelope omits it", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { data: { ok: true }, error: null }));
    const result = await apiFetch<{ ok: boolean }>("/api/v1/platform/auth/session");
    expect(result.data).toEqual({ ok: true });
    expect(result.meta).toBeNull();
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
        meta: null,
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
        jsonResponse(200, { data: { ok: true }, meta: null, error: null }, {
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
    ["omits error", { data: { ok: true }, meta: null }],
    ["sends error: undefined", { data: { ok: true }, meta: null, error: undefined }],
    ["sends error: false", { data: { ok: true }, meta: null, error: false }],
    ["sends error: 0", { data: { ok: true }, meta: null, error: 0 }],
    ["sends error: ''", { data: { ok: true }, meta: null, error: "" }],
  ])("throws for a 200 whose envelope %s", async (_label, body) => {
    fetchMock.mockResolvedValue(jsonResponse(200, body));
    const error = await apiFetch("/api/v1/platform/auth/session").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("malformed_response");
  });

  it("accepts a 200 with no content-type header but a valid envelope", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { data: { ok: true }, error: null }));
    const result = await apiFetch<{ ok: boolean }>("/api/v1/platform/auth/session");
    expect(result.data).toEqual({ ok: true });
  });

  it.each(["application/json", "application/json; charset=utf-8", "application/vnd.sigma+json"])(
    "accepts a 200 sent as %s",
    async (contentType) => {
      fetchMock.mockResolvedValue(
        jsonResponse(200, { data: { ok: true }, meta: null, error: null }, {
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

describe("apiFetch review regressions", () => {
  it("overwrites caller-supplied lowercase x-csrf-token without creating duplicate headers", async () => {
    setCsrfToken("fresh-csrf-token");
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ data: { ok: true }, meta: null, error: null }), {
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
