/**
 * W5 UI — a draft reopened before the post-write refetch lands.
 *
 * The reviewer's suspicion, written down as a test. An edit draft pins the
 * version it opens on (that is the earlier fix, and it is right), and the
 * version it reads comes out of the **cache**. A successful save does not update
 * that cache: it invalidates it, and the refetch takes a round trip. So in the
 * window between "the write landed" and "the refetch answered", the cached
 * record is one version behind what the server now holds — and a draft opened in
 * that window pins the superseded version. The next Save then names an
 * `If-Match` the server has already moved past, and the person is refused with a
 * 412 nobody else caused: their own save, a moment earlier, is what moved the
 * row.
 *
 * Each case below runs against a **version-enforcing** stub rather than one that
 * answers 200 to anything: the symptom is the refusal, so the server has to be
 * able to refuse. The screen's own GET answers the version that stub is holding,
 * and the post-write refetch is *held* — resolved by hand — so the reopen lands
 * squarely inside the window instead of racing it.
 *
 * The earlier fix stays pinned by `w5ui-qa-draft-pin.test.tsx`: a background
 * revalidation must still never advance the version of an open draft. This file
 * is about the one case where the newer version is not somebody else's change
 * but our own, already written.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth } from "../lib/auth";
import { guardKeys, useDeliveryWrite, useVersionFloor } from "../lib/deliveryApi";
import { usePinnedDraft } from "../components/delivery/shared";
import { ProjectMilestones, ProjectWorkspace } from "../components/delivery/project";
import { TaskRecord } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  envelope,
  activityList,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
  taskDetail,
  taskList,
  taskRefs,
} from "./deliveryFixtures";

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
  url: string;
  path: string;
  method: string;
  headers: Headers;
  body: string | null;
}

let calls: Call[] = [];

/**
 * The row every write in a case is guarded on, as the *server* holds it.
 *
 * One number, because each case edits one row: the stub below refuses any
 * `If-Match` that does not name it and bumps it on every write that lands,
 * which is the whole behaviour a version guard has.
 */
let serverVersion = 6;
/** Was a write ever refused with 412? The symptom, in one boolean. */
let conflicts = 0;

/** A GET nobody has answered yet — the post-write refetch, still in flight. */
function heldGet() {
  let release!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

/** Each GET path's answer; replaceable per case, and allowed to be a promise. */
let getResponse: (path: string, url: string) => Response | Promise<Response>;
/** What a write answers. The default enforces the version guard. */
let writeResponse: (call: Call) => Response | Promise<Response>;

/** 412 exactly as the contract sends it, `current_version` included. */
function versionConflict() {
  conflicts += 1;
  return json(412, {
    data: null,
    meta: {},
    error: {
      code: "VERSION_CONFLICT",
      message: "Someone else changed this record first.",
      details: { current_version: serverVersion },
    },
  });
}

/**
 * The guard the routes actually carry: `If-Match` must name the row's current
 * version, and a write that lands moves it on by one.
 */
function guarded(call: Call, body: (version: number) => unknown): Response {
  if (call.headers.get("If-Match") !== `"${serverVersion}"`) return versionConflict();
  serverVersion += 1;
  return json(200, envelope(body(serverVersion)), { ETag: `"${serverVersion}"` });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  const call: Call = {
    url,
    path: new URL(url, "http://localhost").pathname,
    method,
    headers: new Headers(init?.headers as HeadersInit),
    body: typeof init?.body === "string" ? init.body : null,
  };
  calls.push(call);
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeResponse(call);
  return getResponse(call.path, url);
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
  serverVersion = 6;
  conflicts = 0;
  getResponse = (path) => {
    if (path.includes("/reviews")) return json(200, envelope(reviewList()));
    if (/\/projects\/12\/tasks\/\d+$/.test(path)) return json(200, envelope(taskDetail()));
    if (path.endsWith("/projects/12/tasks")) return json(200, envelope(taskList()));
    if (path.endsWith("/projects/12/milestones")) return json(200, envelope(milestoneList()));
    if (path.endsWith("/projects/12/members")) return json(200, envelope(memberList()));
    if (path.endsWith("/projects/12/progress")) return json(200, envelope(progressOut()));
    if (path.endsWith("/projects/12/activity")) return json(200, envelope(activityList()));
    if (path.endsWith("/projects/12")) return json(200, envelope(projectDetail()));
    if (path.endsWith("/platform/projects")) return json(200, envelope(projectList()));
    return json(404, { detail: "Not found" });
  };
  writeResponse = (call) => guarded(call, (version) => taskRefs({ version }));
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia();
});

afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode, path = "/projects/12") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[path]}>{node}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

function writesTo(fragment: string): Call[] {
  return calls.filter((call) => call.method === "PATCH" && call.url.includes(fragment));
}

function ifMatchOf(fragment: string, nth: number): string | null {
  const call = writesTo(fragment)[nth];
  return call ? call.headers.get("If-Match") : null;
}

/* -------------------------------------------------------------------------- */
/* 1. The task edit dialog — work/index.tsx                                     */
/* -------------------------------------------------------------------------- */

describe("a draft reopened before the post-write refetch lands", () => {
  it("saves a task twice in a row without a 412 it caused itself", async () => {
    const { client } = mount(<TaskRecord projectId={12} taskId={301} />);
    await screen.findByRole("heading", { name: "Daily attendance marks" });

    fireEvent.click(screen.getByRole("button", { name: "Edit task" }));
    await screen.findByRole("form", { name: "Edit task" });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Saved once" } });

    // The refetch the save sets off is held: this is the window the reviewer
    // described, and the reopen below lands inside it rather than racing it.
    const held = heldGet();
    getResponse = (path) =>
      /\/projects\/12\/tasks\/\d+$/.test(path)
        ? held.promise
        : json(200, envelope(taskList()));

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/tasks/301")).toHaveLength(1));
    // The version the fields were read at, which is the version the server has.
    expect(ifMatchOf("/tasks/301", 0)).toBe('"6"');
    expect(serverVersion).toBe(7);
    // A landed save closes the dialog.
    await waitFor(() => expect(screen.queryByRole("form", { name: "Edit task" })).toBeNull());

    // Straight back in, while the refetch is still out. The cache still holds
    // version 6; the server is at 7.
    fireEvent.click(screen.getByRole("button", { name: "Edit task" }));
    await screen.findByRole("form", { name: "Edit task" });

    // The refetch answers with the record the first save created, and settles:
    // from here on there is nothing in flight and nothing stale, so a refusal
    // could only come from what the draft pinned while the refetch was out.
    held.release(json(200, envelope(taskDetail({ version: 7, title: "Saved once" }))));
    await waitFor(() => expect(client.isFetching()).toBe(0));

    fireEvent.change(await screen.findByLabelText("Title"), { target: { value: "Saved twice" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/tasks/301")).toHaveLength(2));

    // The version the server is actually at — nobody else touched this row, so
    // there is nothing here for a 412 to be about. Both facts in one assertion:
    // the header that went out, and whether the server refused it.
    expect({ ifMatch: ifMatchOf("/tasks/301", 1), conflicts }).toEqual({ ifMatch: '"7"', conflicts: 0 });
    expect(JSON.parse(writesTo("/tasks/301")[1].body as string)).toMatchObject({
      title: "Saved twice",
    });
  });

  it("offers no save on a task draft whose record this app has already moved past", async () => {
    mount(<TaskRecord projectId={12} taskId={301} />);
    await screen.findByRole("heading", { name: "Daily attendance marks" });

    fireEvent.click(screen.getByRole("button", { name: "Edit task" }));
    await screen.findByRole("form", { name: "Edit task" });
    const held = heldGet();
    getResponse = (path) =>
      /\/projects\/12\/tasks\/\d+$/.test(path) ? held.promise : json(200, envelope(taskList()));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/tasks/301")).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("form", { name: "Edit task" })).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "Edit task" }));
    await screen.findByRole("form", { name: "Edit task" });

    // Fields and version are one fact about one moment, and in this window
    // there is no moment to show: the cached record is behind a write this app
    // performed, so the draft says what it is doing and refuses a save rather
    // than offering the superseded values under a version they never had.
    expect(screen.getByText(/Loading the latest version of this record/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Title")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(writesTo("/tasks/301")).toHaveLength(1);

    held.release(json(200, envelope(taskDetail({ version: 7, title: "Saved once" }))));
    // And then it is an ordinary draft again, on the record as it now is.
    await waitFor(() => expect(screen.getByLabelText("Title")).toHaveValue("Saved once"));
    expect(screen.queryByText(/Loading the latest version of this record/)).toBeNull();
    expect(screen.queryByText(/Someone else changed this record/)).toBeNull();
  });

  /* ------------------------------------------------------------------------ */
  /* 2. The milestone edit dialog — project/Milestones.tsx                      */
  /* ------------------------------------------------------------------------ */

  it("saves a milestone twice in a row without a 412 it caused itself", async () => {
    // The row the fixture list opens on is at version 4.
    serverVersion = 4;
    const { client } = mount(<ProjectMilestones projectId={12} />);
    const card = await screen.findByRole("article", { name: "Attendance rebuild" });
    fireEvent.click(within(card).getByRole("button", { name: "Edit" }));
    await screen.findByRole("dialog", { name: "Edit milestone" });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Saved once" } });

    const moved = (version: number, title: string) => {
      const list = milestoneList();
      list.items[0] = { ...list.items[0], version, title };
      return list;
    };
    writeResponse = (call) => guarded(call, (version) => moved(version, "Saved once").items[0]);

    const held = heldGet();
    getResponse = (path) =>
      path.endsWith("/projects/12/milestones") ? held.promise : json(200, envelope(projectDetail()));

    fireEvent.click(screen.getByRole("button", { name: "Save milestone" }));
    await waitFor(() => expect(writesTo("/milestones/51")).toHaveLength(1));
    expect(ifMatchOf("/milestones/51", 0)).toBe('"4"');
    expect(serverVersion).toBe(5);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit milestone" })).toBeNull());

    // Reopened while the list refetch is still out: the cached row is at 4.
    fireEvent.click(within(await screen.findByRole("article", { name: "Attendance rebuild" })).getByRole("button", { name: "Edit" }));
    await screen.findByRole("dialog", { name: "Edit milestone" });

    held.release(json(200, envelope(moved(5, "Saved once"))));
    await waitFor(() => expect(client.isFetching()).toBe(0));

    fireEvent.change(await screen.findByLabelText("Title"), { target: { value: "Saved twice" } });
    fireEvent.click(screen.getByRole("button", { name: "Save milestone" }));
    await waitFor(() => expect(writesTo("/milestones/51")).toHaveLength(2));

    expect({ ifMatch: ifMatchOf("/milestones/51", 1), conflicts }).toEqual({ ifMatch: '"5"', conflicts: 0 });
  });

  /* ------------------------------------------------------------------------ */
  /* 3. The project edit dialog — project/ProjectEditDialog.tsx                 */
  /* ------------------------------------------------------------------------ */

  it("saves a project twice in a row without a 412 it caused itself", async () => {
    // The project's version is its `ETag`, which the shell reads and hands to
    // the dialog — a different route to the same one fact.
    serverVersion = 9;
    getResponse = (path) =>
      path.endsWith("/projects/12")
        ? json(200, envelope(projectDetail({ version: 9 })), { ETag: '"9"' })
        : json(404, { detail: "Not found" });
    writeResponse = (call) => guarded(call, (version) => ({ ...projectDetail({ version }), icon: undefined }));

    const { client } = mount(
      <Routes>
        <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
          <Route index element={null} />
        </Route>
      </Routes>,
    );
    await screen.findByRole("heading", { name: "Academy Platform" });

    fireEvent.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Saved once" } });

    const held = heldGet();
    getResponse = (path) =>
      path.endsWith("/projects/12") ? held.promise : json(404, { detail: "Not found" });

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/projects/12")).toHaveLength(1));
    expect(ifMatchOf("/projects/12", 0)).toBe('"9"');
    expect(serverVersion).toBe(10);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit project" })).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });

    held.release(json(200, envelope(projectDetail({ version: 10, name: "Saved once" })), { ETag: '"10"' }));
    await waitFor(() => expect(client.isFetching()).toBe(0));

    fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Saved twice" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/projects/12")).toHaveLength(2));

    expect({ ifMatch: ifMatchOf("/projects/12", 1), conflicts }).toEqual({ ifMatch: '"10"', conflicts: 0 });
  });
});

/* -------------------------------------------------------------------------- */
/* 4. What a floor may and may not move                                         */
/* -------------------------------------------------------------------------- */

describe("the version floor", () => {
  interface Row {
    version: number;
    title: string;
  }

  interface DraftProps {
    record: Row | null;
    floor: number | null;
    /** Is the read that would answer the floor still out? Defaults to yes. */
    refreshing?: boolean;
  }

  function draftOf(initialProps: DraftProps) {
    return renderHook(
      ({ record, floor, refreshing = true }: DraftProps) =>
        usePinnedDraft<{ title: string }, Row>({
          identity: 1,
          record,
          seed: (row) => ({ title: row?.title ?? "" }),
          versionOf: (row) => row.version,
          floor,
          /* No read is mounted here, so `pending` is the whole bound: a read
             that fails or never answers is `w5ui-floor-navigation`'s subject. */
          refresh: { pending: refreshing, failed: false, retry: () => {} },
        }),
      { initialProps },
    );
  }

  it("never re-seeds or blanks a draft that is already open", () => {
    // The earlier fix, held: whatever moves the record, an open draft keeps the
    // fields somebody is typing and the version those fields were read at. A
    // floor is no exception — it is a newer version like any other.
    const { result, rerender } = draftOf({ record: { version: 6, title: "Mine" }, floor: null });
    act(() => result.current.setFields({ title: "Typed" }));
    rerender({ record: { version: 6, title: "Mine" }, floor: 7 });

    expect(result.current.fields).toEqual({ title: "Typed" });
    expect(result.current.version).toBe(6);
    expect(result.current.waiting).toBe(false);
  });

  it("waits rather than seeding a new draft from a record its own write superseded", () => {
    const { result, rerender } = draftOf({ record: null, floor: 7 });
    rerender({ record: { version: 6, title: "Before" }, floor: 7 });

    expect(result.current.waiting).toBe(true);
    expect(result.current.version).toBeNull();
    // Reload is no way round it: there is nothing newer to load yet, and
    // pinning 7 over the fields of 6 is the overwrite the pin exists to stop.
    act(() => result.current.reload());
    expect(result.current.version).toBeNull();

    rerender({ record: { version: 7, title: "After" }, floor: 7 });
    expect(result.current.waiting).toBe(false);
    expect(result.current.fields).toEqual({ title: "After" });
    expect(result.current.version).toBe(7);
  });

  it("holds the newest version a write answered, and is never lowered by an older one", async () => {
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>{children}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { result } = renderHook(
      () => ({
        status: useAuth().status,
        floor: useVersionFloor(guardKeys.task(12, 301)),
        other: useVersionFloor(guardKeys.task(12, 302)),
        write: useDeliveryWrite<number, { id: number }>({
          run: async (version) => ({ data: { id: 301 }, meta: {}, version, replayed: false }),
          identity: { key: guardKeys.task(12, 301), label: "Task 301" },
          authority: () => ({ authorized: true, eligible: null, reason: null }),
          guards: () => guardKeys.task(12, 301),
        }),
      }),
      { wrapper },
    );
    // The scope a floor is keyed under is the visitor's, so the session has to
    // have answered before a write publishes one.
    await waitFor(() => expect(result.current.status).toBe("authenticated"));
    expect(result.current.floor).toBeNull();

    await act(async () => {
      await result.current.write.submit(9);
    });
    expect(result.current.floor).toBe(9);
    // An older answer — a replayed receipt, a proxy's stale `ETag` — is not
    // news: the floor is the max of what is known, never a step back.
    await act(async () => {
      await result.current.write.submit(7);
    });
    expect(result.current.floor).toBe(9);
    // And it is about one object: the task next to it is untouched.
    expect(result.current.other).toBeNull();
  });
});
