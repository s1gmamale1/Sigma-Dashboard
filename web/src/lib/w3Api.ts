import { hashKey, notifyManager, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { apiFetch, ApiError, isPasswordChangeRequired } from "./api";
import { useAuth } from "./auth";
import { canReadArea, parseAreas } from "./areas";
import type { ReadNamespace } from "./readNamespaces";
import type { AreaKey, AreaMap } from "./types";

type ObjectData = Record<string, unknown>;
type Parser<T> = (value: unknown) => T;
function invalid(): never { throw new ApiError("The response could not be read.", { status: 200, code: "malformed_response" }); }
export function object(value: unknown): ObjectData {
  if (!value || typeof value !== "object" || Array.isArray(value)) return invalid();
  return value as ObjectData;
}
function string(value: unknown): string { return typeof value === "string" ? value : invalid(); }
function boolean(value: unknown): boolean { return typeof value === "boolean" ? value : invalid(); }
function number(value: unknown): number { return typeof value === "number" && Number.isFinite(value) ? value : invalid(); }
function count(value: unknown): number { const n = number(value); return Number.isInteger(n) && n >= 0 ? n : invalid(); }
function id(value: unknown): string | number { return typeof value === "string" && value.length ? value : count(value); }
function nullable<T>(value: unknown, parser: Parser<T>): T | null { return value === null ? null : parser(value); }
/**
 * A field joined onto a row the server already identifies by its own id: the
 * name is decoration on a reference that works without it. So every value this
 * build cannot read as a name — null, a field an older payload never sent, and
 * anything outside the `string | null` contract — reads as "the server has no
 * value" for that one row, instead of refusing the whole page over it.
 */
function joined(value: unknown): string | null { return typeof value === "string" ? value : null; }
function array<T>(value: unknown, parser: Parser<T>): T[] { return Array.isArray(value) ? value.map(parser) : invalid(); }
function areas(value: unknown): AreaMap { try { return parseAreas(value); } catch { return invalid(); } }
function counts(value: unknown, keys: string[]): Record<string, number> {
  const row = object(value); return Object.fromEntries(keys.map(key => [key, count(row[key])]));
}
export interface Person {
  id: string | number; slug: string; display_name: string; active: boolean; sort_order: number; created_at: string;
}
function person(value: unknown): Person {
  const row = object(value);
  return { id: id(row.id), slug: string(row.slug), display_name: string(row.display_name), active: boolean(row.active), sort_order: number(row.sort_order), created_at: string(row.created_at) };
}
export interface PerformanceItem {
  person_id: string | number; slug: string; display_name: string; active: boolean;
  evaluation_count: number; latest_rating: number | string | null; feedback_count: number;
}
function performanceItem(value: unknown): PerformanceItem {
  const r = object(value);
  return { person_id: id(r.person_id), slug: string(r.slug), display_name: string(r.display_name), active: boolean(r.active), evaluation_count: count(r.evaluation_count), latest_rating: nullable(r.latest_rating, v => typeof v === "string" ? v : number(v)), feedback_count: count(r.feedback_count) };
}
export interface PlatformUser {
  id: string | number; username: string; display_name: string; role: string; active: boolean;
  must_change_password: boolean; created_at: string; last_login_at: string | null;
}
function platformUser(value: unknown): PlatformUser {
  const r = object(value);
  return { id: id(r.id), username: string(r.username), display_name: string(r.display_name), role: string(r.role), active: boolean(r.active), must_change_password: boolean(r.must_change_password), created_at: string(r.created_at), last_login_at: nullable(r.last_login_at, string) };
}
/** A type alias, not an interface: `Metrics` reads it as `Record<string, unknown>`. */
export type HomeSummary = {
  active_people: number; pending_attendance_followups: number; recent_reports_7d: number;
  /** GET /home gates this on the administration capability: a count for an
   * admin, null for a manager or viewer. Never substitute a number for null. */
  users_total: number | null;
};
/**
 * One `needs_attention` row from GET /home. A type alias, not an interface, so
 * `Records` can read it as `Record<string, unknown>`.
 *
 * read_routes.py emits exactly one attention shape today — the
 * `attendance_followup` built from an AttendanceRecord in `needs_chase`. Its
 * fields are parsed by name so the view's labels are compiler-checked; a row
 * carrying some future `type` stays a plain object rather than failing the whole
 * page over a shape this build cannot label.
 *
 * `person_display_name` and `person_slug` are the directory join the endpoint
 * added: a string each, or null when the person behind `person_id` cannot be
 * found. A payload from before the join carries neither, which reads as null
 * too — never as a name.
 */
export type AttendanceFollowup = {
  type: string; attendance_id: string | number; person_id: string | number;
  shift_date: string; chase_state: string;
  person_display_name: string | null; person_slug: string | null;
};
export type AttentionItem = AttendanceFollowup | ObjectData;
function attentionItem(value: unknown): AttentionItem {
  const r = object(value);
  if (r.type !== "attendance_followup") return r;
  return {
    type: string(r.type), attendance_id: id(r.attendance_id), person_id: id(r.person_id),
    shift_date: string(r.shift_date), chase_state: string(r.chase_state),
    person_display_name: joined(r.person_display_name), person_slug: joined(r.person_slug),
  };
}
export interface HomeData { role: string; areas: AreaMap; summary: HomeSummary; needs_attention: AttentionItem[] }
function homeSummary(value: unknown): HomeSummary {
  const r = object(value);
  return {
    ...(counts(r, ["active_people", "pending_attendance_followups", "recent_reports_7d"]) as Omit<HomeSummary, "users_total">),
    users_total: nullable(r.users_total, count),
  };
}
function home(value: unknown): HomeData {
  const r = object(value);
  return { role: string(r.role), areas: areas(r.areas), summary: homeSummary(r.summary), needs_attention: array(r.needs_attention, attentionItem) };
}
function performance(value: unknown) {
  const r = object(value);
  return { items: array(r.items, performanceItem), totals: counts(r.totals, ["people_count", "evaluation_count", "feedback_count"]) };
}
function people(value: unknown) {
  const r = object(value); return { items: array(r.items, person), total: count(r.total) };
}
function overview(value: unknown) {
  const r = object(value);
  return { ...counts(r, ["users_total", "active_users", "admins_count", "active_sessions_count"]), role_area_map: Object.fromEntries(Object.entries(object(r.role_area_map)).map(([role, map]) => [role, areas(map)])) };
}
function users(value: unknown) {
  const r = object(value); return { items: array(r.items, platformUser), total: count(r.total) };
}
/**
 * `_EVALUATION_FIELDS` and `_FEEDBACK_FIELDS` from read_routes.py, by name.
 * Type aliases, not interfaces, so `Records` can read a row as
 * `Record<string, unknown>`.
 */
export type Evaluation = {
  id: string | number; person_id: string | number; period_start: string; period_end: string;
  grade: string; what: string; how: string; why: string; composite_score: number | null;
  created_at: string; updated_at: string;
};
function evaluation(value: unknown): Evaluation {
  const r = object(value);
  return {
    id: id(r.id), person_id: id(r.person_id), period_start: string(r.period_start), period_end: string(r.period_end),
    grade: string(r.grade), what: string(r.what), how: string(r.how), why: string(r.why),
    composite_score: nullable(r.composite_score, number),
    created_at: string(r.created_at), updated_at: string(r.updated_at),
  };
}
export type Feedback = {
  id: string | number; person_id: string | number; feedback_date: string; note: string;
  source: string | null; grade_adjustment: number; created_at: string;
};
function feedback(value: unknown): Feedback {
  const r = object(value);
  return {
    id: id(r.id), person_id: id(r.person_id), feedback_date: string(r.feedback_date), note: string(r.note),
    source: nullable(r.source, string),
    // A signed band (-1, 0 or +1) overriding the composite grade: never a count.
    grade_adjustment: number(r.grade_adjustment), created_at: string(r.created_at),
  };
}
/** GET /performance/{person_id} spreads the same flat summary the list returns
 * and appends the two collections. There is no nested `person` member. */
export type PerformanceDetail = PerformanceItem & { evaluations: Evaluation[]; feedback: Feedback[] };
function performanceDetail(value: unknown): PerformanceDetail {
  const r = object(value);
  return { ...performanceItem(r), evaluations: array(r.evaluations, evaluation), feedback: array(r.feedback, feedback) };
}
/** GET /people/{person_id} spreads `_PERSON_FIELDS` flat and adds the four
 * all-time activity counts. */
export type PersonActivity = { evaluations: number; feedback: number; reports: number; attendance: number };
export type PersonProfile = Person & { activity_counts: PersonActivity };
function peopleDetail(value: unknown): PersonProfile {
  const r = object(value);
  return {
    ...person(r),
    activity_counts: counts(r.activity_counts, ["evaluations", "feedback", "reports", "attendance"]) as PersonActivity,
  };
}
/**
 * The statuses a W3 read acts on from the status line alone, without waiting for
 * — or reading — the body behind it. A 403 or 404 refuses the area and a 401
 * ends the session; `useW3Query` buries the cached records on each of them and
 * reads nothing from the error but its status, so a body that stalls (a hung
 * proxy, a half-closed connection) would only hold the refused records on screen
 * for as long as it took to arrive. Nothing else in the app opts in: the auth and
 * Team callers read their error bodies.
 */
const EAGER_REFUSAL_STATUSES = [401, 403, 404] as const;
/**
 * How long one W3 read may take in total — the response *and* its body. Without
 * it a hung proxy or a half-closed connection left a read pending forever: the
 * page sat on "Loading records…" with no error, no retry and nothing to act on,
 * because React Query cannot time out a fetch nobody aborts. A refusal already
 * acts off the status line (`EAGER_REFUSAL_STATUSES`), so this bounds the
 * statuses that do read a body — a 200 above all.
 */
const READ_TIMEOUT_MS = 15_000;
/**
 * The error a read that ran out of time rejects with. Deliberately none of the
 * statuses that mean something: not 401/403/404, so it is never mistaken for a
 * refusal, never buries a record and never asks for a session recheck. It is an
 * ordinary retryable error — the page says data is unavailable and the next
 * mount or refetch asks again.
 */
function timedOut(path: string): ApiError {
  return new ApiError("The request took too long to answer.", {
    status: 408,
    code: "read_timeout",
    rawDetail: path,
  });
}
async function read<T>(path: string, parser: Parser<T>, signal?: AbortSignal): Promise<T> {
  // Our own controller, chained to the caller's: React Query aborts on unmount
  // and on cancel, and that has to keep working unchanged — an unmount abort is
  // not a timeout and must stay the caller's own reason, so the revert/burial
  // behaviour around it is untouched.
  const controller = new AbortController();
  const forwardAbort = () => controller.abort(signal?.reason);
  signal?.throwIfAborted();
  signal?.addEventListener("abort", forwardAbort, { once: true });
  let expired = false;
  const deadline = setTimeout(() => {
    expired = true;
    controller.abort();
  }, READ_TIMEOUT_MS);
  try {
    const { data } = await apiFetch<unknown>(`/api/v1/platform${path}`, {
      signal: controller.signal,
      eagerErrorStatuses: EAGER_REFUSAL_STATUSES,
    });
    return parser(data);
  } catch (error) {
    // Only *our* deadline becomes a timeout. A caller's abort keeps its own
    // error, and a refusal keeps its status.
    if (expired && !signal?.aborted) throw timedOut(path);
    throw error;
  } finally {
    clearTimeout(deadline);
    signal?.removeEventListener("abort", forwardAbort);
  }
}
export const w3Api = {
  home: (signal?: AbortSignal) => read("/home", home, signal),
  performance: (days = 30, personId?: string, signal?: AbortSignal) => read(`/performance?days=${days}${personId ? `&person_id=${encodeURIComponent(personId)}` : ""}`, performance, signal),
  performanceDetail: (personId: string, signal?: AbortSignal) => read(`/performance/${encodeURIComponent(personId)}`, performanceDetail, signal),
  people: (activeOnly = false, signal?: AbortSignal) => read(`/people?active_only=${activeOnly}`, people, signal),
  person: (personId: string, signal?: AbortSignal) => read(`/people/${encodeURIComponent(personId)}`, peopleDetail, signal),
  overview: (signal?: AbortSignal) => read("/administration/overview", overview, signal),
  users: (signal?: AbortSignal) => read("/administration/users", users, signal),
  user: (userId: string, signal?: AbortSignal) => read(`/administration/users/${encodeURIComponent(userId)}`, platformUser, signal),
};

/**
 * The server answered "you may not see this" (403) or "there is nothing here"
 * (404). Both are concealment answers: the backend returns a generic 404 for a
 * denied platform area, so the UI may not distinguish them either.
 */
export function isDenial(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 403 || error.status === 404);
}

