/**
 * The delivery (W5) data layer: typed transport, reads and the one write hook.
 *
 * Types come from the generated contract by path alias (`@contracts/api`,
 * `web/tsconfig.json`), never copied: `api.d.ts` is types-only, so every import
 * here is `import type` and erases at build time — Vite never resolves a module
 * outside `web/`. A delivery field that disappears from the contract is a
 * frontend type error, which is the point (plan §8.1).
 *
 * Transport stays `./api`: the cookie/CSRF behaviour, the `X-Sigma-Auth-State`
 * handling and the rule that no Authorization header leaves that module are
 * unchanged here. This file adds only what the delivery routes need on top —
 * `If-Match`, `Idempotency-Key`, `ETag` read back off the response, raw binary
 * bodies for the icon PUT, and a bounded deadline on every call.
 *
 * Concealment is the W3 machinery, reused rather than re-implemented: reads go
 * through `useScopedQuery` in the `"w5"` namespace, so a 401 buries every
 * delivery read, a 403/404 buries the projects area, a pending password change
 * routes away, and a session change clears the cache exactly as it does for W3.
 */
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";

import type {
  SchemaActionState,
  SchemaActivityList,
  SchemaDeliveryErrorBody,
  SchemaDeletedOut,
  SchemaIconDetail,
  SchemaIconUploaded,
  SchemaMemberCandidate,
  SchemaMemberCandidateList,
  SchemaMemberList,
  SchemaMemberOut,
  SchemaMilestoneCreate,
  SchemaMilestoneList,
  SchemaMilestoneOut,
  SchemaMilestonePatch,
  SchemaPortfolioActions,
  SchemaProgressOut,
  SchemaProjectActions,
  SchemaProjectDetail,
  SchemaProjectList,
  SchemaProjectPatch,
  SchemaProjectOut,
  SchemaProjectSummary,
  SchemaBackendAppPlatformDeliverySchemasProjectCreate,
  SchemaReviewItem,
  SchemaReviewList,
  SchemaScopeEventItem,
  SchemaTaskActions,
  SchemaTaskCreate,
  SchemaTaskDetail,
  SchemaTaskList,
  SchemaTaskOut,
  SchemaTaskPatch,
  SchemaTaskRefs,
} from "@contracts/api";
import { AUTH_STATE_HEADER_NAME, ApiError, apiFetch, isPasswordChangeRequired, parseETagVersion } from "./api";
import type { ApiMeta } from "./types";
import type { ReadNamespace } from "./readNamespaces";
import { readScope, useRefusalHandler, useScopedQuery } from "./w3Api";
import { useAuth } from "./auth";

/* -------------------------------------------------------------------------- */
/* Contract types, re-exported under screen-readable names                     */
/* -------------------------------------------------------------------------- */

export type ActionState = SchemaActionState;
export type DeliveryErrorCode = SchemaDeliveryErrorBody["code"];
export type PortfolioActions = SchemaPortfolioActions;
export type ProjectActions = SchemaProjectActions;
export type TaskActions = SchemaTaskActions;
export type ProjectSummary = SchemaProjectSummary;
export type ProjectList = SchemaProjectList;
export type ProjectDetail = SchemaProjectDetail;
export type ProgressOut = SchemaProgressOut;
export type MilestoneList = SchemaMilestoneList;
export type MilestoneOut = SchemaMilestoneOut;
export type ActivityList = SchemaActivityList;
export type ScopeEventItem = SchemaScopeEventItem;
export type MemberList = SchemaMemberList;
export type MemberOut = SchemaMemberOut;
export type MemberCandidate = SchemaMemberCandidate;
export type MemberCandidateList = SchemaMemberCandidateList;
export type TaskList = SchemaTaskList;
export type TaskRefs = SchemaTaskRefs;
export type TaskDetail = SchemaTaskDetail;
export type TaskOut = SchemaTaskOut;
export type TaskStatus = TaskRefs["status"];
export type ReviewList = SchemaReviewList;
export type ReviewItem = SchemaReviewItem;
export type IconDetail = SchemaIconDetail;
export type IconUploaded = SchemaIconUploaded;
export type DeletedOut = SchemaDeletedOut;
export type TaskCreate = SchemaTaskCreate;
export type TaskPatch = SchemaTaskPatch;
export type MilestoneCreate = SchemaMilestoneCreate;
export type MilestonePatch = SchemaMilestonePatch;
export type ProjectPatch = SchemaProjectPatch;
export type ProjectOut = SchemaProjectOut;
export type ProjectCreate = SchemaBackendAppPlatformDeliverySchemasProjectCreate;

/** The four board columns, in the order `order=board` returns them. */
export const TASK_STATUSES = ["todo", "in_progress", "in_review", "accepted"] as const;

/**
 * Is the server *still* offering this action?
 *
 * The one predicate every write surface in the area asks — the launching button,
 * the dialog it opens, the confirm handler, and the retry, which is the same
 * request once more. It lives here, beside `ActionState` and inside the module
 * that owns the write path, so `useDeliveryWrite` can refuse on it without the
 * library reaching up into a component: a gate only the components applied is a
 * gate each new surface has to remember, and four of them did not.
 *
 * "Still offering" and not merely "not hidden": `authorized: false` is an action
 * this visitor does not have, and `eligible: false` is one the server has
 * already refused — sending it would be a request we know the answer to.
 * `eligible: null` is "not decidable at read time", where the write itself is
 * the answer, so it counts as live. An absent state fails closed, which is also
 * the authority rule. `resolveAction` in the shared UI builds its three-way
 * visibility on top of this, so the button and the handler cannot disagree.
 */
export function isActionLive(state: ActionLike | undefined | null): boolean {
  return !!state && state.authorized && state.eligible !== false;
}

/**
 * An `ActionState` by shape rather than by generated name.
 *
 * The contract's `ActionState` types `reason` as a `DeliveryErrorCode`, which is
 * the enum the backend has *already* published — and W6's documents refusals
 * (`SELF_APPROVAL_FORBIDDEN`, `REVISION_NOT_LATEST`, the rest of plan §5.2) are
 * not in it yet, so a documents `allowed_actions` is the same three fields with
 * a wider `reason`. Everything that renders authority reads exactly those three
 * fields and treats the reason as an opaque code, so the predicate, the
 * resolver and `ActionButton` take the shape; `ActionState` and the documents
 * module's own are both assignable to it, and neither has to be converted.
 */
export interface ActionLike {
  authorized: boolean;
  eligible: boolean | null;
  reason: string | null;
}

/* -------------------------------------------------------------------------- */
/* Transport                                                                   */
/* -------------------------------------------------------------------------- */

const BASE = "/api/v1/platform";

/**
 * The statuses a delivery call acts on from the status line alone, without
 * waiting for the body behind it — the same set, and for the same reason, as the
 * W3 reads: a 403 or 404 is the generic concealment answer and a 401 ends the
 * session, and none of those decisions needs anything the body could add.
 *
 * Writes do **not** opt in: their 4xx bodies carry the `error.code` the screens
 * map to copy (`VERSION_CONFLICT`, `SELF_ACCEPTANCE_FORBIDDEN`, the 422 field
 * errors), so a write reads its body.
 */
const EAGER_REFUSAL_STATUSES = [401, 403, 404] as const;

/**
 * How long one delivery call may take in total — the response *and* its body.
 * React Query cannot time out a fetch nobody aborts, so without this a hung
 * proxy leaves a read pending forever and a write pending with an unknown
 * outcome.
 */
export const DELIVERY_TIMEOUT_MS = 15_000;

/**
 * What a call that ran out of time rejects with. Deliberately none of the
 * statuses that mean something — not 401/403/404, so it is never read as a
 * refusal and never buries a record, and not 0, because "we gave up" is not
 * "the API is unreachable". 408 is the neutral status the rest of this app
 * already treats as an uncertain outcome.
 */
function timedOut(path: string): ApiError {
  return new ApiError("The request took too long to answer.", {
    status: 408,
    code: "delivery_timeout",
    rawDetail: path,
  });
}

export interface DeliveryResponse<T> {
  data: T;
  /**
   * The envelope's own `meta`.
   *
   * Every delivery read answers `{data, meta, error}` and most routes put
   * nothing in `meta`, so this was dropped on the floor until W6: the documents
   * list and detail carry `meta.limits` (plan §5.0), which is where a client
   * reads the upload caps it pre-checks against. Typed `ApiMeta` rather than a
   * shape, because `Envelope.meta` is `dict[str, Any]` in the contract and
   * generates as an index signature — the documents module validates what it
   * reads out of it at runtime.
   */
  meta: ApiMeta;
  /** The object's `version`, read off `ETag`, or null when the route sends none. */
  version: number | null;
  /** The server replayed a stored idempotency receipt rather than writing again. */
  replayed: boolean;
}

interface CallOptions {
  method?: string;
  /** JSON request body; serialized here so no call site forgets the header. */
  json?: unknown;
  /** Raw bytes with their own media type — the icon PUT, which is not JSON. */
  binary?: { body: BodyInit; contentType: string };
  /**
   * A `multipart/form-data` body — the documents upload routes (plan §5.4).
   *
   * Deliberately *not* given a `Content-Type`: the boundary is the browser's to
   * choose, and naming the media type here would send a header whose boundary
   * does not match the body. `apiFetch` only defaults `Content-Type` for a
   * string body, so a `FormData` passes through untouched.
   */
  form?: FormData;
  /** The guarded object's version. Sent as a quoted `If-Match`. */
  ifMatch?: number | null;
  idempotencyKey?: string | null;
  signal?: AbortSignal;
  /** Container guard for the payload; throws `malformed_response` on a miss. */
  shape?: (data: unknown) => void;
}

/**
 * One delivery call, bounded. Our own controller is chained to the caller's so
 * React Query's unmount/cancel aborts keep their own reason: an unmount abort
 * is not a timeout, and only our deadline is re-raised as one.
 */
export async function call<T>(path: string, options: CallOptions = {}): Promise<DeliveryResponse<T>> {
  const { method = "GET", json, binary, form, ifMatch, idempotencyKey, signal, shape } = options;
  const controller = new AbortController();
  const forwardAbort = () => controller.abort(signal?.reason);
  signal?.throwIfAborted();
  signal?.addEventListener("abort", forwardAbort, { once: true });
  let expired = false;
  const deadline = setTimeout(() => {
    expired = true;
    controller.abort();
  }, DELIVERY_TIMEOUT_MS);

  const headers: Record<string, string> = {};
  // The quoted form the contract requires. `If-Match` guards the row the write
  // targets, which is not always the row it returns — the caller names the
  // version, because only the screen knows which object the route guards.
  if (typeof ifMatch === "number") headers["If-Match"] = `"${ifMatch}"`;
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  if (binary) headers["Content-Type"] = binary.contentType;

  try {
    const response = await apiFetch<T>(`${BASE}${path}`, {
      method,
      headers,
      body: form ?? (binary ? binary.body : json === undefined ? undefined : JSON.stringify(json)),
      signal: controller.signal,
      eagerErrorStatuses: method === "GET" ? EAGER_REFUSAL_STATUSES : undefined,
    });
    shape?.(response.data);
    return {
      data: response.data,
      meta: response.meta,
      version: parseETagVersion(response.headers),
      replayed: response.headers.get("idempotency-replayed") !== null,
    };
  } catch (error) {
    if (expired && !signal?.aborted) throw timedOut(path);
    throw error;
  } finally {
    clearTimeout(deadline);
    signal?.removeEventListener("abort", forwardAbort);
  }
}

/**
 * One delivery read whose body is bytes, bounded the same way `call` is.
 *
 * Written out rather than routed through `apiFetch` because that module's
 * success path is the `{data, meta, error}` envelope, and an image is not one.
 * Everything else is deliberately identical: `credentials: "include"` (ADR
 * 0003 — the cookie is the credential, and there is no signed URL for these
 * bytes), no Authorization header, one deadline over the response and the body
 * together, and a refusal raised as an `ApiError` with its status and its
 * `X-Sigma-Auth-State` so the caller can conceal and reconcile like any other.
 */
async function readBytes(path: string, signal?: AbortSignal): Promise<Blob> {
  const controller = new AbortController();
  const forwardAbort = () => controller.abort(signal?.reason);
  signal?.throwIfAborted();
  signal?.addEventListener("abort", forwardAbort, { once: true });
  let expired = false;
  const deadline = setTimeout(() => {
    expired = true;
    controller.abort();
  }, DELIVERY_TIMEOUT_MS);
  try {
    const response = await fetch(`${BASE}${path}`, {
      method: "GET",
      headers: { Accept: "image/*" },
      credentials: "include",
      signal: controller.signal,
    });
    if (!response.ok) {
      // Let go of a body nobody will read, so it does not hold its connection
      // open behind a status we have already acted on.
      try {
        void Promise.resolve(response.body?.cancel?.()).catch(() => {});
      } catch {
        /* Nothing to release. */
      }
      throw new ApiError(`Request failed with status ${response.status}.`, {
        status: response.status,
        code: response.status === 404 ? "not_found" : response.status === 401 ? "unauthenticated" : "api_error",
        authState: response.headers?.get?.(AUTH_STATE_HEADER_NAME.toLowerCase()) ?? undefined,
      });
    }
    return await response.blob();
  } catch (error) {
    if (expired && !signal?.aborted) throw timedOut(path);
    if (error instanceof ApiError) throw error;
    throw new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" });
  } finally {
    clearTimeout(deadline);
    signal?.removeEventListener("abort", forwardAbort);
  }
}

/**
 * Takes an `object` rather than an index-signature record so the typed param
 * interfaces below pass without each gaining a catch-all key — a catch-all is
 * what would let a misspelled filter reach the server unnoticed.
 */
/* -------------------------------------------------------------------------- */
/* Runtime shape guards                                                        */
/* -------------------------------------------------------------------------- */

/**
 * The generated types are a *compile-time* guarantee; a 200 carrying something
 * else is a runtime one. Without a guard the screens read `data.items.length`
 * off whatever arrived, and a proxy's or a mis-routed handler's payload crashes
 * the page instead of showing "unavailable" — the W3 reads learned this the same
 * way, which is why their parsers reject a malformed 200 as `malformed_response`
 * rather than letting it through.
 *
 * These are container checks, not field-by-field parsers: the contract's own
 * types cover the fields, and duplicating 60 of them here would be the stale
 * copy §8.1 exists to avoid. What is checked is exactly what a screen indexes
 * into before it can show anything — the collection and its total.
 */
function malformed(): never {
  throw new ApiError("The server sent a delivery response this app could not read.", {
    status: 200,
    code: "malformed_response",
  });
}

function expectObject(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return malformed();
  return value as Record<string, unknown>;
}

/** Every delivery list is `{items: [...], total: n}` on every code path. */
function expectList(value: unknown): void {
  const row = expectObject(value);
  if (!Array.isArray(row.items)) malformed();
  if (typeof row.total !== "number" || !Number.isInteger(row.total) || row.total < 0) malformed();
}

/** A single record is identified by its own integer id on every code path. */
function expectRecord(value: unknown, idField: string): void {
  const row = expectObject(value);
  if (typeof row[idField] !== "number") malformed();
}

