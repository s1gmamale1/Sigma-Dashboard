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
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

  /* ----------------------------------------------------------------------
     Leonardo's contract correction: `new_password` is hashed with bcrypt, so
     the server's bound is 72 *UTF-8 bytes*, not 72 characters. A password of
     40 accented characters is 80 bytes and would be refused (or silently
     truncated) by the server, so the screen has to measure bytes.
     -------------------------------------------------------------------- */

  it("refuses a multibyte new password over 72 bytes but under 72 characters", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    // 40 characters, 80 UTF-8 bytes: a character count would wave this through.
    const multibyte = "é".repeat(40);
    expect(multibyte.length).toBe(40);
    expect(new TextEncoder().encode(multibyte).length).toBe(80);
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), multibyte);
    await user.type(screen.getByLabelText(/confirm new password/i), multibyte);
    await user.click(screen.getByRole("button", { name: /change password/i }));

    const error = await screen.findByText(/is too long/i);
    expect(error.textContent).toMatch(/72 bytes/);
    expect(error.textContent).toMatch(/80 bytes/);
    expect(screen.getByLabelText(/^new password$/i)).toHaveAttribute("aria-invalid", "true");
    expect(changePosts()).toBe(0);
  });

  it("accepts a new password of exactly 72 bytes", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    // 70 ASCII bytes + one 2-byte character = 72 bytes, 71 characters.
    const exact = `${"a".repeat(70)}é`;
    expect(new TextEncoder().encode(exact).length).toBe(72);
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), exact);
    await user.type(screen.getByLabelText(/confirm new password/i), exact);
    await user.click(screen.getByRole("button", { name: /change password/i }));

    await waitFor(() => expect(changePosts()).toBe(1));
    expect(screen.queryByText(/is too long/i)).toBeNull();
  });

  it("refuses 73 ASCII characters, which are 73 bytes", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    const long = "a".repeat(73);
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), long);
    await user.type(screen.getByLabelText(/confirm new password/i), long);
    await user.click(screen.getByRole("button", { name: /change password/i }));

    expect((await screen.findByText(/is too long/i)).textContent).toMatch(/73 bytes/);
    expect(changePosts()).toBe(0);
  });

  it("still allows a current password of 300 characters and refuses 301", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "c".repeat(301));
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    expect(await screen.findByText(/longer than 300 characters/i)).toBeTruthy();
    expect(changePosts()).toBe(0);
  }, 20000);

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
    // Pending: the one submit control is marked unavailable — `aria-disabled`,
    // not `disabled`, so it keeps the keyboard — and the handler is what
    // refuses a second send.
    expect(screen.getByRole("button", { name: /changing password/i })).toHaveAttribute(
      "aria-disabled",
      "true",
    );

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

/* --------------------------------------------------------------------------
   W4 review round 1, Important: an *uncertain* change-password outcome.

   The backend changes the password and revokes every session for the account,
   then the answer is lost — a dead socket, a gateway, a 5xx, a timeout, a 2xx
   that never said `password_changed: true`. Nothing about the POST's own status
   can say whether the change happened, so the UI may not keep standing on an
   authenticated state (offering another attempt at a password that may already
   have changed) and may not resend the POST either. It reconciles against
   GET /session, exactly as an uncertain sign-in or sign-out does.
   -------------------------------------------------------------------------- */
