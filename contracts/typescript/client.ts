/**
 * Thin typed client for the Sigma platform API.
 *
 * Hand-written on purpose — only the *types* are generated (`api.d.ts`). This file
 * carries the four things every platform caller would otherwise reimplement:
 *
 *  1. envelope unwrapping — `{data, meta, error}` in, `data` or a typed error out;
 *  2. `ETag` → `If-Match` threading, so an update always carries the version it read;
 *  3. `Idempotency-Key` generation, required on every create;
 *  4. a typed `error.code`, so callers branch on a code instead of matching messages.
 *
 * No runtime dependency beyond `fetch`.
 */

import type { paths } from "./api";

export type ApiPaths = paths;

/** Every stable `error.code` a delivery route can emit. Mirrors `DeliveryErrorCode`. */
export type DeliveryErrorCode =
  | "IF_MATCH_REQUIRED"
  | "IF_MATCH_INVALID"
  | "IDEMPOTENCY_KEY_REQUIRED"
  | "IDEMPOTENCY_KEY_INVALID"
  | "IDEMPOTENCY_KEY_REUSED"
  | "IDEMPOTENCY_IN_PROGRESS"
  | "VERSION_CONFLICT"
  | "SLUG_TAKEN"
  | "INVALID_TRANSITION"
  | "ALREADY_MEMBER"
  | "MEMBER_ROLE_NOT_ELIGIBLE"
  | "LAST_MANAGER"
  | "MEMBER_HAS_TASKS"
  | "MILESTONE_TITLE_TAKEN"
  | "MILESTONE_NOT_EMPTY"
  | "ASSIGNEE_NOT_MEMBER"
  | "FIELD_NOT_PERMITTED"
  | "WEIGHT_INVALID"
  | "WEIGHT_IMMUTABLE"
  | "SCOPE_UNCHANGED"
  | "CANNOT_UNCOMMIT_ACCEPTED"
  | "BASELINE_UNCHANGED"
  | "SELF_ACCEPTANCE_FORBIDDEN"
  | "TASK_NOT_IN_REVIEW"
  | "PROJECT_ALREADY_LINKED"
  | "REPO_ALREADY_LINKED"
  | "USER_HAS_DELIVERY_HISTORY"
  | "WRITE_CONFLICT_RETRY";

/** Generic refusals keep `HTTP_ERROR` deliberately: an unauthorized response must not
 *  reveal anything through its code either. */
export type ApiErrorCode = DeliveryErrorCode | "HTTP_ERROR" | "VALIDATION_ERROR" | "INTERNAL_ERROR";

export interface Envelope<T> {
  data: T | null;
  meta: Record<string, unknown>;
  error: { code: ApiErrorCode; message: string; details: Record<string, unknown> } | null;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: ApiErrorCode,
    message: string,
    readonly details: Record<string, unknown> = {},
    /** Present on a 503 `WRITE_CONFLICT_RETRY`: seconds to wait before retrying. */
    readonly retryAfter?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }

  /** Lock contention, not a conflict: the request is valid and retrying should work. */
  get isRetryable(): boolean {
    return this.code === "WRITE_CONFLICT_RETRY";
  }

  /** The caller's `If-Match` was stale; re-read and retry with the new version. */
  get currentVersion(): number | undefined {
    const value = this.details.current_version;
    return typeof value === "number" ? value : undefined;
  }
}

export interface Result<T> {
  data: T;
  /** The quoted integer `version` to send back as `If-Match` on the next write. */
  etag?: string;
  /** True when the server replayed a stored response instead of acting again. */
  replayed: boolean;
}

/** The platform session sets a readable (non-HttpOnly) CSRF cookie beside the HttpOnly
 *  session cookie, and login also returns the token in its body. Unsafe methods must
 *  echo it back in `X-CSRF-Token` or the backend answers 403. */
export const CSRF_COOKIE = "sigma_csrf";
const UNSAFE_METHODS = new Set(["POST", "PATCH", "PUT", "DELETE"]);

