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
 * The **route, method, path parameters, query parameters, request body and response data
 * are all checked against the generated `api.d.ts`** (W5): `path` is a union of the
 * generated route templates, `method` is narrowed to the methods that route actually
 * declares, `params` to that operation's path parameters, `query` to its declared query
 * parameters, `body` to its JSON request body, and the result to its success envelope's
 * `data`. A typo in a route, a `POST` to a read-only route, a missing path parameter or
 * an invented filter is a compile error, not a 404 at runtime —
 * `contracts/typecheck.sh` proves each of those still fails to compile and then *runs*
 * `client.runtime.ts` against a fake `fetch` to prove what goes on the wire.
 *
 * Two routes are not JSON: the project icon upload and download move raw image bytes.
 * They have their own methods (`putBinary`, `getBinary`), typed from the binary media
 * types the snapshot declares for them, because the envelope wrappers would otherwise
 * have to stringify or re-decode the image. Their *errors* are still the JSON envelope.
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

/** The same operation, reachable **without** first proving `M extends ApiMethod<P>`.
 *
 *  The binary helpers below need `put`/`get` on a route union that was already filtered
 *  to the routes declaring them, and `Extract<"put", ApiMethod<P>> extends ApiMethod<P>`
 *  is not something the checker will grant inside a generic. Every helper is therefore
 *  written against the *operation* type, with the route+method aliases on top. */
type OperationFor<P extends ApiRoute, M extends HttpMethod> = NonNullable<
  ApiPaths[P][M & keyof ApiPaths[P]]
>;

/** This operation's path parameters, or `never` when it takes none.
 *
 *  The nested `infer` matters: `openapi-typescript` writes the absent case as
 *  `path?: never`, and a single `extends { parameters: { path?: infer T } }` would
 *  then infer `unknown` and quietly make every parameter optional. */
type OpPathParams<Op> = Op extends { parameters: infer Params }
  ? Params extends { path?: infer T }
    ? (undefined extends T ? never : T)
    : never
  : never;

export type ApiPathParams<P extends ApiRoute, M extends ApiMethod<P>> = OpPathParams<
  Operation<P, M>
>;

/** This operation's query parameters, or `never` when it declares none.
 *
 *  Unlike `path`, `query` is written `query?: {...}` whenever *every* parameter is
 *  optional and `query: {...}` as soon as one is required — so the `undefined extends T`
 *  test that decides presence for a path cannot decide it here. `NonNullable` answers
 *  "are there any?" (the none case is `query?: never`, i.e. `undefined`), and
 *  `OpQueryRequired` separately answers "must the caller pass them?". */
type OpQueryParams<Op> = Op extends { parameters: infer Params }
  ? Params extends { query?: infer T }
    ? ([NonNullable<T>] extends [never] ? never : NonNullable<T>)
    : never
  : never;

/** True only when the operation has at least one *required* query parameter.
 *
 *  Not `undefined extends T`: TypeScript **strips** `undefined` when it infers from an
 *  optional property into an optional one, so that test answers "required" for a
 *  `query?: {...}` too and every list route would demand an argument. The question is
 *  whether the `query` *property itself* is optional, which is what `Pick` preserves —
 *  a type with no `query` at all can satisfy an optional property and cannot satisfy a
 *  required one. `Extract` keeps it well-formed for an operation with no `parameters.query`
 *  key at all, where `Pick<Params, never>` is empty and the answer is `false`. */
type OpQueryRequired<Op> = Op extends { parameters: infer Params }
  ? Record<string, never> extends Pick<Params, Extract<"query", keyof Params>>
    ? false
    : true
  : false;

export type ApiQueryParams<P extends ApiRoute, M extends ApiMethod<P>> = OpQueryParams<
  Operation<P, M>
>;

/** This operation's JSON request body, or `never` when it takes none. Same shape of
 *  conditional, for the same `requestBody?: never` reason. */
type OpRequestBody<Op> = Op extends { requestBody?: infer RB }
  ? RB extends { content: { "application/json": infer B } }
    ? B
    : never
  : never;

export type ApiRequestBody<P extends ApiRoute, M extends ApiMethod<P>> = OpRequestBody<
  Operation<P, M>
>;

/** The image media types this lane moves as raw bytes. `openapi-typescript` renders a
 *  `format: binary` string as `string`, which is not what a caller holds, so only the
 *  *presence* of these keys is read — the value type is deliberately ignored. */
