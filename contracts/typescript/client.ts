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
 * The **route, method, path parameters, request body and response data are all checked
 * against the generated `api.d.ts`** (W5): `path` is a union of the generated route
 * templates, `method` is narrowed to the methods that route actually declares, `params`
 * to that operation's path parameters, `body` to its JSON request body, and the result
 * to its success envelope's `data`. A typo in a route, a `POST` to a read-only route or
 * a missing path parameter is a compile error, not a 404 at runtime —
 * `contracts/typecheck.sh` proves each of those still fails to compile.
 *
 * No runtime dependency beyond `fetch`.
 */

import type { components, paths } from "./api";

export type ApiPaths = paths;

/** Every route template the server publishes, e.g. `/api/v1/platform/projects/{project_id}`. */
export type ApiRoute = keyof ApiPaths & string;

type HttpMethod = "get" | "post" | "put" | "patch" | "delete";

/** The methods *this* route declares.
 *
 *  `openapi-typescript` writes an undeclared method as `post?: never`, whose type is
 *  `undefined` — not `never` — so both have to be stripped or every route would accept
 *  every verb. `[X] extends [never]` rather than `X extends never`, because the naked
 *  form distributes and collapses to `never` for the declared ones too. */
export type ApiMethod<P extends ApiRoute> = {
  [M in HttpMethod]-?: [NonNullable<ApiPaths[P][M & keyof ApiPaths[P]]>] extends [never] ? never : M;
}[HttpMethod];

type Operation<P extends ApiRoute, M extends ApiMethod<P>> = ApiPaths[P][M & keyof ApiPaths[P]];

/** This operation's path parameters, or `never` when it takes none.
 *
 *  The nested `infer` matters: `openapi-typescript` writes the absent case as
 *  `path?: never`, and a single `extends { parameters: { path?: infer T } }` would
 *  then infer `unknown` and quietly make every parameter optional. */
export type ApiPathParams<P extends ApiRoute, M extends ApiMethod<P>> =
  Operation<P, M> extends { parameters: infer Params }
    ? Params extends { path?: infer T }
      ? (undefined extends T ? never : T)
      : never
    : never;

/** This operation's JSON request body, or `never` when it takes none. Same shape of
 *  conditional, for the same `requestBody?: never` reason. */
export type ApiRequestBody<P extends ApiRoute, M extends ApiMethod<P>> =
  Operation<P, M> extends { requestBody?: infer RB }
    ? RB extends { content: { "application/json": infer B } }
      ? B
      : never
    : never;

/** The routes that declare `M`, so a wrapper refuses a route it cannot be used on. */
export type ApiRoutesWith<M extends HttpMethod> = {
  [P in ApiRoute]: M extends ApiMethod<P> ? P : never;
}[ApiRoute];

type SuccessEnvelope<P extends ApiRoute, M extends ApiMethod<P>> =
  Operation<P, M> extends { responses: infer R }
    ? R extends { 200: { content: { "application/json": infer E } } }
      ? E
      : R extends { 201: { content: { "application/json": infer E } } }
        ? E
        : never
    : never;

/** The unwrapped `data` this route returns on success, straight from the snapshot. */
export type ApiData<P extends ApiRoute, M extends ApiMethod<P>> =
  SuccessEnvelope<P, M> extends { data?: infer D } ? NonNullable<D> : never;

/** `params` is required exactly when the route template has placeholders, and `body`
 *  exactly when the operation declares one — so neither can be forgotten or invented. */
type ParamsOption<P extends ApiRoute, M extends ApiMethod<P>> =
  [ApiPathParams<P, M>] extends [never] ? { params?: undefined } : { params: ApiPathParams<P, M> };
type BodyOption<P extends ApiRoute, M extends ApiMethod<P>> =
  [ApiRequestBody<P, M>] extends [never] ? { body?: undefined } : { body: ApiRequestBody<P, M> };

/** Substitute `{name}` placeholders; every value is encoded, so an id can never inject
 *  a path segment. A placeholder with no value is a programming error, not a request. */
export function buildPath(route: string, params: Record<string, string | number> = {}): string {
  return route.replace(/\{([^}]+)\}/g, (_match, name: string) => {
    const value = params[name];
    if (value === undefined || value === null) {
      throw new Error(`missing path parameter "${name}" for ${route}`);
    }
    return encodeURIComponent(String(value));
  });
}

/**
 * Every stable `error.code` a delivery route can emit.
 *
 * **Derived from the generated types, not retyped.** A hand-maintained copy of this
 * union is a second source of truth that drifts the moment the server adds a code;
 * this one is whatever `DeliveryErrorBody.code` says in the snapshot, so adding a code
 * server-side regenerates it here and a stale copy becomes a compile error.
 */
