/**
 * W5 UI — a write that outlives the screen it was pressed on.
 *
 * The reviewer's second suspicion, written down as a test. A delivery write
 * publishes the version it landed as a **floor** for the object it guards, so a
 * draft reopened before the post-write refetch answers cannot pin the version
 * its own save replaced. That is right, and `w5ui-reopen-version.test.tsx` holds
 * it. What it did not hold is *which* object the floor belongs to.
 *
 * The delivery screens are one mounted component per route pattern: walking from
 * project A to an already-cached project B re-renders the same hooks with B's
 * props while A's `PATCH` is still in flight. The write hook read `guards`,
 * `projectId` and `invalidate` *after* awaiting the response — so A's landed
 * version 11 was published as **B's** floor, A's refusal would have buried B's
 * records, and A's refetch asked for B's. The visible symptom is the first one:
 * B's editor then waits for a refetch that is never coming, with Save blocked,
 * on a record the server never moved.
 *
 * So each case below walks away from the write before letting it answer. The
 * last two are about the other half of the same fix: a wait is only honest while
 * there is something to wait for, and a floor the record never catches up to —
 * a replica answering behind the write it reflects, a proxy's `ETag` — must not
 * leave an editor loading for good.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider, useAuth } from "../lib/auth";
import { guardKeys, useDeliveryWrite, useVersionFloor } from "../lib/deliveryApi";
import type { WriteResult } from "../lib/deliveryApi";
import { usePinnedDraft } from "../components/delivery/shared";
import { ProjectWorkspace } from "../components/delivery/project";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { serverAreas } from "./serverFixtures";
import { envelope, projectDetail } from "./deliveryFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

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
  body: string | null;
}

let calls: Call[] = [];

/**
 * Two projects, each with its own version — which is the whole point: a floor is
 * about one object, and a stub holding one number could not tell the two apart.
 */
let versions: Record<number, number> = { 12: 10, 13: 3 };

/** The two records, as the server holds them right now. */
function detailOf(id: number) {
  return id === 12
    ? projectDetail({ id: 12, version: versions[12] })
    : projectDetail({ id: 13, slug: "sibling-project", name: "Sibling Project", version: versions[13] });
}

/** A response nobody has sent yet — the write, still in flight. */
function held<T>() {
  let release!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

/** How many times a `412` was answered. The self-inflicted refusal, in one number. */
let conflicts = 0;
/** What a write answers; the default enforces each project's own version guard. */
let writeResponse: (call: Call) => Response | Promise<Response>;

function guarded(call: Call): Response {
  const id = Number(call.path.split("/").pop());
  if (call.headers.get("If-Match") !== `"${versions[id]}"`) {
    conflicts += 1;
    return json(412, {
      data: null,
      meta: {},
      error: {
        code: "VERSION_CONFLICT",
        message: "Someone else changed this record first.",
        details: { current_version: versions[id] },
      },
    });
  }
  versions[id] += 1;
  return json(200, envelope({ ...detailOf(id), icon: undefined }), { ETag: `"${versions[id]}"` });
}

let getResponse: (path: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  const call: Call = {
    path: new URL(url, "http://localhost").pathname,
    method,
    headers: new Headers(init?.headers as HeadersInit),
    body: typeof init?.body === "string" ? init.body : null,
  };
  calls.push(call);
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeResponse(call);
  return getResponse(call.path);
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
  conflicts = 0;
  versions = { 12: 10, 13: 3 };
  getResponse = (path) => {
    const match = /\/platform\/projects\/(\d+)$/.exec(path);
    if (match) {
      const id = Number(match[1]);
      return json(200, envelope(detailOf(id)), { ETag: `"${versions[id]}"` });
    }
    return json(404, { detail: "Not found" });
  };
  writeResponse = (call) => guarded(call);
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia();
});

afterEach(() => vi.unstubAllGlobals());

/** Every cache key the burial has written its sentinel over. */
function concealedKeys(client: QueryClient): readonly unknown[][] {
  return client
    .getQueryCache()
    .getAll()
    .filter((entry) => (entry.state.data as { w3Concealed?: unknown } | undefined)?.w3Concealed === true)
    .map((entry) => [...entry.queryKey]);
}

function patchesTo(id: number): Call[] {
  return calls.filter((call) => call.method === "PATCH" && call.path.endsWith(`/projects/${id}`));
}