export type BinaryMediaType = "image/png" | "image/jpeg" | "image/webp";

/** The binary media types the operation accepts as a request body (`never` if none). */
type OpBinaryRequestBody<Op> = Op extends { requestBody?: infer RB }
  ? RB extends { content: infer C }
    ? ([Extract<keyof C, BinaryMediaType>] extends [never]
        ? never
        : Extract<keyof C, BinaryMediaType>)
    : never
  : never;

/** The binary media types the operation serves on success (`never` if none). */
type OpBinaryResponse<Op> = Op extends { responses: infer R }
  ? R extends { 200: { content: infer C } }
    ? ([Extract<keyof C, BinaryMediaType>] extends [never]
        ? never
        : Extract<keyof C, BinaryMediaType>)
    : never
  : never;

export type ApiBinaryRequestBody<P extends ApiRoute, M extends ApiMethod<P>> =
  OpBinaryRequestBody<Operation<P, M>>;
export type ApiBinaryResponse<P extends ApiRoute, M extends ApiMethod<P>> = OpBinaryResponse<
  Operation<P, M>
>;

/** The routes that declare `M`, so a wrapper refuses a route it cannot be used on. */
export type ApiRoutesWith<M extends HttpMethod> = {
  [P in ApiRoute]: M extends ApiMethod<P> ? P : never;
}[ApiRoute];

/** The routes whose `PUT` takes raw image bytes, and whose `GET` serves them. Derived
 *  from the snapshot, so `putBinary`/`getBinary` cannot be aimed at a JSON route and a
 *  second binary route would be accepted without touching this file. */
export type ApiBinaryUploadRoute = {
  [P in ApiRoutesWith<"put">]: [OpBinaryRequestBody<OperationFor<P, "put">>] extends [never]
    ? never
    : P;
}[ApiRoutesWith<"put">];
export type ApiBinaryDownloadRoute = {
  [P in ApiRoutesWith<"get">]: [OpBinaryResponse<OperationFor<P, "get">>] extends [never]
    ? never
    : P;
}[ApiRoutesWith<"get">];

type OpSuccessEnvelope<Op> = Op extends { responses: infer R }
  ? R extends { 200: { content: { "application/json": infer E } } }
    ? E
    : R extends { 201: { content: { "application/json": infer E } } }
      ? E
      : never
  : never;

/** The unwrapped `data` this route returns on success, straight from the snapshot. */
type OpData<Op> = OpSuccessEnvelope<Op> extends { data?: infer D } ? NonNullable<D> : never;

export type ApiData<P extends ApiRoute, M extends ApiMethod<P>> = OpData<Operation<P, M>>;

/** `params` is required exactly when the route template has placeholders, `query` when
 *  the operation declares a required query parameter (and is *accepted* whenever it
 *  declares any), and `body` exactly when the operation declares one — so none of the
 *  three can be forgotten or invented. */
type ParamsOptionOf<Op> = [OpPathParams<Op>] extends [never]
  ? { params?: undefined }
  : { params: OpPathParams<Op> };
type QueryOptionOf<Op> = [OpQueryParams<Op>] extends [never]
  ? { query?: undefined }
  : OpQueryRequired<Op> extends true
    ? { query: OpQueryParams<Op> }
    : { query?: OpQueryParams<Op> };
type BodyOptionOf<Op> = [OpRequestBody<Op>] extends [never]
  ? { body?: undefined }
  : { body: OpRequestBody<Op> };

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
 * Render declared query parameters as a `?a=1&b=2` suffix, or `""` when there is
 * nothing to send.
 *
 * `undefined` is skipped because it means "not asked for", and so is `null`: every
 * optional filter on this API is a `None`-defaulted parameter, so *omitting* it is how
 * a caller spells null — sending `?status=null` would fail the route's own pattern with
 * a 422. Encoding is `URLSearchParams`', so a value can never inject a second parameter.
 */
export function buildQuery(query: Record<string, unknown> | undefined): string {
  if (query === undefined) return "";
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    // Repeated parameters, for any route that ever declares an array filter.
    if (Array.isArray(value)) {
      for (const item of value) {
        if (item !== undefined && item !== null) search.append(name, String(item));
      }
      continue;
    }
    search.append(name, String(value));
  }
  const rendered = search.toString();
  return rendered === "" ? "" : `?${rendered}`;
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

