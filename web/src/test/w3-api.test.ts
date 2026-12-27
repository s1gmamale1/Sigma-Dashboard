import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { w3Api } from "../lib/w3Api";
import { serverAreas } from "./serverFixtures";
const calls = [
  ["/home", () => w3Api.home()],
  ["/performance?days=30", () => w3Api.performance()],
  ["/performance/person%2Fa", () => w3Api.performanceDetail("person/a")],
  ["/people?active_only=false", () => w3Api.people()],
  ["/people/person%2Fa", () => w3Api.person("person/a")],
  ["/administration/overview", () => w3Api.overview()],
  ["/administration/users", () => w3Api.users()],
  ["/administration/users/user%2Fa", () => w3Api.user("user/a")],
] as const;
let body: unknown;
let status: number;
const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
beforeEach(() => { status = 200; fetchMock.mockClear(); vi.stubGlobal("fetch", fetchMock); });
afterEach(() => vi.unstubAllGlobals());
describe("all eight W3 endpoint transports", () => {
  it.each(calls)("%s uses strict envelopes and included credentials", async (path, call) => {
    body = { data: {}, error: null }; // Missing mandatory meta.
    await expect(call()).rejects.toMatchObject({ code: "malformed_response" });
    expect(fetchMock).toHaveBeenCalledWith(`/api/v1/platform${path}`, expect.objectContaining({ method: "GET", credentials: "include" }));
  });
  it.each(calls)("%s rejects null payloads", async (_path, call) => {
    body = { data: null, meta: {}, error: null };
    await expect(call()).rejects.toMatchObject({ code: "malformed_response" });
  });
  it.each(calls)("%s preserves 404", async (_path, call) => {
    status = 404; body = { data: null, meta: {}, error: { code: "not_found", message: "Not found" } };
    await expect(call()).rejects.toMatchObject({ status: 404, code: "not_found" });
  });
  it("does not coerce fabricated or malformed counts", async () => {
    body = { data: { items: [], total: "12" }, meta: {}, error: null };
    await expect(w3Api.people()).rejects.toMatchObject({ code: "malformed_response" });
    body = { data: { items: [], totals: { people_count: -1, evaluation_count: 0, feedback_count: 0 } }, meta: {}, error: null };
    await expect(w3Api.performance()).rejects.toMatchObject({ code: "malformed_response" });
  });
  it("accepts the administration-gated null user count on home", async () => {
    // GET /api/v1/platform/home returns summary.users_total as a count for an
    // admin and null for a manager or viewer; the other three counts are never
    // gated and so are never null.
    const summary = { active_people: 3, pending_attendance_followups: 1, recent_reports_7d: 2, users_total: null };
    const data = { role: "viewer", areas: serverAreas("viewer"), summary, needs_attention: [] };
    body = { data, meta: {}, error: null };
    await expect(w3Api.home()).resolves.toMatchObject({ summary: { users_total: null, active_people: 3 } });
    body = { data: { ...data, summary: { ...summary, users_total: 15 } }, meta: {}, error: null };
    await expect(w3Api.home()).resolves.toMatchObject({ summary: { users_total: 15 } });
    body = { data: { ...data, summary: { ...summary, users_total: "15" } }, meta: {}, error: null };
    await expect(w3Api.home()).rejects.toMatchObject({ code: "malformed_response" });
    body = { data: { ...data, summary: { ...summary, active_people: null } }, meta: {}, error: null };
    await expect(w3Api.home()).rejects.toMatchObject({ code: "malformed_response" });
  });
  it("reads the person name and slug a follow-up now carries, or null", async () => {
    // GET /api/v1/platform/home joins the directory onto each
    // `attendance_followup`: both fields are strings, or null when the person
    // behind `person_id` cannot be found. A payload from before the join
    // carries neither, and must still read.
    const row = { type: "attendance_followup", attendance_id: 91, person_id: 71, shift_date: "2026-01-05", chase_state: "needs_chase" };
    const data = { role: "admin", areas: serverAreas("admin"), summary: { active_people: 3, pending_attendance_followups: 1, recent_reports_7d: 2, users_total: 15 }, needs_attention: [{ ...row, person_display_name: "Synthetic Person", person_slug: "synthetic-person" }] };
    body = { data, meta: {}, error: null };
    await expect(w3Api.home()).resolves.toMatchObject({ needs_attention: [{ person_id: 71, person_display_name: "Synthetic Person", person_slug: "synthetic-person" }] });

    body = { data: { ...data, needs_attention: [{ ...row, person_display_name: null, person_slug: null }] }, meta: {}, error: null };
    await expect(w3Api.home()).resolves.toMatchObject({ needs_attention: [{ person_display_name: null, person_slug: null }] });

    body = { data: { ...data, needs_attention: [row] }, meta: {}, error: null };
    await expect(w3Api.home()).resolves.toMatchObject({ needs_attention: [{ person_display_name: null, person_slug: null }] });

    // A non-string name is not a name: never coerced into one on screen, and
    // never worth the page either. The row is identified by `person_id`
    // regardless, so an out-of-contract join field costs that field alone.
    body = { data: { ...data, needs_attention: [{ ...row, person_display_name: 71 }] }, meta: {}, error: null };
    await expect(w3Api.home()).resolves.toMatchObject({ needs_attention: [{ person_id: 71, person_display_name: null }] });
    body = { data: { ...data, needs_attention: [{ ...row, person_slug: 71 }] }, meta: {}, error: null };
    await expect(w3Api.home()).resolves.toMatchObject({ needs_attention: [{ person_id: 71, person_slug: null }] });
  });
  it("encodes the performance person filter", async () => {
    body = { data: { items: [], totals: { people_count: 0, evaluation_count: 0, feedback_count: 0 } }, meta: {}, error: null };
    await w3Api.performance(7, "person/a");
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/platform/performance?days=7&person_id=person%2Fa", expect.anything());
  });
});