describe("a change-password outcome nobody can vouch for", () => {
  /** Fill the three fields with a valid, accepted combination and submit. */
  async function submitValid(user: ReturnType<typeof userEvent.setup>) {
    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));
  }

  /** Mount on the change-password screen with the obligation standing. */
  async function mountOwing() {
    signedIn = { ...VIEWER, must_change_password: true };
    const mounted = mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());
    return mounted;
  }

  it("asks GET /session after a network failure and, with the session gone, signs in again", async () => {
    const user = userEvent.setup();
    const { router } = await mountOwing();
    const before = sessionCalls();
    // The change went through server-side and every session was revoked; the
    // response never made it back.
    changePasswordResponse = () => {
      signedIn = null;
      throw new TypeError("Failed to fetch");
    };

    await submitValid(user);

    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(before));
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    // The explanation survives the gate that unmounted the form, and says the
    // password *may* have changed rather than claiming either way.
    const notice = await screen.findByText(/your password may have been changed/i);
    expect(notice.textContent).toMatch(/sign in again/i);
    // Exactly one POST: a password change is never retried on the visitor's behalf.
    expect(changePosts()).toBe(1);
  });

  it("keeps the visitor on the form, with a clear message, when the session is still there", async () => {
    const user = userEvent.setup();
    const { router } = await mountOwing();
    const before = sessionCalls();
    // A 5xx: the server answered badly, and said nothing about the password.
    changePasswordResponse = () => json(503, { detail: "upstream down" });

    await submitValid(user);

    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(before));
    await waitFor(() => expect(changeScreen()).toBeTruthy());
    expect(router.state.location.pathname).toBe("/change-password");
    const message = await screen.findByText(/could not confirm whether your password was changed/i);
    expect(message.textContent).toMatch(/your session is still active/i);
    // Submittable again — by the visitor, not by the app.
    expect(screen.getByRole("button", { name: /change password/i })).not.toBeDisabled();
    expect(changePosts()).toBe(1);
  });

  it("reconciles a 2xx that never confirmed the change", async () => {
    const user = userEvent.setup();
    const { router } = await mountOwing();
    const before = sessionCalls();
    changePasswordResponse = () => {
      signedIn = null;
      // A 200 with no `password_changed: true` is not a confirmation — and not
      // proof that nothing happened either.
      return json(200, { data: {}, meta: {}, error: null });
    };

    await submitValid(user);

    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(before));
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(await screen.findByText(/your password may have been changed/i)).toBeTruthy();
    // Not the confirmed-change notice: that claim was never earned.
    expect(screen.queryByText(/your password was changed\. sign in again/i)).toBeNull();
    expect(changePosts()).toBe(1);
  });

  it("reconciles a timeout status the same way", async () => {
    const user = userEvent.setup();
    await mountOwing();
    const before = sessionCalls();
    changePasswordResponse = () => json(408, { detail: "Request Timeout" });

    await submitValid(user);

    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(before));
    expect(changePosts()).toBe(1);
  });

  it("says nothing about the session when the server answered 422, and asks for no check", async () => {
    const user = userEvent.setup();
    await mountOwing();
    const before = sessionCalls();
    changePasswordResponse = () => json(422, { detail: [{ loc: ["body", "new_password"] }] });

    await submitValid(user);

    expect(await screen.findByText(/was not accepted/i)).toBeTruthy();
    // The server answered about the request itself: the password did not change,
    // so there is nothing to reconcile and no reason to close the gate.
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(sessionCalls()).toBe(before);
    expect(screen.queryByText(/may have been changed/i)).toBeNull();
  });

  it("asks for no check after a wrong current password (400)", async () => {
    const user = userEvent.setup();
    await mountOwing();
    const before = sessionCalls();
    changePasswordResponse = () =>
      json(400, { data: null, meta: {}, error: { code: "bad_request", message: "wrong" } });

    await submitValid(user);

    expect(await screen.findByText(/current password is not correct/i)).toBeTruthy();
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(sessionCalls()).toBe(before);
  });

  it("drops the explanation when the next attempt starts", async () => {
    const user = userEvent.setup();
    await mountOwing();
    changePasswordResponse = () => json(500, { detail: "boom" });

    await submitValid(user);
    expect(
      await screen.findByText(/could not confirm whether your password was changed/i),
    ).toBeTruthy();

    // A second attempt, this time answered properly: the stale explanation goes
    // and the server's own answer about the input is what shows.
    changePasswordResponse = () =>
      json(400, { data: null, meta: {}, error: { code: "bad_request", message: "wrong" } });
    await waitFor(() => expect(changeScreen()).toBeTruthy());
    await submitValid(user);

    expect(await screen.findByText(/current password is not correct/i)).toBeTruthy();
    expect(screen.queryByText(/could not confirm whether your password was changed/i)).toBeNull();
  });
});

/* --------------------------------------------------------------------------
   W4 review round 1, Minor: character limits are Unicode code points, and the
   422 guidance has to match the policy the server enforces.
   -------------------------------------------------------------------------- */
describe("character limits and policy copy", () => {
  /** Three characters a person typed; `.length` says six. */
  const THREE_ASTRAL = "😀".repeat(3);

  it("refuses three supplementary characters, which .length counts as six", async () => {
    const user = userEvent.setup();
    expect(THREE_ASTRAL.length).toBe(6);
    expect([...THREE_ASTRAL].length).toBe(3);
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), THREE_ASTRAL);
    await user.type(screen.getByLabelText(/confirm new password/i), THREE_ASTRAL);
    await user.click(screen.getByRole("button", { name: /change password/i }));

    expect(await screen.findByText(/must be at least 6 characters/i)).toBeTruthy();
    expect(changePosts()).toBe(0);
  });

  it("accepts a current password of 300 supplementary characters", async () => {
    const user = userEvent.setup();
    // 300 characters, 600 UTF-16 units: a `.length` check would refuse a
    // password the server accepts.
    const current = "😀".repeat(300);
    expect(current.length).toBe(600);
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    // Typing 600 UTF-16 units through userEvent is slow; one change event with
    // the whole value is the same thing as far as the field is concerned.
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: current },
    });
    await user.click(screen.getByRole("button", { name: /change password/i }));

    await waitFor(() => expect(changePosts()).toBe(1));
    expect(screen.queryByText(/longer than 300 characters/i)).toBeNull();
  }, 20000);

  it("states the real policy after a 422: at least 6 characters, at most 72 UTF-8 bytes", async () => {
    const user = userEvent.setup();
    signedIn = { ...VIEWER, must_change_password: true };
    changePasswordResponse = () => json(422, { detail: [{ loc: ["body", "new_password"] }] });
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassword");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    const message = await screen.findByText(/was not accepted/i);
    expect(message.textContent).toMatch(/at least 6 characters/i);
    expect(message.textContent).toMatch(/72 UTF-8 bytes/i);
    // The old copy quoted the *current* password's bound, which the server
    // refuses for a new one.
    expect(message.textContent).not.toMatch(/300/);
  });
});

