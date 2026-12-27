/**
 * W4: the temp-password flow.
 *
 * A user whose session says `must_change_password` must never reach the app
 * shell, must never *ask* for a W3 record, and must be told the one thing they
 * can act on — rather than the generic concealment the W3 gate returns for a
 * refused area (QA evidence: sigma-w3-gate/fe-followup/summary.md §1).
 *
 * Everything here goes through the real router, the real guards and the real
 * provider; only `fetch` is a stand-in.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { getCsrfToken, setCsrfToken } from "../lib/api";
import { AuthProvider } from "../lib/auth";
import { serverAreas, w3ReadData } from "./serverFixtures";

/** Node's undici Request rejects jsdom's AbortSignal; the router only needs this. */
class RouterRequest {
  readonly url: string;
  readonly method: string;
  readonly signal?: AbortSignal;
  constructor(input: string | URL, init: { method?: string; signal?: AbortSignal } = {}) {
    this.url = String(input);
    this.method = init.method ?? "GET";
    this.signal = init.signal;
  }
}
vi.stubGlobal("Request", RouterRequest);

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/**
 * A refusal whose body never arrives. The flow may only read the status line
 * and the `X-Sigma-Auth-State` header: awaiting this body would hold the
 * refused records on screen for as long as it took to never arrive.
 */
function hangingRefusal(status: number, headers: Record<string, string> = {}): Response {
  return {
    ok: false,
    status,
    headers: new Headers(headers),
    body: null,
    json: () => new Promise<unknown>(() => {}),
  } as unknown as Response;
}

const AUTH_STATE_HEADER = { "X-Sigma-Auth-State": "password-change-required" };

const VIEWER = {
  username: "qa_viewer",
  display_name: "QA Viewer",
  role: "viewer",
  must_change_password: false,
  areas: serverAreas("viewer"),
};

/** A record only an authorized 200 could have produced. */
const MARKER_PERSON = {
  id: 71,
  slug: "synthetic-marker",
  display_name: "Synthetic Marker Person",
  active: true,
  sort_order: 1,
  created_at: "2026-12-20",
};

/** The session the *server* holds, independent of what the SPA believes. */
let signedIn: typeof VIEWER | null = null;
/** Per-call overrides for the W3 reads, keyed by path. */
let w3Responses: Record<string, () => Response> = {};
/** What POST /auth/change-password answers. */
let changePasswordResponse: () => Response | Promise<Response> = () =>
  json(200, { data: { password_changed: true }, meta: {}, error: null });

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) {
    return signedIn
      ? json(200, { data: signedIn, meta: {}, error: null })
      : json(200, { data: null, meta: {}, error: null });
  }
  if (url.includes("/auth/change-password") && method === "POST") {
    return changePasswordResponse();
  }
  if (url.includes("/auth/login") && method === "POST") {
    signedIn = VIEWER;
    return json(200, { data: { ...signedIn, csrf_token: "csrf-synth" }, meta: {}, error: null });
  }
  if (url.includes("/auth/logout") && method === "POST") {
    signedIn = null;
    return json(200, { data: { logged_out: true }, meta: {}, error: null });
  }
  const path = url.replace(/^.*\/api\/v1\/platform/, "").replace(/\?.*$/, "");
  const override = w3Responses[path];
  if (override) return override();
  const w3 = w3ReadData(url, signedIn?.role ?? "viewer");
  if (w3 !== undefined) return json(200, { data: w3, meta: {}, error: null });
  return json(404, { detail: "Not found" });
});

const w3Reads = () =>
  fetchMock.mock.calls.filter(([input]) => {
    const url = String(input);
    return url.includes("/api/v1/platform/") && !url.includes("/auth/");
  }).length;

const sessionCalls = () =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/session")).length;

const changePosts = () =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/change-password")).length;

/** Every record the cache still holds, serialized: concealment that only reaches
 * the DOM is undone by the next mount, which reads the cache first. */
const cachedRecords = (client: QueryClient) =>
  client
    .getQueryCache()
    .getAll()
    .map((query) => JSON.stringify(query.state.data ?? null))
    .join(" ");