/**
 * The server answered "there is no session" (401). Unlike a denial this says
 * nothing about one area: the session every cached read was made under is gone,
 * so everything read under it is unauthorized from this moment on, and the
 * answer is not "hide this page" but "find out who, if anyone, is signed in".
 */
export function isSessionExpired(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401;
}

/**
 * What a denied read leaves in the query cache in place of the records it
 * buried. React Query keeps the last successful `data` through every later
 * failure, so treating a denial as an ordinary error would put the very records
 * the server just refused back on screen the moment a 503 or a dropped
 * connection followed it — and would hand them straight to the next mount off
 * the warm cache. Replacing the cached entry is what makes the concealment
 * permanent: only a fresh authorized 200 overwrites this.
 */
const CONCEALED = { w3Concealed: true } as const;
/**
 * The same burial, written because the *session* was refused rather than the
 * area. It is tagged separately only so the reason a record is missing stays
 * readable in the cache; both sentinels conceal identically, and neither is
 * ever handed to a page.
 */
const SESSION_CONCEALED = { w3Concealed: true, w3Session: true } as const;
type Concealed = typeof CONCEALED | typeof SESSION_CONCEALED;
/** Tagged, not compared by identity: React Query's structural sharing may hand
 * back a copy of whatever was written. */
function isConcealed(value: unknown): boolean {
  return typeof value === "object" && value !== null && (value as { w3Concealed?: unknown }).w3Concealed === true;
}