function query(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    if (typeof value !== "string" && typeof value !== "number" && typeof value !== "boolean") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

/**
 * A delivery path id is an integer in the contract, and a router param is a
 * string that may be anything a visitor typed. A param this app cannot turn
 * into one is not asked for at all: the read is disabled and the screen shows
 * its own not-found, rather than sending `/projects/NaN` and relying on the
 * server's generic 404.
 */
export function parseRecordId(value: string | undefined): number | null {
  if (typeof value !== "string" || !/^\d+$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

/* -------------------------------------------------------------------------- */
/* Every operation the screens need                                            */
/* -------------------------------------------------------------------------- */

export interface TaskListParams {
  milestone_id?: number | null;
  status?: TaskStatus | null;
  assignee_user_id?: number | null;
  committed?: boolean | null;
  order?: "id" | "board" | "review_age";
  limit?: number;
  offset?: number;
}

export interface ReviewListParams {
  project_id?: number | null;
  submitted_by_user_id?: number | null;
  assignee_user_id?: number | null;
  limit?: number;
  offset?: number;
}

export interface PageParams {
  limit?: number;
  offset?: number;
}

/**
 * Every `/projects/**` and `/reviews` operation the W5 screens call, typed from
 * the contract. The repo-link routes are deliberately absent: no screen in this
 * wave shows repository evidence.
 *
 * Which writes carry which header follows the backend, not a guess
 * (`delivery/routes.py`, `delivery/tasks.py`, `delivery/icon_routes.py`):
 * creates take `Idempotency-Key` as **required** and no `If-Match`; updates and
 * the task actions take `If-Match` as required and `Idempotency-Key` as
 * optional; `scope/baseline` and the icon PUT take both.
 */
export const deliveryApi = {
  /* reads */
  projects: (params: { status?: string | null } & PageParams = {}, signal?: AbortSignal) =>
    call<ProjectList>(`/projects${query(params)}`, { signal, shape: expectList }),
  project: (projectId: number, signal?: AbortSignal) =>
    call<ProjectDetail>(`/projects/${projectId}`, { signal, shape: (data) => expectRecord(data, "id") }),
  progress: (projectId: number, signal?: AbortSignal) =>
    call<ProgressOut>(`/projects/${projectId}/progress`, { signal, shape: (data) => expectRecord(data, "project_id") }),
  milestones: (projectId: number, signal?: AbortSignal) =>
    call<MilestoneList>(`/projects/${projectId}/milestones`, { signal, shape: expectList }),
  members: (projectId: number, signal?: AbortSignal) =>
    call<MemberList>(`/projects/${projectId}/members`, { signal, shape: expectList }),
  /**
   * The accounts `POST /{project_id}/members` would accept right now.
   *
   * Authorization here is `member.add`'s, not "authority ≠ none" like its
   * sibling reads, so a manager who may add members may read it while a plain
   * member gets the same generic 404 the write would answer.
   */
  memberCandidates: (
    projectId: number,
    params: { q?: string | null } & PageParams = {},
    signal?: AbortSignal,
  ) =>
    call<MemberCandidateList>(`/projects/${projectId}/member-candidates${query(params)}`, {
      signal,
      shape: expectList,
    }),
  activity: (projectId: number, params: { kind?: string | null } & PageParams = {}, signal?: AbortSignal) =>
    call<ActivityList>(`/projects/${projectId}/activity${query(params)}`, { signal, shape: expectList }),
  tasks: (projectId: number, params: TaskListParams = {}, signal?: AbortSignal) =>
    call<TaskList>(`/projects/${projectId}/tasks${query(params)}`, { signal, shape: expectList }),
  task: (projectId: number, taskId: number, params: PageParams = {}, signal?: AbortSignal) =>
    call<TaskDetail>(`/projects/${projectId}/tasks/${taskId}${query(params)}`, { signal, shape: (data) => expectRecord(data, "id") }),
  reviews: (params: ReviewListParams = {}, signal?: AbortSignal) =>
    call<ReviewList>(`/reviews${query(params)}`, { signal, shape: expectList }),
  /**
   * The icon's **bytes**. `GET /{id}/icon` answers an image, not an envelope —
   * the metadata a screen shows comes with the project record's `icon` field —
   * so this is the one read that cannot go through `apiFetch`, which validates
   * a JSON envelope on every 2xx. What it does share is everything that matters:
   * the session cookie, the 15-second deadline over the response *and* its
   * body, and an `ApiError` carrying the status and `X-Sigma-Auth-State` so a
   * refusal reaches the same handling every other delivery call's does.
   */
  iconBytes: (projectId: number, signal?: AbortSignal) => readBytes(`/projects/${projectId}/icon`, signal),

  /* writes — project. The create carries `Idempotency-Key` only: there is no
     project row to guard yet, which is §3.0.3's one lock-order exemption. */
  createProject: (body: ProjectCreate, ctx: WriteHeaders) =>
    call<ProjectOut>(`/projects`, { method: "POST", json: body, ...ctx }),
  /* `ProjectOut`, not `ProjectDetail`: the write answers the bare row (no
     `allowed_actions`, `counts`, `managers` or `icon`) — see
     `patch_project`'s `write_envelope(ProjectOut)` and
     `Envelope_ProjectOut_` in the generated contract. A caller that needs the
     detail record reads it back through `projectReadKeys`. */
  patchProject: (projectId: number, body: ProjectPatch, ctx: WriteHeaders) =>
    call<ProjectOut>(`/projects/${projectId}`, { method: "PATCH", json: body, ...ctx }),
  setBaseline: (projectId: number, body: { reason: string }, ctx: WriteHeaders) =>
    call<unknown>(`/projects/${projectId}/scope/baseline`, { method: "POST", json: body, ...ctx }),

  /* writes — milestones */
  createMilestone: (projectId: number, body: MilestoneCreate, ctx: WriteHeaders) =>
    call<MilestoneOut>(`/projects/${projectId}/milestones`, { method: "POST", json: body, ...ctx }),
  patchMilestone: (projectId: number, milestoneId: number, body: MilestonePatch, ctx: WriteHeaders) =>
    call<MilestoneOut>(`/projects/${projectId}/milestones/${milestoneId}`, { method: "PATCH", json: body, ...ctx }),
  deleteMilestone: (projectId: number, milestoneId: number, ctx: WriteHeaders) =>
    call<DeletedOut>(`/projects/${projectId}/milestones/${milestoneId}`, { method: "DELETE", ...ctx }),

  /* writes — members */
  addMember: (projectId: number, body: { user_id: number; kind: "manager" | "member" }, ctx: WriteHeaders) =>
    call<MemberOut>(`/projects/${projectId}/members`, { method: "POST", json: body, ...ctx }),
  patchMember: (projectId: number, memberId: number, body: { kind: "manager" | "member" }, ctx: WriteHeaders) =>
    call<MemberOut>(`/projects/${projectId}/members/${memberId}`, { method: "PATCH", json: body, ...ctx }),
  deleteMember: (projectId: number, memberId: number, ctx: WriteHeaders) =>
    call<DeletedOut>(`/projects/${projectId}/members/${memberId}`, { method: "DELETE", ...ctx }),

  /* writes — tasks */
  createTask: (projectId: number, body: TaskCreate, ctx: WriteHeaders) =>
    call<TaskOut>(`/projects/${projectId}/tasks`, { method: "POST", json: body, ...ctx }),
  patchTask: (projectId: number, taskId: number, body: TaskPatch, ctx: WriteHeaders) =>
    call<TaskOut>(`/projects/${projectId}/tasks/${taskId}`, { method: "PATCH", json: body, ...ctx }),
  submitTask: (projectId: number, taskId: number, body: { note: string }, ctx: WriteHeaders) =>
    call<TaskOut>(`/projects/${projectId}/tasks/${taskId}/submit`, { method: "POST", json: body, ...ctx }),
  acceptTask: (projectId: number, taskId: number, body: { note: string }, ctx: WriteHeaders) =>
    call<TaskOut>(`/projects/${projectId}/tasks/${taskId}/accept`, { method: "POST", json: body, ...ctx }),
  reopenTask: (projectId: number, taskId: number, body: { reason: string }, ctx: WriteHeaders) =>
    call<TaskOut>(`/projects/${projectId}/tasks/${taskId}/reopen`, { method: "POST", json: body, ...ctx }),
  commitTask: (projectId: number, taskId: number, body: { reason: string }, ctx: WriteHeaders) =>
    call<TaskOut>(`/projects/${projectId}/tasks/${taskId}/commit`, { method: "POST", json: body, ...ctx }),
  uncommitTask: (projectId: number, taskId: number, body: { reason: string }, ctx: WriteHeaders) =>
    call<TaskOut>(`/projects/${projectId}/tasks/${taskId}/uncommit`, { method: "POST", json: body, ...ctx }),

  /* writes — icon. Raw bytes with their own media type: not multipart, not JSON. */
  putIcon: (projectId: number, bytes: BodyInit, contentType: string, ctx: WriteHeaders) =>
    call<IconUploaded>(`/projects/${projectId}/icon`, {
      method: "PUT",
      binary: { body: bytes, contentType },
      ...ctx,
    }),
  deleteIcon: (projectId: number, ctx: WriteHeaders) =>
    call<DeletedOut>(`/projects/${projectId}/icon`, { method: "DELETE", ...ctx }),
};

export interface WriteHeaders {
  ifMatch?: number | null;
  idempotencyKey?: string | null;
  signal?: AbortSignal;
}

/* -------------------------------------------------------------------------- */
/* Error classification                                                        */
/* -------------------------------------------------------------------------- */

/**
 * Every member of the contract's `DeliveryErrorCode`, as a value.
 *
 * It has to be a value because the question `deliveryErrorCode` answers is a
 * runtime one — "is the string this response carried one of the contract's
 * codes?" — and a type cannot be asked that. The previous form of this table was
 * a hand-written `new Set<string>([…])`, which the compiler could not check
 * against the union at all: when commit `80aade6` widened the generated union
 * with the eighteen W6 document codes, the Set silently stayed eighteen codes
 * behind and `deliveryErrorCode()` answered `null` for every one of them.
 *
 * Typed `Record<DeliveryErrorCode, true>` instead, so the compiler holds both
 * ends:
 *
 * - a code the contract **adds** is a missing key, and `npm run typecheck` fails
 *   with TS2741 naming it;
 * - a code the contract **removes or renames** is an excess property, and the
 *   same typecheck fails with TS2353 — TS2561 where the leftover name is close
 *   enough to a real one for the compiler to suggest the replacement.
 *
 * Exported for the test that walks it: because the `Record` forces every union
 * member to be a key, this object's runtime keys *are* the union, which is the
 * only way a test can read a type. It is the second such table in the app —
 * `REASONS` in `delivery/shared/errors` is the first — and the two being kept
 * apart is deliberate: each is exhaustive by its own annotation, so comparing
 * them at runtime is a real cross-check rather than a tautology.
 */
export const DELIVERY_CODE_TABLE: Record<DeliveryErrorCode, true> = {
  /* Preconditions and request keys. */
  IF_MATCH_REQUIRED: true,
  IF_MATCH_INVALID: true,
  IDEMPOTENCY_KEY_REQUIRED: true,
  IDEMPOTENCY_KEY_INVALID: true,
  IDEMPOTENCY_KEY_REUSED: true,
  IDEMPOTENCY_IN_PROGRESS: true,
  VERSION_CONFLICT: true,
  /* Projects, members, milestones, tasks and scope (W5). */
  SLUG_TAKEN: true,
  INVALID_TRANSITION: true,
  ALREADY_MEMBER: true,
  MEMBER_ROLE_NOT_ELIGIBLE: true,
  LAST_MANAGER: true,
  MEMBER_HAS_TASKS: true,
  MILESTONE_TITLE_TAKEN: true,
  MILESTONE_NOT_EMPTY: true,
  ASSIGNEE_NOT_MEMBER: true,
  FIELD_NOT_PERMITTED: true,
  WEIGHT_INVALID: true,
  WEIGHT_IMMUTABLE: true,
  SCOPE_UNCHANGED: true,
  CANNOT_UNCOMMIT_ACCEPTED: true,
  BASELINE_UNCHANGED: true,
  SELF_ACCEPTANCE_FORBIDDEN: true,
  TASK_NOT_IN_REVIEW: true,
  PROJECT_ALREADY_LINKED: true,
  REPO_ALREADY_LINKED: true,
  /* Project icons (W5). */
  ICON_EMPTY: true,
  ICON_TOO_LARGE: true,
  ICON_UNSUPPORTED_FORMAT: true,
  ICON_INVALID_IMAGE: true,
  ICON_DIMENSIONS_EXCEEDED: true,
  ICON_ANIMATED: true,
  ICON_UPLOAD_TIMEOUT: true,
  /* Documents and revisions (W6, commit 80aade6). */
  APPROVAL_REQUIRES_HUMAN_SESSION: true,
  DOCUMENT_UPLOAD_TIMEOUT: true,
  DOCUMENT_ARCHIVED: true,
  DOCUMENT_NOT_ARCHIVED: true,
  DOCUMENT_REVISION_LIMIT_REACHED: true,
  REVISION_NOT_LATEST: true,
  REVISION_ALREADY_DECIDED: true,
  REVISION_ALREADY_LATEST: true,
  SELF_APPROVAL_FORBIDDEN: true,
  REVISION_SEQUENCE_CONFLICT: true,
  EXPORT_EMPTY: true,
  DOCUMENT_TOO_LARGE: true,
  REQUEST_TOO_LARGE: true,
  DOCUMENT_REENCODE_TOO_LARGE: true,
  EXPORT_TOO_LARGE: true,
  DOCUMENT_TYPE_UNSUPPORTED: true,
  DOCUMENT_REJECTED: true,
  MULTIPART_INVALID: true,
  /* Platform-wide delivery refusals. */
  USER_HAS_DELIVERY_HISTORY: true,
  WRITE_CONFLICT_RETRY: true,
};

/** The same table as the membership test `deliveryErrorCode` performs. */
const DELIVERY_CODES: ReadonlySet<string> = new Set(Object.keys(DELIVERY_CODE_TABLE));

/** The stable `error.code` a delivery refusal carries, or null for anything else. */
export function deliveryErrorCode(error: unknown): DeliveryErrorCode | null {
  if (!(error instanceof ApiError)) return null;
  return DELIVERY_CODES.has(error.code) ? (error.code as DeliveryErrorCode) : null;
}

/** 412: the caller's `If-Match` named a version the row has moved past. */
export function isVersionConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 412;
}

/** 428: the route requires `If-Match` and this request carried none. */
export function isIfMatchRequired(error: unknown): boolean {
  return error instanceof ApiError && error.status === 428;
}

/** 409: a business conflict on an object the caller may see. */
export function isBusinessConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409;
}

/** The version the row has actually reached, when a 412 published one. */
export function currentVersionOf(error: unknown): number | null {
  if (!(error instanceof ApiError)) return null;
  const value = error.details?.current_version;
  return typeof value === "number" && Number.isSafeInteger(value) ? value : null;
}

/**
 * The 422 field errors, keyed by field name. Covers every shape the platform
 * emits, because a screen should not have to know which one arrived:
 *
 * - `details.errors` — what the API actually answers. The envelope handler in
 *   `backend/app/main.py` turns a `RequestValidationError` into
 *   `{error: {code: "VALIDATION_ERROR", details: {errors: [{type, loc, msg}]}}}`
 *   (`safe_validation_errors` keeps exactly those three keys, dropping
 *   pydantic's `input`/`ctx`/`url` so a 422 cannot echo the submitted value
 *   back). This is the shape every delivery and platform route produces.
 * - `details.detail` — FastAPI's own raw array, for anything answering outside
 *   that handler. `api.ts`'s `parseError` wraps a bare top-level
 *   `{detail: [...]}` body as `details.detail`, so it arrives here under that
 *   key; kept as a fallback rather than removed.
 * - a flat `details` map of field -> message, which a delivery refusal raises
 *   for the fields it names itself.
 *
 * Every value is a **sentence**, and a value that is not one is dropped. The
 * flat map is also where the W6 document refusals publish their machine reason —
 * `details.reason = "IMAGE_DECODE_FAILED"` beside the 422 — and `WriteNotice`
 * renders each field as `<field>: <text>`, so a screen that had just said "That
 * image could not be read, so nothing was stored." printed
 * `reason: IMAGE_DECODE_FAILED` underneath it. The code is already the headline
 * sentence's own source (`reasonText`); as a line of its own it is the raw name
 * §12.3 exists to keep off the screen, and it marks no field a person can go and
 * fix. See `isMachineCode`.
 */
export function fieldErrors(error: unknown): Record<string, string> {
  if (!(error instanceof ApiError) || error.status !== 422) return {};
  const out: Record<string, string> = {};
  const details = error.details;
  if (!details) return out;
  const rows = Array.isArray(details.errors) ? details.errors : details.detail;
  if (Array.isArray(rows)) {
    for (const entry of rows) {
      if (typeof entry !== "object" || entry === null) continue;
      const row = entry as { loc?: unknown; msg?: unknown };
      const loc = Array.isArray(row.loc) ? row.loc.filter((part) => typeof part === "string") : [];
      const field = loc.length > 0 ? String(loc[loc.length - 1]) : "";
      if (field && typeof row.msg === "string" && !isMachineCode(row.msg)) out[field] = row.msg;
    }
    return out;
  }
  for (const [key, value] of Object.entries(details)) {
    if (typeof value === "string" && !isMachineCode(value)) out[key] = value;
  }
  return out;
}

/**
 * A machine name rather than something written for a person: no lowercase
 * letter and no space in it, which is every code in the contract's enums
 * (`IMAGE_DECODE_FAILED`, `PDF_MALFORMED`, `TYPE_MISMATCH`, `EMPTY_FILE`) and
 * nothing the API's own validation messages look like — pydantic answers
 * "Field required", "Input should be greater than 0".
 *
 * Deliberately a shape test and not a lookup in the code tables: the tables
 * cover the codes this build knows, and a code a later contract adds is exactly
 * the one that would otherwise reach a person as its own raw name.
 */
function isMachineCode(text: string): boolean {
  return text.length > 0 && !/[a-z\s]/.test(text);
}

/**
 * The refusals this client raises itself, before anything is sent.
 *
 * They are `status: 0` like a dropped connection, and that is the whole problem
 * they had: `outcomeUnknown` reads status 0 as "it may have been written", so
 * the notice offered a Try again and said the change *might* have landed. For a
 * request that never left the browser both are false, and "retrying is safe —
 * it will not apply the change twice" is a sentence about a request that does
 * not exist.
 */
const NOT_SENT_CODES = new Set([
  /** The server has withdrawn the action this write performs. */
  "action_withdrawn",
  /** The compact shell renders no write control, and a retry is a write. */
  "read_only_surface",
  /** The same intent is already in flight. */
  "write_in_flight",
  /** `retry()` with nothing retained to re-send. */
  "no_intent",
]);

/**
 * Was this failure raised here rather than answered by the server? Then nothing
 * reached the API, nothing changed, and there is no receipt to replay.
 */
export function wasNotSent(error: unknown): boolean {
  return error instanceof ApiError && error.status === 0 && NOT_SENT_CODES.has(error.code);
}

/**
 * Did this failure leave the server's state unknown? A refusal the server
 * answered (every 4xx except 408) changed nothing, so retrying is a fresh
 * intent. A deadline, a dropped connection or a 5xx may or may not have
 * written, which is exactly when the same `Idempotency-Key` has to go back out.
 */
export function outcomeUnknown(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  // A request this client refused to send is the one certainty in the set.
  if (wasNotSent(error)) return false;
  if (error.status === 408 || error.status === 0) return true;
  return error.status >= 500;
}

/**
 * §11 row 8, and the **only** coded 403 in the contract: a decision route
 * reached with anything but a cookie session (`docs/API.md`, "the only coded
 * 403; the generic ones keep `HTTP_ERROR`").
 *
 * Named here rather than in the documents area because the rule it selects is
 * the write hook's, not the tab's — see `isWriteRefusal`.
 */
const HUMAN_SESSION_REFUSAL = "APPROVAL_REQUIRES_HUMAN_SESSION";

/**
 * The server refused a **write** itself, leaving the record it named readable.
 *
 * Two statuses reach this, and Leonardo's ruling is that they take the same
 * rule.
 *
 * **404.** The contract is deliberate: a write the caller may not perform is
 * answered with the *generic 404*, never a 403 — `docs/authz-matrix.md` spells
 * it out route by route ("A denied area is the same generic 404, so a `viewer`
 * hitting a write route never sees a 403"), and Leonardo confirmed it. So on a
 * write this status does not mean "there is nothing here"; it means "not by
 * you".
 *
 * **403 `APPROVAL_REQUIRES_HUMAN_SESSION`.** The API sends exactly two 403s on
 * a write, and this is the one that is the *write's*. `require_human_session`
 * raises it on the decision route **before any object is looked up** (§5.5), so
 * it refuses the credential *kind* and says nothing whatever about the
 * document — a bearer-holding project manager and a bearer-holding stranger get
 * the identical answer, which is the point of raising it ahead of the lookup.
 * The other one is `"Account is disabled"` (§11 row 5, `auth.py`), which is not
 * about this write at all: it is about the account every cached record was read
 * under. It is left where it already went rather than duplicated here — which,
 * stated as it actually behaves, is `useRefusalHandler`'s `isDenial` branch:
 * the records are buried and the screen answers with the generic not-found,
 * the same as for any other "you may not see this". Nothing on this path signs
 * such a session out (only a 401 reconciles; the login form has the one
 * disabled-account sign-out), and whether a disabled account should be signed
 * out mid-session is a session-layer decision, not this hook's to take. Nor is
 * it one this hook *could* take by handing the error to the session layer: a
 * `GET /session` answering 403 is knowledge the auth provider records as
 * **unknown**, which renders as the recovery screen rather than a sign-out, and
 * a reconciliation that comes back 200 clears the query cache — lifting the very
 * burial this branch just wrote. Both halves were measured (a probe adding
 * `refreshSession()` to the denial branch took `w6-write-404`'s disabled-account
 * case from one session read to two and left nothing concealed). A real
 * sign-out is a change to how `auth.tsx` classifies that 403, raised upward.
 * The error carries the generic `HTTP_ERROR`, so the code is what separates the
 * two.
 *
 * Which is why neither may be handled like a refused *read*. A read's 404 is
 * the screen's own answer — the records are buried and the page becomes the
 * generic not-found, because a refused project really is indistinguishable from
 * a missing one from here. Routing a *write's* 404 through the same handling
 * replaced the screen the person was standing on with "Page not found — That
 * address is not available." and said nothing at all about the press: measured
 * live on project edit, the milestone patch, the board's accept and the
 * documents decision, with a 40 ms DOM trace showing no notice on any frame.
 * The record was still there, still readable, and still theirs to look at; only
 * the change was refused. §11 row 8 had the same shape and its own patch — the
 * documents tab opted out of the burial through `conceals` — which left the
 * sentence inside a dialog the withdrawal was about to close. One rule, in one
 * place, now answers both.
 *
 * The write hook therefore keeps the screen, reports the named failure where it
 * survives the control going away, and re-reads the record — which is what makes
 * the refusal visible as the thing it is, because the refreshed
 * `allowed_actions` take the control off the screen in front of them. If that
 * read is itself refused, *its* 404 buries as it always did: only a read may say
 * not-found.
 *
 * The password-change 403 is excluded explicitly. It is recognised from the
 * `X-Sigma-Auth-State` header rather than from a code, so today it cannot also
 * carry one; the guard is here so that a future contract pairing the two could
 * not route an account-wide obligation through a per-write notice.
 */
export function isWriteRefusal(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  if (isPasswordChangeRequired(error)) return false;
  if (error.status === 404) return true;
  return error.status === 403 && deliveryErrorCode(error) === HUMAN_SESSION_REFUSAL;
}

/* -------------------------------------------------------------------------- */
/* Idempotency keys                                                            */
/* -------------------------------------------------------------------------- */

/** A fresh key for a fresh user intent. */
export function newIdempotencyKey(): string {
  const webCrypto = globalThis.crypto;
  if (webCrypto && typeof webCrypto.randomUUID === "function") return webCrypto.randomUUID();
  // No UUID source (older jsdom, a hardened embed): still unique enough for a
  // per-request receipt, and never derived from anything the user typed.
  const random = () => Math.random().toString(36).slice(2, 10);
  return `${Date.now().toString(36)}-${random()}-${random()}`;
}

/* -------------------------------------------------------------------------- */
/* Cache keys and reads                                                        */
/* -------------------------------------------------------------------------- */

/**
 * The cache key of every delivery read, relative to the visitor scope
 * `useScopedQuery` prepends. A write names the keys it invalidates from this
 * same table, so "which reads does this write affect" is one readable answer
 * rather than a string duplicated per call site.
 */
export const deliveryKeys = {
  projects: (params: Record<string, unknown> = {}) => ["projects", params] as const,
  project: (projectId: number) => ["project", projectId] as const,
  progress: (projectId: number) => ["progress", projectId] as const,
  milestones: (projectId: number) => ["milestones", projectId] as const,
  members: (projectId: number) => ["members", projectId] as const,
  memberCandidates: (projectId: number, params: Record<string, unknown> = {}) =>
    ["member-candidates", projectId, params] as const,
  activity: (projectId: number, params: Record<string, unknown> = {}) => ["activity", projectId, params] as const,
  tasks: (projectId: number, params: Record<string, unknown> = {}) => ["tasks", projectId, params] as const,
  task: (projectId: number, taskId: number) => ["task", projectId, taskId] as const,
  reviews: (params: Record<string, unknown> = {}) => ["reviews", params] as const,
  icon: (projectId: number) => ["icon", projectId] as const,
  /* W6 documents. Keyed `[family, projectId, …]` like every other
     project-scoped read, so `projectOfKey` narrows a refusal to this project
     without a second mechanism. */
  documents: (projectId: number, params: Record<string, unknown> = {}) =>
    ["documents", projectId, params] as const,
  document: (projectId: number, documentId: number) => ["document", projectId, documentId] as const,
  revisions: (projectId: number, documentId: number, params: Record<string, unknown> = {}) =>
    ["revisions", projectId, documentId, params] as const,
  /* The binary reads: the project icon's bytes above, a revision's content
     (§5.7) and the two ZIP exports (§8).
   *
   * Nothing is cached under these — the bytes go straight to the browser's save
   * flow and are never held — so no sentinel can ever be written over them.
   * They are here because a refusal is classified by its *key*: these are
   * auxiliary reads, so `burialOf` narrows their burial to the read itself,
   * which is the whole point. Before they had keys there was nothing to
   * classify, so a refused download was handed the project burial a refused
   * record read gets, and one revision's 404 replaced a document record the
   * server was still serving with the generic not-found.
   *
   * Keyed `[family, projectId, …]` like every other project-scoped read so the
   * project they name is readable from the key alone. */
  projectExport: (projectId: number) => ["project-export", projectId] as const,
  documentExport: (projectId: number, documentId: number) =>
    ["document-export", projectId, documentId] as const,
  revisionContent: (projectId: number, documentId: number, revisionId: number) =>
    ["revision-content", projectId, documentId, revisionId] as const,
};

/** Everything under one project — what a project-scoped write invalidates. */
export function projectReadKeys(projectId: number): readonly (readonly unknown[])[] {
  return [
    deliveryKeys.project(projectId),
    deliveryKeys.progress(projectId),
    deliveryKeys.milestones(projectId),
    deliveryKeys.members(projectId),
    // The candidate list is "accounts not already on this project", so every
    // membership write changes it — a stale page offers an account whose add
    // would answer 409 ALREADY_MEMBER. Keyed by prefix: the search term and the
    // page are part of the key, and all of them are now wrong.
    ["member-candidates", projectId],
    ["activity", projectId],
    ["tasks", projectId],
    ["task", projectId],
    deliveryKeys.icon(projectId),
    // W6: a documents write bumps the document's own `version` and the project
    // activity, and a project write can change who may read documents at all —
    // so the families travel together, by prefix (the filter, the page and the
    // document id are part of the key and all of them are now unverified).
    ["documents", projectId],
    ["document", projectId],
    ["revisions", projectId],
    ["projects"],
    ["reviews"],
  ];
}

export const DELIVERY_NAMESPACE: ReadNamespace = "w5";

/**
 * The read families whose key names one project: `[family, projectId, …]`.
 *
 * Every delivery read lives in the one `projects` area, so the area is not the
 * unit a refusal is about — the project is. A 404 for project 999 is the
 * generic "no access or no such project" for *that* project and says nothing
 * about project 12, which is why the burial below is narrowed to the keys that
 * name the refused project. `projects` and `reviews` are deliberately absent:
 * both span projects, so a refusal on either really is the area's.
 */
const PROJECT_SCOPED_READS = new Set([
  "project", "progress", "milestones", "members", "member-candidates", "activity", "tasks", "task", "icon",
  // W6 documents: every documents read is one project's, and a 404 on one of
  // them is the generic "no access or no such project" for *that* project.
  "documents", "document", "revisions",
  // The binary reads. They hold no cache entry, so being here changes nothing
  // a sentinel can reach; it keeps `projectOfKey` able to answer for them, so
  // the one classification covers every delivery read and not only the cached
  // ones.
  "project-export", "document-export", "revision-content",
]);

/** The project a cache key is about, or null when the key spans projects. */
function projectOfKey(key: readonly unknown[]): number | null {
  if (typeof key[0] !== "string" || !PROJECT_SCOPED_READS.has(key[0])) return null;
  return typeof key[1] === "number" ? key[1] : null;
}

/**
 * The cross-project queue: `GET /reviews`, one cache entry holding rows from
 * every project.
 *
 * A row is not a summary of a task, it *is* the task record — the whole
 * `TaskRefs` with its own `allowed_actions` — and the queue renders it with a
 * live Accept and Reopen beside it. So when a write against one project's task
 * is refused, the refused record is still on screen there: a 404 left both
 * queue rows, the title, the description and an enabled confirmation dialog up.
 * The queue is one entry, so burying it takes the other projects' rows with it;
 * that is the honest answer for an aggregate whose latest word about any row is
 * now in doubt, and the entry is stale, so the queue re-asks.
 *
 * `projects` is not here: a portfolio row is a project summary the list route
 * authorized on its own, and burying it on a refused write against one of them
 * is exactly the area-wide burial that was wrong the first time round.
 */
const AGGREGATE_READS = new Set(["reviews"]);

/**
 * "Bury only what belongs to this project" — see `conceal` in `w3Api`.
 *
 * `aggregates` widens it to the cross-project queue above. A *write* names the
 * object the person was acting on, and the queue is the other place that same
 * record is shown with its own controls; a refused *read* of one project leaves
 * the queue alone, since it is answering for every other project too.
 */
function withinProject(projectId: number, aggregates = false) {
  return (relativeKey: readonly unknown[]) => {
    if (projectOfKey(relativeKey) === projectId) return true;
    return aggregates && typeof relativeKey[0] === "string" && AGGREGATE_READS.has(relativeKey[0]);
  };
}

/* -------------------------------------------------------------------------- */
/* Primary record reads, and the auxiliary reads around them                   */
/* -------------------------------------------------------------------------- */

/**
 * The record read a screen **is** — the one whose refusal is the screen's own
 * answer.
 *
 * Only these three may decide not-found, and only these three bury the project
 * around them: the project for every project page, the document for a document
 * record, the task for a task record. They are exactly the reads the screens
 * gate `<NotFoundPage />` on (`delivery/project/index.tsx`,
 * `delivery/documents/DocumentRecord.tsx`, `delivery/work/index.tsx`), and a
 * refusal of one of them really is "this record is not here, or not yours",
 * which is indistinguishable from a missing one by contract.
 *
 * **Every other delivery read is auxiliary**: a panel, an option list, a
 * counter, a history, a page of a list. The server refuses several of them
 * *narrower* than it refuses the record — `GET /projects/{id}/member-candidates`
 * answers the generic 404 wherever `member.add` is refused, while
 * `GET /projects/{id}` beside it answers 200 — so an auxiliary refusal says
 * nothing whatever about whether the screen may be read. Burying the project
 * over one took the whole screen down with the picker: Raphael measured
 * `/projects/1` and its members tab ending at "Page not found" after a demotion,
 * with the project read answering 200 on every frame.
 *
 * So an auxiliary refusal buries **only its own read**, which hides or disables
 * that one part of the UI (`ScreenState` draws its empty sentence over a
 * concealed read) and leaves the screen standing. Classified here, once, rather
 * than opted out of per screen: `IconPanel` used to hand-roll exactly that
 * exception for the icon bytes, and a read that forgot to is the one that
 * buries a screen. That is what happened to the **binary** reads — a download
 * and an export are not React Query reads, so they inherited nothing from this
 * and were handed the project burial by hand, which took a document record down
 * over one revision's 404. Every read now names its key (`RefusalScope.read`
 * for the ones with no cache entry) and is classified here.
 */
const PRIMARY_RECORD_READS = new Set(["project", "document", "task"]);

/**
 * The part of a read's key that names its object: every leading scalar member,
 * stopping at the params object a list read ends with.
 *
 * `["member-candidates", 12, {q, limit, offset}]` → `["member-candidates", 12]`,
 * so a refusal buries the picker's other pages and search terms too — they are
 * the same read of the same object, and all of them are now refused. It stops at
 * the params so a refused page 1 does not leave page 2 holding records from
 * before the refusal.
 */
function readIdentity(key: readonly unknown[]): readonly unknown[] {
  const identity: unknown[] = [];
  for (const part of key) {
    if (typeof part !== "string" && typeof part !== "number") break;
    identity.push(part);
  }
  return identity;
}

/** "Bury only this one read of this one object" — the auxiliary rule above. */
function withinRead(identity: readonly unknown[]) {
  return (relativeKey: readonly unknown[]) => identity.every((part, index) => relativeKey[index] === part);
}

/**
 * How wide a refused *read* of this key buries — the project for the record
 * reads a screen is, the read alone for everything else.
 *
 * Total in the key: it derives the project itself rather than being handed one,
 * so there is no second answer for a read whose key names no project. Those
 * are the two cross-project reads (`projects`, `reviews`) and they are
 * auxiliary like all the rest, so they bury their own family. Leaving them to
 * the area default instead was the other half of the same defect: Reviews reads
 * `GET /projects` as its filter-options list, and a 404 for those options
 * buried the queue beside them, which had answered 200.
 */
function burialOf(key: readonly unknown[]) {
  const projectId = projectOfKey(key);
  return typeof key[0] === "string" && PRIMARY_RECORD_READS.has(key[0]) && projectId !== null
    ? withinProject(projectId)
    : withinRead(readIdentity(key));
}

/** How wide a refusal reaches inside the area it was answered for. */
export interface RefusalScope {
  /** Also bury the cross-project queue showing the named project's records. */
  aggregates?: boolean;
  /**
   * Bury the records the refusal named at all. `false` keeps the session
   * branches — a 401, the password-change 403 — and drops the project burial,
   * for a refusal whose record is **no longer on screen**.
   *
   * There is one caller: a write that outlived the screen it was pressed on.
   * The burial exists so the records the server has just refused do not sit
   * behind an error banner, and that is a sentence about the screen showing
   * them. A person who has walked from project 1's reviews queue to project 1's
   * own record, or from one of its documents to another, is not reading the
   * refused record — they are reading a sibling the server has refused nothing
   * about, and burying "project 1" took *their* screen down instead, with the
   * generic not-found over records that had answered 200 on every frame
   * (measured: G10 → `/projects/1`, G11 → `/projects/1/documents/7`; a walk to a
   * different project was unaffected, which is the burial's own scope showing
   * through). The notice naming the failure is published either way and is the
   * honest thing to say to someone standing somewhere else.
   */
  records?: boolean;
  /**
   * The cache key of the **read** this refusal answers, for a read that is not
   * a React Query one: the binary downloads and exports (§5.7, §8) and the
   * project icon's bytes.
   *
   * Set it and the burial is `burialOf(read)` — the same classification every
   * cached read gets, from the same table. A write leaves it unset: a write
   * names an *object*, not a read of one, and its burial is the project it
   * named (widened to the aggregates, waived when it outlived its screen).
   *
   * This is the member that keeps the rule central. A binary read inherits
   * nothing from `useDeliveryQuery`, so before it had a key to be classified by
   * it was handed `withinProject`, and a revision-content 404 buried the
   * document record and its history while `GET /documents/{id}` beside it
   * answered 200 — an auxiliary refusal taking a screen down, which is the
   * defect `PRIMARY_RECORD_READS` exists to end.
   */
  read?: readonly unknown[];
}

/**
 * The refusal handling every delivery call shares: concealment scoped to the
 * project when the caller names one, the session reconciliation and the
 * password-change route-away. Used by the write hook and by the binary reads —
 * the downloads, the exports and the icon's bytes — which are not React Query
 * reads and so cannot inherit it from one.
 *
 * A caller that is a **read** passes its key as `scope.read` and is classified
 * exactly as a cached read is (`burialOf`); a caller that is a **write** names
 * only the project. The session branches — a 401, the password-change 403 —
 * are not scoped by either and run whatever is passed.
 */
export function useDeliveryRefusal() {
  const handle = useRefusalHandler(DELIVERY_NAMESPACE, "projects");
  return (error: unknown, projectId?: number | null, scope: RefusalScope = {}): boolean => {
    const within = scope.read
      ? burialOf(scope.read)
      : typeof projectId === "number"
        ? withinProject(projectId, scope.aggregates)
        : undefined;
    return handle(error, within, { records: scope.records });
  };
}

/**
 * One delivery read. `enabled=false` asks nothing at all.
 *
 * Exported so the W6 documents module keys its reads through the *same*
 * concealment, project-scoping and burial machinery rather than opening a
 * second read family beside it: a 401 buries the `"w5"` namespace, a 403/404 on
 * a screen's own record read buries only the refused project, a 403/404 on any
 * auxiliary read buries only that read (`burialOf`), and the tab-return
 * revalidation already knows that namespace. A documents read registered any
 * other way would be the one nobody re-asks.
 */
export function useDeliveryQuery<T>(
  key: readonly unknown[],
  fetcher: (signal: AbortSignal) => Promise<DeliveryResponse<T>>,
  enabled = true,
) {
  const query = useScopedQuery<DeliveryResponse<T>>(
    DELIVERY_NAMESPACE,
    "projects",
    key,
    async (signal) => fetcher(signal),
    enabled,
    // Always classified, including the two reads whose key names no project:
    // `projects` and `reviews` are auxiliary like the rest, so each buries its
    // own family. Falling through to the area default here is what let a
    // refused filter-options list bury the queue rendering it.
    burialOf(key),
  );
  return {
    ...query,
    data: query.data?.data,
    /** The `ETag` version of the object this read returned, for the next write. */
    version: query.data?.version ?? null,
    /** The envelope's `meta` — where `meta.limits` travels (plan §5.0). */
    meta: query.data?.meta,
  };
}

export function useProjects(params: { status?: string | null } & PageParams = {}, enabled = true) {
  const key = useMemo(() => deliveryKeys.projects(params as Record<string, unknown>), [params]);
  return useDeliveryQuery<ProjectList>(key, (signal) => deliveryApi.projects(params, signal), enabled);
}

export function useProject(projectId: number | null) {
  return useDeliveryQuery<ProjectDetail>(
    deliveryKeys.project(projectId ?? -1),
    (signal) => deliveryApi.project(projectId as number, signal),
    projectId !== null,
  );
}

export function useProjectProgress(projectId: number | null) {
  return useDeliveryQuery<ProgressOut>(
    deliveryKeys.progress(projectId ?? -1),
    (signal) => deliveryApi.progress(projectId as number, signal),
    projectId !== null,
  );
}

export function useProjectMilestones(projectId: number | null) {
  return useDeliveryQuery<MilestoneList>(
    deliveryKeys.milestones(projectId ?? -1),
    (signal) => deliveryApi.milestones(projectId as number, signal),
    projectId !== null,
  );
}

export function useProjectMembers(projectId: number | null) {
  return useDeliveryQuery<MemberList>(
    deliveryKeys.members(projectId ?? -1),
    (signal) => deliveryApi.members(projectId as number, signal),
    projectId !== null,
  );
}

/**
 * The member picker's candidates. `enabled` is the project's `member.add`
 * authorization: this read answers 404 where the write refuses, so asking
 * without it would turn an unauthorized picker into a not-found banner.
 */
export function useProjectMemberCandidates(
  projectId: number | null,
  params: { q?: string | null } & PageParams = {},
  enabled = true,
) {
  const key = useMemo(
    () => deliveryKeys.memberCandidates(projectId ?? -1, params as Record<string, unknown>),
    [projectId, params],
  );
  return useDeliveryQuery<MemberCandidateList>(
    key,
    (signal) => deliveryApi.memberCandidates(projectId as number, params, signal),
    projectId !== null && enabled,
  );
}

export function useProjectActivity(
  projectId: number | null,
  params: { kind?: string | null } & PageParams = {},
) {
  const key = useMemo(
    () => deliveryKeys.activity(projectId ?? -1, params as Record<string, unknown>),
    [projectId, params],
  );
  return useDeliveryQuery<ActivityList>(
    key,
    (signal) => deliveryApi.activity(projectId as number, params, signal),
    projectId !== null,
  );
}

export function useProjectTasks(projectId: number | null, params: TaskListParams = {}) {
  const key = useMemo(
    () => deliveryKeys.tasks(projectId ?? -1, params as Record<string, unknown>),
    [projectId, params],
  );
  return useDeliveryQuery<TaskList>(
    key,
    (signal) => deliveryApi.tasks(projectId as number, params, signal),
    projectId !== null,
  );
}

/**
 * The board's tasks as every page up to `pages`, concatenated.
 *
 * `GET /{project_id}/tasks` caps `limit` at 100, so a project with more than
 * 100 tasks is only reachable through `offset` — one request per page inside a
 * single read, so the board stays one loading state and one cache entry. The
 * key still starts `["tasks", projectId]`, which is what a project write
 * invalidates.
 *
 * `total` and the envelope come from the last page the server answered, and the
 * walk stops as soon as it holds everything the server counted: a page that
 * comes back short (or empty) ends it rather than asking past the end.
 */
export function useProjectTaskPages(
  projectId: number | null,
  params: Omit<TaskListParams, "limit" | "offset">,
  pages: number,
  pageSize: number,
) {
  const key = useMemo(
    () => [...deliveryKeys.tasks(projectId ?? -1, params as Record<string, unknown>), "pages", pages, pageSize] as const,
    [projectId, params, pages, pageSize],
  );
  return useDeliveryQuery<TaskList>(
    key,
    async (signal) => {
      const items: TaskList["items"] = [];
      let last: DeliveryResponse<TaskList> | null = null;
      for (let page = 0; page < Math.max(1, pages); page += 1) {
        const response = await deliveryApi.tasks(
          projectId as number,
          { ...params, limit: pageSize, offset: page * pageSize },
          signal,
        );
        last = response;
        for (const task of response.data.items) items.push(task);
        // An empty page is the end of the list; `total` is the server's own
        // count of the filtered set, so holding that many is also the end.
        if (response.data.items.length === 0 || items.length >= response.data.total) break;
      }
      // `pages >= 1` always, so the loop ran at least once and answered.
      const answer = last as DeliveryResponse<TaskList>;
      return { ...answer, data: { ...answer.data, items } };
    },
    projectId !== null,
  );
}

export function useTask(projectId: number | null, taskId: number | null, params: PageParams = {}) {
  const key = useMemo(
    () => [...deliveryKeys.task(projectId ?? -1, taskId ?? -1), params] as const,
    [projectId, taskId, params],
  );
  return useDeliveryQuery<TaskDetail>(
    key,
    (signal) => deliveryApi.task(projectId as number, taskId as number, params, signal),
    projectId !== null && taskId !== null,
  );
}

export function useReviews(params: ReviewListParams = {}, enabled = true) {
  const key = useMemo(() => deliveryKeys.reviews(params as Record<string, unknown>), [params]);
  return useDeliveryQuery<ReviewList>(key, (signal) => deliveryApi.reviews(params, signal), enabled);
}

/* -------------------------------------------------------------------------- */
/* The version floor: what this app has already written                        */
/* -------------------------------------------------------------------------- */

/**
 * The object a guarded write names — what its `If-Match` is about.
 *
 * Deliberately not `deliveryKeys`: those name *reads*, and a read is not the
 * unit a version guards. One milestone row is guarded on its own version while
 * the list it lives in is one cache entry, and the project's icon routes are
 * guarded on the **project's** version rather than on the icon's. So the
 * guarded object gets its own names.
 */
export const guardKeys = {
  project: (projectId: number) => ["project", projectId] as const,
  task: (projectId: number, taskId: number) => ["task", projectId, taskId] as const,
  milestone: (projectId: number, milestoneId: number) => ["milestone", projectId, milestoneId] as const,
  member: (projectId: number, memberId: number) => ["member", projectId, memberId] as const,
  /**
   * The document row. Every W6 *update* — a new revision, a decision, a restore,
   * archive and unarchive — is guarded on `delivery_documents.version` and bumps
   * it by the CAS of plan §10, including the writes whose response describes a
   * revision or an approval rather than the document. One guarded object, so one
   * floor: a decision landing is exactly what a restore pressed a moment later
   * must not pin the version of.
   */
  document: (projectId: number, documentId: number) => ["document", projectId, documentId] as const,
};

/**
 * The newest version each guarded object has been seen at, per `QueryClient`.
 *
 * A successful write answers with the row it just created — a new version — but
 * the cache is not patched from a write response (it carries no
 * `allowed_actions`, so the screen's authority has to be read again), it is
 * *invalidated*, and the refetch takes a round trip. For the length of that
 * trip the cached record is one version behind what the server holds, and a
 * draft opened in that window would pin the superseded version and be refused
 * with a 412 its own save had caused. This is the one fact kept from the write
 * response so that cannot happen: the version, and nothing else.
 *
 * Per `QueryClient` because the floors are about one visitor's session — the
 * key below carries the read scope on top, so a session change cannot serve a
 * floor read under the old one. Nothing but integers is held, and only for
 * objects this app has actually written to.
 */
interface VersionFloors {
  held: Map<string, number>;
  listeners: Set<() => void>;
}

const FLOORS = new WeakMap<QueryClient, VersionFloors>();

function floorsOf(client: QueryClient): VersionFloors {
  let found = FLOORS.get(client);
  if (found === undefined) {
    found = { held: new Map<string, number>(), listeners: new Set<() => void>() };
    FLOORS.set(client, found);
  }
  return found;
}

function floorKey(scope: readonly unknown[], object: readonly unknown[]): string {
  return JSON.stringify([...scope, ...object]);
}

/** The visitor scope as one comparable value. */
function scopeKey(scope: readonly unknown[]): string {
  return JSON.stringify(scope);
}

/**
 * Raise the floor to the version a write answered with — the **max** of what is
 * already known and what came back, never a step down. An `ETag`-stripping
 * proxy is covered by the body's own `version`, exactly as the reads are.
 */
function raiseVersionFloor(
  floors: VersionFloors,
  scope: readonly unknown[],
  object: readonly unknown[],
  version: number | null,
) {
  if (version === null) return;
  const key = floorKey(scope, object);
  const held = floors.held.get(key);
  if (held !== undefined && held >= version) return;
  floors.held.set(key, version);
  for (const listener of Array.from(floors.listeners)) listener();
}

/** The `version` a write response body carries, when it carries one. */
function bodyVersion(data: unknown): number | null {
  const value = (data as { version?: unknown } | null | undefined)?.version;
  return typeof value === "number" ? value : null;
}

/**
 * The newest version this app knows the named object has reached, or `null`.
 *
 * What a draft compares the record it would seed from against: a record older
 * than this is one a write of our own has already superseded, so there is no
 * single moment for fields and version to be read from yet — see
 * `usePinnedDraft`. It is only ever raised by a write that *landed*, so a
 * record the refetch brings back always catches up with it.
 */
export function useVersionFloor(object: readonly unknown[] | null): number | null {
  const client = useQueryClient();
  const { user, isMocked } = useAuth();
  const preview = isMocked || user?.isMocked === true;
  const scope = readScope(DELIVERY_NAMESPACE, user, preview, "projects");
  const key = object === null ? null : floorKey(scope, object);
  const floors = floorsOf(client);
  const subscribe = useCallback(
    (listener: () => void) => {
      floors.listeners.add(listener);
      return () => {
        floors.listeners.delete(listener);
      };
    },
    [floors],
  );
  const snapshot = useCallback(() => (key === null ? null : floors.held.get(key) ?? null), [floors, key]);
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

/* -------------------------------------------------------------------------- */
/* Writes that outlived the screen they were pressed on                        */
/* -------------------------------------------------------------------------- */

/**
 * A refusal that arrived for a record the screen has already left.
 *
 * Nothing aborts a write, and a retry the person started survives the
 * navigation that follows it — deliberately, because the request it re-sends is
 * about the object it was minted for and that object is still there (see
 * `w5ui-floor-navigation.test.tsx`). What must *not* survive is the report: a
 * sentence about document 41, or a "Try again" that would re-send 41's request,
 * has no business on document 42's screen.
 *
 * Dropping it silently is the other half of the wrong answer, though — the
 * person pressed something, it failed, and nobody was told. So the write hook
 * publishes it here instead: one non-blocking notice on whatever screen the
 * person is on now, naming the record it was for, with nothing to press.
 *
 * Per `QueryClient`, like the version floors, and carrying the read scope it was
 * published under so a session change cannot show one visitor's failure to the
 * next.
 */
export interface OutlivedWrite {
  /** Identifies this notice for as long as it is on screen. */
  id: number;
  /** The record the request was for, as its own screen named it. */
  label: string;
  error: ApiError;
  /**
   * Why this notice has nothing to press — which is a different sentence for
   * each of the two ways a write ends up reported here.
   *
   * - `"left"`: the person navigated away from the record. A Try again would
   *   re-send that record's request, under that record's `If-Match` and key,
   *   from a screen about another record — so the notice says to open the
   *   record again.
   * - `"refused"`: the server refused the write itself, and the person is
   *   **still on the record**. There is nothing to try again because the answer
   *   will not change; what the notice says instead is where the re-read that
   *   the refusal set off has got to — see `reread`. The write hook's refusal
   *   branch.
   */
  why: "left" | "refused";
  /**
   * `why: "refused"` only — how far the re-read the refusal set off has got.
   *
   * The notice's reason for having nothing to press ends in a claim about the
   * controls: the refreshed `allowed_actions` are what take the refused action
   * off the screen, and that is the only honest way to show "you may no longer
   * do this". But the sentence was written the moment the refusal arrived,
   * while the re-read was still in flight — so for as long as it took to answer,
   * the notice said the record *had been* re-read and the controls were current
   * when neither was true yet, over a screen still drawing the control the
   * person had just been refused.
   *
   * So it is published as `"pending"` and the hook moves it on when the
   * invalidation settles. The notice says what is true at each point and never
   * reaches for the next one — including at the end, because settling is not
   * answering:
   *
   * - `"done"`: every read that was asked came back. The controls on screen are
   *   the server's current answer, which is the sentence this state earns.
   * - `"failed"`: at least one of them did not — a 503, a dropped connection, a
   *   fetch paused offline, a read abandoned when the person left the record,
   *   or no affected read to ask at all. The screen is still
   *   drawing the `allowed_actions` the refused press was made under, so the
   *   notice says the controls may still offer what was just refused rather
   *   than claiming they are current. See `refetch`.
   */
  reread?: "pending" | "done" | "failed";
  /**
   * The area's own words for this refusal — `deliveryMessage` by default (the
   * notice applies it), `documentMessage` where the surface passes one.
   *
   * Held as the function rather than the finished sentence so the copy tables
   * stay in the component layer: `errors.ts` imports *this* module, so this
   * module may not import it back.
   *
   * `hint` is read only for `why: "refused"`. A §11 row carries both halves —
   * row 8's hint ("Sign in in a browser and record the decision there — an API
   * token cannot approve or reject") is the only actionable thing about it, and
   * dropping it in the move from the dialog to this region would have been the
   * sentence losing its point. On a `why: "left"` notice it is deliberately not
   * read: those hints are about pressing the control again, which is the one
   * thing a notice over another record may not invite.
   */
  describe?: (error: unknown) => { message: string; hint?: string | null } | null;
  /** The visitor scope this failure was published under, as a key. */
  scope: string;
}

interface OutlivedWrites {
  held: readonly OutlivedWrite[];
  listeners: Set<() => void>;
  next: number;
}

const OUTLIVED = new WeakMap<QueryClient, OutlivedWrites>();

function outlivedOf(client: QueryClient): OutlivedWrites {
  let found = OUTLIVED.get(client);
  if (found === undefined) {
    found = { held: [], listeners: new Set<() => void>(), next: 1 };
    OUTLIVED.set(client, found);
  }
  return found;
}

function announceOutlived(store: OutlivedWrites) {
  for (const listener of Array.from(store.listeners)) listener();
}

/** Put one on screen, handing back the id the hook needs to follow it. */
function publishOutlived(store: OutlivedWrites, entry: Omit<OutlivedWrite, "id">): number {
  const id = store.next;
  store.held = [...store.held, { ...entry, id }];
  store.next += 1;
  announceOutlived(store);
  return id;
}

/**
 * The re-read this notice was published alongside has settled.
 *
 * `answered` is the difference between the two endings, and it is the whole
 * reason this takes an argument: a notice that moved to `"done"` on every
 * settle told the person the controls were current after reads that came back
 * 503, over a screen still drawing the control the server had just refused —
 * which is the early claim this state exists to stop, one step later. See
 * `OutlivedWrite.reread`.
 *
 * A fresh array, because `useOutlivedWrites` compares the snapshot by identity.
 * A notice already dismissed is simply gone, and this is a no-op — the person
 * closing a notice is not a thing a late read may undo.
 */
/**
 * What one invalidated key is evidence of — see `refetch`.
 *
 * - `"answered"`: every reader this key had when the ask went out is still on
 *   screen and holding data the ask put there.
 * - `"unread"`: nobody was reading it, so no request was sent and there is
 *   nothing to have come back. Neither an answer nor a failure.
 * - `"lost"`: a read failed, was abandoned, or never left the browser.
 */
type ReadEvidence = "answered" | "unread" | "lost";

function rereadSettled(store: OutlivedWrites, id: number, answered: boolean) {
  if (!store.held.some((entry) => entry.id === id && entry.reread === "pending")) return;
  const next = answered ? ("done" as const) : ("failed" as const);
  store.held = store.held.map((entry) => (entry.id === id ? { ...entry, reread: next } : entry));
  announceOutlived(store);
}

/**
 * The failures waiting to be read, for this visitor, newest last.
 *
 * The shell renders them; every delivery screen is inside it, which is what
 * makes "the current screen" true whichever screen that now is.
 */
export function useOutlivedWrites(): readonly OutlivedWrite[] {
  const client = useQueryClient();
  const { user, isMocked } = useAuth();
  const preview = isMocked || user?.isMocked === true;
  const scope = scopeKey(readScope(DELIVERY_NAMESPACE, user, preview, "projects"));
  const store = outlivedOf(client);
  const subscribe = useCallback(
    (listener: () => void) => {
      store.listeners.add(listener);
      return () => {
        store.listeners.delete(listener);
      };
    },
    [store],
  );
  const snapshot = useCallback(() => store.held, [store]);
  const held = useSyncExternalStore(subscribe, snapshot, snapshot);
  // Filtered outside the snapshot: `useSyncExternalStore` compares by identity,
  // and a fresh array per read would never settle.
  return useMemo(() => held.filter((entry) => entry.scope === scope), [held, scope]);
}

/** Take one off the screen. The only control the notice carries. */
export function useDismissOutlivedWrite(): (id: number) => void {
  const client = useQueryClient();
  const store = outlivedOf(client);
  return useCallback(
    (id: number) => {
      const next = store.held.filter((entry) => entry.id !== id);
      if (next.length === store.held.length) return;
      store.held = next;
      announceOutlived(store);
    },
    [store],
  );
}

/* -------------------------------------------------------------------------- */
/* The write hook                                                              */
/* -------------------------------------------------------------------------- */

export type WriteStatus = "idle" | "pending" | "error" | "success";

/**
 * One request, as it was when it **started** — and for as long as it lives,
 * retries included.
 *
 * Its variables, its one `Idempotency-Key`, the very function that performs it,
 * and the objects it is *about*: which object's version it guards, which project
 * a refusal of it refuses, and which reads it moved. Every one of those is read
 * synchronously as the request goes out and carried with it; none is looked up
 * again after the `await`.
 *
 * Navigation is the reason. These screens are one mounted component per route
 * pattern, so walking from project A to an already-cached project B re-renders
 * the same hook with B's callbacks while A's write is still in flight — and a
 * callback read after the response lands answers for B. That is how A's landed
 * version became *B's* version floor: B's editor then waited for a refetch that
 * was never coming, with Save blocked, on a record the server had never moved.
 * A refusal of A's write would have buried B's records for the same reason.
 *
 * `authority` and `blocked` are deliberately **not** here: "is the server still
 * offering this?" and "may this surface write at all?" are questions about the
 * moment the request goes out, not about the moment it was pressed, and they are
 * asked before anything is sent rather than after.
 */
interface WriteIntent<V, T> {
  vars: V;
  key: string;
  run: UseDeliveryWriteOptions<V, T>["run"];
  /**
   * Which generation of this hook's life the request belongs to, and how its
   * screen named the record at that moment.
   *
   * The generation is what decides whether the answer may be published here at
   * all; the name is what the notice says when it may not. Both are read as the
   * request goes out, for the same reason the objects below are: by the time it
   * answers, this hook may be serving another record entirely.
   */
  generation: number;
  label: string;
  /**
   * Which thing *within* the collection this create is about, where the surface
   * composes requests for several of them in turn — see `WriteTarget.subject`.
   * `null` for every write whose target is already named by `guarded`.
   */
  subject: string | null;
  /** The object whose `If-Match` this write names, and whose floor it raises. */
  guarded: readonly unknown[] | null;
  /** The project a refusal of this write is scoped to; `null` for the area. */
  project: number | null;
  /** The reads this write affects, called with the answer once there is one. */
  invalidate: UseDeliveryWriteOptions<V, T>["invalidate"];
}

/**
 * The target as the hook holds it, with "nothing is selected" read as *unchanged*.
 *
 * A surface that serves a selection names it in the key — the revision a
 * decision dialog is open on, the task a board is accepting — and between two
 * selections that member is `null`. That is not a different record: closing a
 * dialog is not navigating to another one, and the panel notice a refusal left
 * behind is still about the row it was for. Worse, a refusal can *withdraw the
 * very action it refused*, which closes the dialog carrying the sentence (§11,
 * `w6-docs` review2) — if `null` opened a new generation, that refusal would
 * erase its own explanation.
 *
 * So an absent selection keeps the previous one, and only a *different* record
 * closes the generation. A member is absent when it is `null` or `undefined`;
 * every other value, `0` included, is a record.
 */
function resolveTarget(previous: readonly unknown[], next: readonly unknown[]): readonly unknown[] {
  if (previous.length !== next.length) return next;
  return next.map((member, index) => (member === null || member === undefined ? previous[index] : member));
}

/**
 * Is this the same record as before?
 *
 * Compared by **value**, exactly as a query key is — `deliveryKeys.projects()`
 * ends in a fresh `{}` of list parameters on every call, and an identity
 * compared by reference would therefore read as a new record on every render,
 * open a generation on every render, and loop.
 */
function sameTarget(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a.length === b.length && JSON.stringify(a) === JSON.stringify(b);
}

/**
 * What this request's target is called, as the request goes out.
 *
 * A string where the target is the record the screen is of; a function of the
 * variables where the row is a submit-time value and this is the only moment it
 * is known. See `WriteTarget.label`.
 */
function nameOf<V>(label: string | ((vars: V) => string), vars: V): string {
  return typeof label === "function" ? label(vars) : label;
}

/**
 * Which thing in the collection this request was for, as an entry key member —
 * `null` where the surface names none. See `WriteTarget.subject`.
 */
function subjectOf<V>(subject: ((vars: V) => string | number | null) | undefined, vars: V): string | null {
  const chosen = subject?.(vars);
  return chosen === null || chosen === undefined ? null : String(chosen);
}

/** `projectId` as the options allow it — a value, a function of the variables, or unset. */
function projectOfWrite<V>(
  subject: number | null | undefined | ((vars: V) => number | null),
  vars: V,
): number | null {
  return typeof subject === "function" ? subject(vars) : subject ?? null;
}

export interface WriteContext {
  /** The key to send. The same value comes back on a retry of the same intent. */
  idempotencyKey: string;
}

export interface WriteSuccess<T> {
  ok: true;
  data: T;
  version: number | null;
  replayed: boolean;
}
export interface WriteFailure {
  ok: false;
  error: ApiError;
  /** The server's answer left the outcome unknown; `retry()` reuses the key. */
  unknown: boolean;
}
/**
 * The request settled, and the surface that sent it is no longer looking at the
 * record it was sent for.
 *
 * Not a failure — it may well have landed, and the version floor, the refetch
 * and the refusal handling it set off all stand, because every one of those is a
 * fact about the object the request *named*. What has no meaning any more is the
 * **continuation**: `ok` is what every caller reads to decide whether to close
 * its dialog, empty its fields or navigate, and each of those is about the
 * record the press was made on. A decision reopened on task 301, superseded by a
 * walk to 302 and then answered `200 OK` closed *302's* dialog, mid-decision,
 * with no decision taken on 302 at all.
 *
 * So `ok` is false here for the same reason the hook suppresses `onSuccess`,
 * `data` and the `success` status for such a result: there is nothing on this
 * screen that this answer may finish. `superseded` says which of the two
 * `ok: false` cases it is, for a caller that wants to tell "nothing to finish"
 * from "refused".
 */
export interface WriteSuperseded {
  ok: false;
  superseded: true;
  /** Nothing was refused, so there is no refusal to report. */
  error: null;
  unknown: false;
}
export type WriteResult<T> = WriteSuccess<T> | WriteFailure | WriteSuperseded;

/**
 * One press whose outcome is still outstanding, as a screen-level notice reads
 * it — **one entry per target**, not one per surface.
 *
 * A panel's notice used to be about whichever of its writes was last pressed,
 * and a write holds one error: a panel serving many rows through one hook
 * therefore had one voice for all of them, and the newest press took it. Fail
 * member 31's role change, start its retry, remove member 32 successfully, then
 * let 31's retry fail, and nothing was left on screen — 32's press was the
 * latest and 32 had nothing to report. Fail 31's role change and then press
 * 32's, and 31's sentence is replaced by a request about another person
 * altogether; if 32 then succeeds the panel goes quiet over a change that never
 * landed. Either way a row's failure was lost without anybody being told.
 *
 * So every target keeps its own outcome, in its own words, under its own "Try
 * again" — which re-sends *that* row's request, the one pressed on it, with the
 * `Idempotency-Key` it was minted with and the `If-Match` it was minted
 * against. A list, because a person may be waiting on more than one answer at
 * once, ordered oldest first so an entry already on screen keeps its place when
 * another arrives beside it.
 */
export interface OutstandingWrite {
  /**
   * Unique across every hook the screen owns: this operation's own id, and the
   * object the request was for.
   *
   * The operation is half of it because two operations on one object are two
   * things a person may be waiting on — an icon upload and an icon delete are
   * both guarded on the project, and a delete that succeeded is not an answer to
   * an upload that failed.
   *
   * A create guards no object, so where the surface chooses *what* it creates
   * the chosen thing is named here too — see `WriteTarget.subject`. Without it
   * every add through one picker was a press on "the collection" and the second
   * one took the first's only voice, which is the same defect per-target
   * outcomes were introduced to end, one level down.
   */
  id: string;
  /** The object's full name, as this write's `identity.label` resolved it. */
  label: string;
  error: ApiError;
  /** The server's answer left the outcome unknown; the retry reuses the key. */
  unknown: boolean;
  /** When this outcome was filed, across every hook the screen owns. */
  at: number;
  /** Re-send *this* request: the same key, the same body, the same `If-Match`. */
  retry: () => Promise<unknown>;
  /**
   * Would it be allowed to go out right now?
   *
   * This entry's own row's live authority, re-read on every render, and the
   * read-only gate — the same question the control that launched it asks, and
   * the same answer: a refetch that withdraws the action takes this button too,
   * and the sentence explaining what happened stays.
   */
  canRetry: boolean;
}

/** One hook's record of a target whose outcome is still outstanding. */
interface OutcomeEntry<V, T> {
  id: string;
  label: string;
  error: ApiError;
  at: number;
  intent: WriteIntent<V, T>;
}

/**
 * The order outcomes were filed in, across every hook a screen owns.
 *
 * Module-level because a screen merges several hooks' lists into one notice and
 * they have to interleave: a per-hook counter would sort every member patch
 * ahead of every member removal however the answers actually arrived.
 */
let outcomeOrdinal = 0;

/**
 * The object a request was for, as an entry key.
 *
 * `guards(vars)` already names it — that is the object `If-Match` locks — so
 * this is the write target the audit means rather than a second notion of one.
 * A write that guards nothing (a create: there is no row yet) is keyed on the
 * collection, which is what its target is — unless the surface says *which*
 * thing in that collection the request was for, in which case that is the target
 * and the collection alone would merge several of them into one entry. See
 * `WriteTarget.subject`.
 */
function targetIdOf(operation: string, guarded: readonly unknown[] | null, subject: string | null): string {
  const object = guarded ? JSON.stringify(guarded) : "collection";
  return subject === null ? `${operation}|${object}` : `${operation}|${object}|${subject}`;
}

/**
 * The record a write surface is writing to **right now**.
 *
 * Required, and the third option required for the same reason `authority` and
 * `guards` are. These screens are one mounted component per route pattern, so
 * moving from project 41 to project 42 — or from one selected row to the next —
 * is a prop change, not a remount: the hook keeps its `status`, its `error` and
 * its retained intent, and every one of those is a statement about the record
 * that has just left. Each screen used to answer that for itself by calling
 * `reset()` at the right moment, and the screens that forgot were found one at a
 * time. Answering it here is what makes the reset structural: the hook opens a
 * new generation the moment the identity changes, so no caller can forget.
 */
export interface WriteTarget<V = unknown> {
  /**
   * The record, as key members — `["project", 42]`, `guardKeys.task(…)`, the
   * selected row's id. Compared member by member; a change is a new generation.
   *
   * It must be the **whole** write target, not just the project: where the
   * surface serves a selection, the selected row belongs in here too. One
   * mounted screen owns these hooks above its rows, so a decision refused for
   * task 41, cancelled, and then opened on task 42 put 41's sentence and 41's
   * "Try again" in 42's dialog — the project never changed.
   *
   * A *create* has no row yet, so it names the collection it creates into (the
   * project), which is the thing navigation changes.
   *
   * A member that is `null` or `undefined` means **nothing is selected**, which
   * is read as *unchanged* rather than as another record: see `resolveTarget`.
   * Closing a dialog is not navigating, and a refusal that withdraws the action
   * it refused closes that dialog itself.
   */
  key: readonly unknown[];
  /**
   * How a notice names that record once the screen has moved on — a title, not
   * an id, because an id is not a label. Changing it alone is not a new
   * identity: a refetch that renames a project must not drop a pending write.
   *
   * It names the **whole** target, like `key` — and where the two can differ,
   * this is the one that must still be whole. A press that submits a row
   * straight into a screen-level notice has no selection for `key` to hold (a
   * member's role change, a milestone card's Close, a board card's move: the row
   * is a submit-time value and nothing on the screen is pointing at it), so the
   * key is the screen's own record and the notice naming "Academy Platform" is
   * all the person was told about a change to one member of it.
   *
   * A **function of the variables** is therefore allowed, and is how such a
   * surface names the row: it is called as the request goes out — the one moment
   * the row is known — and the answer travels with the intent, so a retry that
   * fails two records later still says which member, candidate or task it was
   * for. A plain string is the right answer wherever the target really is the
   * record the screen is of.
   */
  label: string | ((vars: V) => string);
  /**
   * Which thing *inside* the collection a create is about, where the surface
   * composes requests for several of them one after another.
   *
   * Outcomes are filed one per target, and the target is the object `If-Match`
   * locks — `guards(vars)`. A create guards nothing, so every press through one
   * hook is a press on "the collection", and the second one **replaced** the
   * first's entry: on the member picker, candidate B's press erased candidate
   * A's unconfirmed 500 ("this may have landed"), and B landing cleared it
   * outright. A's original-key Try again — the only way to find out whether a
   * membership row exists — went with it, which is the gap G4 was un-waived for
   * once over, in the one place the un-waiver did not reach.
   *
   * So a surface that *chooses* what it creates says so here, as a stable id of
   * the thing chosen (the candidate's `user_id`). It is resolved as the request
   * goes out and carried on the intent, like `label` and `guarded`: a retry is
   * the same request about the same subject, so it lands on its own entry and
   * keeps its ordinal, while another subject's press files beside it.
   *
   * Deliberately **not** every create. Where the thing being created is the one
   * draft a dialog holds — a milestone, a project, a document, a task — a second
   * press is that same draft once more, and replacing its entry is the intended
   * answer; keying those per press would leave a 422 about a title the person has
   * since corrected standing under a Try again that re-sends it.
   *
   * It does not touch the concurrency guards: `pendingRef` is per generation, and
   * `guards`, `If-Match` and the `Idempotency-Key` are untouched. This is the
   * identity of a *report*, not of a request.
   */
  subject?: (vars: V) => string | number | null;
}

export interface UseDeliveryWriteOptions<V, T> {
  /** Perform the call. The hook supplies the key; the caller supplies `If-Match`. */
  run: (vars: V, ctx: WriteContext) => Promise<DeliveryResponse<T>>;
  /**
   * The record this surface is writing to — see `WriteTarget`.
   *
   * Required. A change opens a new generation: the status, the error and the
   * retained intent's right to publish here all belong to the record that has
   * gone, and a "Try again" drawn from them would re-send its request under its
   * `Idempotency-Key` and its `If-Match`, which is not a press the new record's
   * reader may be invited to make.
   *
   * Its `label` may be a function of the variables, for the surfaces whose row
   * is only known as the press is made — see `WriteTarget.label`.
   */
  identity: WriteTarget<V>;
  /**
   * The area's own words for a refusal, for the one notice this hook raises
   * itself: the one on the screen a failed write outlived (`OutlivedWrite`).
   *
   * Unset means `deliveryMessage`, the W5 vocabulary. The documents surfaces
   * pass `documentMessage`, exactly as they pass it to their `WriteNotice`.
   */
  describe?: (error: unknown) => { message: string } | null;
  /**
   * The reads this write affects, relative to the visitor scope. Every write
   * response lacks `allowed_actions`, so a screen may never patch its cache from
   * one: it refetches.
   *
   * Captured as the request starts and called with the answer when it lands, so
   * the reads refetched are the ones this write moved — not the ones belonging
   * to a project the screen navigated to in the meantime.
   */
  invalidate?: (vars: V, data: T) => readonly (readonly unknown[])[];
  onSuccess?: (result: WriteSuccess<T>, vars: V) => void;
  /**
   * The project this write is about, when it is about one. A function where
   * only the variables know — the Reviews queue writes across projects.
   *
   * It is what a refusal is scoped to: a 403/404 on a write against project 12
   * buries project 12's cached reads and leaves every other project alone. A
   * write with no project — `POST /projects` — leaves it unset, and a refusal
   * there is the area's.
   *
   * Resolved as the request starts and carried with it, like `guards`: the
   * project a refusal refuses is the one the request was sent for.
   */
  projectId?: number | null | ((vars: V) => number | null);
  /**
   * The server action this write performs, re-read from the **live** record.
   *
   * Required, and required for a reason: "is the server still offering this?"
   * was asked by each screen separately, and the screens that forgot were found
   * one at a time — four panel retries, one dialog, one disclosure. Every write
   * goes through this hook, so this is the one place the question can be asked
   * for all of them, and a new surface cannot be written without answering it.
   *
   * It is called with the intent's own variables each time the request goes out,
   * on the first attempt and on every retry, and it is read through a ref — so
   * it closes over the *current* render's read. That is what makes a withdrawn
   * authorization bite: the intent keeps the row it was minted for (the version
   * the key was minted against), while the authority is looked up in the list as
   * the last refetch left it. A write whose record has left the read entirely
   * returns `undefined`, which fails closed.
   *
   * Give it the action behind the control that launched the write — the same
   * `ActionState` the button is rendered from. Then the button and the handler
   * can only ever agree.
   */
  authority: (vars: V) => ActionLike | undefined | null;
  /**
   * The object this write's `If-Match` guards — `guardKeys.task(…)` and
   * friends — or `null` for a write that guards nothing (a create).
   *
   * Required, and for the same reason `authority` is: a landed write moves the
   * guarded row's version, the cache does not learn that until the refetch
   * answers, and a draft opened in between would pin the version the write
   * replaced. Answering here is what publishes the new version as a floor, so
   * the next draft on that object cannot open behind it. A surface that forgot
   * would hand its own visitors a 412 they caused themselves, which is exactly
   * the kind of per-surface omission this codebase has paid for before.
   *
   * It names the *guarded* object, not the one the response describes: the icon
   * routes return an icon and are guarded on the project.
   *
   * Asked once, as the request starts, and the answer travels with the request
   * to the end — including through a retry, which is the same request about the
   * same row. Unlike `authority` this is deliberately *not* re-read afterwards:
   * it says what this write is about, and that cannot change while it is in
   * flight, however far the screen around it has navigated. See `WriteIntent`.
   */
  guards: (vars: V) => readonly unknown[] | null;
  /**
   * This surface renders no write control at all — the compact shell, where the
   * projects screens are read-only.
   *
   * The message a failed desktop write left stays readable through a rotation,
   * but every control that would send a request goes, and a retry is a request.
   * Passing it here refuses the write itself rather than only hiding a button,
   * so a handler reached any other way (an Enter on a field, a focus-held
   * `aria-disabled` control, a race with the media query) cannot get one out.
   */
  blocked?: boolean;
  /**
   * "This refusal left the reads behind the screen stale."
   *
   * 412 and 428 say so by their status, and an unknown outcome says so by not
   * knowing — those three are refetched for every surface. A **409** does not:
   * most of them are a fact about the record the screen is already showing
   * ("another revision landed first", "that revision already carries a
   * decision", "this document is archived"), and the copy for those states tells
   * the person the screen has been reloaded. That sentence is a claim, and this
   * is the option that makes it true; a surface whose copy makes no such claim
   * leaves it unset and nothing is re-asked.
   *
   * Asked once, when the refusal arrives, and only for a refusal the server
   * answered — a never-sent request and a concealed one never reach it.
   */
  staleAfter?: (error: ApiError) => boolean;
  /**
   * Is this refusal about the **object** the write named, or about something
   * else entirely? Default: about the object.
   *
   * A 401, the password-change 403 and the disabled-account 403 all mean the
   * records this screen is showing may no longer be the visitor's to see, so
   * they are buried. What happens to the *session* beside the burial is not one
   * rule: `useRefusalHandler` reconciles against `GET /session` for the 401 and
   * sends the account to the change-password screen for its own 403, while the
   * disabled-account 403 (§11 row 5, the generic `HTTP_ERROR`) is read as an
   * ordinary denial and **only** conceals — no sign-out happens on that path,
   * which is a session-layer gap raised upward rather than patched here.
   *
   * An area that can name a refusal which is about neither the object nor the
   * account says so here, and returning `false` skips the burial only: the
   * error is still published and the write is still refused. Fails closed —
   * anything the caller does not recognise keeps the concealment.
   *
   * **A second guard, as of Leonardo's write-403 ruling.** The one refusal this
   * was built for, W6's `APPROVAL_REQUIRES_HUMAN_SESSION`, is now answered by
   * `isWriteRefusal` *before* this is consulted, together with the generic 404
   * it shares a rule with — because "do not bury" was only half of what that
   * row needed, and the other half (say it where the withdrawal cannot close it
   * over) could not be expressed per area. So on a write no error reaches this
   * option today. It is kept because it states the area's own answer to the
   * question, and because narrowing the central branch later must not silently
   * re-bury the row; the test that pins the row is
   * `w6-write-403.test.tsx`, not this option.
   */
  conceals?: (error: ApiError) => boolean;
}

export interface DeliveryWrite<V, T> {
  status: WriteStatus;
  pending: boolean;
  error: ApiError | null;
  /** True while `error` is a failure whose server-side outcome is unknown. */
  unknown: boolean;
  data: T | null;
  submit: (vars: V) => Promise<WriteResult<T>>;
  /**
   * Re-send the last intent: the **same** `Idempotency-Key`, and the same
   * request it was minted for — the same target, body and `If-Match`.
   *
   * Refused on exactly what `submit` is refused on, re-read at the moment it
   * runs: the surface being read-only, and the server still offering the action
   * behind the retained intent.
   */
  retry: () => Promise<WriteResult<T>>;
  /**
   * Is there an intent to re-send, and would it be allowed to go out?
   *
   * What a "Try again" control is *rendered* from — the render-time half of the
   * same question `retry()` asks as it runs. A refetch that withdraws the
   * action takes the button with it, exactly as it takes the button that
   * launched the write; the notice explaining what happened stays, because that
   * is what happened.
   */
  canRetry: boolean;
  /**
   * Every press through this hook whose outcome is still outstanding, one entry
   * per **target** — see `OutstandingWrite`.
   *
   * What a screen-level notice is drawn from, in place of `error`: `error` is
   * one slot for a surface that may serve forty rows through one hook, so the
   * row pressed second took the row pressed first's only voice. A single-target
   * surface (a dialog, a form) reads `error` as before — there it is the same
   * one fact, and this list is that fact with nothing else in it.
   */
  outstanding: OutstandingWrite[];
  reset: () => void;
}

/**
 * The one write path the delivery screens use.
 *
 * - `Idempotency-Key` is minted per **intent**. A retry after a timeout, a
 *   dropped connection or a 5xx re-sends the same key, so a write that did land
 *   replays its stored receipt instead of writing twice; a new `submit()` is a
 *   new intent and mints a new key. The key is bound to the object it was
 *   minted against, because both live in the same `WriteIntent` and only ever
 *   travel together: the call that carries a key is the one captured with it,
 *   closed over the record the press was drawn on. So a key minted for document
 *   41 cannot go out on 42 even when the screen has moved there — the retry
 *   re-sends 41's request, keyed and `If-Match`ed for 41, and 42's own first
 *   press is a new intent under a new key. Were the two ever recombined the
 *   server would answer 42's archive out of 41's stored receipt.
 * - `If-Match` comes from the caller, because only the screen knows which object
 *   the route guards — 412 and 428 are reported, never worked around, and both
 *   refetch the affected reads so the person sees the row as it now is.
 * - Every settled write invalidates the reads it affects: write responses carry
 *   no `allowed_actions`, so the screen's authority has to be re-read. A 412 or
 *   428 invalidates too — the record moved, and the stale copy on screen is the
 *   reason the write was refused.
 * - The handler refuses repeats while pending, so a control that keeps focus
 *   with `aria-disabled` cannot double-submit.
 */
export function useDeliveryWrite<V, T>(options: UseDeliveryWriteOptions<V, T>): DeliveryWrite<V, T> {
  const { run, invalidate, onSuccess, projectId, authority, guards, blocked = false, staleAfter, conceals, identity, describe } = options;
  const client = useQueryClient();
  const { user, isMocked } = useAuth();
  const preview = isMocked || user?.isMocked === true;
  const [status, setStatus] = useState<WriteStatus>("idle");
  const [error, setError] = useState<ApiError | null>(null);
  const [data, setData] = useState<T | null>(null);
  /**
   * Which generations have a request in flight — not *whether* one does.
   *
   * The flag it replaces belonged to the surface, and the surface outlives the
   * record: nothing aborts a write, so a save pressed on project 41 is still out
   * when the screen re-renders on 42, and 42's first press met a guard held by a
   * request about another record. It was refused as a repeat — the one refusal
   * that means "wait, this is already saving" — on a screen where nothing was
   * being saved, and refused *silently*, because that branch published nothing
   * at all. The press did nothing and said nothing.
   *
   * So the guard is per generation, which is per record. Two requests may then
   * be in flight at once — the record the person left and the one they are on —
   * which was always true of the network; only the *display* was ever single.
   * Each attempt adds its own generation on the way out and removes it in
   * `finally`, so one settling cannot clear another's guard, and a repeat is
   * only ever a second press about the same record.
   */
  const pendingRef = useRef<Set<number>>(new Set());
  /**
   * This hook's own id, so a merged notice can tell its entries from a sibling
   * hook's and React can key them — see `OutstandingWrite.id`.
   */
  const operation = useId();
  /**
   * Every target this hook has an outstanding outcome for — see
   * `OutstandingWrite`. Display state, so an identity change and `reset()` clear
   * it exactly as they clear `error`.
   */
  const [outcomes, setOutcomes] = useState<OutcomeEntry<V, T>[]>([]);
  /**
   * File an outcome against its own target, replacing that target's previous
   * one and leaving every other target's alone.
   *
   * The ordinal of an entry already on screen is **kept**: a retry that fails
   * again is the same row's answer once more, and letting it jump to the end of
   * the list would move a sentence the person is already reading.
   */
  const fileOutcome = useCallback((entry: Omit<OutcomeEntry<V, T>, "at">) => {
    setOutcomes((prev) => {
      const at = prev.find((held) => held.id === entry.id)?.at ?? (outcomeOrdinal += 1);
      return [...prev.filter((held) => held.id !== entry.id), { ...entry, at }].sort((a, b) => a.at - b.at);
    });
  }, []);
  /** This target has answered; it has nothing outstanding any more. */
  const clearOutcome = useCallback((id: string) => {
    setOutcomes((prev) => (prev.some((held) => held.id === id) ? prev.filter((held) => held.id !== id) : prev));
  }, []);
  /**
   * Is the surface that owns this hook still on screen?
   *
   * The generation answers "has this screen moved to another record"; it cannot
   * answer "has this screen gone". A panel unmounted while its retry is in
   * flight — a disclosure closed, a tab left, a list row that stopped matching a
   * filter — has the *same* generation, so a refusal arriving afterwards passed
   * the guard and was published with `setError` into a tree React had already
   * thrown away: no notice anywhere, no report, a write that failed in silence.
   *
   * So an unmounted owner counts as superseded, which routes the failure to the
   * `OutlivedWrite` notice the shell renders instead. Set in an effect rather
   * than assumed, because React may mount, unmount and mount again (StrictMode
   * does exactly that) and the second mount is a live screen.
   */
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  /**
   * The intent in flight or last settled — see `WriteIntent`. The function it
   * holds matters as much as the key: a screen closes over the version it was
   * holding when the person pressed, so re-running the *current* one would send
   * a newer `If-Match` under a key minted for the older request — and if the
   * first attempt did commit, that second request would overwrite whatever
   * landed in between. The objects it holds travel for the same reason: a retry
   * is the same request once more, about the same row of the same project.
   */
  const intentRef = useRef<WriteIntent<V, T> | null>(null);
  /**
   * Which episode of this hook's life the state on screen belongs to.
   *
   * Nothing aborts a write — `call` chains only React Query's own signal, and a
   * POST that has left the browser is a request the server may still be acting
   * on, so cancelling it would be a lie about what happened. One component
   * serves every `/projects/:projectId/documents/:documentId`, so moving
   * between two records is a prop change, not a remount: the screen resets its
   * writes during the render that first sees the new id, and the request
   * pressed on the old one is still in flight. Published afterwards it put that
   * record's refusal — and, with it, a "Try again" for an intent minted against
   * document 41's version under 41's `Idempotency-Key` — on top of document 42.
   *
   * `reset()` opens a new generation, and so does a change of `identity` — the
   * screen no longer has to remember to call it. A request carries the
   * generation it was minted in and may only publish into that one; a failure
   * that may not publish here is published as an `OutlivedWrite` instead, so it
   * is still reported, on the screen that now exists, naming the record it was
   * for. Deliberately the *display* alone: the
   * refusal handling, the version floor and the invalidation all describe the
   * object the request named, which is still a fact however far the screen has
   * since navigated — the same rule the documents binary read's generation
   * keeps.
   *
   * This ref is the **committed** generation, which is the only one a request
   * in flight may be measured against: it moves in `reset()`, which is an event
   * and therefore a thing that happened, and otherwise only in the layout
   * effect below, once the render that opened the new episode has committed.
   * See `episode`.
   */
  const generationRef = useRef(0);
  /**
   * Where a new generation's number comes from.
   *
   * An allocator rather than an increment of the committed one, because a
   * render may ask for a number and then never commit — React replays a render
   * it threw away, and a transition render may be abandoned altogether. Those
   * numbers are simply never used by anything; what a generation has to be is
   * *different*, never consecutive.
   */
  const nextGenerationRef = useRef(0);
  /**
   * The options as the **committed** render left them.
   *
   * Read through refs so `submit` and `retry` stay stable across renders — a
   * control that holds focus while pending must not be re-created mid-press —
   * and, for `authority`, `blocked` and `guards`, because a ref is what makes
   * the lookup *live*: a closure captured once would answer with the read as it
   * was when the person pressed, while a ref answers with the read as the last
   * refetch left it.
   *
   * Every one of them is published by the commit-phase effect below, beside the
   * generation, and never during the render itself. React throws renders away —
   * it replays one it discarded, and it abandons a transition render that
   * suspends — and a ref written during a render that never commits keeps the
   * write. Record 41 was still on screen, a transition to 42 had run and been
   * abandoned, and `runRef`/`onSuccessRef` already held 42's closures: Save sent
   * **42's** request from 41's screen, and the write already in flight on 41
   * completed through 42's `onSuccess`. Nothing of 42 was ever drawn.
   *
   * So the options travel with the generation, which is the other half of the
   * same fact: the committed render is the one the person is looking at, and the
   * callbacks a press runs have to be that render's. `useRef(...)` seeds them
   * from the first render, which is a render that does commit before anything
   * can press anything.
   */
  const runRef = useRef(run);
  const invalidateRef = useRef(invalidate);
  const onSuccessRef = useRef(onSuccess);
  const refusal = useDeliveryRefusal();
  const refusalRef = useRef(refusal);
  const projectIdRef = useRef(projectId);
  const authorityRef = useRef(authority);
  const blockedRef = useRef(blocked);
  const guardsRef = useRef(guards);
  const staleAfterRef = useRef(staleAfter);
  const concealsRef = useRef(conceals);
  // The name travels with the intent, so the notice a failure raises on another
  // screen says what this screen called the record while it was here. A function
  // is read as the request goes out, which is when a submit-time row is known —
  // see `WriteTarget.label`. Published at commit with the rest: the name of a
  // record a render only considered is not this screen's name for anything.
  const labelRef = useRef(identity.label);
  // Which thing in the collection a press is for, where the surface chooses one
  // — read as the request goes out, for the same reason the label is, and
  // published at commit with the rest. See `WriteTarget.subject`.
  const subjectRef = useRef(identity.subject);
  const describeRef = useRef(describe);

  /**
   * The identity change, handled where no caller can forget it.
   *
   * During the render that first sees the new record — React's documented
   * "adjust state while rendering", never an effect, so nothing is ever
   * committed showing the old record's sentence against the new one. It is the
   * display alone that goes, exactly as `reset()` drops it: a new generation,
   * `idle`, no error, no data.
   *
   * The retained intent deliberately stays. A retry is the request it always
   * was — the same target, the same body, the same `If-Match`, the same
   * `Idempotency-Key` — and `w5ui-floor-navigation.test.tsx` pins that a retry
   * the person started still completes against the object it named, raising
   * *that* object's floor. What the new screen may not do is offer that press:
   * `canRetry` below is false from here on, because the intent belongs to a
   * generation that has closed.
   *
   * The record it compares against is held in **state**, not in a ref, which is
   * the half of that pattern that is easy to get wrong. React may start a render
   * and throw it away, and a ref written during one it threw away keeps the
   * write: the hook would hold the new record while the committed `status` and
   * `error` still described the old one — stale words on screen that nothing
   * would clear, because the comparison now says there is nothing to clear.
   * Through state, the new record and the dropped display commit together or not
   * at all. `DocumentRecord` pins its open dialog the same way.
   *
   * The **generation travels with it, in the same state**, for the half of that
   * reason that is easier still to get wrong. A render that asks for a new
   * episode may never commit: React throws a render away and replays it, and a
   * transition render that suspends may be abandoned entirely — the person
   * started walking to record 42, the walk never happened, and they are still
   * reading 41. A generation written into a ref during that render survives the
   * render that produced it, so the save still out on 41 came back to a hook
   * that had moved on without it: its answer was discarded as superseded and
   * `status` stayed `pending` for good, with Save disabled on a record nothing
   * was saving. So the number is allocated here and *published* to the requests
   * in flight only by the layout effect below, which runs when this render
   * commits and not otherwise.
   */
  const [episode, setEpisode] = useState(() => ({ target: identity.key, generation: 0 }));
  const resolvedTarget = resolveTarget(episode.target, identity.key);
  if (!sameTarget(episode.target, resolvedTarget)) {
    setEpisode({ target: resolvedTarget, generation: (nextGenerationRef.current += 1) });
    setStatus("idle");
    setError(null);
    setData(null);
    /* The per-target outcomes are the same display state at another scale: every
       one of them is a sentence about a row of the record that has just left,
       under a Try again that would re-send that record's request. */
    setOutcomes([]);
  }
  /**
   * The new episode **and the options it came with**, told to the requests in
   * flight and to the next press — once this render has committed.
   *
   * A layout effect rather than an ordinary one: effects that run after paint
   * are scheduled, and a response settling in between would be published into
   * the display this render has just cleared. The commit phase is one
   * synchronous block, so nothing can settle between the render above and this.
   *
   * No dependency array, because the options are not a dependency of anything
   * here — they are what is being published, and every commit is a new answer to
   * "what is on screen now". A render React threw away publishes nothing: that
   * is the whole point. Before this, the generation waited for the commit and
   * the callbacks did not, so an abandoned transition to record 42 left `run`,
   * `onSuccess`, `authority`, `guards` and the rest describing 42 while 41 was
   * still the record on screen and 41's own write was still in flight — see
   * `runRef`.
   */
  useLayoutEffect(() => {
    if (episode.generation !== generationRef.current) generationRef.current = episode.generation;
    runRef.current = run;
    invalidateRef.current = invalidate;
    onSuccessRef.current = onSuccess;
    refusalRef.current = refusal;
    projectIdRef.current = projectId;
    authorityRef.current = authority;
    blockedRef.current = blocked;
    guardsRef.current = guards;
    staleAfterRef.current = staleAfter;
    concealsRef.current = conceals;
    labelRef.current = identity.label;
    subjectRef.current = identity.subject;
    describeRef.current = describe;
  });

  const scope = readScope(DELIVERY_NAMESPACE, user, preview, "projects");
  const floors = floorsOf(client);
  const outlived = outlivedOf(client);
  const scopeOfWrites = scopeKey(scope);

  /**
   * Re-ask the reads a write affected, and say whether they came back.
   *
   * Returns when every one of them has settled — which only the refusal branch
   * waits for, because only it says something about the re-read in front of the
   * person. Every other caller is firing and forgetting, as it always was, and
   * says so with `void`. Never rejects: a read that failed has still settled,
   * and a notice may not be left claiming a re-read is in flight because one of
   * the keys came back 503.
   *
   * `true` means every read this invalidation actually re-asked **came back
   * with records** — which is the only thing that entitles the refusal notice to
   * say the controls beside it are current. Settling is not answering, so the
   * answer is read as evidence of the reads themselves rather than off the
   * aggregate promise, which resolves for several things that are not an answer:
   *
   * - a read that **failed**. `throwOnError` is what surfaces that at all:
   *   `refetchQueries` swallows every individual failure by default
   *   (`promise.catch(noop)`), so the aggregate promise resolved identically
   *   whether the record came back or every key answered 503 — which is exactly
   *   the claim this function was asked for and could not make.
   * - a read that was **abandoned**. query-core cancels a fetch whose last
   *   observer goes with `revert: true` when the query function consumed
   *   `signal` (`removeObserver`), and `Query.fetch` *resolves* such a fetch with
   *   the restored data rather than rejecting it — so leaving the record, or
   *   walking to a sibling one, while the re-read was in flight settled the
   *   invalidation with the cache untouched and nothing asked a second time. The
   *   abandoned query is also no longer *active*, and `[].every(…)` is `true`,
   *   so reading the answer off the list of readers that are left turned
   *   "nothing came back" into "everything came back".
   * - a read the browser **paused**, offline. query-core returns
   *   `Promise.resolve()` for a fetch that was paused at the start
   *   (`isPaused ? Promise.resolve() : promise`), so an offline re-read resolves
   *   without a request having left at all. It writes no data, so the freshness
   *   test below answers it without naming `fetchStatus` — and keeps answering
   *   it after a resume, where the same read did eventually come back.
   * - **nothing to re-ask.** A write names the whole family of reads its change
   *   could have moved, and most of those keys have no reader on the screen the
   *   press was made from: `refetchQueries` sends a request for the *active*
   *   entries alone, so a key nobody is reading is evidence of nothing either
   *   way — it is neither an answer nor a failure, and a re-read in which every
   *   key was like that is a claim about a request that was never made.
   *
   * So each key is judged on the readers it had **when the ask went out**: they
   * have to still be on screen and holding data this invalidation put there.
   * Failing closed is deliberate throughout — the notice's other sentence only
   * says the controls *may* still change, which stays true however the re-read
   * ended.
   */
  const refetch = useCallback(
    (keys: readonly (readonly unknown[])[]): Promise<boolean> => {
      const cache = client.getQueryCache();
      const asked = keys.map((key) => {
        const queryKey = [...scope, ...key];
        /* The readers this key has on screen as the ask goes out — which is
           exactly the set query-core is about to re-ask — and what each of them
           is holding. `dataUpdateCount` moves only when data is written, and a
           cancelled fetch restores the state captured at fetch start, count
           included, so an abandoned read cannot leave evidence behind. */
        const reading = cache
          .findAll({ queryKey, type: "active" })
          .map((entry) => ({ entry, held: entry.state.dataUpdateCount }));
        return client
          .invalidateQueries({ queryKey }, { throwOnError: true })
          .then((): ReadEvidence => {
            if (reading.length === 0) return "unread";
            /* Matched by hash, not by count: a reader that went and a newcomer
               under the same key prefix are the same *number* of readers.
               Walking from document 41 to 42 is exactly that — the invalidated
               key is the project's, 41's read is abandoned and 42's answers —
               and 41 is the record the notice is about. */
            const live = new Set(cache.findAll({ queryKey, type: "active" }).map((entry) => entry.queryHash));
            return reading.every(
              ({ entry, held }) =>
                live.has(entry.queryHash) && entry.state.status === "success" && entry.state.dataUpdateCount > held,
            )
              ? "answered"
              : "lost";
          })
          .catch((): ReadEvidence => "lost");
      });
      return Promise.all(asked).then(
        (answers) => answers.every((answer) => answer !== "lost") && answers.includes("answered"),
      );
    },
    // The scope members are the visitor identity; spreading them keeps the
    // callback honest when a session change rewrites the scope.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [client, ...scope],
  );

  const perform = useCallback(
    async (intent: WriteIntent<V, T>): Promise<WriteResult<T>> => {
      const { vars, key, run: send, guarded, project, invalidate: affected, generation, label, subject } = intent;
      // The generation the *intent* was minted in, not the one this attempt
      // starts in: that is the whole point — by the time it settles,
      // `generationRef` may belong to the record that replaced this one, and a
      // retry of a request minted before the move is still about the old one.
      // An owner that has gone altogether counts the same way: see `mountedRef`.
      const superseded = () => generation !== generationRef.current || !mountedRef.current;
      /**
       * A control that keeps focus while pending stays clickable on purpose
       * (aria-disabled, not disabled), so the refusal lives here — and it is a
       * refusal of a second press about *this* request's own record, the only
       * press that is a repeat of it. See `pendingRef`.
       *
       * Published, not merely returned: a press that disappeared without a word
       * is what this branch used to be. The status is deliberately left as it
       * is — the request this refuses is still out, and `pending` is how every
       * control on the surface knows that — so the sentence stands beside a
       * surface that is still saving, which is exactly what it says. And only on
       * the screen it belongs to: a repeat of an intent whose screen has gone is
       * reported by the attempt already in flight, wherever that reports.
       */
      const target = targetIdOf(operation, guarded, subject);
      if (pendingRef.current.has(generation)) {
        const already = inFlight();
        if (!superseded()) {
          setError(already);
          /* Filed against the row it is about, like every other outcome: on a
             panel serving many rows, "this change is already being saved" has to
             say which change, and the request it refers to is still out and will
             replace this entry with its own answer. */
          fileOutcome({ id: target, label, error: already, intent });
        }
        return { ok: false, error: already, unknown: false };
      }
      /**
       * Nothing goes out from a surface that renders no write controls, and
       * nothing goes out on authority the server has withdrawn — the first
       * attempt and every retry alike, since a retry *is* the request again.
       *
       * Read here, as the request is about to go out, rather than when the
       * control was drawn: between the two sits the refetch every write
       * performs, which is exactly where a demotion, a handed-over acceptance
       * or a self-acceptance refusal arrives. The error is published so the
       * person is told why their press did nothing; it is classified as
       * never-sent, so the notice does not offer to try again and does not
       * claim the change may have landed.
       */
      const stop = blockedRef.current ? readOnlySurface() : !isActionLive(authorityRef.current(vars)) ? withdrawn() : null;
      if (stop) {
        /* Reported on the screen the press belongs to — or, where that screen
           has moved on, on the one the person is reading now, exactly as every
           other failure of this request is. A `setError` here would put a
           sentence about the record they left on top of the record they are on;
           dropping it would be the silence this notice exists to end. */
        if (superseded()) {
          publishOutlived(outlived, { label, error: stop, describe: describeRef.current, scope: scopeOfWrites, why: "left" });
        } else {
          setError(stop);
          setStatus("error");
          fileOutcome({ id: target, label, error: stop, intent });
        }
        return { ok: false, error: stop, unknown: false };
      }
      pendingRef.current.add(generation);
      /* The retained intent is what a Try again re-sends, so only a request that
         may publish here may be recorded here: an attempt minted in a generation
         that has since closed must not replace the intent the *current* record's
         notice is holding. */
      if (!superseded()) intentRef.current = intent;
      /* Pending is a statement about this surface, so an attempt that may not
         publish here does not make it. A retained retry re-sent after the screen
         moved on — the W5 contract, deliberately kept — set the new record to
         pending and then, superseded, never cleared it: Save stayed disabled, on
         a record nothing was saving, for good. */
      if (!superseded()) {
        setStatus("pending");
        setError(null);
      }
      try {
        const response = await send(vars, { idempotencyKey: key });
        const result: WriteSuccess<T> = { ok: true, ...response };
        /**
         * The row has moved, and this is the first — for a while, the only —
         * place that knows it. Published *before* anything below, because
         * `onSuccess` is what closes an edit dialog, and the person may reopen
         * it in the same breath: the floor has to be standing by the time the
         * next draft asks what version this object is at.
         *
         * `guarded` is the object this request named when it *started*, not the
         * one this hook's props name now — the two differ for exactly as long as
         * a write outlives the screen it was pressed on. See `WriteIntent`.
         */
        if (guarded) {
          raiseVersionFloor(floors, scope, guarded, response.version ?? bodyVersion(response.data));
        }
        /**
         * A write that landed after its screen moved on still moved the row, so
         * the floor above and the invalidation below stand. What does not is
         * anything the replacing record would wear: `data`, a `success` status,
         * and `onSuccess` — which closes a dialog, clears a form or navigates,
         * each about the record this request was pressed on and none of them
         * about the one on screen.
         *
         * The **returned** result is the other half of that, and suppressing
         * `onSuccess` alone left it open: the decision dialogs do not take a
         * success callback at all, they `await` the press and close on `.ok`.
         * A reopen pressed on task 301, superseded by a walk to 302 and then
         * answered 200, closed 302's dialog with no decision taken on 302. So
         * the answer a superseded caller gets says there is nothing here to
         * finish — see `WriteSuperseded`.
         */
        if (superseded()) {
          void refetch(affected?.(vars, response.data) ?? []);
          return { ok: false, superseded: true, error: null, unknown: false };
        }
        setData(response.data);
        setStatus("success");
        /* This target has answered, so it has nothing outstanding — and only
           this one: a role change that landed for member 32 is not an answer to
           the removal of member 31 that failed beside it. */
        clearOutcome(target);
        void refetch(affected?.(vars, response.data) ?? []);
        onSuccessRef.current?.(result, vars);
        return result;
      } catch (cause) {
        const apiError =
          cause instanceof ApiError
            ? cause
            : new ApiError("The write could not be completed.", { status: 0, code: "network_error" });
        // Only into the generation that asked. A refusal of the write pressed on
        // document 41 is not a sentence about document 42, and a Try again drawn
        // from it offers 42's reader a re-send of 41's request — 41's version,
        // under 41's key — which is not a press 42's screen may invite.
        // Everything below still runs: see `generationRef`.
        const outlivedScreen = superseded();
        if (!outlivedScreen) {
          setError(apiError);
          setStatus("error");
          /* And against the row it was for, which is what a shared notice reads:
             `error` is one slot, so on a panel serving many rows the press made
             second used to take the press made first's only voice. */
          fileOutcome({ id: target, label, error: apiError, intent });
        }
        // A refusal is not an ordinary error: it is answered exactly as a
        // refused *read* is answered, by `useRefusalHandler`, because it says
        // exactly what a refused read says. Each of its three branches buries
        // what was refused — otherwise the records the server has just refused
        // stay on screen behind the error — and what else it does differs by
        // status, which is worth stating precisely because this comment used to
        // claim all three reconciled the session:
        //   - 401: the session every cached record was read under is gone, so
        //     the burial is session-wide and `refreshSession()` asks who, if
        //     anyone, is still signed in. The only branch that reconciles.
        //   - the password-change 403: `requirePasswordChange()`, which puts the
        //     account on the change-password screen.
        //   - any other 403/404, which includes `"Account is disabled"` (§11
        //     row 5, a generic `HTTP_ERROR`): `isDenial`, which **conceals and
        //     nothing more**. The disabled account is told apart from an
        //     authority refusal only by a message, so the screen answers it the
        //     way it answers every "you may not see this" — with the generic
        //     not-found over the buried records. Signing such a session out is
        //     the session layer's to do and it does not do it on this path (the
        //     login form has the only disabled-account sign-out); nothing is
        //     duplicated here, and the gap is Michelangelo's to route.
        // Nothing is invalidated afterwards: a refetch would re-ask for what was
        // refused.
        // What no longer reaches here is a refusal of the *write*: the branch
        // above answers the generic 404 and §11 row 8 before this, because
        // neither says the records may not be read. See `isWriteRefusal`.
        // `project` is the one this request was sent for, read when it started:
        // a refusal must bury the records of the project that was refused, not
        // of whichever project the screen has since moved to.
        // `aggregates`: a refused write is also refused in the cross-project
        // queue, where the same task record sits with its own Accept.
        /**
         * The screen this failure belongs to is gone, so nobody has been told.
         *
         * `setError` above was refused for the right reason and the retry gate
         * with it; dropping the fact as well would be a write that failed in
         * silence. One non-blocking notice on whatever screen the person is on
         * now, naming the record it was for, with nothing to press — the press
         * it could offer re-sends another record's request.
         *
         * Published **before** the refusal below, and for a refusal as much as
         * for anything else. "The screen answers a 403/404 itself" is only true
         * of the screen the refusal belongs to: burying project 41's records
         * tells somebody reading project 41, and this person is reading 42,
         * where nothing changed and nothing was said. Their press on 41 simply
         * disappeared. This is the one sentence saying the change did not land.
         *
         * And it is now the *whole* of what a 403/404 does once its screen is
         * gone: the burial below is waived for it, because "project 41" is also
         * what project 41's other records are keyed under and the person is
         * usually reading one of them. A 401 still buries and reconciles — that
         * one is about the session, not the record. See `RefusalScope.records`.
         */
        if (outlivedScreen) {
          publishOutlived(outlived, {
            label,
            error: apiError,
            describe: describeRef.current,
            scope: scopeOfWrites,
            why: "left",
          });
        }
        /**
         * The server refused this write itself, and the record it named is
         * still readable: the generic 404 every authority-refused write carries,
         * or §11 row 8's 403 about the credential kind (see `isWriteRefusal`).
         *
         * Handled **before** the refusal classification below, and deliberately
         * not by it: that path buries every cached read of the project the
         * request named, and a buried project renders as the generic
         * not-found. So pressing Save on a record a demotion had just taken the
         * authority for replaced the whole screen with "Page not found" and
         * never mentioned the press at all — on project edit, the milestone
         * patch, the board's accept and the documents decision alike. The record
         * is still readable; it was the *change* that was refused.
         *
         * Three things happen instead, and the order is the point.
         *
         * 1. **The screen stays.** Nothing is concealed, so nothing navigates.
         * 2. **The failure is named where it survives the control.** Not in the
         *    surface's own notice: step 3 is about to withdraw the action, which
         *    closes the dialog that notice lives in and, on a dialog-only
         *    surface, takes the sentence with it. The shell's `OutlivedWrite`
         *    region is mounted above every delivery screen and outlives all of
         *    it, which is exactly the property wanted here — with `why:
         *    "refused"`, because the person has *not* left the record and
         *    "there is nothing to try again" needs the other reason. There is no
         *    Try again either way: the server's answer will not change.
         *    The per-target outcome and the error are dropped so the sentence is
         *    said once rather than twice.
         * 3. **The record is re-read.** If it answers 200 the refreshed
         *    `allowed_actions` remove the control in front of them, which is the
         *    only honest way to show "you may no longer do this". If that read
         *    is refused in turn, its own 404 buries as a read's always has — and
         *    *then* the screen is the not-found, answered by the read that
         *    earned it.
         */
        if (isWriteRefusal(apiError)) {
          let notice: number | null = null;
          if (!outlivedScreen) {
            notice = publishOutlived(outlived, {
              label,
              error: apiError,
              /**
               * The area's words when the refusal has a **code**, and the shared
               * table when its only name is a status.
               *
               * An area's copy is consulted by code first and by status only as
               * a fallback, and a status table can state nothing but what the
               * status means for a *read* of that area: the documents tab
               * answers a 404 with "That document is not available." (§1.2 — one
               * indistinguishable sentence for a denied area, a missing row and
               * a cross-project id), which is right for a refused download and
               * false here, where the document is on screen beside the notice
               * saying it. An authority-refused write is the one 404 that
               * carries no §11 code, so there is nothing of the area's to lose
               * and the server's own sentence ("You may not do that.") is the
               * accurate one — which is what the shared `deliveryMessage` falls
               * through to.
               *
               * §11 row 8 is the other side of that: it is a *coded* refusal, so
               * the area's table answers it by its own row — "A decision on a
               * revision has to come from a signed-in browser session." — which
               * is the one sentence that explains it, and the whole reason it
               * must not be buried. So the test is the code, not the status.
               */
              describe: deliveryErrorCode(apiError) === null ? undefined : describeRef.current,
              scope: scopeOfWrites,
              why: "refused",
              /* Raised when the re-read below answers: until then the notice may
                 not say the controls are current. */
              reread: "pending",
            });
            clearOutcome(target);
            /* The surface says nothing of its own: the sentence is on the shell
               notice, and leaving `error` set would put a second copy of it
               under a control step 3 is about to remove. */
            setError(null);
            setStatus("idle");
          }
          const reread = refetch(affected?.(vars, undefined as unknown as T) ?? []);
          /* Not awaited: the press is answered now. The notice is what waits —
             and it waits on `rereadSettled` rather than on this function, so an
             unmount between the two cannot leave the sentence half-said.
             `answered` is carried through because step 3 is only step 3 if the
             reads came back: a 503 leaves the refused control on screen, which
             is a different sentence rather than the same one said later. */
          if (notice !== null) {
            const published = notice;
            void reread.then((answered) => rereadSettled(outlived, published, answered));
          }
          return { ok: false, error: apiError, unknown: false };
        }
        /**
         * `records`: the burial is about the screen showing the refused
         * records, so it reaches only as far as the person who was shown them.
         *
         * `outlivedScreen` is exactly "they are not on that record any more",
         * and the one thing they *are* on is a sibling of it — one component
         * serves every `:projectId` and every `:documentId`, so the walk that
         * outlived this write is usually a walk inside the project the burial is
         * keyed on. Burying it replaced their screen with the generic not-found
         * over records nothing had refused, while the refusal's own notice sat
         * above it saying they had left the record. The session branches are not
         * waived: a 401 and the password-change 403 are about every record read
         * under that session, wherever the person now stands. See `RefusalScope`.
         */
        if (
          concealsRef.current?.(apiError) !== false
          && refusalRef.current(apiError, project, { aggregates: true, records: !outlivedScreen })
        ) {
          // Nothing more is published *on this screen* for a refusal that was
          // handled: a 401 ends the session and a 403/404 replaces the refused
          // records with their own state, so the person is already being told —
          // on this screen, by the screen. A second notice naming a record they
          // may not see would be the one claim this module has no standing to
          // make.
          //
          // Which includes the outcome filed above, under the row's own name:
          // the entry was filed before the refusal was classified, because until
          // `refusal` has answered this is an ordinary failure. Panels draw their
          // notices from this list, so leaving the entry in it would put the
          // refused record's title back on a screen the burial has just taken it
          // off — `w5ui-review2.test.tsx` pins that it does not.
          if (!outlivedScreen) clearOutcome(target);
          return { ok: false, error: apiError, unknown: false };
        }
        // 412/428 mean the record moved on: refetch so the screen stops showing
        // the version the write was refused for. A refusal the server answered
        // changed nothing else, so nothing else is invalidated — unless the
        // surface says this state is one that did leave its reads stale, which
        // is what its own copy has already told the person.
        if (
          isVersionConflict(apiError) ||
          isIfMatchRequired(apiError) ||
          outcomeUnknown(apiError) ||
          staleAfterRef.current?.(apiError) === true
        ) {
          void refetch(affected?.(vars, undefined as unknown as T) ?? []);
        }
        return { ok: false, error: apiError, unknown: outcomeUnknown(apiError) };
      } finally {
        // Its own generation only: another record's attempt may be in flight
        // beside this one, and its guard is not this one's to clear.
        pendingRef.current.delete(generation);
      }
    },
    // `scope` is spread for the same reason `refetch` spreads it: the members
    // are the visitor identity, and a session change has to rewrite the key a
    // floor is published under.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [refetch, floors, outlived, operation, fileOutcome, clearOutcome, ...scope],
  );

  /**
   * A new press is a new intent, so it takes a fresh key and the call as the
   * screen means it *now* — along with the objects the screen means now, read
   * here rather than after the response, because by then this hook may belong to
   * another project entirely. See `WriteIntent`.
   */
  const submit = useCallback(
    (vars: V) =>
      perform({
        vars,
        key: newIdempotencyKey(),
        run: runRef.current,
        generation: generationRef.current,
        // Resolved here, with the row in hand, and carried: by the time a
        // failure is reported the picker may point elsewhere and the row may
        // have left the read entirely.
        label: nameOf(labelRef.current, vars),
        /* And which of the collection's candidates it is for, where the surface
           picks one — the entry key a second press must not land on. */
        subject: subjectOf(subjectRef.current, vars),
        guarded: guardsRef.current(vars),
        project: projectOfWrite(projectIdRef.current, vars),
        invalidate: invalidateRef.current,
      }),
    [perform],
  );

  // The same request once more: the same key, the same call, and the same
  // objects it was always about.
  const retry = useCallback(() => {
    const intent = intentRef.current;
    if (!intent) return Promise.resolve<WriteResult<T>>({ ok: false, error: nothingToRetry(), unknown: false });
    return perform(intent);
  }, [perform]);

  const reset = useCallback(() => {
    // Whatever is already in flight belongs to the state being cleared, so it
    // loses its right to publish here — see `generationRef`. Published to the
    // requests in flight at once, unlike an identity change: this is an event,
    // so it is a thing that happened rather than a render that may yet be
    // thrown away, and a response may settle before React has re-rendered.
    const opened = (nextGenerationRef.current += 1);
    generationRef.current = opened;
    setEpisode((prev) => ({ target: prev.target, generation: opened }));
    intentRef.current = null;
    setStatus("idle");
    setError(null);
    setData(null);
    setOutcomes([]);
  }, []);

  /**
   * The render-time half of the retry gate.
   *
   * Evaluated on every render from the retained intent and the live read, so a
   * refetch that withdraws the action re-renders this screen and the control
   * goes — the notice it sat under stays. Reading `intentRef` during render is
   * safe here because nothing else ever sees it: the intent is written in the
   * same tick as the `status`/`error` change that caused this render, so there
   * is no state this could be a frame behind.
   *
   * The generation it compares against is this render's — `episode.generation`,
   * not the committed `generationRef` — because this is a statement about what
   * the render it belongs to would draw. During the render that first sees a new
   * record the two differ by design: the committed one still belongs to the
   * request in flight on the record that has left, and this one already belongs
   * to the record on screen. A render that never commits draws nothing.
   */
  const canRetry =
    !blocked &&
    intentRef.current !== null &&
    // The intent outlives an identity change on purpose — the request it holds
    // is still about the record it named — but the *offer* does not travel with
    // it. A Try again on project 42 that re-sends project 41's `PATCH` under
    // 41's key is not a press 42's reader may be invited to make.
    intentRef.current.generation === episode.generation &&
    isActionLive(authority(intentRef.current.vars));

  /**
   * The same gate, per outstanding target.
   *
   * Each entry answers it from *its own* row — a role change refused for member
   * 31 is offered again only while the server still offers `member.update` on
   * member 31 — and from the same live read the launching control is drawn
   * from, re-evaluated here on every render. An entry whose row has left the
   * list answers `undefined`, which fails closed: the sentence stays, the
   * button goes.
   *
   * The generation is checked for the reason the single `canRetry` checks it:
   * the intent outlives an identity change on purpose, but the *offer* does not
   * travel with it. In practice an identity change empties this list anyway.
   */
  const outstanding: OutstandingWrite[] = outcomes.map((entry) => ({
    id: entry.id,
    label: entry.label,
    error: entry.error,
    unknown: outcomeUnknown(entry.error),
    at: entry.at,
    retry: () => perform(entry.intent),
    canRetry:
      !blocked &&
      entry.intent.generation === episode.generation &&
      isActionLive(authority(entry.intent.vars)),
  }));

  return {
    status,
    pending: status === "pending",
    error,
    unknown: error !== null && outcomeUnknown(error),
    data,
    submit,
    retry,
    canRetry,
    outstanding,
    reset,
  };
}

function inFlight(): ApiError {
  return new ApiError("This change is already being saved.", { status: 0, code: "write_in_flight" });
}

function nothingToRetry(): ApiError {
  return new ApiError("There is nothing to retry.", { status: 0, code: "no_intent" });
}

/** The server is no longer offering the action this write performs. */
function withdrawn(): ApiError {
  return new ApiError("This change is no longer available to you.", { status: 0, code: "action_withdrawn" });
}

/** The compact shell renders no write control, and a retry is a write. */
function readOnlySurface(): ApiError {
  return new ApiError("This screen is read-only on a small screen.", { status: 0, code: "read_only_surface" });
}
