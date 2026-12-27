/**
 * W5 follow-ups on the temp-password flow (QA `sigma-w4-gate` Minor, §7 Obs. B
 * and Obs. C):
 *
 * 1. `POST /auth/change-password` had no deadline, so a hung request left the
 *    screen on "Changing password…" forever. A deadline is an *uncertain*
 *    outcome — the server may have changed the password and revoked every
 *    session before its answer was lost — so it joins the existing
 *    reconciliation against `GET /session` instead of claiming either result,
 *    and the POST is never sent a second time.
 * 2. Sign out was disabled while that POST was in flight, which is the one way
 *    out of a screen that cannot finish. It stays enabled, and a sign-out wins:
 *    whatever the POST says afterwards may not reopen this screen or overwrite
 *    the signed-out state.
 * 3. A rejected submit left focus on `<body>` (the pressed button was disabled
 *    while pending), so nothing was announced and the field to fix was four
 *    tabs away.
 * 4. The session-recovery banner carried no ARIA live role.
 *
 * Everything goes through the real router, guards and provider; only `fetch` is
 * a stand-in.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { setCsrfToken } from "../lib/api";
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

const VIEWER = {
  username: "qa_viewer",
  display_name: "QA Viewer",
  role: "viewer",
  must_change_password: true,
  areas: serverAreas("viewer"),
};

/** The session the *server* holds, independent of what the SPA believes. */
let signedIn: typeof VIEWER | null = null;
/** What `GET /auth/session` answers, when the test wants something unusual. */
let sessionResponse: (() => Response | Promise<Response>) | null = null;
/** What `POST /auth/change-password` answers. */
let changePasswordResponse: () => Response | Promise<Response> = () =>
  json(200, { data: { password_changed: true }, meta: {}, error: null });

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) {
    if (sessionResponse) return sessionResponse();
    return signedIn
      ? json(200, { data: signedIn, meta: {}, error: null })
      : json(200, { data: null, meta: {}, error: null });
  }
  if (url.includes("/auth/change-password") && method === "POST") return changePasswordResponse();
  if (url.includes("/auth/logout") && method === "POST") {
    signedIn = null;
    return json(200, { data: { logged_out: true }, meta: {}, error: null });
  }
  const w3 = w3ReadData(url, signedIn?.role ?? "viewer");
  if (w3 !== undefined) return json(200, { data: w3, meta: {}, error: null });
  return json(404, { detail: "Not found" });
});

const countCalls = (fragment: string, method?: string) =>
  fetchMock.mock.calls.filter(([input, init]) => {
    const matchesMethod = method
      ? ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === method
      : true;
    return String(input).includes(fragment) && matchesMethod;
  }).length;

const changePosts = () => countCalls("/auth/change-password", "POST");
const logoutPosts = () => countCalls("/auth/logout", "POST");
const sessionCalls = () => countCalls("/auth/session");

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

const changeScreen = () => screen.queryByRole("heading", { name: /set a new password/i });
const signInScreen = () => screen.queryByRole("heading", { name: /sign in to sigma/i });
/** The submit control, under either of its labels ("Changing password…" while pending). */
const submitButton = () => screen.getByRole("button", { name: /chang(e|ing) password/i });

/** Type the three fields with a valid, self-consistent set of passwords. */
function fillValidForm(current = "temp-pass", next = "newpassword") {
  fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: current } });
  fireEvent.change(screen.getByLabelText(/^new password$/i), { target: { value: next } });
  fireEvent.change(screen.getByLabelText(/confirm new password/i), { target: { value: next } });
}

/** A POST that never answers, as a stalled proxy or a dead socket leaves it. */
const hangs = () => new Promise<Response>(() => {});

/** The tab goes to the background, then comes back: the return revalidates. */
async function leaveTab() {
  await act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    window.dispatchEvent(new Event("blur"));
    document.dispatchEvent(new Event("visibilitychange"));
  });
}
async function returnToTab() {
  await act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
}