/**
 * Bury every cached read in the refusal's scope — the denying query's own entry
 * among them.
 *
 * One page may read an area through several cache keys at once — Administration
 * reads the overview, the user table and one user's detail; Performance and
 * People key their list by the chosen filter — and a denial on one of them is a
 * refusal the siblings' pre-denial records may not disclose around it. Burying
 * only the denied key left the others to put those records back on screen the
 * moment the denial stopped being the latest answer, or the moment the visitor
 * switched a filter back.
 *
 * The burial is written here rather than left to the queryFn's return value,
 * and it is written without awaiting anything, because the denying query's own
 * entry is the one most easily resurrected: React Query cancels a query whose
 * last observer unmounts with `revert: true`, which restores the state it held
 * *before* the refused fetch — pre-401 records and all (query.js
 * `removeObserver`). Reconciling a 401 closes the auth gate, and the closed
 * gate unmounts the page, so that is the ordinary path and not a corner case.
 * Cancelling first is what puts the sentinel beyond its reach: cancelling
 * reverts every in-flight read in scope synchronously, the writes below then
 * replace what the revert restored, and a retryer that has already settled
 * ignores every later cancel (retryer.js `cancel`), so the unmount can no
 * longer revert anything. It also stops a fetch that started before the
 * refusal from writing its pre-refusal payload back over the sentinel.
 */
