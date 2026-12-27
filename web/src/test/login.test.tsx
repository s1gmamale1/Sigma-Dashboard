import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { setCsrfToken } from "../lib/api";
import LoginPage from "../routes/LoginPage";
import { serverAreas } from "./serverFixtures";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers(),
    json: async () => body,
  } as unknown as Response;
}

const UNAUTHENTICATED = () => Promise.resolve(jsonResponse(401, { detail: "Not authenticated" }));

/** Replaced per test to drive the login endpoint. */
let sessionHandler: () => Promise<Response> = UNAUTHENTICATED;
let loginHandler: () => Promise<Response> = UNAUTHENTICATED;

const fetchMock = vi.fn((input: RequestInfo | URL, _init?: RequestInit) => {
  const url = String(input);
  if (url.includes("/auth/session")) return sessionHandler();
  if (url.includes("/auth/login")) return loginHandler();
  return Promise.resolve(jsonResponse(404, { detail: "Not found" }));
});

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={["/login"]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/" element={<h1>Dashboard home</h1>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

/** Render and let the on-mount session probe settle. */
async function renderSettled() {
  renderLogin();
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  return userEvent.setup();
}

async function signIn(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText("Username"), "leo");
  await user.type(screen.getByLabelText("Password"), "correct horse");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

beforeEach(() => {
  fetchMock.mockClear();
  sessionHandler = UNAUTHENTICATED;
  loginHandler = UNAUTHENTICATED;
  vi.stubGlobal("fetch", fetchMock);
  setCsrfToken(null);
});

afterEach(() => {
  vi.unstubAllGlobals();
  setCsrfToken(null);
});

describe("LoginPage accessibility and structure", () => {
  it("renders an accessible sign-in form", async () => {
    await renderSettled();

    expect(screen.getByRole("heading", { level: 1, name: "Sign in to Sigma" })).toBeInTheDocument();

    const username = screen.getByLabelText("Username");
    expect(username).toHaveAttribute("autocomplete", "username");

    const password = screen.getByLabelText("Password");
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveAttribute("autocomplete", "current-password");

    expect(screen.getByRole("button", { name: "Sign in" })).toHaveAttribute("type", "submit");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("explains the ADR 0003 cookie-only session model", async () => {
    await renderSettled();
    expect(screen.getByText(/ADR 0003/)).toBeInTheDocument();
    expect(screen.getByText(/HttpOnly cookie/)).toBeInTheDocument();
    expect(screen.getByText(/no access token is ever written to/i)).toBeInTheDocument();
  });

  it("shows no MOCKED badge when the backend answers 401", async () => {
    await renderSettled();
    expect(screen.queryByText("MOCKED")).not.toBeInTheDocument();
  });
});

describe("LoginPage real login", () => {
  it("posts credentials to the platform auth endpoint and navigates home", async () => {
    loginHandler = () =>
      Promise.resolve(
        jsonResponse(200, {
          data: {
            username: "leo",
            display_name: "Leo",
            role: "admin",
            permissions: {},
            areas: serverAreas("admin"),
            must_change_password: false,
            csrf_token: "csrf-abc",
          },
          meta: { request_id: "req-1" },
          error: null,
        }),
      );

    const user = await renderSettled();
    await signIn(user);

    await screen.findByRole("heading", { name: "Dashboard home" });

    const call = fetchMock.mock.calls.find(([url]) => String(url).includes("/auth/login"));
    expect(call?.[0]).toBe("/api/v1/platform/auth/login");

    const init = call?.[1] as RequestInit;
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(JSON.parse(String(init.body))).toEqual({
      username: "leo",
      password: "correct horse",
    });

    const headers = (init.headers ?? {}) as Record<string, string>;
    expect(
      Object.keys(headers).some((key) => key.toLowerCase() === "authorization"),
    ).toBe(false);
  });
});

describe("LoginPage error states", () => {
  it("shows a rate-limit message on 429", async () => {
    loginHandler = () =>
      Promise.resolve(jsonResponse(429, { detail: "Too many login attempts from 10.0.0.4" }));

    const user = await renderSettled();
    await signIn(user);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Too many attempts — please wait a minute before trying again.",
    );
    expect(screen.queryByText(/10\.0\.0\.4/)).not.toBeInTheDocument();
  });

  it("shows a disabled-account message on 403", async () => {
    loginHandler = () =>
      Promise.resolve(
        jsonResponse(403, {
          data: null,
          meta: null,
          error: { code: "account_disabled", message: "Account is disabled" },
        }),
      );

    const user = await renderSettled();
    await signIn(user);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This account is disabled. Contact an administrator.");
  });

  it("shows an invalid-credentials message on 401", async () => {
    loginHandler = () => Promise.resolve(jsonResponse(401, { detail: "Invalid credentials" }));

    const user = await renderSettled();
    await signIn(user);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Invalid username or password.");
  });

  it("shows a generic message on 500 without leaking server internals", async () => {
    loginHandler = () =>
      Promise.resolve(
        jsonResponse(500, {
          detail:
            "psycopg2.OperationalError: FATAL: password authentication failed for user \"sigma\"",
        }),
      );

    const user = await renderSettled();
    await signIn(user);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Something went wrong. Please try again.");
    expect(screen.queryByText(/psycopg2/)).not.toBeInTheDocument();
    expect(screen.queryByText(/OperationalError/)).not.toBeInTheDocument();
  });
});

describe("LoginPage preview mode", () => {
  it("shows a MOCKED badge and offers preview only when the backend is unreachable", async () => {
    sessionHandler = () => Promise.reject(new TypeError("Failed to fetch"));

    const user = await renderSettled();

    expect(await screen.findByText("MOCKED")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Continue in preview (MOCKED)" }));
    await screen.findByRole("heading", { name: "Dashboard home" });
  });

  it("disables preview while a real sign-in is still pending", async () => {
    sessionHandler = () => Promise.reject(new TypeError("Failed to fetch"));
    let resolveLogin!: (value: Response) => void;
    loginHandler = () =>
      new Promise<Response>((settle) => {
        resolveLogin = settle;
      });

    const user = await renderSettled();
    await screen.findByText("MOCKED");

    await user.type(screen.getByLabelText("Username"), "leo");
    await user.type(screen.getByLabelText("Password"), "correct horse");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    // A real login may be minting a cookie: the preview shortcut must not be
    // offered as a way around it.
    expect(screen.getByRole("button", { name: "Continue in preview (MOCKED)" })).toBeDisabled();

    await act(async () => {
      resolveLogin(jsonResponse(401, { detail: "Invalid credentials" }));
    });
  });

  it("offers preview again once the attempt that blocked it has settled", async () => {
    // The backend is unreachable throughout, so a real sign-in cannot land and
    // preview stays the only way in: refusing it for good would strand the
    // visitor on a dead button.
    sessionHandler = () => Promise.reject(new TypeError("Failed to fetch"));
    loginHandler = () => Promise.reject(new TypeError("Failed to fetch"));

    const user = await renderSettled();
    await screen.findByText("MOCKED");
    await signIn(user);

    const preview = await screen.findByRole("button", {
      name: "Continue in preview (MOCKED)",
    });
    await waitFor(() => expect(preview).toBeEnabled());
    await user.click(preview);
    await screen.findByRole("heading", { name: "Dashboard home" });
  });
});
