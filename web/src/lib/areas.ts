import type { AreaKey, AreaMap, AuthUser } from "./types";

export const AREA_KEYS = ["home", "team", "performance", "people", "administration"] as const;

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

/** Only older payloads (or preview users) without areas use this locked matrix. */
export function getUserAreas(user: AuthUser | null): AreaMap {
  if (user?.areas !== undefined) return user.areas;
  return Object.fromEntries(AREA_KEYS.map(area => [area, {
    read: !!user && (area !== "administration" || user.role === "admin"),
    write: !!user && area !== "home" && (user.role === "admin" || (user.role === "manager" && area !== "administration")),
  }])) as AreaMap;
}

export function canReadArea(user: AuthUser | null, area: AreaKey): boolean {
  return getUserAreas(user)[area].read;
}
export function canWriteArea(user: AuthUser | null, area: AreaKey): boolean {
  const grant = getUserAreas(user)[area];
  return grant.read && grant.write;
}