function conceal(
  client: QueryClient,
  scope: readonly unknown[],
  sentinel: Concealed = CONCEALED,
  /**
   * Narrows the burial to the refused *object* inside the area.
   *
   * The W3 reads leave it unset: an area is the smallest thing the platform
   * reads refuse. The delivery reads do not work that way — every project is
   * read through the one `projects` area, so a 404 for project 999 is a refusal
   * of that project and burying the area took every other project's cached
   * records with it. The predicate receives each cached key with the visitor
   * scope stripped, which is the part that names the object.
   */
  within?: (relativeKey: readonly unknown[]) => boolean,
) {
  const inScope = within
    ? { queryKey: scope, predicate: (entry: { queryKey: readonly unknown[] }) => within(entry.queryKey.slice(scope.length)) }
    : { queryKey: scope };
  // One notification batch, so no observer renders the pre-refusal records the
  // revert briefly restores between the cancel and the write.
  notifyManager.batch(() => {
    // Not awaited, and it may not be: for the denying query this resolves with
    // its own fetch promise, which cannot settle until this function returns.
    void client.cancelQueries(inScope);
    client.setQueriesData(inScope, sentinel);
  });
}

/** Everything a 401 buries: the whole read family. A denial is scoped to one
 * area because the server refused that area; a 401 refused the session, which
 * is what every cached read of every area was made under. */