function getsOf(id: number): Call[] {
  return calls.filter((call) => call.method === "GET" && call.path.endsWith(`/projects/${id}`));
}

/** Controls inside the workspace's own outlet: the route changes, the shell does not. */
function GoTo() {
  const navigate = useNavigate();
  return (
    <>
      <button type="button" onClick={() => navigate("/projects/12")}>
        Open the main project
      </button>
      <button type="button" onClick={() => navigate("/projects/13")}>
        Open the sibling project
      </button>
    </>
  );
}

function mountWorkspace(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[path]}>
            {/* The shell's own notice region, because that is where a write
                that outlived its screen — or one the server refused — is
                reported. */}
            <OutlivedWriteNotices />
            <Routes>
              <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
                <Route index element={<GoTo />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

/**
 * Start on the sibling project, then walk to the main one.
 *
 * The first visit is what puts project 13 in the cache — and a *cached* record is
 * what this finding needs. The workspace then renders the sibling's record the
 * instant the route changes back, so the edit dialog, and the write hook inside
 * it, is re-rendered with the new project rather than unmounted and built again.
 * A project nobody had read would unmount the dialog while the record was in
 * flight, and an unmounted hook has no newer callback to read.
 */
async function startOnSiblingThenMain() {
  const mounted = mountWorkspace("/projects/13");
  await screen.findByRole("heading", { name: "Sibling Project" });
  fireEvent.click(screen.getByRole("button", { name: "Open the main project" }));
  await screen.findByRole("heading", { name: "Academy Platform" });
  return mounted;
}

/* -------------------------------------------------------------------------- */
/* 1. The repro: save project A, walk to project B, let A answer                */
/* -------------------------------------------------------------------------- */

describe("a write that lands after the screen has navigated", () => {
  it("does not make project A's version the floor project B's editor waits on", async () => {
    const { client } = await startOnSiblingThenMain();

    // The save goes out and is *not* answered: the window the whole finding
    // lives in is the one between a request leaving and its response landing.
    const answer = held<Response>();
    writeResponse = () => answer.promise;

    fireEvent.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Saved once" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patchesTo(12)).toHaveLength(1));
    expect(patchesTo(12)[0].headers.get("If-Match")).toBe('"10"');

    // Away to the sibling project while that save is still out. Same shell, same
    // dialog instance, different record — this is the navigation the finding is
    // about, and project 13 answers from its own read at version 3.
    fireEvent.click(screen.getByRole("button", { name: "Open the sibling project" }));
    await screen.findByRole("heading", { name: "Sibling Project" });
    const readsOfB = getsOf(13).length;

    // And now A answers. Version 11 is A's — it is not news about B.
    writeResponse = (call) => guarded(call);
    answer.release(guarded(patchesTo(12)[0]));
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(versions).toEqual({ 12: 11, 13: 3 });

    // B's editor opens on B's record, at B's version. Before this fix it showed
    // "Loading the latest version of this record…" and nothing else — forever,
    // because the refetch it was waiting for had already happened.
    fireEvent.click(await screen.findByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });
    expect(screen.queryByText(/Loading the latest version of this record/)).toBeNull();
    expect(await screen.findByLabelText("Project name")).toHaveValue("Sibling Project");

    // The reads A's write invalidated are the ones it moved — which are A's, and
    // A's are not mounted any more, so nothing is re-asked. What must *not*
    // happen is B's read being refetched on the strength of a write about A.
    expect(getsOf(13).length).toBe(readsOfB);

    // Save sends the version B is actually at, and nothing refuses it.
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Sibling renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patchesTo(13)).toHaveLength(1));
    expect({ ifMatch: patchesTo(13)[0].headers.get("If-Match"), conflicts }).toEqual({
      ifMatch: '"3"',
      conflicts: 0,
    });
  });

  /**
   * A 404 on A's write is "you may not make that change to project 12" — the
   * generic status the authz matrix gives every write refused for want of
   * authority, never "project 12 does not exist" (`isWriteRefusal`). It used to
   * bury project 12's records, which was narrowed so that B's screen did not
   * become the generic not-found with it; now it buries nothing at all, and the
   * press is reported where the person can actually read it.
   */
  it("reports A's refusal on the screen now showing B, and buries nothing", async () => {
    const { client } = await startOnSiblingThenMain();

    const answer = held<Response>();
    writeResponse = () => answer.promise;
    fireEvent.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patchesTo(12)).toHaveLength(1));

    fireEvent.click(screen.getByRole("button", { name: "Open the sibling project" }));
    await screen.findByRole("heading", { name: "Sibling Project" });

    answer.release(json(404, { data: null, meta: {}, error: { code: "NOT_FOUND", message: "You may not do that." } }));

    // Named, on the screen the person is on now, for the record it was about —
    // and with nothing to press, since a Try again here would re-send 12's
    // request from 13's screen.
    const named = await screen.findByText("Academy Platform", { selector: ".outlived__record" });
    expect(named.closest(".outlived__item")).toHaveTextContent("You may not do that.");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // Neither project's records were concealed: a write's 404 refuses the
    // change, not the record, so no screen becomes the not-found page.
    expect(concealedKeys(client)).toEqual([]);
    expect(screen.getByRole("heading", { name: "Sibling Project" })).toBeInTheDocument();
  });

  it("raises the floor of the object the request named, through a retry as well", async () => {
    /* One client for the whole case: `rerender` re-renders the wrapper too, and a
       client built inside it would be a new one each time — floors are held per
       `QueryClient`, so that would throw away the very fact under test. */
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>{children}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    // The first attempt is refused with a 503: the outcome is unknown, so the
    // intent is retained and a retry re-sends it. The navigation happens in
    // between, exactly where a person would press "Try again" on the new screen.
    let attempts = 0;
    const { result, rerender } = renderHook(
      ({ id }: { id: number }) => ({
        status: useAuth().status,
        a: useVersionFloor(guardKeys.project(12)),
        b: useVersionFloor(guardKeys.project(13)),
        write: useDeliveryWrite<number, { id: number }>({
          run: async (version) => {
            attempts += 1;
            if (attempts === 1) throw new ApiError("Gateway", { status: 503, code: "HTTP_ERROR" });
            return { data: { id }, meta: {}, version, replayed: false };
          },
          // The screen's own record, which is what `rerender` below moves.
          identity: { key: guardKeys.project(id), label: `Project ${id}` },
          authority: () => ({ authorized: true, eligible: null, reason: null }),
          guards: () => guardKeys.project(id),
        }),
      }),
      { wrapper, initialProps: { id: 12 } },
    );
    await waitFor(() => expect(result.current.status).toBe("authenticated"));

    await act(async () => {
      await result.current.write.submit(11);
    });
    expect({ a: result.current.a, b: result.current.b, unknown: result.current.write.unknown }).toEqual({
      a: null,
      b: null,
      unknown: true,
    });

    // The screen is project 13's now; the held intent is still project 12's.
    rerender({ id: 13 });
    await act(async () => {
      await result.current.write.retry();
    });
    expect({ a: result.current.a, b: result.current.b }).toEqual({ a: 11, b: null });

    // A fresh press on this screen is about this screen's project, as it should be.
    await act(async () => {
      await result.current.write.submit(4);
    });
    expect({ a: result.current.a, b: result.current.b }).toEqual({ a: 11, b: 4 });
  });

  it("publishes one object's version under one object's name", async () => {
    /* One client for the whole case: `rerender` re-renders the wrapper too, and a
       client built inside it would be a new one each time — floors are held per
       `QueryClient`, so that would throw away the very fact under test. */
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>{children}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const gate = held<void>();
    const { result, rerender } = renderHook(
      ({ id }: { id: number }) => ({
        status: useAuth().status,
        project: useVersionFloor(guardKeys.project(12)),
        sibling: useVersionFloor(guardKeys.project(13)),
        task: useVersionFloor(guardKeys.task(12, 301)),
        milestone: useVersionFloor(guardKeys.milestone(12, 51)),
        write: useDeliveryWrite<number, { id: number }>({
          run: async (version) => {
            await gate.promise;
            return { data: { id }, meta: {}, version, replayed: false };
          },
          identity: { key: guardKeys.project(id), label: `Project ${id}` },
          authority: () => ({ authorized: true, eligible: null, reason: null }),
          guards: () => guardKeys.project(id),
        }),
      }),
      { wrapper, initialProps: { id: 12 } },
    );
    await waitFor(() => expect(result.current.status).toBe("authenticated"));

    let settled!: Promise<WriteResult<{ id: number }>>;
    act(() => {
      settled = result.current.write.submit(11);
    });
    rerender({ id: 13 });
    await act(async () => {
      gate.release();
      await settled;
    });

    // Every other guarded object is untouched — the project next to it, and the
    // task and milestone inside this very project. A floor names one row.
    expect({
      project: result.current.project,
      sibling: result.current.sibling,
      task: result.current.task,
      milestone: result.current.milestone,
    }).toEqual({ project: 11, sibling: null, task: null, milestone: null });
  });
});

