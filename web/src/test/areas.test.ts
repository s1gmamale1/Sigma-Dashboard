import { describe, expect, it } from "vitest";
import { AREA_KEYS, canReadArea, canWriteArea, getUserAreas, parseAreas } from "../lib/areas";
import type { AuthUser } from "../lib/types";
import { serverAreas } from "./serverFixtures";
const user = (role: AuthUser["role"]): AuthUser => ({ id: role, username: role, displayName: role, role });
const preview = (role: AuthUser["role"]): AuthUser => ({ ...user(role), isMocked: true });
describe("area authorization", () => {
  it.each(["admin", "manager", "viewer", "lead"] as const)("infers the locked preview matrix for mocked %s", role => {
    const u = preview(role);
    for (const area of AREA_KEYS) {
      expect(canReadArea(u, area)).toBe(area !== "administration" || role === "admin");
      expect(canWriteArea(u, area)).toBe(area !== "home" && (role === "admin" || (role === "manager" && area !== "administration")));
    }
  });
  it.each(["admin", "manager", "viewer", "lead"] as const)("fails closed for a non-mocked %s with no server areas", role => {
    // Only the server may grant a real session's areas: a payload that arrived
    // without them is malformed, and inferring grants from the role here is
    // what let a denied area render.
    expect(getUserAreas(user(role))).toEqual(
      Object.fromEntries(AREA_KEYS.map(area => [area, { read: false, write: false }])),
    );
    for (const area of AREA_KEYS) {
      expect(canReadArea(user(role), area)).toBe(false);
      expect(canWriteArea({ ...user(role), isMocked: false }, area)).toBe(false);
    }
  });
  it("still prefers a present server map over both rules", () => {
    expect(canReadArea({ ...preview("admin"), areas: serverAreas("viewer") }, "administration")).toBe(false);
    expect(canWriteArea({ ...user("lead"), areas: serverAreas("admin") }, "people")).toBe(true);
    expect(canReadArea({ ...user("viewer"), areas: serverAreas("viewer") }, "performance")).toBe(true);
  });
  it.each([null, [], {}, { home: { read: "true", write: false } }])("rejects malformed present maps: %j", areas => {
    expect(() => parseAreas(areas)).toThrow();
  });
  it("denies anonymous users", () => {
    expect(canReadArea(null, "home")).toBe(false);
    expect(canWriteArea(null, "people")).toBe(false);
  });
});
