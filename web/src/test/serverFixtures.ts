/**
 * Shared stand-ins for what the platform API actually answers, mirroring
 * backend/app/permissions.py and backend/app/platform/read_routes.py.
 *
 * Live `GET /auth/session` and `POST /auth/login` payloads must carry a
 * complete areas map, so every fixture standing in for a live payload carries
 * one too. Inferring it from the role in the frontend is exactly what the
 * fail-closed rule in `getUserAreas` now forbids.
 */
import { AREA_KEYS } from "../lib/areas";
import type { AreaMap } from "../lib/types";

const GRANTS: Record<string, Record<string, readonly string[]>> = {
  admin: {
    home: ["read"],
    team: ["read", "write"],
    performance: ["read", "write"],
    people: ["read", "write"],
    projects: ["read", "write"],
    administration: ["read", "write"],
  },
  manager: {
    home: ["read"],
    team: ["read", "write"],
    performance: ["read", "write"],
    people: ["read", "write"],
    projects: ["read", "write"],
  },
  viewer: { home: ["read"], team: ["read"], performance: ["read"], people: ["read"], projects: ["read"] },
};

/** `areas_for_role`: a role the server does not know fails closed everywhere. */
export function serverAreas(role: string): AreaMap {
  const grants = GRANTS[role] ?? {};
  return Object.fromEntries(
    AREA_KEYS.map((area) => [
      area,
      { read: grants[area]?.includes("read") ?? false, write: grants[area]?.includes("write") ?? false },
    ]),
  ) as AreaMap;
}

/**
 * Empty-but-valid `data` for each W3 read, shaped exactly as
 * backend/app/platform/read_routes.py returns it.
 *
 * Auth-focused suites stub one fetch for every URL and fall through to a 404.
 * A 404 on a page read is a *concealment* answer now, so that fallthrough would
 * replace the page those suites assert on with the generic not-found. They use
 * this to answer the reads plausibly and keep exercising auth.
 */
export function w3ReadData(url: string, role = "admin"): unknown | undefined {
  const path = url.replace(/^.*\/api\/v1\/platform/, "").replace(/\?.*$/, "");
  if (path === "/home") {
    return {
      role,
      areas: serverAreas(role),
      summary: {
        active_people: 0,
        pending_attendance_followups: 0,
        recent_reports_7d: 0,
        // Gated on the administration capability, exactly as the endpoint does.
        users_total: GRANTS[role]?.administration ? 0 : null,
      },
      needs_attention: [],
    };
  }
  if (path === "/performance") return { items: [], totals: { people_count: 0, evaluation_count: 0, feedback_count: 0 } };
  if (path === "/people") return { items: [], total: 0 };
  if (path === "/administration/users") return { items: [], total: 0 };
  if (path === "/administration/overview") {
    return {
      users_total: 0, active_users: 0, admins_count: 0, active_sessions_count: 0,
      role_area_map: Object.fromEntries(["admin", "manager", "viewer"].map((r) => [r, serverAreas(r)])),
    };
  }
  return undefined;
}