function mountApp(initialPath = "/") {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: 30_000, retry: false, refetchOnWindowFocus: false } },
  });
  const router = createMemoryRouter(appRoutes, { initialEntries: [initialPath] });
  const view = render(
    <QueryClientProvider client={client}>
      <ThemeProvider>
        <AuthProvider>
          <RouterProvider router={router} />
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  return { client, router, view };
}

/** The change-password screen, by its heading. */
const changeScreen = () => screen.queryByRole("heading", { name: /set a new password/i });

beforeEach(() => {
  signedIn = null;
  w3Responses = {};
  changePasswordResponse = () =>
    json(200, { data: { password_changed: true }, meta: {}, error: null });
  setCsrfToken(null);
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  setCsrfToken(null);
});

describe("a session that must change its password", () => {
  it("shows the change-password screen instead of the shell, and reads no W3 records", async () => {
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/people");

    await waitFor(() => expect(changeScreen()).toBeTruthy());
    // Not the shell, and not the generic concealment the area gate renders.
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.queryByText(/page not found/i)).toBeNull();
    expect(w3Reads()).toBe(0);
  });

  it("clears cached W3 records before publishing the user", async () => {
    signedIn = { ...VIEWER, must_change_password: true };
    const { client } = mountApp("/people");
    // An older tab's warm cache, as a persisted pageshow would restore it.
    client.setQueryData(["w3", "qa_viewer", "people"], { items: [MARKER_PERSON], total: 1 });

    await waitFor(() => expect(changeScreen()).toBeTruthy());
    expect(cachedRecords(client)).not.toContain("Synthetic Marker Person");
  });

  it("offers current, new and confirm fields plus a way out", async () => {
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");

    await waitFor(() => expect(changeScreen()).toBeTruthy());
    expect(screen.getByLabelText(/current password/i)).toBeTruthy();
    expect(screen.getByLabelText(/^new password$/i)).toBeTruthy();
    expect(screen.getByLabelText(/confirm new password/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /sign out/i })).toBeTruthy();
  });

  it("sends no request for a mismatched confirmation, and says so inline", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassward");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    expect(await screen.findByText(/do not match/i)).toBeTruthy();
    expect(changePosts()).toBe(0);
    expect(screen.getByLabelText(/confirm new password/i)).toHaveAttribute("aria-invalid", "true");
  });

  it("refuses a new password under six characters without asking the server", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "short");
    await user.type(screen.getByLabelText(/confirm new password/i), "short");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    // Distinct from the field's standing hint, which says the same bound.
    expect(await screen.findByText(/must be at least 6 characters/i)).toBeTruthy();
    expect(screen.getByLabelText(/^new password$/i)).toHaveAttribute("aria-invalid", "true");
    expect(changePosts()).toBe(0);
  });

  it("requires the current password", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    expect(await screen.findByText(/enter your current password/i)).toBeTruthy();
    expect(changePosts()).toBe(0);
  });

  it("posts the contract body, disables submit while pending, and signs the user back out", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    setCsrfToken("csrf-synth");
    let release!: () => void;
    changePasswordResponse = () =>
      new Promise<Response>((resolve) => {
        release = () => resolve(json(200, { data: { password_changed: true }, meta: {}, error: null }));
      });

    const { client, router } = mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());
    client.setQueryData(["w3", "qa_viewer", "people"], { items: [MARKER_PERSON], total: 1 });

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    await waitFor(() => expect(changePosts()).toBe(1));
    const [, init] = fetchMock.mock.calls.find(([input]) =>
      String(input).includes("/auth/change-password"),
    )!;
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      current_password: "temp-pass",
      new_password: "newpassword",
    });
    expect((init as RequestInit).headers).toMatchObject({ "X-CSRF-Token": "csrf-synth" });
    // Pending: the one submit control is disabled so it cannot be sent twice.
    expect(screen.getByRole("button", { name: /changing password/i })).toBeDisabled();

    signedIn = null;
    release();

    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(await screen.findByText(/password was changed/i)).toBeTruthy();
    expect(cachedRecords(client)).not.toContain("Synthetic Marker Person");
    expect(getCsrfToken()).toBeNull();
  });

  it("shows a server error for a wrong current password and stays put", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    changePasswordResponse = () =>
      json(400, { data: null, meta: {}, error: { code: "bad_request", message: "wrong password" } });

    const { router } = mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "wrong-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    expect(await screen.findByText(/current password is not correct/i)).toBeTruthy();
    expect(router.state.location.pathname).toBe("/change-password");
    expect(screen.getByRole("button", { name: /change password/i })).not.toBeDisabled();
  });

  it("reports a rejected new password (422) without claiming the current one was wrong", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    changePasswordResponse = () => json(422, { detail: [{ loc: ["body", "new_password"] }] });

    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    expect(await screen.findByText(/was not accepted/i)).toBeTruthy();
    expect(screen.queryByText(/current password is not correct/i)).toBeNull();
  });

  it("hands a 401 during the change to the normal session handling", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    changePasswordResponse = () => {
      signedIn = null;
      return json(401, { detail: "Not authenticated" });
    };

    const { router } = mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());
    const before = sessionCalls();

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    // GET /session is the authority, and it answers "no one": /login, not a
    // claim made from the mutation's own status.
    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(before));
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
  });

  it("signs out from the change-password screen", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    const { router } = mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.click(screen.getByRole("button", { name: /sign out/i }));

    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(
      fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/logout")).length,
    ).toBe(1);
  });
});