function sessionScopeFor(namespace: ReadNamespace): readonly unknown[] {
  return [namespace];
}

/**
 * How many times one expiry may be reconciled before the UI stops asking.
 * Reconciling closes the auth gate, the closed gate unmounts and remounts the
 * protected page, and the remount re-asks the read — so a read that keeps
 * answering 401 while `GET /session` keeps answering 200 would cycle forever.
 * One `GET /session` per authorized load is all it takes to learn whether the
 * session is gone; past that the records stay buried and the page says so,
 * without another request.
 */
const MAX_SESSION_RECHECKS = 1;
/**
 * Per query client, so one test's or tab's budget is nobody else's: who it was
 * spent for, how much of it is gone, and which reads were refused while it was
 * being spent — `refused` is what makes an authorized 200 hand the budget back
 * only when it comes from a read that was actually refused.
 */
const sessionRechecks = new WeakMap<QueryClient, { visitor: unknown; used: number; refused: Set<string> }>();
/** This visitor's record of the budget, created empty when the last one belongs
 * to someone else: a different visitor is a different session. */
function sessionRechecksFor(client: QueryClient, visitor: unknown) {
  const spent = sessionRechecks.get(client);
  if (spent && spent.visitor === visitor) return spent;
  const fresh = { visitor, used: 0, refused: new Set<string>() };
  sessionRechecks.set(client, fresh);
  return fresh;
}
/** Spend one reconciliation, or report that the bound is reached. Either way the
 * refused read is recorded, so the one read whose 200 may lift the bound is
 * known even once there is nothing left to spend. */
function takeSessionRecheck(client: QueryClient, visitor: unknown, self: string): boolean {
  const spent = sessionRechecksFor(client, visitor);
  spent.refused.add(self);
  if (spent.used >= MAX_SESSION_RECHECKS) return false;
  spent.used += 1;
  return true;
}
/**
 * An authorized 200 proves the session is good — but only a 200 from the read
 * that was refused proves the expiry is over. A page reads several keys at
 * once, and on Administration the overview may answer 200 while the user table
 * answers 401: handing the budget back on *any* 200 let that pair cycle, since
 * every gate closure remounts the page, the overview's 200 restored the budget
 * and the user table's next 401 spent it again. Nothing resets while the
 * refused read stays refused.
 */
function releaseSessionRecheck(client: QueryClient, visitor: unknown, self: string) {
  const spent = sessionRechecks.get(client);
  if (!spent) return;
  if (spent.visitor !== visitor || spent.refused.has(self)) sessionRechecks.delete(client);
}

/**
 * Everything one denial buries: this visitor's reads of one area, inside one
 * namespace. Exported so a second read family — the W5 delivery screens — keys
 * its cache the same way instead of re-deriving the identity half of it. The
 * identity members are what makes a visitor change, a role change or an areas
 * change invalidate every key: a record read under the old session must never
 * be served under the new one.
 */
export function readScope(
  namespace: ReadNamespace,
  user: { id?: unknown; role?: unknown; areas?: unknown } | null | undefined,
  preview: boolean,
  area: AreaKey,
): readonly unknown[] {
  return [namespace, user?.id, user?.role, user?.areas, preview, area];
}

