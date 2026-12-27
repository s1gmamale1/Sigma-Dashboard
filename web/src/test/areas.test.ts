import { describe, expect, it } from "vitest";
import { AREA_KEYS, canReadArea, canWriteArea, getUserAreas, parseAreas } from "../lib/areas";
import type { AuthUser } from "../lib/types";
const user = (role: AuthUser["role"]): AuthUser => ({ id: role, username: role, displayName: role, role });
describe("area authorization", () => {
  it.each(["admin", "manager", "viewer", "lead"] as const)("uses the locked legacy fallback for %s", role => {
    const u = user(role);
    for (const area of AREA_KEYS) {
      expect(canReadArea(u, area)).toBe(area !== "administration" || role === "admin");
      expect(canWriteArea(u, area)).toBe(area !== "home" && (role === "admin" || (role === "manager" && area !== "administration")));
    }
  });
  it("server denials override even admin and server grants override lead", () => {
    const areas = getUserAreas(user("viewer"));
    expect(canReadArea({ ...user("admin"), areas }, "administration")).toBe(false);
    expect(canWriteArea({ ...user("lead"), areas: getUserAreas(user("admin")) }, "people")).toBe(true);
  });
  it.each([null, [], {}, { home: { read: "true", write: false } }])("rejects malformed present maps: %j", areas => {
    expect(() => parseAreas(areas)).toThrow();
  });
  it("denies anonymous users", () => {
    expect(canReadArea(null, "home")).toBe(false);
    expect(canWriteArea(null, "people")).toBe(false);
  });
});