describe("a 403 that carries X-Sigma-Auth-State: password-change-required", () => {
  it("moves the visitor to the change-password screen without waiting for the body", async () => {
    signedIn = { ...VIEWER, must_change_password: false };
    w3Responses = { "/people": () => hangingRefusal(403, AUTH_STATE_HEADER) };

    const { client } = mountApp("/people");

    await waitFor(() => expect(changeScreen()).toBeTruthy());
    expect(cachedRecords(client)).not.toContain("Synthetic Marker Person");
  });

  it("drops every cached W3 area, not just the refused one", async () => {
    signedIn = { ...VIEWER, must_change_password: false };
    w3Responses = { "/people": () => hangingRefusal(403, AUTH_STATE_HEADER) };

    const { client } = mountApp("/people");
    client.setQueryData(["w3", "qa_viewer", "viewer", {}, false, "performance"], {
      items: [MARKER_PERSON],
    });

    await waitFor(() => expect(changeScreen()).toBeTruthy());
    expect(cachedRecords(client)).not.toContain("Synthetic Marker Person");
  });

  it("does not start a recheck loop", async () => {
    signedIn = { ...VIEWER, must_change_password: false };
    w3Responses = { "/people": () => hangingRefusal(403, AUTH_STATE_HEADER) };

    mountApp("/people");
    await waitFor(() => expect(changeScreen()).toBeTruthy());
    const settled = sessionCalls();
    const reads = w3Reads();

    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(sessionCalls()).toBe(settled);
    expect(w3Reads()).toBe(reads);
  });

  it("leaves an ordinary 403 to the existing concealment", async () => {
    signedIn = { ...VIEWER, must_change_password: false };
    w3Responses = {
      "/people": () => json(403, { data: null, meta: {}, error: { code: "forbidden", message: "no" } }),
    };

    mountApp("/people");

    expect(await screen.findByText(/page not found/i)).toBeTruthy();
    expect(changeScreen()).toBeNull();
  });
});

describe("preview (MOCKED)", () => {
  it("is unaffected: a preview session still renders the shell", async () => {
    const user = userEvent.setup();
    vi.stubEnv("VITE_MOCK_AUTH", "true");
    signedIn = null;

    const { router } = mountApp("/login");
    const preview = await screen.findByRole("button", { name: /continue in preview/i });
    await user.click(preview);

    await waitFor(() => expect(router.state.location.pathname).toBe("/"));
    expect(changeScreen()).toBeNull();
    expect(screen.queryAllByRole("navigation").length).toBeGreaterThan(0);
  });
});
