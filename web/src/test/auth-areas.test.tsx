import { act, render, waitFor, cleanup } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { AuthProvider, useAuth, type AuthContextValue } from "../lib/auth";
import { getUserAreas } from "../lib/areas";
const areas = getUserAreas({ id: "test", username: "test", displayName: "Test", role: "viewer" });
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