export type DeliveryErrorCode = components["schemas"]["DeliveryErrorBody"]["code"];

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

/** Everything that is the same for every route. `params` and `body` are added per
 *  route by `RequestOptions` below, with the types the snapshot declares for it. */
export interface CommonOptions {
  /** Overrides the cookie-derived token. Pass the one `POST /auth/login` returned when
   *  the cookie is not readable from this context (SSR, a non-browser runtime). */
  csrfToken?: string;
  /** The version this write is conditioned on — the `ETag` from the read. */
  ifMatch?: string | number;
  /** Required on creates. Omit and the client generates one. */
  idempotencyKey?: string;
  signal?: AbortSignal;
}

export type RequestOptions<P extends ApiRoute, M extends ApiMethod<P>> = CommonOptions &
  ParamsOption<P, M> &
  BodyOption<P, M>;

/** `options` is optional only for a route that needs neither params nor a body. */
type WrapperArgs<P extends ApiRoute, M extends HttpMethod> = M extends ApiMethod<P>
  ? [ApiPathParams<P, M>] extends [never]
    ? [ApiRequestBody<P, M>] extends [never]
      ? [options?: RequestOptions<P, M>]
      : [options: RequestOptions<P, M>]
    : [options: RequestOptions<P, M>]
  : never;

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

  /** `method` and `path` are checked against the snapshot, and so are `params`, `body`
   *  and the `data` this resolves to. */
  async request<P extends ApiRoute, M extends ApiMethod<P>>(
    method: M,
    path: P,
    ...rest: [ApiPathParams<P, M>] extends [never]
      ? [ApiRequestBody<P, M>] extends [never]
        ? [options?: RequestOptions<P, M>]
        : [options: RequestOptions<P, M>]
      : [options: RequestOptions<P, M>]
  ): Promise<Result<ApiData<P, M>>> {
    const options = (rest[0] ?? {}) as RequestOptions<P, M>;
    const verb = method.toUpperCase();
    const url = buildPath(path, options.params as Record<string, string | number> | undefined);
    const headers: Record<string, string> = { Accept: "application/json" };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    if (options.ifMatch !== undefined) {
      // The server requires an exact quoted integer: `*` and weak validators are 400.
      const raw = String(options.ifMatch);
      headers["If-Match"] = raw.startsWith('"') ? raw : `"${raw}"`;
    }
    if (CREATE_METHODS.has(verb)) {
      headers["Idempotency-Key"] = options.idempotencyKey ?? newIdempotencyKey();
    } else if (options.idempotencyKey) {
      // Optional on updates, and resolved *before* `If-Match`: a retry of a request that
      // already succeeded is legitimately holding the pre-write version.
      headers["Idempotency-Key"] = options.idempotencyKey;
    }
    if (UNSAFE_METHODS.has(verb)) {
      // Cookie auth is the default below (`credentials: "include"`), and every unsafe
      // method under a cookie session is rejected with 403 without this header.
      const token = options.csrfToken ?? this.csrfToken ?? csrfTokenFromCookie();
      if (token) headers["X-CSRF-Token"] = token;
    }

    const response = await this.fetchImpl(`${this.baseUrl}${url}`, {
      method: verb,
      headers,
      credentials: "include",
      signal: options.signal,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });

    const envelope = (await response.json()) as Envelope<ApiData<P, M>>;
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
      data: envelope.data as ApiData<P, M>,
      etag: response.headers.get("ETag") ?? undefined,
      replayed: response.headers.get("Idempotency-Replayed") === "true",
    };
  }

  /** The four convenience wrappers keep their old shape; only `path` and `options` are
   *  now tied to the snapshot, so each one refuses a route that does not declare its
   *  method. */
  get<P extends ApiRoutesWith<"get">>(path: P, ...rest: WrapperArgs<P, "get">) {
    return this.request("get" as Extract<"get", ApiMethod<P>>, path, ...(rest as [never]));
  }

  create<P extends ApiRoutesWith<"post">>(path: P, ...rest: WrapperArgs<P, "post">) {
    return this.request("post" as Extract<"post", ApiMethod<P>>, path, ...(rest as [never]));
  }

  update<P extends ApiRoutesWith<"patch">>(path: P, ...rest: WrapperArgs<P, "patch">) {
    return this.request("patch" as Extract<"patch", ApiMethod<P>>, path, ...(rest as [never]));
  }

  remove<P extends ApiRoutesWith<"delete">>(path: P, ...rest: WrapperArgs<P, "delete">) {
    return this.request("delete" as Extract<"delete", ApiMethod<P>>, path, ...(rest as [never]));
  }
}
