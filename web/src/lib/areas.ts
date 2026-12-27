import type { AreaKey, AreaMap, AuthUser } from "./types";

/** Mirrors backend `PLATFORM_AREAS`, in navigation order. */
export const AREA_KEYS = ["home", "team", "performance", "people", "projects", "administration"] as const;

/** Present maps must be complete and boolean; malformed grants never fall back. */
export function parseAreas(value: unknown): AreaMap {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid areas");
  const source = value as Record<string, unknown>;
  const result = {} as AreaMap;
  for (const key of AREA_KEYS) {
    const grant = source[key];
    if (!grant || typeof grant !== "object" || Array.isArray(grant) ||
      !("read" in grant) || typeof grant.read !== "boolean" ||
      !("write" in grant) || typeof grant.write !== "boolean") throw new Error("Invalid areas");
    result[key] = { read: grant.read, write: grant.write };
  }
  return result;
}

const DENY_ALL = (): AreaMap =>
  Object.fromEntries(AREA_KEYS.map(area => [area, { read: false, write: false }])) as AreaMap;

/**
 * The server's map when it sent one. Otherwise only an explicitly MOCKED
 * preview user gets the locked role matrix below: a preview has no server to
 * ask and its grants decide nothing real. Everyone else fails closed — a live
 * session or login payload must carry a complete `areas` map (auth.tsx rejects
 * one that does not), so a real user arriving here means the map was lost, and
 * inferring grants from the role would reopen an area the server denied.
 */
export function getUserAreas(user: AuthUser | null): AreaMap {
  if (user?.areas !== undefined) return user.areas;
  if (user?.isMocked !== true) return DENY_ALL();
  return Object.fromEntries(AREA_KEYS.map(area => [area, {
    read: area !== "administration" || user.role === "admin",
    write: area !== "home" && (user.role === "admin" || (user.role === "manager" && area !== "administration")),
  }])) as AreaMap;
}

export function canReadArea(user: AuthUser | null, area: AreaKey): boolean {
  return getUserAreas(user)[area].read;
}
export function canWriteArea(user: AuthUser | null, area: AreaKey): boolean {
  const grant = getUserAreas(user)[area];
  return grant.read && grant.write;
}