async function reachChangeScreen() {
  signedIn = { ...VIEWER, must_change_password: true };
  const mounted = mountApp("/");
  await waitFor(() => expect(changeScreen()).toBeTruthy());
  return mounted;
}

beforeEach(() => {
  signedIn = null;
  sessionResponse = null;
  changePasswordResponse = () =>
    json(200, { data: { password_changed: true }, meta: {}, error: null });
  setCsrfToken(null);
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  setCsrfToken(null);
});

/* -------------------------------------------------------------------------- */
/* 1. The POST has a deadline, and the deadline is an uncertain outcome         */
/* -------------------------------------------------------------------------- */

describe("the change-password POST has a bounded deadline", () => {
  it("stops waiting and reconciles against GET /session instead of claiming either result", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    changePasswordResponse = hangs;
    await reachChangeScreen();
    const sessionsBefore = sessionCalls();

    fillValidForm();
    fireEvent.click(submitButton());
    await waitFor(() => expect(changePosts()).toBe(1));
    expect(submitButton()).toHaveAttribute("aria-busy", "true");

    // Still waiting a second short of the deadline: nothing is claimed yet.
    await act(async () => {
      vi.advanceTimersByTime(14_000);
    });
    expect(screen.queryByText(/could not confirm whether your password/i)).toBeNull();
    expect(submitButton()).toHaveAttribute("aria-busy", "true");

    await act(async () => {
      vi.advanceTimersByTime(2_000);
    });

    // The deadline asks the one authority on the cookie, exactly as an
    // uncertain sign-in or sign-out does.
    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(sessionsBefore));
    expect(
      await screen.findByText(/could not confirm whether your password was changed/i),
    ).toBeInTheDocument();
    // Not a failure claim, and not a success claim. (The confirmed copy is
    // "Your password was changed. Sign in again with your new password.")
    expect(screen.queryByText(/could not change your password right now/i)).toBeNull();
    expect(screen.queryByText(/sign in again with your new password/i)).toBeNull();
  });

  it("never sends the POST a second time", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());
    await waitFor(() => expect(changePosts()).toBe(1));

    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });
    await screen.findByText(/could not confirm whether your password was changed/i);
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });

    // One POST, whatever the reconciliation decides: a resend could change the
    // password a second time.
    expect(changePosts()).toBe(1);
  });

  it("leaves the form usable again once the deadline has settled", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());
    await waitFor(() => expect(changePosts()).toBe(1));
    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });

    await screen.findByText(/could not confirm whether your password was changed/i);
    await waitFor(() => expect(submitButton()).not.toBeDisabled());
    expect(screen.getByLabelText(/current password/i)).not.toBeDisabled();
  });
});

/* -------------------------------------------------------------------------- */
/* 2. Sign out stays reachable, and wins                                        */
/* -------------------------------------------------------------------------- */