/** A fetched image: the bytes as served, never decoded or re-encoded by the client. */
export interface BinaryResult {
  data: Uint8Array;
  /** The served media type, e.g. `image/png`. */
  contentType: string;
  /** The project version the image belongs to, ready to be sent back as `If-Match`. */
  etag?: string;
}

/** What `putBinary` will put on the wire untouched. */
export type BinaryBody = ArrayBuffer | ArrayBufferView | Blob;

/** Build the typed error for a refusal. The envelope is optional because a non-envelope
 *  body (a proxy's 502, say) must still surface as an `ApiError`, not a parse crash. */
function apiErrorFrom(response: Response, envelope?: Envelope<unknown> | null): ApiError {
  const error = envelope?.error ?? {
    code: "HTTP_ERROR" as const,
    message: response.statusText,
    details: {},
  };
  const retryAfter = response.headers.get("Retry-After");
  return new ApiError(
    response.status,
    error.code,
    error.message,
    error.details,
    retryAfter ? Number(retryAfter) : undefined,
  );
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

type OptionsOf<Op> = CommonOptions & ParamsOptionOf<Op> & QueryOptionOf<Op> & BodyOptionOf<Op>;

export type RequestOptions<P extends ApiRoute, M extends ApiMethod<P>> = OptionsOf<
  Operation<P, M>
>;

/** `options` may be omitted only for a route that needs no params, no required query
 *  parameter and no body. */
type OptionsArgs<Op> = [OpPathParams<Op>] extends [never]
  ? [OpRequestBody<Op>] extends [never]
    ? OpQueryRequired<Op> extends true
      ? [options: OptionsOf<Op>]
      : [options?: OptionsOf<Op>]
    : [options: OptionsOf<Op>]
  : [options: OptionsOf<Op>];

type WrapperArgs<P extends ApiRoute, M extends HttpMethod> = M extends ApiMethod<P>
  ? OptionsArgs<Operation<P, M>>
  : never;

/** `putBinary`'s options: the same common fields, this route's path and query
 *  parameters, and the raw bytes in place of a JSON body. */
export type BinaryUploadOptions<P extends ApiBinaryUploadRoute> = CommonOptions &
  ParamsOptionOf<OperationFor<P, "put">> &
  QueryOptionOf<OperationFor<P, "put">> & {
    /** Sent verbatim: no JSON, no `multipart/form-data`, no copy. */
    body: BinaryBody;
    /** One of the media types the snapshot declares for this route. Defaults to
     *  `image/png`; the server re-encodes whatever it accepts to PNG anyway. */
    contentType?: OpBinaryRequestBody<OperationFor<P, "put">>;
  };

/** `getBinary`'s options. There is no body and no `Idempotency-Key` on a read. */
export type BinaryDownloadOptions<P extends ApiBinaryDownloadRoute> = Pick<
  CommonOptions,
  "signal"
> &
  ParamsOptionOf<OperationFor<P, "get">> &
  QueryOptionOf<OperationFor<P, "get">>;

/** A key is only safe to retry with if it is stable across attempts, so it is generated
 *  once per logical request, never per attempt. */
export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `idem-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

/** Methods whose routes declare `idempotency="required"` server-side: every create, and
 *  the lane's one `PUT` (the icon upload), which refuses a keyless request outright. */
const KEY_REQUIRED_METHODS = new Set(["POST", "PUT"]);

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

  /** Everything every request sends, so the JSON and the binary paths cannot drift on
   *  `If-Match` quoting, the idempotency key or CSRF. `contentType` is `undefined` for a
   *  request with no body at all. */
  private commonHeaders(
    verb: string,
    options: CommonOptions,
    contentType: string | undefined,
    accept: string,
  ): Record<string, string> {
    const headers: Record<string, string> = { Accept: accept };
    if (contentType !== undefined) headers["Content-Type"] = contentType;
    if (options.ifMatch !== undefined) {
      // The server requires an exact quoted integer: `*` and weak validators are 400.
      const raw = String(options.ifMatch);
      headers["If-Match"] = raw.startsWith('"') ? raw : `"${raw}"`;
    }
    if (KEY_REQUIRED_METHODS.has(verb)) {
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
    return headers;
  }

  /** `method` and `path` are checked against the snapshot, and so are `params`, `query`,
   *  `body` and the `data` this resolves to. */
  async request<P extends ApiRoute, M extends ApiMethod<P>>(
    method: M,
    path: P,
    ...rest: OptionsArgs<Operation<P, M>>
  ): Promise<Result<ApiData<P, M>>> {
    const options = (rest[0] ?? {}) as RequestOptions<P, M>;
    const verb = method.toUpperCase();
    const url =
      buildPath(path, options.params as Record<string, string | number> | undefined) +
      buildQuery(options.query as Record<string, unknown> | undefined);
    const headers = this.commonHeaders(
      verb,
      options,
      options.body === undefined ? undefined : "application/json",
      "application/json",
    );

    const response = await this.fetchImpl(`${this.baseUrl}${url}`, {
      method: verb,
      headers,
      credentials: "include",
      signal: options.signal,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });

    const envelope = (await response.json()) as Envelope<ApiData<P, M>>;
    if (!response.ok || envelope.error) throw apiErrorFrom(response, envelope);
    return {
      data: envelope.data as ApiData<P, M>,
      etag: response.headers.get("ETag") ?? undefined,
      replayed: response.headers.get("Idempotency-Replayed") === "true",
    };
  }

  /** Upload raw image bytes to a route whose `PUT` declares a binary body.
   *
   *  The bytes go on the wire untouched — `fetch` is handed the caller's buffer, not a
   *  string — and an `Idempotency-Key` is always sent because the route requires one
   *  (`idempotency="required"`): the body *is* the stored fingerprint, so the same key
   *  with different bytes is refused and the same key with the same bytes replays.
   *
   *  The success response is the ordinary JSON envelope, so the result is the same
   *  `Result<data>` every write returns. */
  async putBinary<P extends ApiBinaryUploadRoute>(
    path: P,
    options: BinaryUploadOptions<P>,
  ): Promise<Result<OpData<OperationFor<P, "put">>>> {
    const url =
      buildPath(path, options.params as Record<string, string | number> | undefined) +
      buildQuery(options.query as Record<string, unknown> | undefined);
    const headers = this.commonHeaders(
      "PUT",
      options,
      (options.contentType as string | undefined) ?? "image/png",
      "application/json",
    );

    const response = await this.fetchImpl(`${this.baseUrl}${url}`, {
      method: "PUT",
      headers,
      credentials: "include",
      signal: options.signal,
      body: options.body as BodyInit,
    });

    const envelope = (await response.json()) as Envelope<OpData<OperationFor<P, "put">>>;
    if (!response.ok || envelope.error) throw apiErrorFrom(response, envelope);
    return {
      data: envelope.data as OpData<OperationFor<P, "put">>,
      etag: response.headers.get("ETag") ?? undefined,
      replayed: response.headers.get("Idempotency-Replayed") === "true",
    };
  }

  /** Fetch a route whose `GET` serves raw image bytes.
   *
   *  Returns the bytes, never a decoded or re-encoded image. A refusal is still the JSON
   *  envelope — the server does not negotiate, it answers an image on success and the
   *  envelope on everything else — so errors on this route branch on `error.code` like
   *  every other route, and a body that is not an envelope at all still surfaces as an
   *  `ApiError` rather than a parse crash. */
  async getBinary<P extends ApiBinaryDownloadRoute>(
    path: P,
    options: BinaryDownloadOptions<P>,
  ): Promise<BinaryResult> {
    const url =
      buildPath(path, options.params as Record<string, string | number> | undefined) +
      buildQuery(options.query as Record<string, unknown> | undefined);

    const response = await this.fetchImpl(`${this.baseUrl}${url}`, {
      method: "GET",
      headers: { Accept: "image/*, application/json" },
      credentials: "include",
      signal: options.signal,
    });

    if (!response.ok) {
      let envelope: Envelope<unknown> | null = null;
      try {
        envelope = (await response.json()) as Envelope<unknown>;
      } catch {
        envelope = null;
      }
      throw apiErrorFrom(response, envelope);
    }
    return {
      data: new Uint8Array(await response.arrayBuffer()),
      contentType: response.headers.get("Content-Type") ?? "application/octet-stream",
      etag: response.headers.get("ETag") ?? undefined,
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
