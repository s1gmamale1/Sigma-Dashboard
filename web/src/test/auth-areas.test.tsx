import { act, render, waitFor, cleanup } from "@testing-library/react";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth, type AuthContextValue } from "../lib/auth";
import { serverAreas } from "./serverFixtures";
const areas = serverAreas("viewer");
let auth: AuthContextValue;
function Probe() { auth = useAuth(); return null; }
let payload: unknown;
let current: unknown;
const fetchMock = vi.fn(async (path: string) => {
  const data = path.endsWith("/login") ? payload : current;
  return new Response(JSON.stringify({ data, meta: {}, error: null }), { status: 200, headers: { "Content-Type": "application/json" } });
});
beforeEach(() => { payload = { username: "test", role: "admin", areas }; current = payload; vi.stubGlobal("fetch", fetchMock); vi.stubEnv("VITE_MOCK_AUTH", "false"); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); });
it("maps session areas without broadening an admin denial", async () => {
  render(<AuthProvider><Probe /></AuthProvider>);
  await waitFor(() => expect(auth.status).toBe("authenticated"));
  expect(auth.user?.areas).toEqual(areas);
  expect(auth.user?.areas?.administration.read).toBe(false);
});
it("maps login areas and nested session maps", async () => {
  current = { user: { username: "test", role: "admin" }, areas };
  render(<AuthProvider><Probe /></AuthProvider>);
  await waitFor(() => expect(auth.status).toBe("authenticated"));
  expect(auth.user?.areas).toEqual(areas);
  await act(async () => { await auth.login("test", "synthetic"); });
  expect(auth.user?.areas).toEqual(areas);
});
it.each([null, {}, [], { ...areas, administration: { read: "true", write: true } }])("rejects malformed session areas %j", async invalid => {
  current = { username: "test", role: "admin", areas: invalid };
  render(<AuthProvider><Probe /></AuthProvider>);
  await waitFor(() => expect(auth.status).toBe("unavailable"));
  expect(auth.user).toBeNull();
});
it("rejects malformed login areas and reconciles", async () => {
  current = null; payload = { username: "test", role: "admin", areas: null };
  render(<AuthProvider><Probe /></AuthProvider>);
  await waitFor(() => expect(auth.status).toBe("unauthenticated"));
  await act(async () => { await expect(auth.login("test", "synthetic")).rejects.toMatchObject({ code: "malformed_login_response" }); });
  expect(auth.user).toBeNull();
});

/* -------------------------------------------------------------------------- */
/* R1 Important 2: a live payload must carry a complete server areas map        */
/* -------------------------------------------------------------------------- */

/** Every shape a 200 may carry in place of the complete five-key boolean map. */
const INCOMPLETE: Array<[string, Record<string, unknown>]> = [
  ["no areas key at all", { username: "test", role: "admin" }],
  ["areas: undefined", { username: "test", role: "admin", areas: undefined }],
  ["areas missing administration", {
    username: "test", role: "admin",
    areas: { home: { read: true, write: false }, team: { read: true, write: true }, performance: { read: true, write: true }, people: { read: true, write: true } },
  }],
  ["areas missing a write flag", {
    username: "test", role: "admin",
    areas: { ...serverAreas("admin"), people: { read: true } },
  }],
  ["areas as a permissions-style list map", {
    username: "test", role: "admin",
    areas: { home: ["read"], team: ["read", "write"], performance: ["read"], people: ["read"], administration: [] },
  }],
  ["areas nested under a nested user", { user: { username: "test", role: "admin" } }],
];

describe("GET /session requires a complete server areas map", () => {
  it.each(INCOMPLETE)("treats %s as unavailable rather than signing anyone in", async (_label, data) => {
    current = data;
    render(<AuthProvider><Probe /></AuthProvider>);
    await waitFor(() => expect(auth.status).toBe("unavailable"));
    expect(auth.user).toBeNull();
    // Malformed is not proof of absence: the cookie may still be live.
    expect(auth.serverSession).toBe("unknown");
  });
});

describe("POST /login requires a complete server areas map", () => {
  it.each(INCOMPLETE)("rejects %s as a malformed login response", async (_label, data) => {
    current = null; payload = data;
    render(<AuthProvider><Probe /></AuthProvider>);
    await waitFor(() => expect(auth.status).toBe("unauthenticated"));
    await act(async () => {
      await expect(auth.login("test", "synthetic")).rejects.toMatchObject({ code: "malformed_login_response" });
    });
    expect(auth.user).toBeNull();
    expect(auth.status).not.toBe("authenticated");
  });
});

it("accepts a complete server areas map on login", async () => {
  current = null; payload = { username: "test", role: "manager", areas: serverAreas("manager") };
  render(<AuthProvider><Probe /></AuthProvider>);
  await waitFor(() => expect(auth.status).toBe("unauthenticated"));
  current = payload;
  await act(async () => { await auth.login("test", "synthetic"); });
  await waitFor(() => expect(auth.status).toBe("authenticated"));
  expect(auth.user?.areas).toEqual(serverAreas("manager"));
});