describe("sign out while the change-password POST is in flight", () => {
  it("keeps the Sign out button enabled", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());
    await waitFor(() => expect(changePosts()).toBe(1));

    // Marked unavailable without being removed from the keyboard (see §5).
    expect(submitButton()).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: /sign out/i })).not.toBeDisabled();
  });

  it("signs the visitor out without waiting for the hung POST", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());
    await waitFor(() => expect(changePosts()).toBe(1));

    fireEvent.click(screen.getByRole("button", { name: /sign out/i }));

    // The queue is serialized, so the sign-out can only run if the hung POST is
    // given up — which is what the visitor asked for.
    await waitFor(() => expect(logoutPosts()).toBe(1));
    await waitFor(() => expect(signInScreen()).toBeTruthy());
    expect(changeScreen()).toBeNull();
  });

  it("does not let the POST's own outcome reopen the screen or claim anything", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());
    await waitFor(() => expect(changePosts()).toBe(1));
    fireEvent.click(screen.getByRole("button", { name: /sign out/i }));
    await waitFor(() => expect(signInScreen()).toBeTruthy());

    const sessionsAfterSignOut = sessionCalls();
    // Let every microtask the abandoned POST still owns run out.
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(signInScreen()).toBeTruthy();
    expect(changeScreen()).toBeNull();
    // The sign-out is the one answer about the cookie, so no reconciliation is
    // started behind it and no uncertain-change copy is published.
    expect(sessionCalls()).toBe(sessionsAfterSignOut);
    expect(screen.queryByText(/could not confirm whether your password/i)).toBeNull();
    expect(screen.queryByText(/your server session could not be verified/i)).toBeNull();
    expect(changePosts()).toBe(1);
  });

  /**
   * The same rule one step earlier (W5 review R1, *Important*). The queue is
   * serialized, so a submit made while something else holds it — a quiet
   * return-to-front revalidation, here — is still *queued* when Sign out is
   * pressed: there is no controller to abort yet, and a sign-out counter read
   * when the body finally starts has already moved. The POST then goes out
   * behind the sign-out and holds revocation for its whole 15s deadline.
   */
  it("never sends a POST that was queued when the visitor asked to sign out", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    // A return-to-front revalidation takes the queue and gets no answer: the
    // form stays usable (it is not a counted mutation), so a submit queues.
    sessionResponse = hangs;
    await leaveTab();
    await returnToTab();
    await waitFor(() => expect(sessionCalls()).toBe(2));

    fillValidForm();
    fireEvent.click(submitButton());
    // Queued behind the unanswered session read: nothing is on the wire yet.
    expect(changePosts()).toBe(0);

    fireEvent.click(screen.getByRole("button", { name: /sign out/i }));

    // The sign-out gives up the session read, and the queued password change is
    // discarded rather than sent — so revocation is not held behind it.
    await waitFor(() => expect(logoutPosts()).toBe(1));
    expect(changePosts()).toBe(0);
    await waitFor(() => expect(signInScreen()).toBeTruthy());
    expect(changeScreen()).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* 3. Focus after a rejected submit                                             */
/* -------------------------------------------------------------------------- */

describe("focus after the server rejects a change-password submit", () => {
  it("moves to the current-password field when that password was wrong", async () => {
    changePasswordResponse = () => json(400, { detail: "current password is incorrect" });
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());

    expect(await screen.findByText(/that current password is not correct/i)).toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByLabelText(/current password/i));
  });

  it("moves to the new-password field when the new password was refused", async () => {
    changePasswordResponse = () => json(422, { detail: "password too weak" });
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());

    expect(await screen.findByText(/that new password was not accepted/i)).toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByLabelText(/^new password$/i));
  });

  it("moves to the error message when no one field is to blame", async () => {
    changePasswordResponse = () => json(429, { detail: "slow down" });
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/too many attempts/i);
    expect(document.activeElement).toBe(alert);
  });

  it("never leaves focus on <body>", async () => {
    for (const status of [400, 422, 429, 404]) {
      changePasswordResponse = () => json(status, { detail: "refused" });
      const { view } = await reachChangeScreen();

      fillValidForm();
      fireEvent.click(submitButton());

      await waitFor(() => expect(submitButton()).not.toBeDisabled());
      expect(document.activeElement).not.toBe(document.body);
      view.unmount();
      fetchMock.mockClear();
      signedIn = null;
    }
  });
});

/* -------------------------------------------------------------------------- */
/* 4. The session-recovery banner is a live region                              */
/* -------------------------------------------------------------------------- */

