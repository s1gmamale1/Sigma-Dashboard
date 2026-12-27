/** Explicit test-only fixtures. Never imported by the app or used as fallback data. */
const keys = ["home", "team", "performance", "people", "administration"];
const areasFor = role => Object.fromEntries(keys.map(area => [area, {
  read: area !== "administration" || role === "admin",
  write: area !== "home" && (role === "admin" || (role === "manager" && area !== "administration")),
}]));
const person = { id: 71, slug: "synthetic-person-with-a-long-handle-for-overflow-checks", display_name: "Synthetic Person / Long Display Name", active: true, sort_order: 1, created_at: "2026-12-20T12:00:00Z" };
const user = { id: 81, username: "synthetic_user", display_name: "Synthetic User", role: "viewer", active: true, must_change_password: false, created_at: "2026-12-20T12:00:00Z", last_login_at: null };
export async function installMockApi(context, signedIn) {
  const payloads = {
    "/auth/session": signedIn ? { username: "synthetic_admin", display_name: "Synthetic Admin", role: "admin", areas: areasFor("admin") } : null,
    "/home": { role: "admin", areas: areasFor("admin"), summary: { active_people: 12, pending_attendance_followups: 2, recent_reports_7d: 8, users_total: 15 }, needs_attention: [{ title: "Synthetic attendance follow-up", message: "Synthetic fixture for layout verification only.", count: 2 }] },
    "/performance": { items: [{ person_id: 71, slug: person.slug, display_name: person.display_name, active: true, evaluation_count: 4, latest_rating: 4.5, feedback_count: 6 }], totals: { people_count: 1, evaluation_count: 4, feedback_count: 6 } },
    "/performance/71": { person, evaluations: [{ rating: 4.5, notes: "Synthetic evaluation for layout verification.", created_at: "2026-12-20T12:00:00Z" }], feedback: [{ content: "Synthetic feedback for layout verification.", created_at: "2026-12-20T12:00:00Z" }] },
    "/people": { items: [person], total: 1 },
    "/people/71": { profile: person, activity_counts: { evaluations: 4, feedback: 6, attendance_records: 18, reports: 8 } },
    "/administration/overview": { users_total: 15, active_users: 14, admins_count: 2, active_sessions_count: 3, role_area_map: Object.fromEntries(["admin", "manager", "viewer", "lead"].map(role => [role, areasFor(role)])) },
    "/administration/users": { items: [user], total: 1 },
    "/administration/users/81": user,
  };
  await context.route("**/api/v1/platform/**", route => {
    const endpoint = new URL(route.request().url()).pathname.replace("/api/v1/platform", "");
    const found = Object.hasOwn(payloads, endpoint);
    return route.fulfill({ status: found ? 200 : 404, contentType: "application/json", body: JSON.stringify({ data: found ? payloads[endpoint] : null, meta: {}, error: found ? null : { code: "not_found", message: "Not found" } }) });
  });
}
