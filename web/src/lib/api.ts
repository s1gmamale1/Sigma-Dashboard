/**
 * Transport for the Sigma platform API.
 *
 * ADR 0003: browsers authenticate with a server-side session carried in an
 * HttpOnly `sigma_session` cookie. Nothing here reads or writes localStorage or
 * sessionStorage, and no Authorization header ever leaves this module — an
 * unusable bearer header is answered with 401 by the backend, so we strip it.
 * State-changing verbs carry `X-CSRF-Token`, read from the JS-readable
 * `sigma_csrf` cookie and falling back to the token login handed us in memory.
 */
import type { ApiEnvelope, ApiMeta } from "./types";

/** Cookie the backend sets alongside the HttpOnly session cookie. */
export const CSRF_COOKIE_NAME = "sigma_csrf";
/** Header the backend expects on every state-changing request. */
export const CSRF_HEADER_NAME = "X-CSRF-Token";
/**
 * Response header the backend puts on a refusal that is about the *account* and
 * not the area: today the one value below, set on the 403 raised while a
 * password change is pending. It travels on the status line's headers, so the
 * app can act on it without reading — or waiting for — the body.
 */
export const AUTH_STATE_HEADER_NAME = "X-Sigma-Auth-State";
export const PASSWORD_CHANGE_REQUIRED_STATE = "password-change-required";

const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId?: string;
  readonly details?: Record<string, unknown>;
  /** Raw FastAPI `detail` string, when the response used that shape. */
  readonly rawDetail?: string;
  /** `X-Sigma-Auth-State` as it arrived, when the response carried one. */
  readonly authState?: string;

  constructor(
    message: string,
    init: {
      status: number;
      code: string;
      requestId?: string;
      details?: Record<string, unknown>;
      rawDetail?: string;
      authState?: string;
    },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.requestId = init.requestId;
    this.details = init.details;
    this.rawDetail = init.rawDetail;
    this.authState = init.authState;
  }
}

/**
 * The refusal that means "this account owes a password change", recognised from
 * the status line and its headers alone — never from the body, which a W3 read
 * refusal does not wait for. Other 403s are area concealment and keep their
 * existing treatment.
 */
export function isPasswordChangeRequired(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 403 &&
    error.authState?.trim().toLowerCase() === PASSWORD_CHANGE_REQUIRED_STATE
  );
}

/* -------------------------------------------------------------------------- */
/* CSRF token                                                                  */
/* -------------------------------------------------------------------------- */

let inMemoryCsrfToken: string | null = null;

/** Store the `csrf_token` returned by login. Memory only — never storage. */
export function setCsrfToken(token: string | null): void {
  inMemoryCsrfToken = token && token.length > 0 ? token : null;
}

export function getCsrfToken(): string | null {
  return inMemoryCsrfToken;
}

/**
 * Read `sigma_csrf` out of a cookie string, defaulting to `document.cookie`.
 * Returns null when the cookie is absent or empty.
 */
export function readCsrfCookie(cookieString?: string): string | null {
  const raw =
    cookieString ?? (typeof document === "undefined" ? "" : document.cookie);
  if (!raw) return null;

  for (const part of raw.split(";")) {
    const separator = part.indexOf("=");
    if (separator === -1) continue;
    const name = part.slice(0, separator).trim();
    if (name !== CSRF_COOKIE_NAME) continue;
    const value = part.slice(separator + 1).trim();
    if (!value) return null;
    try {
      return decodeURIComponent(value) || null;
    } catch {
      return value;
    }
  }
  return null;
}

/** Cookie first (the server may have rotated it), in-memory login token next. */
function resolveCsrfToken(): string | null {
  return readCsrfCookie() ?? getCsrfToken();
}

/* -------------------------------------------------------------------------- */
/* Error parsing                                                               */
/* -------------------------------------------------------------------------- */

const CODE_BY_STATUS: Record<number, string> = {
  0: "network_error",
  400: "bad_request",
  401: "unauthenticated",
  403: "forbidden",
  404: "not_found",
  409: "conflict",
  422: "unprocessable_entity",
  429: "rate_limited",
  500: "server_error",
  502: "bad_gateway",
  503: "service_unavailable",
  504: "gateway_timeout",
};

