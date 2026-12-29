/** Explicit test-only fixtures. Never imported by the app or used as fallback data. */
import { deliveryPayloads, iconPngBase64 } from "./w5-delivery-fixtures.mjs";

const keys = ["home", "team", "performance", "people", "projects", "administration"];
const areasFor = role => Object.fromEntries(keys.map(area => [area, {
  read: area !== "administration" || role === "admin",
  write: area !== "home" && (role === "admin" || (role === "manager" && area !== "administration")),
}]));
const person = { id: 71, slug: "synthetic-person-with-a-long-handle-for-overflow-checks", display_name: "Synthetic Person / Long Display Name", active: true, sort_order: 1, created_at: "2026-12-20T12:00:00Z" };
const user = { id: 81, username: "synthetic_user", display_name: "Synthetic User", role: "viewer", active: true, must_change_password: false, created_at: "2026-12-20T12:00:00Z", last_login_at: null };
/** The flat `_performance_summary` both performance reads return. */
const performanceSummary = { person_id: 71, slug: person.slug, display_name: person.display_name, active: true, evaluation_count: 4, latest_rating: 87, feedback_count: 6 };
/** The attendance follow-ups GET /home returns, with their directory join. */
const homeFollowups = [
  { type: "attendance_followup", attendance_id: 91, person_id: 71, shift_date: "2026-12-22", chase_state: "needs_chase", person_display_name: person.display_name, person_slug: person.slug },
  { type: "attendance_followup", attendance_id: 92, person_id: 72, shift_date: "2026-12-26", chase_state: "needs_chase", person_display_name: "Synthetic Second Person", person_slug: "synthetic-second-person" },
  { type: "attendance_followup", attendance_id: 93, person_id: 73, shift_date: "2026-11-30", chase_state: "needs_chase", person_display_name: "Synthetic Third Person", person_slug: "synthetic-third-person" },
];
/**
 * `mustChangePassword` stands the session up as one that owes the server a new
 * password, which is the only way the change-password screen renders: its gate
 * sends everybody else away. The payload is otherwise the same admin session.
 */
export async function installMockApi(context, signedIn, { mustChangePassword = false } = {}) {
  const payloads = {
    "/auth/session": signedIn
      ? { username: "synthetic_admin", display_name: "Synthetic Admin", role: "admin", areas: areasFor("admin"), must_change_password: mustChangePassword }
      : null,
    /* The summary figure and the rows are one fact, so the fixture states them
       as one: `pending_attendance_followups` is the length of `needs_attention`
       rather than a number beside it that disagrees. Every row carries the
       directory join the route now sends (`person_display_name`,
       `person_slug`), and their shift dates span several ages so the age band
       has more than one bar to draw. GET /home only ever returns rows that
       still need a chase, which is why `chase_state` is the same on each. */
    "/home": { role: "admin", areas: areasFor("admin"), summary: { active_people: 12, pending_attendance_followups: homeFollowups.length, recent_reports_7d: 8, users_total: 15 }, needs_attention: homeFollowups },
    "/performance": { items: [performanceSummary], totals: { people_count: 1, evaluation_count: 4, feedback_count: 6 } },
    "/performance/71": {
      ...performanceSummary,
      // `grade` is a closed set in backend/app/schemas.py: Over | Good | Average | Under.
      evaluations: [{ id: 11, person_id: 71, period_start: "2026-12-01", period_end: "2026-12-31", grade: "Over", what: "Synthetic what text, long enough to check how a full evaluation paragraph wraps inside the records column.", how: "Synthetic how text for layout verification.", why: "Synthetic why text for layout verification.", composite_score: 87, created_at: "2026-12-20T12:00:00Z", updated_at: "2026-12-21T12:00:00Z" }],
      feedback: [{ id: 21, person_id: 71, feedback_date: "2026-12-18", note: "Synthetic feedback note for layout verification.", source: "weekly_review", grade_adjustment: 1, created_at: "2026-12-18T12:00:00Z" }],
    },
    "/people": { items: [person], total: 1 },
    "/people/71": { ...person, activity_counts: { evaluations: 4, feedback: 6, reports: 8, attendance: 18 } },
    // The server's own roles (backend/app/permissions.py). There is no `lead`.
    "/administration/overview": { users_total: 15, active_users: 14, admins_count: 2, active_sessions_count: 3, role_area_map: Object.fromEntries(["admin", "manager", "viewer"].map(role => [role, areasFor(role)])) },
    "/administration/users": { items: [user], total: 1 },
    "/administration/users/81": user,
    /* The W5 delivery reads. Keyed by whole pathname like the rest, so
       `/projects/12` cannot answer for `/projects/12/progress`. */
    ...deliveryPayloads,
  };
  await context.route("**/api/v1/platform/**", route => {
    const endpoint = new URL(route.request().url()).pathname.replace("/api/v1/platform", "");
    const found = Object.hasOwn(payloads, endpoint);
    return route.fulfill({ status: found ? 200 : 404, contentType: "application/json", body: JSON.stringify({ data: found ? payloads[endpoint] : null, meta: {}, error: found ? null : { code: "not_found", message: "Not found" } }) });
  });
  /* Registered last on purpose: playwright matches the most recently added
     handler first, so this takes the icon path back off the JSON catch-all. */
  await context.route("**/api/v1/platform/projects/*/icon", route =>
    route.fulfill({ status: 200, contentType: "image/png", body: Buffer.from(iconPngBase64, "base64") }));
}
