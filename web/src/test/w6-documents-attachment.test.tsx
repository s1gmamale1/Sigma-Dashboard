/**
 * W6 — what a download or an export does *after* it fails, and what the title
 * field counts. The three findings of the first documents review, each with the
 * screen or hook behaviour it is about.
 *
 * 1. **A retry re-reads the viewport and the authority, now.** `useAttachment`
 *    holds only the *subject*; the call, the server action behind it and
 *    "does the compact shell render a control for this at all" are resolved
 *    from the screen's current render on every press. Holding the request
 *    object instead meant a failed desktop export could still be re-sent after
 *    the window narrowed past 860 px, where §5.8/D10 renders no export control —
 *    and a refetch that withdrew the action was never seen.
 * 2. **A refused download is a refusal, not just a message.** A 401, the
 *    password-change 403 and the generic 403/404 each reach the shared delivery
 *    refusal handling: this project's records are buried, exactly as a refused
 *    read or a refused write does it, and the session is reconciled for the 401
 *    alone (the generic 403 — the disabled account among them — conceals and
 *    nothing more). Without the burial the records the server had just refused
 *    stayed on screen behind the error.
 * 3. **`title` is counted in characters, as the server counts them** (§11:
 *    1–200 characters). `.length` is UTF-16 code units, so 101 emoji read as
 *    202 and were refused before anything was sent.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth } from "../lib/auth";
import { ProjectDocuments } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import { documentList, documentMeta } from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const DOCUMENT = 41;
const REVISION = 301;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function refusal(status: number, code: string, message: string, headers: Record<string, string> = {}) {
  return json(status, { data: null, meta: {}, error: { code, message } }, headers);
}

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
let routes: { path: string; method?: string; answer: () => Response }[] = [];

function route(path: string, answer: () => Response, method?: string) {
  routes.unshift({ path, method, answer });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.path === path && (entry.method === undefined || entry.method === method));
  if (hit) return hit.answer();
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
});

/**
 * A `matchMedia` that can actually change.
 *
 * The other W6 suites stub a frozen width, which is enough for "what is
 * rendered at 860 and at 861" — but the finding here is about the window
 * *moving* while a failed request is held, so the listeners have to fire.
 */
function installMedia(width: number) {
  let current = width;
  const listeners = new Set<() => void>();
  const query = (text: string) => ({
    get matches() {
      return text.includes("860") && current <= 860;
    },
    media: text,
    onchange: null,
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    addListener: (listener: () => void) => listeners.add(listener),
    removeListener: (listener: () => void) => listeners.delete(listener),
    dispatchEvent: () => false,
  });
  vi.stubGlobal("matchMedia", query);
  return {
    resize(next: number) {
      current = next;
      act(() => {
        for (const listener of [...listeners]) listener();
      });
    },
  };
}

function AuthProbe() {
  const { passwordChangeRequired } = useAuth();
  return <p data-testid="auth-probe">{passwordChangeRequired ? "password-change-owed" : "no-obligation"}</p>;
}