describe("the session-recovery banner", () => {
  it("is announced: it carries a live role", async () => {
    // A 500 is the app answering badly: nothing is known about the cookie, so
    // the visitor gets the settled-but-unknown recovery banner.
    sessionResponse = () => json(500, { detail: "boom" });
    mountApp("/");

    const text = await screen.findByText(/your server session could not be verified/i);
    const region = text.closest("[role='status']");
    expect(region).not.toBeNull();
    expect(region).toHaveTextContent(/your server session could not be verified/i);
    // The retry control belongs to the same announcement.
    expect(region).toHaveTextContent(/check session/i);
  });

  /**
   * QA `sigma-w5-gate` **M-28**. A live region has to *exist* before its text
   * changes for the change to be announced: a `role="status"` node inserted
   * already carrying its message is the one shape most screen readers stay
   * quiet about. The same codebase gets this right for the W3 read state
   * (`primitives.tsx` — one host, mounted in every state).
   */
  it("exists before its text, and the text is inserted into the node that was already there", async () => {
    // A session read that has not answered yet: the gate is still deciding, so
    // the recovery copy is not shown — but the region it will go in must be.
    let release: (response: Response) => void = () => undefined;
    sessionResponse = () => new Promise<Response>((resolve) => (release = resolve));
    mountApp("/");

    const host = await screen.findByTestId("auth-feedback");
    const region = host.querySelector("[role='status']");
    expect(region).not.toBeNull();
    expect(region).toHaveTextContent("");

    // Empty, it may not cost the grid above it a gap track or a padded box.
    const empty = getComputedStyle(region!);
    expect(empty.position).toBe("absolute");
    expect(empty.padding).toBe("0px");

    // Now let the read settle with no answer about the cookie. The copy has to
    // arrive *inside the same node*, not with a replacement for it.
    await act(async () => {
      release(json(500, { detail: "boom" }));
    });

    await waitFor(() =>
      expect(region).toHaveTextContent(/your server session could not be verified/i),
    );
    expect(host.querySelector("[role='status']")).toBe(region);
    expect(getComputedStyle(region!).position).not.toBe("absolute");
  });
});

/* -------------------------------------------------------------------------- */
/* 5. The pending submit control keeps the keyboard (QA M-29)                   */
/* -------------------------------------------------------------------------- */

/**
 * Disabling the focused element blurs it, so the real `disabled` attribute on
 * the pressed submit button dropped the keyboard to `<body>` for the whole 15 s
 * the POST may take. `primitives.tsx:120-128` names this hazard and answers it
 * for Retry: stay mounted, mark `aria-disabled`, and let the handler be what
 * refuses the second press.
 */
describe("the change-password submit control while the POST is pending", () => {
  it("keeps the keyboard on itself instead of dropping it to <body>", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    const submit = submitButton();
    submit.focus();
    fireEvent.click(submit);
    await waitFor(() => expect(changePosts()).toBe(1));

    // Same element, still focused, and announced as unavailable rather than
    // removed from the accessibility tree.
    expect(submitButton()).toBe(submit);
    expect(document.activeElement).toBe(submit);
    expect(submit).toHaveAttribute("aria-disabled", "true");
    expect(submit).not.toHaveAttribute("disabled");
    expect(submit).toHaveAttribute("aria-busy", "true");
    // The one way out of a request that may never answer.
    expect(screen.getByRole("button", { name: /sign out/i })).not.toBeDisabled();
  });

  it("refuses a second submit in the handler, so no second POST is sent", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    const submit = submitButton();
    submit.focus();
    fireEvent.click(submit);
    await waitFor(() => expect(changePosts()).toBe(1));

    // An `aria-disabled` control is still clickable — and still activates the
    // form from the keyboard — so the refusal has to live in the handler.
    fireEvent.click(submit);
    fireEvent.keyDown(submit, { key: "Enter" });
    submit.click();
    await act(async () => {
      await Promise.resolve();
    });

    expect(changePosts()).toBe(1);
    expect(document.activeElement).toBe(submit);
  });

  /**
   * The other way this form is submitted: Enter from one of the password
   * fields. The pressed control is then the *field*, not the button, so making
   * the button `aria-disabled` saves nothing — the real `disabled` attribute on
   * the three inputs blurs whichever one the visitor was typing in, and the
   * keyboard ends on `<body>` for the whole deadline again.
   *
   * jsdom does not implement implicit submission, so Enter is spelled out the
   * way the browser performs it: the key event on the field, then `submit` on
   * the field's own form. Focus is not moved by either.
   *
   * jsdom also does not blur an element when it is disabled, so the
   * `activeElement` assertions below pass either way here — the attribute
   * assertions are what hold the fix in this suite, and the real blur is
   * checked in headless Chrome (`w5-carry/focus-check/`).
   */
  it("keeps the keyboard in the form when Enter is pressed from a field", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    const field = screen.getByLabelText(/confirm new password/i);
    field.focus();
    fireEvent.keyDown(field, { key: "Enter" });
    fireEvent.submit(field.closest("form")!);
    await waitFor(() => expect(changePosts()).toBe(1));

    expect(document.activeElement).not.toBe(document.body);
    expect(document.activeElement).toBe(field);
    expect(field).not.toHaveAttribute("disabled");
    // Still in the tab order and still announced, just not editable.
    expect(field).toHaveAttribute("readonly");
    expect(screen.getByLabelText(/current password/i)).toHaveAttribute("readonly");
    expect(screen.getByLabelText(/^new password$/i)).toHaveAttribute("readonly");
    expect(screen.getByRole("button", { name: /sign out/i })).not.toBeDisabled();
  });

  it("does not let the fields be edited while the POST is pending", async () => {
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm("temp-pass", "newpassword");
    const field = screen.getByLabelText(/^new password$/i) as HTMLInputElement;
    field.focus();
    fireEvent.keyDown(field, { key: "Enter" });
    fireEvent.submit(field.closest("form")!);
    await waitFor(() => expect(changePosts()).toBe(1));

    // Typing is what a person does; `user-event` honours `readonly` where
    // `fireEvent.change` writes straight past it.
    await userEvent.type(field, "typed-while-pending");
    expect(field.value).toBe("newpassword");
    expect(changePosts()).toBe(1);
  });
});

