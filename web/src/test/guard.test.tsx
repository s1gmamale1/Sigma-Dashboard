import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Outlet, RouterProvider, createMemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { AuthProvider } from "../lib/auth";
import { safeNextPath } from "../lib/redirect";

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

const ADMIN = { username: "synth_admin", display_name: "Synthetic Admin", role: "admin", must_change_password: false };
const VIEWER = { username: "synth_viewer", display_name: "Synthetic Viewer", role: "viewer", must_change_password: false };

let signedIn: typeof ADMIN | null = null;
let sessionDelay: Promise<void> | null = null;
/** When true POST /logout 500s and the server session stays live. */
let logoutFails = false;
/** When set, POST /login answers with this instead of minting a session. */
let loginFailure: (() => Response) | null = null;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) {
    if (sessionDelay) await sessionDelay;
    return signedIn ? json(200, { data: signedIn, meta: {}, error: null }) : json(401, { detail: "Not authenticated" });
  }
  if (url.includes("/auth/login") && method === "POST") {
    if (loginFailure) return loginFailure();
    signedIn = ADMIN;
    return json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null });
  }
  if (url.includes("/auth/logout") && method === "POST") {
    if (logoutFails) return json(500, { detail: "Logout exploded" });
    signedIn = null;
    return json(200, { data: { logged_out: true }, meta: {}, error: null });
  }
  return json(404, { detail: "Not found" });
});

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="loc">{`${location.pathname}${location.search}`}</output>;
}

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      {
        element: (
          <>
            <LocationProbe />
            <Outlet />
          </>
        ),
        children: appRoutes,
      },
    ],
    { initialEntries: [path] },
  );
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <RouterProvider router={router} />
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  return { router, queryClient };
}

const loc = () => screen.getByTestId("loc").textContent;

/** Dispatch a bfcache restore. jsdom's Event has no `persisted`, so we add it. */
function firePageShow(persisted: boolean) {
  const event = new Event("pageshow");
  Object.defineProperty(event, "persisted", { value: persisted });
  window.dispatchEvent(event);
}

beforeEach(() => {
  window.localStorage.clear();
  signedIn = null;
  sessionDelay = null;
  logoutFails = false;
  loginFailure = null;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});

const GUARDED = ["/", "/projects", "/projects/demo", "/reviews", "/team", "/admin"];

describe("RequireSession", () => {
  it("shows a neutral loading state while GET /session is pending", async () => {
    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });
    signedIn = ADMIN;
    renderAt("/projects");
    expect(screen.getByText(/checking your session/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();
    release();
    expect(await screen.findByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument();
  });

  it.each(GUARDED)("signed-out deep link %s redirects to /login with next", async (path) => {
    renderAt(path);
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    const expected = path === "/" ? "/login" : `/login?next=${encodeURIComponent(path)}`;
    expect(loc()).toBe(expected);
    expect(screen.getByRole("heading", { level: 1, name: "Sign in to Sigma" })).toBeInTheDocument();
  });

  it.each(GUARDED.filter((p) => p !== "/"))("login returns to the deep link %s", async (path) => {
    renderAt(path);
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Username"), "synth_admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(loc()).toBe(path));
    const heading = path === "/admin" ? "Admin" : path === "/projects/demo" ? "Project overview" : path.slice(1, 2).toUpperCase() + path.slice(2);
    expect(await screen.findByRole("heading", { level: 1, name: heading })).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 50));
    expect(loc()).toBe(path);
  });

  it.each(["//evil.com", "https://evil.com", "/\\evil.com", "javascript:alert(1)", "/login"])(
    "rejects open redirect next=%s and lands on /",
    async (evil) => {
      renderAt(`/login?next=${encodeURIComponent(evil)}`);
      await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });
      const user = userEvent.setup();
      await user.type(screen.getByLabelText("Username"), "synth_admin");
      await user.type(screen.getByLabelText("Password"), "pw");
      await user.click(screen.getByRole("button", { name: "Sign in" }));
      await waitFor(() => expect(loc()).toBe("/"));
    },
  );

  it("/login while already signed in redirects to /", async () => {
    signedIn = ADMIN;
    renderAt("/login");
    await waitFor(() => expect(loc()).toBe("/"));
    expect(await screen.findByRole("heading", { level: 1, name: "Home" })).toBeInTheDocument();
  });

  it("/login?next=/team while already signed in still goes to /", async () => {
    signedIn = ADMIN;
    renderAt("/login?next=%2Fteam");
    await waitFor(() => expect(loc()).toBe("/"));
  });

  it("logout clears the query cache and lands on /login", async () => {
    signedIn = ADMIN;
    const { queryClient } = renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });
    queryClient.setQueryData(["cached"], { secret: "signed-in data" });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
    await waitFor(() => expect(loc()).toBe("/login"));
    expect(queryClient.getQueryCache().getAll()).toHaveLength(0);
  });
});