/**
 * One area read, concealed on refusal, in a named read family.
 *
 * `namespace` is that family: `"w3"` for the platform reads this module serves,
 * `"w5"` for the delivery reads of `deliveryApi.ts`. A 401 buries the whole
 * namespace — the session every cached read of the family was made under is
 * gone — a 403/404 buries one area inside it, and a pending password change
 * buries the namespace and routes away.
 *
 * It is a `ReadNamespace` and not a `string` on purpose: `READ_NAMESPACES` is
 * what the tab-return revalidation iterates, so a family keyed by a name that
 * is not in that list would be the one nobody re-asks on return to the front.
 * Typing it here makes registering the name the only way to open a read family.
 */
export function useScopedQuery<T>(
  namespace: ReadNamespace,
  area: AreaKey,
  key: readonly unknown[],
  fetcher: (signal: AbortSignal) => Promise<T>,
  enabled = true,
  /** See `conceal`: narrows a 403/404 burial to the object it refused. */
  buries?: (relativeKey: readonly unknown[]) => boolean,
) {
  const { user, status, isMocked, refreshSession, requirePasswordChange } = useAuth();
  const client = useQueryClient();
  const preview = isMocked || user?.isMocked === true;
  const live = status === "authenticated" && !!user && !preview && canReadArea(user, area) && enabled;
  /** Everything one denial buries: this visitor's reads of this one area. */
  const scope = readScope(namespace, user, preview, area);
  const sessionScope = sessionScopeFor(namespace);
  const queryKey = [...scope, ...key];
  const query = useQuery<T | Concealed>({
    queryKey,
    queryFn: async ({ signal }) => {
      const self = hashKey(queryKey);
      try {
        const data = await fetcher(signal);
        // An authorized 200 proves the session is good, so a later expiry gets
        // a fresh reconciliation budget — if this is the read that was refused.
        releaseSessionRecheck(client, user?.id, self);
        return data;
      } catch (error) {
        // Resolving rather than rejecting is deliberate: an error would let the
        // records React Query keeps underneath it come back, and the sentinel
        // `conceal` writes is what replaces them. The returned value only
        // matters when nothing cancelled this fetch; the cache write is the
        // record either way.
        // Checked before the denial branch, because this *is* a 403: the
        // `X-Sigma-Auth-State` header — read off the status line, with the body
        // never awaited — is the one thing that tells the two apart. This
        // refusal is about the account, not the area, so every cached W3 record
        // goes (the obligation outlives any one area), and the visitor is moved
        // to the change-password screen instead of being shown the generic
        // concealment, which is the one thing they cannot act on.
        if (isPasswordChangeRequired(error)) {
          conceal(client, sessionScope, SESSION_CONCEALED);
          // No session recheck, so there is no loop: the route change unmounts
          // this page, and nothing re-asks the read that was refused.
          requirePasswordChange();
          return SESSION_CONCEALED;
        }
        if (isDenial(error)) {
          conceal(client, scope, CONCEALED, buries);
          return CONCEALED;
        }
        if (isSessionExpired(error)) {
          // Bury first, reconcile second, and never await the reconciliation:
          // concealment may not wait on a request that can hang, fail or come
          // back uncertain, and awaiting it here would leave this fetch in
          // flight while the ask closes the gate — whose unmount reverts an
          // in-flight query to its pre-401 data. Only a fresh authorized 200
          // ever lifts this, so an inconclusive recheck leaves the records
          // buried rather than on screen.
          conceal(client, sessionScope, SESSION_CONCEALED);
          // AuthContext owns the answer: its serialized queue coalesces this ask
          // with any check already running, a confirmed absence clears the cache
          // and RequireSession redirects to /login, and anything less certain
          // keeps the gate closed over hidden records.
          if (takeSessionRecheck(client, user?.id, self)) void refreshSession();
          return SESSION_CONCEALED;
        }
        throw error;
      }
    },
    enabled: live, retry: false,
    // A concealed entry is stale the moment it is written, so the next mount
    // re-asks the server instead of serving the sentinel out of the client's
    // staleTime window. Every other entry keeps the client default.
    ...(isConcealed(client.getQueryData(queryKey)) ? { staleTime: 0 } : {}),
  });
  const concealed = live && isConcealed(query.data);
  // The denial is the server's last word only while nothing newer has answered.
  // Once a 503 or a dropped connection follows it the page owes the visitor the
  // unavailable state instead — with the buried records still buried.
  const denied = concealed && query.error === null;
  // The sentinel never leaves this hook: `concealed` is all a page sees of it.
  // Disabled queries may still have cached data. Preview never displays it.
  return {
    ...query,
    data: live && !concealed ? (query.data as T | undefined) : undefined,
    error: live ? query.error : null,
    isLoading: live && query.isPending,
    preview,
    // `concealed` outlives `denied`: a page reading the area several ways at
    // once needs to know the records are still buried once a later non-denial
    // error has taken the denial's place as the server's last word.
    concealed,
    denied,
  };
}