/* -------------------------------------------------------------------------- */
/* 6. Focus after the deadline remounts the form (QA M-3)                       */
/* -------------------------------------------------------------------------- */

/**
 * The deadline is the one rejection path that unmounts this form: it is an
 * *unverified* outcome, so the provider drops session knowledge to unknown, the
 * derived gate closes, and the form is remounted only when `GET /session`
 * answers that the visitor is still signed in and still owes a password. The
 * focus the catch placed on the message went with the old tree, so the keyboard
 * ended on `<body>` and the provider's explanation — the only thing that submit
 * produced — was not in the tab order either.
 */
describe("focus after the change-password deadline", () => {
  it("lands on the recovery message the remounted form shows", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    const submit = submitButton();
    submit.focus();
    fireEvent.click(submit);
    await waitFor(() => expect(changePosts()).toBe(1));

    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });

    const alert = await screen.findByText(/could not confirm whether your password was changed/i);
    // The gate really did take the form away and bring it back.
    expect(changeScreen()).toBeTruthy();
    expect(submitButton()).not.toBe(submit);
    expect(document.activeElement).toBe(alert);
  });

  it("does not take focus from a visitor who moved elsewhere", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    changePasswordResponse = hangs;
    await reachChangeScreen();

    fillValidForm();
    fireEvent.click(submitButton());
    await waitFor(() => expect(changePosts()).toBe(1));
    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });
    await screen.findByText(/could not confirm whether your password was changed/i);

    // They read the message and tabbed on to the way out.
    const signOut = screen.getByRole("button", { name: /sign out/i });
    signOut.focus();
    // Anything that re-renders the form with the same message standing.
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "temp-pass-2" },
    });

    expect(document.activeElement).toBe(signOut);
  });

  it("still lands on the field for a 400 and on the message for a 429", async () => {
    // The paths that do *not* unmount keep the behaviour the W4 gate closed:
    // the remount handler may not pull focus off the field that needs fixing.
    for (const [status, expected] of [
      [400, "current"],
      [429, "alert"],
    ] as const) {
      changePasswordResponse = () => json(status, { detail: "refused" });
      const { view } = await reachChangeScreen();

      fillValidForm();
      fireEvent.click(submitButton());
      await screen.findByRole("alert");

      expect(document.activeElement).toBe(
        expected === "current"
          ? screen.getByLabelText(/current password/i)
          : screen.getByRole("alert"),
      );
      view.unmount();
      fetchMock.mockClear();
      signedIn = null;
    }
  });
});