/* --------------------------------------------------------------------------
   W4 review round 1, Minor: a rejected submit left focus on the button, with
   nothing said about what was wrong.
   -------------------------------------------------------------------------- */
describe("focus on a rejected submit", () => {
  async function mountOwing() {
    signedIn = { ...VIEWER, must_change_password: true };
    mountApp("/");
    await waitFor(() => expect(changeScreen()).toBeTruthy());
  }

  /** The error text the focused field points `aria-describedby` at. */
  function describedText(field: HTMLElement) {
    return (field.getAttribute("aria-describedby") ?? "")
      .split(/\s+/)
      .filter(Boolean)
      .map((id) => document.getElementById(id)?.textContent ?? "")
      .join(" ");
  }

  it("moves to the current-password field and describes its error", async () => {
    const user = userEvent.setup();
    await mountOwing();

    // Current empty, new too short: the first invalid field is the current one.
    await user.type(screen.getByLabelText(/^new password$/i), "short");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    const field = screen.getByLabelText(/current password/i);
    expect(document.activeElement).toBe(field);
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(describedText(field)).toMatch(/enter your current password/i);
  });

  it("moves to the new-password field when only it is invalid", async () => {
    const user = userEvent.setup();
    await mountOwing();

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "short");
    await user.type(screen.getByLabelText(/confirm new password/i), "short");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    const field = screen.getByLabelText(/^new password$/i);
    expect(document.activeElement).toBe(field);
    expect(describedText(field)).toMatch(/at least 6 characters/i);
  });

  it("moves to the confirmation field when that is the only mismatch", async () => {
    const user = userEvent.setup();
    await mountOwing();

    await user.type(screen.getByLabelText(/current password/i), "temp-pass");
    await user.type(screen.getByLabelText(/^new password$/i), "newpassword");
    await user.type(screen.getByLabelText(/confirm new password/i), "newpassward");
    await user.click(screen.getByRole("button", { name: /change password/i }));

    const field = screen.getByLabelText(/confirm new password/i);
    expect(document.activeElement).toBe(field);
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(describedText(field)).toMatch(/do not match/i);
  });
});

/* --------------------------------------------------------------------------
   W4 regression: the exact stale-tab case from the QA evidence.

   A normal session reads /people and the records land in the cache with the
   client's 30 s staleTime. The account's password is then reset server-side,
   the tab is restored from the back/forward cache, and the persisted `pageshow`
   re-asks GET /session. Inside the staleTime window nothing re-asks for the
   records, so unless the cache is dropped *before* the new user is published,
   the old rows render again next to a session that may not read anything.
   -------------------------------------------------------------------------- */
describe("a tab restored after the server reset the password", () => {
  it("never shows the records it read before the reset", async () => {
    signedIn = { ...VIEWER };
    w3Responses = {
      "/people": () => json(200, { data: { items: [MARKER_PERSON], total: 1 }, meta: {}, error: null }),
    };
    const { client } = mountApp("/people");

    // The tab as it stood: records an authorized 200 produced.
    expect(await screen.findByText(MARKER_PERSON.display_name)).toBeTruthy();
    expect(cachedRecords(client)).toContain(MARKER_PERSON.display_name);
    const readsBefore = w3Reads();

    // The reset happens while this tab is in the back/forward cache.
    signedIn = { ...VIEWER, must_change_password: true };

    /* Any *re-render* of the stale rows is a failure, even one later replaced:
       the observer watches added nodes, so a row that flashes and goes is still
       caught. Removal of the rows already on screen is not an addition. */
    let reappeared = false;
    const observer = new MutationObserver((records) => {
      for (const record of records) {
        for (const node of Array.from(record.addedNodes)) {
          if (node.textContent?.includes(MARKER_PERSON.display_name)) reappeared = true;
        }
      }
    });
    observer.observe(document.body, { childList: true, subtree: true, characterData: true });

    let visibleAfterDispatch: boolean | undefined;
    await act(async () => {
      const event = new Event("pageshow");
      Object.defineProperty(event, "persisted", { value: true });
      window.dispatchEvent(event);
      // The gate closes inside dispatch, before the revalidation fetch runs.
      visibleAfterDispatch = screen.queryByText(MARKER_PERSON.display_name) !== null;
      await Promise.resolve();
    });

    await waitFor(() => expect(changeScreen()).toBeTruthy());
    observer.disconnect();

    expect(visibleAfterDispatch).toBe(false);
    expect(reappeared).toBe(false);
    expect(screen.queryByText(MARKER_PERSON.display_name)).toBeNull();
    expect(cachedRecords(client)).not.toContain(MARKER_PERSON.display_name);
    // Nothing re-asked for the records on the way: the cache was dropped, not
    // refreshed, and the change-password screen asks for no W3 read at all.
    expect(w3Reads()).toBe(readsBefore);
    expect(screen.queryByRole("navigation")).toBeNull();
  });
});