/**
 * The same concealment and reconciliation a refused *read* performs, for a
 * caller that is not a query — a write, or a binary read outside React Query.
 *
 * A write refusal says exactly what a read refusal says: a 401 means the
 * session every cached record was read under is gone, the password-change 403
 * means this account owes a change before it may do anything, and a 403/404 is
 * the generic "you may not see this" over the object the write named. Treating
 * those as ordinary errors left the refused records on screen behind an error
 * banner and never asked who, if anyone, is still signed in.
 *
 * Unlike the read path this does not spend the session-recheck budget. The
 * budget exists because a *read* re-fires on every remount, and reconciling
 * closes the auth gate, which remounts — a write is a person pressing a button,
 * so there is no cycle to bound, and spending the budget here would deny a
 * later read the one recheck it is allowed.
 *
 * Returns true when the error was a refusal this handled, so the caller can
 * tell "the screen is now concealed" from "report this to the person".
 *
 * `records: false` keeps the two session branches and drops the third. It is
 * for a caller whose refusal is about an object that is **no longer on
 * screen** — see `useDeliveryWrite`'s outlived branch: a 403/404 buries the
 * records the refusal named, and burying records nobody is reading only takes
 * down whatever the person has since walked to. The session branches are not
 * optional there, because a dead session and an account owing a password change
 * are about every record ever read under them, wherever the person now stands.
 */
export function useRefusalHandler(namespace: ReadNamespace, area: AreaKey) {
  const { user, isMocked, refreshSession, requirePasswordChange } = useAuth();
  const client = useQueryClient();
  const preview = isMocked || user?.isMocked === true;
  const scope = readScope(namespace, user, preview, area);
  const sessionScope = sessionScopeFor(namespace);
  return (
    error: unknown,
    within?: (relativeKey: readonly unknown[]) => boolean,
    { records = true }: { records?: boolean } = {},
  ): boolean => {
    if (isPasswordChangeRequired(error)) {
      conceal(client, sessionScope, SESSION_CONCEALED);
      requirePasswordChange();
      return true;
    }
    if (isSessionExpired(error)) {
      conceal(client, sessionScope, SESSION_CONCEALED);
      // Never awaited: AuthContext's serialized queue owns the answer, and a
      // reconciliation that hangs may not hold the burial back.
      void refreshSession();
      return true;
    }
    if (isDenial(error)) {
      if (records) conceal(client, scope, CONCEALED, within);
      return true;
    }
    return false;
  };
}

/**
 * The W3 platform reads. A thin naming of `useScopedQuery` in the `"w3"`
 * namespace, kept so every existing call site and its tests read unchanged —
 * the query keys, the burial scopes and the reconciliation budget are the same
 * values they were before the namespace became a parameter.
 */
export function useW3Query<T>(area: AreaKey, key: readonly unknown[], fetcher: (signal: AbortSignal) => Promise<T>, enabled = true) {
  return useScopedQuery<T>("w3", area, key, fetcher, enabled);
}