export function csrfTokenFromCookie(cookieHeader?: string): string | undefined {
  const source = cookieHeader ?? (typeof document === "undefined" ? "" : document.cookie);
  for (const part of source.split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name === CSRF_COOKIE && value.length) return decodeURIComponent(value.join("="));
  }
  return undefined;
}

export interface RequestOptions {
  /** Overrides the cookie-derived token. Pass the one `POST /auth/login` returned when
   *  the cookie is not readable from this context (SSR, a non-browser runtime). */
  csrfToken?: string;
  /** The version this write is conditioned on — the `ETag` from the read. */
  ifMatch?: string | number;
  /** Required on creates. Omit and the client generates one. */
  idempotencyKey?: string;
  body?: unknown;
  signal?: AbortSignal;
}

/** A key is only safe to retry with if it is stable across attempts, so it is generated
 *  once per logical request, never per attempt. */
export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `idem-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

const CREATE_METHODS = new Set(["POST"]);

export class PlatformClient {
  constructor(
    private readonly baseUrl = "",
    private readonly fetchImpl: typeof fetch = fetch,
    /** Session CSRF token, when the cookie cannot be read from this context. */
    private csrfToken?: string,
  ) {}

  /** Remember the token `POST /api/v1/platform/auth/login` returned. */
  setCsrfToken(token: string | undefined): void {
    this.csrfToken = token;
  }

  async request<T>(method: string, path: string, options: RequestOptions = {}): Promise<Result<T>> {
    const headers: Record<string, string> = { Accept: "application/json" };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    if (options.ifMatch !== undefined) {
      // The server requires an exact quoted integer: `*` and weak validators are 400.
      const raw = String(options.ifMatch);
      headers["If-Match"] = raw.startsWith('"') ? raw : `"${raw}"`;
    }
    if (CREATE_METHODS.has(method)) {
      headers["Idempotency-Key"] = options.idempotencyKey ?? newIdempotencyKey();
    } else if (options.idempotencyKey) {
      // Optional on updates, and resolved *before* `If-Match`: a retry of a request that
      // already succeeded is legitimately holding the pre-write version.
      headers["Idempotency-Key"] = options.idempotencyKey;
    }
    if (UNSAFE_METHODS.has(method)) {
      // Cookie auth is the default below (`credentials: "include"`), and every unsafe
      // method under a cookie session is rejected with 403 without this header.
      const token = options.csrfToken ?? this.csrfToken ?? csrfTokenFromCookie();
      if (token) headers["X-CSRF-Token"] = token;
    }

    const response = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method,
      headers,
      credentials: "include",
      signal: options.signal,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });

    const envelope = (await response.json()) as Envelope<T>;
    if (!response.ok || envelope.error) {
      const error = envelope.error ?? { code: "HTTP_ERROR" as const, message: response.statusText, details: {} };
      const retryAfter = response.headers.get("Retry-After");
      throw new ApiError(
        response.status,
        error.code,
        error.message,
        error.details,
        retryAfter ? Number(retryAfter) : undefined,
      );
    }
    return {
      data: envelope.data as T,
      etag: response.headers.get("ETag") ?? undefined,
      replayed: response.headers.get("Idempotency-Replayed") === "true",
    };
  }

  get<T>(path: string, signal?: AbortSignal) {
    return this.request<T>("GET", path, { signal });
  }

  create<T>(path: string, body: unknown, idempotencyKey?: string, csrfToken?: string) {
    return this.request<T>("POST", path, { body, idempotencyKey, csrfToken });
  }

  update<T>(path: string, body: unknown, ifMatch: string | number, idempotencyKey?: string, csrfToken?: string) {
    return this.request<T>("PATCH", path, { body, ifMatch, idempotencyKey, csrfToken });
  }

  remove<T>(path: string, ifMatch: string | number, csrfToken?: string) {
    return this.request<T>("DELETE", path, { ifMatch, csrfToken });
  }
}
