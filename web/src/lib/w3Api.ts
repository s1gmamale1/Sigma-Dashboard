import { useQuery } from "@tanstack/react-query";
import { apiFetch, ApiError } from "./api";
import { useAuth } from "./auth";
import { canReadArea, parseAreas } from "./areas";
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
export interface HomeData { role: string; areas: AreaMap; summary: HomeSummary; needs_attention: ObjectData[] }
function homeSummary(value: unknown): HomeSummary {
  const r = object(value);
  return {
    ...(counts(r, ["active_people", "pending_attendance_followups", "recent_reports_7d"]) as Omit<HomeSummary, "users_total">),
    users_total: nullable(r.users_total, count),
  };
}
function home(value: unknown): HomeData {
  const r = object(value);
  return { role: string(r.role), areas: areas(r.areas), summary: homeSummary(r.summary), needs_attention: array(r.needs_attention, object) };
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
/** Detail member names are not locked in the brief. Validate the object envelope
 * and known collections; the view only exposes explicit display fields. */
function performanceDetail(value: unknown): ObjectData & { evaluations: ObjectData[]; feedback: ObjectData[] } {
  const r = object(value);
  if (r.person !== undefined) object(r.person);
  return { ...r, evaluations: array(r.evaluations, object), feedback: array(r.feedback, object) };
}
function peopleDetail(value: unknown) {
  const r = object(value);
  for (const key of ["profile", "person", "activity_counts", "activity", "counts"]) {
    if (r[key] !== undefined) {
      const fields = object(r[key]);
      if (["activity_counts", "activity", "counts"].includes(key)) {
        for (const value of Object.values(fields)) count(value);
      }
    }
  }
  return r;
}
async function read<T>(path: string, parser: Parser<T>, signal?: AbortSignal): Promise<T> {
  const { data } = await apiFetch<unknown>(`/api/v1/platform${path}`, { signal });
  return parser(data);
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

export function useW3Query<T>(area: AreaKey, key: readonly unknown[], fetcher: (signal: AbortSignal) => Promise<T>, enabled = true) {
  const { user, status, isMocked } = useAuth();
  const preview = isMocked || user?.isMocked === true;
  const live = status === "authenticated" && !!user && !preview && canReadArea(user, area) && enabled;
  const query = useQuery({
    queryKey: ["w3", user?.id, user?.role, user?.areas, preview, area, ...key],
    queryFn: ({ signal }) => fetcher(signal), enabled: live, retry: false,
  });
  // React Query keeps the last successful data when a refetch fails, so a
  // denial arriving after a good load would otherwise leave protected records
  // on screen beside an error. Withhold the data here and let the page render
  // the generic not-found boundary from `denied`.
  const denied = live && isDenial(query.error);
  // Disabled queries may still have cached data. Preview never displays it.
  return {
    ...query,
    data: live && !denied ? query.data : undefined,
    error: live ? query.error : null,
    isLoading: live && query.isPending,
    preview,
    denied,
  };
}