function mountList() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents`]}>
          <Routes>
            <Route path="*" element={<ProjectDocuments projectId={PROJECT} />} />
          </Routes>
        </MemoryRouter>
        <AuthProbe />
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const listPath = `/api/v1/platform/projects/${PROJECT}/documents`;
const exportPath = `${listPath}/export`;
const contentPath = `${listPath}/${DOCUMENT}/revisions/${REVISION}/content`;

function listRoute() {
  route(listPath, () => json(200, envelope(documentList(), documentMeta())), "GET");
}

const asked = (path: string) => calls.filter((call) => call.path === path).length;

beforeEach(() => {
  calls = [];
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* -------------------------------------------------------------------------- */
/* 1 — a held retry answers to the shell it is pressed in                       */
/* -------------------------------------------------------------------------- */

describe("a failed export cannot be retried once the shell is compact (§5.8, D10)", () => {
  it("takes Try again away with the control it belongs to when the window narrows", async () => {
    const media = installMedia(1440);
    listRoute();
    route(exportPath, () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy"), "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    const before = asked(exportPath);

    // The same account, the same failure, a narrower window: every write
    // control goes, and the retry is a write.
    media.resize(860);
    await waitFor(() => expect(screen.queryByRole("button", { name: "New document" })).toBeNull());
    expect(screen.queryByRole("button", { name: "Export all (ZIP)" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // The message stays — what happened still happened — and nothing was re-sent.
    expect(screen.getByText(/The document was busy/)).toBeInTheDocument();
    expect(asked(exportPath)).toBe(before);
  });

  it("offers it again when the window widens back past the boundary", async () => {
    const media = installMedia(1440);
    listRoute();
    route(exportPath, () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy"), "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    await screen.findByText(/The document was busy/);
    media.resize(860);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());

    media.resize(861);
    const retry = await screen.findByRole("button", { name: "Try again" });
    await userEvent.click(retry);
    await waitFor(() => expect(asked(exportPath)).toBe(2));
  });

  it("keeps a single-revision download retryable on the compact shell", async () => {
    // The one action §5.8 keeps down here, so its notice keeps its retry: the
    // capability is a property of the action, not of the viewport alone.
    installMedia(390);
    listRoute();
    route(contentPath, () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy"), "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Download r3" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(asked(contentPath)).toBe(2));
  });

  it("refuses a retry whose action the latest read withdrew", async () => {
    // The authority is re-read from the current render, not from the one the
    // press came from: a refetch that takes `documents.export` away has to
    // take the held retry with it.
    installMedia(1440);
    let authorized = true;
    route(
      listPath,
      () =>
        json(
          200,
          envelope(
            documentList({
              allowed_actions: {
                "document.create": { authorized: true, eligible: true, reason: null },
                "documents.export": authorized
                  ? { authorized: true, eligible: true, reason: null }
                  : { authorized: false, eligible: false, reason: null },
              },
            }),
            documentMeta(),
          ),
        ),
      "GET",
    );
    route(exportPath, () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy"), "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    await screen.findByText(/The document was busy/);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    authorized = false;
    await userEvent.selectOptions(screen.getByLabelText("Order"), "title");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Export all (ZIP)" })).toBeNull());
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* 2 — a refused download reaches the shared refusal handling                   */
/* -------------------------------------------------------------------------- */

describe("a refused download conceals and reconciles like every other call", () => {
  it("asks who is signed in after a 401, instead of only saying so", async () => {
    installMedia(1440);
    listRoute();
    route(contentPath, () => refusal(401, "HTTP_ERROR", "Invalid session"), "GET");
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    const sessionsBefore = asked("/api/v1/platform/auth/session");
    await userEvent.click(screen.getByRole("button", { name: "Download r3" }));

    expect(await screen.findByText(/Your session has ended/)).toBeInTheDocument();
    await waitFor(() =>
      expect(asked("/api/v1/platform/auth/session")).toBeGreaterThan(sessionsBefore),
    );
  });

  it("says a 404 beside the list and buries nothing", async () => {
    installMedia(1440);
    listRoute();
    route(contentPath, () => refusal(404, "HTTP_ERROR", "Not found"), "GET");
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    await userEvent.click(screen.getByRole("button", { name: "Download r3" }));

    // §1.2's one sentence for "no access or no such thing".
    expect(await screen.findByText("That document is not available.")).toBeInTheDocument();
    /**
     * And the list beside it stays.
     *
     * This case used to assert the opposite — the refused row gone and "These
     * documents are not available" in its place — because a download had no
     * cache key to be classified by, so its refusal was handed the burial a
     * refused *record* read gets. That is the burial rule for a read a screen
     * **is**, and a download is not one: the server refused the bytes of one
     * revision while `GET /documents` beside it answered 200, so burying the
     * collection hid records nothing had refused. On the record screen the same
     * hole replaced the whole document with the generic not-found. A download is
     * an auxiliary read, keyed `deliveryKeys.revisionContent` and classified by
     * `burialOf` like every other read — and it holds no cache entry, so there
     * is nothing of it to bury.
     */
    expect(screen.getByRole("row", { name: /Statement of work/ })).toBeInTheDocument();
    expect(screen.queryByText(/These documents are not available/)).toBeNull();
  });

  it("routes a password-change 403 to the obligation, not to copy", async () => {
    installMedia(1440);
    listRoute();
    route(
      contentPath,
      () =>
        refusal(403, "HTTP_ERROR", "PASSWORD_CHANGE_REQUIRED: change it", {
          "X-Sigma-Auth-State": "password-change-required",
        }),
      "GET",
    );
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    await userEvent.click(screen.getByRole("button", { name: "Download r3" }));
    await waitFor(() => expect(screen.getByTestId("auth-probe")).toHaveTextContent("password-change-owed"));
  });

  it("leaves an ordinary failure alone — no burial, no recheck", async () => {
    installMedia(1440);
    listRoute();
    route(contentPath, () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy"), "GET");
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    const sessionsBefore = asked("/api/v1/platform/auth/session");
    await userEvent.click(screen.getByRole("button", { name: "Download r3" }));

    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    // The records are still the server's latest word on them.
    expect(screen.getByRole("row", { name: /Statement of work/ })).toBeInTheDocument();
    expect(asked("/api/v1/platform/auth/session")).toBe(sessionsBefore);
  });
});

/* -------------------------------------------------------------------------- */
/* 3 — the title is counted in characters                                       */
/* -------------------------------------------------------------------------- */

describe("the title pre-check counts characters, not UTF-16 units (§11)", () => {
  /** 101 characters, 202 UTF-16 code units. */
  const EMOJI = "😀".repeat(101);

  it("sends 101 emoji against a 200-character cap", async () => {
    installMedia(1440);
    listRoute();
    route(`${listPath}`, () => json(201, envelope({ document: null, revision: null })), "POST");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    const dialog = within(screen.getByRole("dialog"));
    // `user.paste` throws in jsdom (no `clipboardData.getData`), and typing 101
    // emoji one key at a time is seconds of nothing.
    fireEvent.change(dialog.getByLabelText("Title"), { target: { value: EMOJI } });
    await userEvent.upload(dialog.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));

    expect(dialog.getByText("101 of 200 characters.")).toBeInTheDocument();
    const create = dialog.getByRole("button", { name: "Create document" });
    expect(create).not.toHaveAttribute("aria-disabled");
    await userEvent.click(create);
    await waitFor(() => expect(calls.some((call) => call.method === "POST" && call.path === listPath)).toBe(true));
  });

  it("still refuses 201 of them", async () => {
    installMedia(1440);
    listRoute();
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("Title"), { target: { value: "😀".repeat(201) } });
    await userEvent.upload(dialog.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));

    expect(dialog.getByText(/201 of 200 characters/)).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Create document" })).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(dialog.getByRole("button", { name: "Create document" }));
    expect(calls.some((call) => call.method === "POST" && call.path === listPath)).toBe(false);
  });
});