function codeForStatus(status: number): string {
  return CODE_BY_STATUS[status] ?? (status >= 500 ? "server_error" : "api_error");
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

/**
 * A 2xx that is not JSON is not a Sigma response. An absent content-type is
 * tolerated (unit-test mocks and some proxies omit it); a *present* one that
 * is not `application/json` or a `+json` suffix type is rejected, so an HTML
 * 200 from a proxy or SPA fallback can never be read as a successful call.
 */
function isJsonContentType(raw: string | null | undefined): boolean {
  if (!raw) return true;
  const type = raw.split(";")[0]?.trim().toLowerCase() ?? "";
  if (!type) return true;
  return type === "application/json" || type.endsWith("+json");
}

function malformedResponse(status: number, detail: string, requestId?: string): ApiError {
  return new ApiError("The server sent a response this app could not read.", {
    status,
    code: "malformed_response",
    requestId,
    rawDetail: detail,
  });
}

/**
 * Accepts every error shape the platform can emit without crashing:
 * `{ error: { code, message, details } }`, `{ error: "text" }`, FastAPI's
 * `{ detail: "text" }` or `{ detail: [...] }`, or no body at all.
 *
 * Exported for the one caller outside this module that reads a response body
 * itself: a documents download or export answers **bytes** on success, so it
 * cannot go through `apiFetch` — but a refused one answers the ordinary
 * `{data, meta, error}` envelope, and `error.code` is the whole message there
 * (`EXPORT_EMPTY` and `EXPORT_TOO_LARGE` are published nowhere else). A second
 * copy of this parsing beside that fetch is a copy that drifts.
 */
export function parseError(
  status: number,
  payload: unknown,
  requestId?: string,
  authState?: string,
): ApiError {
  let code = codeForStatus(status);
  let message = "";
  let details: Record<string, unknown> | undefined;
  let rawDetail: string | undefined;

  if (isRecord(payload)) {
    const { error, detail, message: topMessage } = payload;

    if (isRecord(error)) {
      code = asString(error.code) ?? code;
      message = asString(error.message) ?? message;
      if (isRecord(error.details)) details = error.details;
    } else if (typeof error === "string" && error.length > 0) {
      message = error;
    }

    if (typeof detail === "string" && detail.length > 0) {
      rawDetail = detail;
      if (!message) message = detail;
    } else if (Array.isArray(detail)) {
      // FastAPI validation errors: keep the structure, not a crashy join.
      details = details ?? { detail };
      if (!message) message = "Request validation failed.";
    } else if (isRecord(detail)) {
      details = details ?? detail;
      rawDetail = asString(detail.message);
      if (!message) message = rawDetail ?? message;
    }

    if (!message) message = asString(topMessage) ?? "";
  }

  if (!message) message = `Request failed with status ${status}.`;

  return new ApiError(message, { status, code, requestId, details, rawDetail, authState });
}

/** Read `X-Sigma-Auth-State`, tolerating transports (and test doubles) with no
 * usable headers object. */
function readAuthState(response: Response): string | undefined {
  return asString(response.headers?.get?.(AUTH_STATE_HEADER_NAME.toLowerCase()));
}

/* -------------------------------------------------------------------------- */
/* Response headers                                                            */
/* -------------------------------------------------------------------------- */

/**
 * The read-only slice of the response headers a caller is handed back.
 *
 * The delivery routes put concurrency state on the status line — `ETag` is the
 * object's `version`, and a replayed idempotent write is marked with
 * `Idempotency-Replayed` — so a caller that has to build the next `If-Match`
 * needs the header, not only the body. Narrowed to `get` on purpose: nothing
 * outside this module may mutate a response, and the unit-test doubles across
 * this app build bare objects whose `headers` may be absent entirely.
 */
export interface ResponseHeaders {
  get(name: string): string | null;
}

const NO_HEADERS: ResponseHeaders = { get: () => null };

function readableHeaders(response: Response): ResponseHeaders {
  const headers = response.headers;
  if (!headers || typeof headers.get !== "function") return NO_HEADERS;
  return { get: (name: string) => headers.get(name) };
}

/**
 * `ETag` as the delivery contract publishes it — a quoted version — reduced to
 * the number inside, which is what `If-Match` is built from. A header that is
 * absent or not a quoted integer reads as null rather than as a version this
 * app invented: a write that then carries no `If-Match` is refused with 428 by
 * the server, which is the honest outcome.
 */
export function parseETagVersion(headers: ResponseHeaders | null | undefined): number | null {
  const raw = headers?.get("etag");
  if (typeof raw !== "string") return null;
  const match = /^(?:W\/)?"(\d+)"$/.exec(raw.trim());
  if (!match) return null;
  const version = Number(match[1]);
  return Number.isSafeInteger(version) && version >= 0 ? version : null;
}

/* -------------------------------------------------------------------------- */
/* Headers                                                                     */
/* -------------------------------------------------------------------------- */

function toHeaderRecord(init?: HeadersInit): Record<string, string> {
  const record: Record<string, string> = {};
  if (!init) return record;
  new Headers(init).forEach((value, key) => {
    record[key] = value;
  });
  return record;
}

/** Delete any Authorization header regardless of casing. ADR 0003: cookie only. */
function stripAuthorization(headers: Record<string, string>): void {
  for (const key of Object.keys(headers)) {
    if (key.toLowerCase() === "authorization") delete headers[key];
  }
}

function hasHeader(headers: Record<string, string>, name: string): boolean {
  const wanted = name.toLowerCase();
  return Object.keys(headers).some((key) => key.toLowerCase() === wanted);
}

/* -------------------------------------------------------------------------- */
/* apiFetch                                                                    */
/* -------------------------------------------------------------------------- */

export interface ApiFetchOptions extends RequestInit {
  /** Skip the CSRF header on a write (used only for endpoints that forbid it). */
  skipCsrf?: boolean;
  /**
   * Statuses to act on the moment the status line is known, without reading the
   * response body at all.
   *
   * Opt-in, and used only by the W3 read transport, which acts on 401, 403 and
   * 404 by status alone: a 403 or 404 buries that area's cached records, a 401
   * buries the whole namespace and asks for one session recheck, and none of
   * those decisions needs anything the body could add. The body behind a refusal
   * can stall — a hung proxy, a half-closed connection — and awaiting it left
   * the refused records on screen for as long as it took to never arrive.
   *
   * Every other caller (login, session, logout, Team) reads error bodies for
   * their `code`, `message` and FastAPI `detail`, so the default is to parse.
   */
  eagerErrorStatuses?: readonly number[];
}

/**
 * Let go of a body this call will never read, so the response does not hold its
 * connection open behind a status we already acted on. Never awaited and never
 * allowed to throw: the status is the answer, and a transport that cannot be
 * cancelled (already locked, already consumed, or not a real stream in a test)
 * may not take it away.
 */
function releaseBody(response: Response): void {
  try {
    void Promise.resolve(response.body?.cancel?.()).catch(() => {});
  } catch {
    /* Nothing to release. */
  }
}

/** Abort both headers and body waits, including transports that ignore the signal. */
async function withAbort<T>(operation: () => Promise<T>, signal?: AbortSignal | null): Promise<T> {
  if (!signal) return operation();
  signal.throwIfAborted();
  let onAbort!: () => void;
  const aborted = new Promise<never>((_resolve, reject) => {
    onAbort = () => reject(signal.reason);
    signal.addEventListener("abort", onAbort, { once: true });
  });
  try {
    return await Promise.race([operation(), aborted]);
  } finally {
    signal.removeEventListener("abort", onAbort);
  }
}

export async function apiFetch<T>(
  path: string,
  options: ApiFetchOptions = {},
): Promise<{ data: T; meta: ApiMeta; headers: ResponseHeaders }> {
  const {
    skipCsrf = false,
    eagerErrorStatuses,
    headers: headersInit,
    method,
    ...rest
  } = options;

  const verb = (method ?? "GET").toUpperCase();
  const headers = toHeaderRecord(headersInit);
  stripAuthorization(headers);

  if (!hasHeader(headers, "accept")) headers.Accept = "application/json";
  // Only a string body is assumed to be JSON. A raw binary body (the project
  // icon PUT sends `image/png` bytes, not multipart and not JSON) states its own
  // media type, and defaulting that to `application/json` would make the server
  // reject bytes it can decode.
  if (typeof rest.body === "string" && !hasHeader(headers, "content-type")) {
    headers["Content-Type"] = "application/json";
  }

  if (UNSAFE_METHODS.has(verb) && !skipCsrf) {
    const token = resolveCsrfToken();
    if (token) {
      for (const key of Object.keys(headers)) {
        if (key.toLowerCase() === CSRF_HEADER_NAME.toLowerCase()) delete headers[key];
      }
      headers[CSRF_HEADER_NAME] = token;
    }
  }

  let response: Response;
  try {
    response = await withAbort(
      () => fetch(path, {
        ...rest,
        method: verb,
        headers,
        // ADR 0003: the session cookie is the credential, so always send it.
        credentials: "include",
      }),
      rest.signal,
    );
  } catch (cause) {
    throw new ApiError(
      "Could not reach the Sigma API.",
      { status: 0, code: "network_error", rawDetail: cause instanceof Error ? cause.message : undefined },
    );
  }

  // Before the body: a status the caller opted to act on is already the whole
  // answer, and reading further could only delay it. The body nobody will read
  // is released rather than left pending behind the error we are about to throw.
  if (!response.ok && eagerErrorStatuses?.includes(response.status)) {
    releaseBody(response);
    throw parseError(
      response.status,
      null,
      asString(response.headers?.get?.("x-request-id")),
      // The one thing a refusal says that the status cannot: *why* the account,
      // rather than the area, was refused. It is on the headers already.
      readAuthState(response),
    );
  }

  let payload: unknown = null;
  let parsed = false;
  try {
    payload = await withAbort(() => response.json(), rest.signal);
    parsed = true;
  } catch (cause) {
    // Cancellation is not a malformed response, even after headers arrived.
    if (rest.signal?.aborted) throw cause;
    payload = null;
  }

  const envelope = isRecord(payload) ? (payload as unknown as ApiEnvelope<T>) : null;
  // Only for reading `request_id` off whatever arrived — the success path below
  // re-checks the shape before any of it is handed back to a caller.
  const looseMeta = envelope && isRecord(envelope.meta) ? (envelope.meta as ApiMeta) : null;
  const requestId =
    asString(looseMeta?.request_id) ?? response.headers?.get?.("x-request-id") ?? undefined;

  if (!response.ok) {
    // Error bodies stay forgiving: any shape (or none) still yields an ApiError.
    throw parseError(response.status, payload, requestId, readAuthState(response));
  }

  // Success is the strict path. Swallowing a parse failure here would turn an
  // HTML 200 page, a truncated body or a non-envelope payload into a silent
  // `{ data: null }` that callers read as "the request worked".
  const contentType = response.headers?.get?.("content-type") ?? null;
  if (!isJsonContentType(contentType)) {
    throw malformedResponse(response.status, `Expected JSON, got "${contentType}".`, requestId);
  }
  if (!parsed) {
    throw malformedResponse(response.status, "Response body was not valid JSON.", requestId);
  }
  if (!envelope) {
    throw malformedResponse(
      response.status,
      "Response body was not a JSON object.",
      requestId,
    );
  }
  if (!("data" in envelope)) {
    throw malformedResponse(
      response.status,
      'Response body is missing the "data" key of the { data, meta, error } envelope.',
      requestId,
    );
  }

  const { error } = envelope;
  if (error) {
    throw parseError(response.status, payload, requestId);
  }
  if (!("error" in envelope) || error !== null) {
    // The contract is `{ data, meta, error }` with an explicit `error: null` on
    // success. A missing key is not "no error": it is a body this app cannot
    // tell apart from a partial write or a non-Sigma 200, and a present-but-
    // falsy value (false, 0, "") is not a shape the contract allows either.
    throw malformedResponse(
      response.status,
      'Response body is missing an explicit "error": null on the { data, meta, error } envelope.',
      requestId,
    );
  }
  if (!("meta" in envelope) || !isRecord(envelope.meta)) {
    // `meta` is as mandatory as `data` and `error`: the backend's Envelope
    // declares `meta: dict[str, Any]` defaulting to `{}`, and `ok()` always
    // sends `meta or {}`, so every Sigma 2xx carries a `meta` *object*. A body
    // that omits it, or sends null / an array / a scalar, came from somewhere
    // else (a proxy, a partial write, another service) and must not be read as
    // a successful call — a logout, above all, where "success" revokes access.
    // Checked after the error branches so error responses stay forgiving.
    throw malformedResponse(
      response.status,
      'Response body is missing a "meta" object on the { data, meta, error } envelope.',
      requestId,
    );
  }

  return {
    data: envelope.data as T,
    meta: envelope.meta as ApiMeta,
    // Additive: existing callers destructure `data`/`meta` and are unaffected.
    headers: readableHeaders(response),
  };
}