/* -------------------------------------------------------------------------- */
/* 2. A wait that ends                                                          */
/* -------------------------------------------------------------------------- */

describe("a draft waiting for a record its own write moved past", () => {
  interface Row {
    version: number;
    title: string;
  }

  it("opens on the newest record there is once the read has settled", () => {
    const { result, rerender } = renderHook(
      ({ refreshing }: { refreshing: boolean }) =>
        usePinnedDraft<{ title: string }, Row>({
          identity: 1,
          record: { version: 6, title: "Behind" },
          seed: (row) => ({ title: row?.title ?? "" }),
          versionOf: (row) => row.version,
          floor: 9,
          refresh: { pending: refreshing, failed: false, retry: () => {} },
        }),
      { initialProps: { refreshing: true } },
    );
    // While the refetch is out there is an answer coming, and this copy is history.
    expect({ waiting: result.current.waiting, version: result.current.version }).toEqual({
      waiting: true,
      version: null,
    });

    // It has answered, and the record is still behind the floor. Waiting on from
    // here is waiting for nothing: the draft opens on what there is, and a save
    // the server refuses is reported as the 412 it is.
    rerender({ refreshing: false });
    expect({
      waiting: result.current.waiting,
      version: result.current.version,
      fields: result.current.fields,
    }).toEqual({ waiting: false, version: 6, fields: { title: "Behind" } });
  });

  it("reloads from the settled record rather than refusing to reload at all", () => {
    const { result, rerender } = renderHook(
      ({ refreshing }: { refreshing: boolean }) =>
        usePinnedDraft<{ title: string }, Row>({
          identity: 1,
          record: { version: 6, title: "Behind" },
          seed: (row) => ({ title: row?.title ?? "" }),
          versionOf: (row) => row.version,
          floor: 9,
          refresh: { pending: refreshing, failed: false, retry: () => {} },
        }),
      { initialProps: { refreshing: true } },
    );
    act(() => result.current.reload());
    // Nothing newer has arrived yet, so there is nothing to reload from.
    expect(result.current.version).toBeNull();

    rerender({ refreshing: false });
    act(() => result.current.reload());
    expect({ version: result.current.version, fields: result.current.fields }).toEqual({
      version: 6,
      fields: { title: "Behind" },
    });
  });

  it("opens the project editor again when the floor is one the read never reaches", async () => {
    // A replica answering behind the write it is meant to reflect: the `PATCH`
    // says 12, every `GET` says 9. The floor can then never be met, and before
    // this fix the editor waited on it for as long as the screen was open.
    getResponse = (path) =>
      /\/platform\/projects\/12$/.test(path)
        ? json(200, envelope(projectDetail({ id: 12, version: 9 })), { ETag: '"9"' })
        : json(404, { detail: "Not found" });
    writeResponse = () =>
      json(200, envelope({ ...projectDetail({ id: 12, version: 12 }), icon: undefined }), { ETag: '"12"' });

    const { client } = mountWorkspace("/projects/12");
    await screen.findByRole("heading", { name: "Academy Platform" });

    fireEvent.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Saved once" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patchesTo(12)).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit project" })).toBeNull());
    // The refetch that save set off has answered — with version 9, again.
    await waitFor(() => expect(client.isFetching()).toBe(0));

    fireEvent.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });
    expect(screen.queryByText(/Loading the latest version of this record/)).toBeNull();
    expect(await screen.findByLabelText("Project name")).toHaveValue("Academy Platform");

    // And it can still be saved: the version it names is the one the record this
    // app holds is at. If the server disagrees it answers 412, which is a thing
    // the person is told and can act on — unlike a form that never opens.
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patchesTo(12)).toHaveLength(2));
    expect(patchesTo(12)[1].headers.get("If-Match")).toBe('"9"');
  });
});
