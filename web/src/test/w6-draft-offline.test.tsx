/**
 * W6 follow-up 1 — a post-save refetch the browser will not send.
 *
 * `usePinnedDraft` makes a draft **wait** when the record this app holds is
 * older than a version its own save landed: seeding from it would pin the
 * version that save replaced, and the next save would be refused with a 412
 * nobody else caused. What ends that wait is the refetch, and what the hook was
 * told about the refetch was `isFetching` alone.
 *
 * `isFetching` is not "a read is on its way". React Query has two axes: a query
 * is `pending`/`success`/`error` *and* `fetching`/`paused`/`idle`. With the
 * default `networkMode: "online"` a refetch started while the browser is offline
 * is **paused** — `fetchStatus === "paused"`, `isFetching === false`, no request
 * on the wire and no error either. Read through `isFetching` that is
 * indistinguishable from "the read answered", so the draft opened on the stale
 * record, pinned the version its own save had replaced, and the first moment the
 * connection came back the save was refused — a false 412 on the person's own
 * work, caused by their own previous save.
 *
 * So the case below is one save, made offline the instant it lands, and the
 * editor reopened inside that window. The draft must hold; the bounded wait must
 * still end in an error with a Retry that is not dead; and the moment the browser
 * is back the record must arrive and the next save must name the version the
 * server is really at.
 */
import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { DRAFT_WAIT_LIMIT_MS } from "../components/delivery/shared";
import { ProjectWorkspace } from "../components/delivery/project";
import { serverAreas } from "./serverFixtures";
import { envelope, projectDetail } from "./deliveryFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const DRAFT_WAITING = /Loading the latest version of this record/;
const DRAFT_STALLED = /The latest version of this record could not be loaded/;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

interface Call {
  path: string;
  method: string;
  headers: Headers;
}

let calls: Call[] = [];
/** The project as the server holds it: version 10, until a save moves it. */
let version = 10;
/** How many times the server answered 412 — the self-inflicted refusal, in one number. */
let conflicts = 0;

/** A response nobody has sent yet — the write, still in flight. */
function held<T>() {
  let release!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

/** The route's own guard: `If-Match` must name the version the row is at. */
function guarded(call: Call): Response {
  if (call.headers.get("If-Match") !== `"${version}"`) {
    conflicts += 1;
    return json(412, {
      data: null,
      meta: {},
      error: {
        code: "VERSION_CONFLICT",
        message: "Someone else changed this record first.",
        details: { current_version: version },
      },
    });
  }
  version += 1;
  return json(200, envelope({ ...projectDetail({ id: 12, version }), icon: undefined }), {
    ETag: `"${version}"`,
  });
}

let writeResponse: (call: Call) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  const call: Call = {
    path: new URL(url, "http://localhost").pathname,
    method,
    headers: new Headers(init?.headers as HeadersInit),
  };
  calls.push(call);
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeResponse(call);
  if (/\/platform\/projects\/12$/.test(call.path)) {
    return json(200, envelope(projectDetail({ id: 12, version })), { ETag: `"${version}"` });
  }
  return json(404, { detail: "Not found" });
});

/** jsdom has no `matchMedia`; the read-only hook asks for one. */
function installMatchMedia() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    dispatchEvent: () => false,
  }));
}

beforeEach(() => {
  calls = [];
  version = 10;
  conflicts = 0;
  writeResponse = (call) => guarded(call);
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia();
});

afterEach(() => {
  // The online flag is a module singleton: a case that left it false would take
  // every later file down with it.
  onlineManager.setOnline(true);
  vi.unstubAllGlobals();
});

function projectGets() {
  return calls.filter((call) => call.method === "GET" && call.path.endsWith("/projects/12"));
}

function patches() {
  return calls.filter((call) => call.method === "PATCH" && call.path.endsWith("/projects/12"));
}

function mountWorkspace() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>
            <Routes>
              <Route path="/projects/:projectId" element={<ProjectWorkspace />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

/** How many of this client's reads are paused — started, but not on the wire. */
function pausedReads(client: QueryClient) {
  return client
    .getQueryCache()
    .getAll()
    .filter((entry) => entry.state.fetchStatus === "paused").length;
}

describe("a draft reopened while the post-save refetch is paused", () => {
  it("waits for the record rather than pinning the version its own save replaced", async () => {
    // The wait limit is this case's subject twice over — it is what the offline
    // branch has to end in — so the clock is driven by hand.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const { client } = mountWorkspace();
      await screen.findByRole("heading", { name: "Academy Platform" });

      fireEvent.click(screen.getByRole("button", { name: "Edit project" }));
      await screen.findByRole("dialog", { name: "Edit project" });
      fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Saved once" } });

      // The save is held so the browser can go offline between the request
      // leaving and the response landing — which is the window the refetch it
      // sets off is born into.
      const save = held<Response>();
      writeResponse = () => save.promise;
      fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(patches()).toHaveLength(1));
      expect(patches()[0].headers.get("If-Match")).toBe('"10"');

      const readsBefore = projectGets().length;
      act(() => {
        onlineManager.setOnline(false);
      });
      writeResponse = (call) => guarded(call);
      save.release(guarded(patches()[0]));

      // The save landed — version 11, and the dialog closed with it — and the
      // refetch it invalidated is **paused**: started, counted by nothing, and
      // not on the wire.
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit project" })).toBeNull());
      await waitFor(() => expect(pausedReads(client)).toBeGreaterThan(0));
      expect({ version, sent: projectGets().length - readsBefore }).toEqual({ version: 11, sent: 0 });

      // Straight back in. The record this app holds is the one its own save
      // replaced, and nothing has answered since: there is nothing to edit here
      // yet, and saying otherwise is what pins a stale `If-Match`.
      fireEvent.click(await screen.findByRole("button", { name: "Edit project" }));
      await screen.findByRole("dialog", { name: "Edit project" });
      expect(screen.getByText(DRAFT_WAITING)).toBeInTheDocument();
      expect(screen.queryByLabelText("Project name")).toBeNull();

      // A paused read is no more likely to answer than a hung one, so the same
      // bound ends it: an error, and something to press.
      await act(async () => {
        vi.advanceTimersByTime(DRAFT_WAIT_LIMIT_MS + 1);
      });
      const control = await screen.findByRole("button", { name: "Try again" });
      expect(screen.getByText(DRAFT_STALLED)).toBeInTheDocument();
      expect(control).not.toHaveAttribute("aria-disabled", "true");

      // Pressing it while the browser is still offline cannot produce a record —
      // and must not pretend it did. The message is held, and nothing goes out.
      fireEvent.click(control);
      await act(async () => {
        vi.advanceTimersByTime(10);
      });
      expect(screen.getByText(DRAFT_STALLED)).toBeInTheDocument();
      expect(screen.queryByLabelText("Project name")).toBeNull();
      expect(projectGets().length - readsBefore).toBe(0);

      // Back online: the paused read resumes, the record arrives, and the draft
      // opens on it.
      await act(async () => {
        onlineManager.setOnline(true);
      });
      await waitFor(() => expect(screen.getByLabelText("Project name")).toHaveValue("Academy Platform"));
      expect(screen.queryByText(DRAFT_STALLED)).toBeNull();

      // And it is the record its own save made: this save names version 11, and
      // nothing refuses it.
      fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(patches()).toHaveLength(2));
      expect({ ifMatch: patches()[1].headers.get("If-Match"), conflicts }).toEqual({
        ifMatch: '"11"',
        conflicts: 0,
      });
    } finally {
      vi.useRealTimers();
    }
  });
});