describe("RequireSession after a bfcache restore", () => {
  it("hides the protected view behind the session gate while /session revalidates", async () => {
    signedIn = ADMIN;
    renderAt("/projects");
    await screen.findByRole("heading", { level: 1, name: "Projects" });

    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });

    act(() => {
      firePageShow(true);
    });

    // The restored page must not keep showing protected content on trust.
    expect(screen.getByText(/checking your session/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();

    release();
    expect(await screen.findByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument();
  });

  it("sends a restored page whose session is gone to /login?next=", async () => {
    signedIn = ADMIN;
    renderAt("/projects");
    await screen.findByRole("heading", { level: 1, name: "Projects" });

    signedIn = null;
    await act(async () => {
      firePageShow(true);
    });

    await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/projects")}`));
    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();
  });

  it("leaves a normal (non-persisted) pageshow alone", async () => {
    signedIn = ADMIN;
    renderAt("/projects");
    await screen.findByRole("heading", { level: 1, name: "Projects" });

    act(() => {
      firePageShow(false);
    });

    expect(screen.getByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument();
    expect(screen.queryByText(/checking your session/i)).not.toBeInTheDocument();
  });
});

describe("a sign-out that fails, through the real shell", () => {
  /** Open the account menu and press Sign out. */
  async function signOut(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
  }

  it("still shows the failure after reconciliation remounts the shell", async () => {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    // The reconciliation is held open, so the gate — which unmounts the shell
    // that raised the error — is observable.
    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });

    const user = userEvent.setup();
    await signOut(user);

    await waitFor(() =>
      expect(screen.getByText(/checking your session/i)).toBeInTheDocument(),
    );
    expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();

    // The session is still live, so a fresh shell mounts — and it has to carry
    // the explanation the signed-in user is owed.
    await act(async () => {
      release();
    });
    expect(await screen.findByRole("heading", { level: 1, name: "Team" })).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);
    expect(loc()).toBe("/team");
  });

  it("lets the user dismiss the failure", async () => {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    const user = userEvent.setup();
    await signOut(user);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/could not sign out/i);

    await user.click(screen.getByRole("button", { name: /dismiss/i }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("clears the failure once a later sign-out succeeds", async () => {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    const user = userEvent.setup();
    await signOut(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);

    logoutFails = false;
    await signOut(user);
    await waitFor(() => expect(loc()).toBe("/login"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("a sign-in that fails, through the real router", () => {
  /** Fill the form from scratch and submit it. */
  async function attemptSignIn(user: ReturnType<typeof userEvent.setup>) {
    await user.clear(screen.getByLabelText("Username"));
    await user.clear(screen.getByLabelText("Password"));
    await user.type(screen.getByLabelText("Username"), "synth_admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
  }

  it.each([
    ["a 401", () => json(401, { detail: "Invalid credentials" }), "Invalid username or password."],
    [
      "a 403 for a disabled account",
      () => json(403, { detail: "Account is disabled" }),
      "This account is disabled. Contact an administrator.",
    ],
    [
      "a 429",
      () => json(429, { detail: "Too many login attempts from 10.0.0.4" }),
      "Too many attempts — please wait a minute before trying again.",
    ],
  ])("reports %s on the form it was typed into", async (_label, failure, message) => {
    loginFailure = failure;
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    const user = userEvent.setup();
    await attemptSignIn(user);

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByLabelText("Username")).toBeInTheDocument();
    expect(loc()).toBe("/login");
  });

  it.each([
    ["a 500", () => json(500, { detail: "Login exploded" })],
    [
      "a 2xx that is not a session",
      () => json(200, { data: { display_name: "No username" }, meta: {}, error: null }),
    ],
  ])("still reports %s after reconciliation remounts the form", async (_label, failure) => {
    loginFailure = failure;
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    // Neither outcome proves the cookie was never written, so the provider
    // reconciles behind the loading gate — which unmounts the form that asked.
    // Holding GET /session open makes that window observable.
    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });

    const user = userEvent.setup();
    await attemptSignIn(user);

    await waitFor(() => expect(screen.getByText(/checking your session/i)).toBeInTheDocument());
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();

    // No session was minted, so the form comes back — and it has to carry the
    // explanation the visitor is owed, not a blank slate.
    await act(async () => {
      release();
    });
    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Something went wrong. Please try again.",
    );
    expect(loc()).toBe("/login");
  });

  it("clears the failure on dismiss, and on the attempt that succeeds", async () => {
    loginFailure = () => json(401, { detail: "Invalid credentials" });
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    const user = userEvent.setup();
    await attemptSignIn(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");

    await user.click(screen.getByRole("button", { name: /dismiss/i }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());

    // A failure again, then the attempt that works: no stale alert may survive.
    await attemptSignIn(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");

    loginFailure = null;
    await attemptSignIn(user);
    await waitFor(() => expect(loc()).toBe("/"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("Admin role gating", () => {
  it("hides Admin and redirects /admin for a non-admin", async () => {
    signedIn = VIEWER;
    renderAt("/admin");
    await waitFor(() => expect(loc()).toBe("/"));
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    expect(screen.queryByRole("menuitem", { name: /admin/i })).not.toBeInTheDocument();
  });

  it("shows Admin to an admin", async () => {
    signedIn = ADMIN;
    renderAt("/admin");
    expect(await screen.findByRole("heading", { level: 1, name: "Admin" })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    expect(screen.getByRole("menuitem", { name: /admin/i })).toBeInTheDocument();
  });
});

describe("safeNextPath", () => {
  it.each([
    ["/projects", "/projects"],
    ["/projects/demo?tab=x#y", "/projects/demo?tab=x#y"],
    ["//evil.com", "/"],
    ["https://evil.com", "/"],
    ["/\\evil.com", "/"],
    ["//evil.com/path", "/"],
    ["/login", "/"],
    [null, "/"],
  ])("%s -> %s", (input, expected) => {
    expect(safeNextPath(input as string | null)).toBe(expected);
  });
});
