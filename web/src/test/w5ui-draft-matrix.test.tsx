/**
 * W5 UI — the post-save window, on every surface that has one, through the screen.
 *
 * `w5ui-reopen-version` and `w5ui-floor-navigation` establish the mechanism: a
 * landed write publishes the version it created as a **floor** for the row it
 * guards, and a draft reopened before the post-write refetch answers waits for
 * that refetch rather than pinning the version its own save replaced. What those
 * two files did not cover is what QA asked for next — the branches where the
 * refetch does *not* answer, and the same five questions asked of all three edit
 * surfaces rather than of the hook in isolation:
 *
 *   a. The post-save `GET` fails, or hangs past `DRAFT_WAIT_LIMIT_MS`. Either
 *      way the wait must end in something the person can read and something
 *      they can press — and pressing it must actually produce the record.
 *   b. A save the server refuses (412) or never completes (503) must not raise
 *      the floor. Only a landed write knows a version.
 *   c. Two saves in a row, then a reopen: the floor is the newest version, not
 *      the first. The second reopen below is what tells those apart — a floor
 *      stuck at the first save's version would let the draft pin a record the
 *      second save had already moved past, and the server would refuse it.
 *   d. Another writer lands *above* the floor. That is an ordinary record, and
 *      an ordinary edit: no wait, no stall, no conflict notice.
 *   e. A save that outlives the record it was pressed on (A → B navigation).
 *      The project surface is covered by `w5ui-floor-navigation`; the task and
 *      milestone surfaces are covered here, and B's row is deliberately *below*
 *      A's landed version, which is the only arrangement in which publishing
 *      A's floor under B's name is visible at all.
 *
 * Every case holds the post-save `GET` back — a promise resolved by hand — so
 * the reopen lands squarely inside the window rather than racing it, and every
 * assertion is made against the rendered screen, with the server's own version
 * guard able to refuse: the symptom these fixes exist for is a 412 nobody else
 * caused, so the stub has to be able to answer one.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { DRAFT_WAIT_LIMIT_MS } from "../components/delivery/shared";
import { ProjectMilestonesRoute, ProjectWorkspace } from "../components/delivery/project";
import { TaskRecordRoute } from "../components/delivery/work";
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

/** The second task, used as "B" in the navigation cases. */
const SECOND_TASK = "Chase state transitions";
/** The milestone row every milestone case edits. */
const MILESTONE_TITLE = "Attendance rebuild";

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** The server's own words for the two refusals these cases need. */
function conflictBody(version: number) {
  return {
    data: null,
    meta: {},
    error: {
      code: "VERSION_CONFLICT",
      message: "Someone else changed this record first.",
      details: { current_version: version },
    },
  };
}
const UNAVAILABLE = { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Service unavailable." } };

interface Call {
  path: string;
  method: string;
  headers: Headers;
  body: string | null;
}

let calls: Call[] = [];

/**
 * Every guarded row these cases write to, as the server holds it at the start.
 *
 * Keyed by the path of the route that guards it, which is also the path its
 * `PATCH` goes to — so one table answers both "what will `If-Match` be refused
 * against?" and "whose floor is this?". The second task and the sibling
 * project's milestone sit *below* what their neighbour's save lands at, which is
 * what makes a floor published under the wrong row's name visible.
 */
const START_ROWS = {
  "/projects/12/tasks/301": 6,
  "/projects/12/tasks/302": 3,
  "/projects/12/milestones/51": 4,
  "/projects/13/milestones/51": 4,
  "/projects/12": 9,
  "/projects/13": 3,
} as const;
type RowKey = keyof typeof START_ROWS;

let rows: Record<RowKey, number>;
/** How many times the server answered 412. The self-inflicted refusal, in one number. */
let conflicts = 0;

function rowKeyOf(path: string): RowKey | null {
  return (Object.keys(START_ROWS) as RowKey[]).find((key) => path.endsWith(key)) ?? null;
}

/* -------------------------------------------------------------------------- */
/* The server                                                                   */
/* -------------------------------------------------------------------------- */

/** The milestone list with the edited row at a version. */
function milestoneListAt(version: number) {
  const list = milestoneList();
  list.items = [{ ...list.items[0], version }, ...list.items.slice(1)];
  return list;
}

function detailOf(id: number) {
  return id === 13
    ? projectDetail({ id: 13, slug: "sibling-project", name: "Sibling Project", version: rows["/projects/13"] })
    : projectDetail({ version: rows["/projects/12"] });
}

/** A landed write's answer: the row, at the version it now holds. */
function landed(key: RowKey, version: number): Response {
  const id = Number(key.split("/").pop());
  if (key.includes("/tasks/")) {
    return json(200, envelope(taskRefs({ id, version })), { ETag: `"${version}"` });
  }
  if (key.includes("/milestones/")) {
    return json(200, envelope({ ...milestoneListAt(version).items[0] }), { ETag: `"${version}"` });
  }
  return json(200, envelope({ ...projectDetail({ id, version }), icon: undefined }), { ETag: `"${version}"` });
}

/**
 * The guard the routes actually carry: `If-Match` must name the row's current
 * version, and a write that lands moves it on by one.
 */
function guarded(call: Call): Response {
  const key = rowKeyOf(call.path);
  if (key === null) return json(404, { detail: "Not found" });
  if (call.headers.get("If-Match") !== `"${rows[key]}"`) {
    conflicts += 1;
    return json(412, conflictBody(rows[key]));
  }
  rows[key] += 1;
  return landed(key, rows[key]);
}

/** Every read that is not the record the surface under test is editing. */
function sideRead(path: string): Response {
  const detail = /\/platform\/projects\/(\d+)$/.exec(path);
  if (detail) {
    const id = Number(detail[1]);
    return json(200, envelope(detailOf(id)), { ETag: `"${rows[`/projects/${id}` as RowKey]}"` });
  }
  const task = /\/projects\/12\/tasks\/(\d+)$/.exec(path);
  if (task) {
    const id = Number(task[1]);
    return json(
      200,
      envelope(
        id === 302
          ? taskDetail({ id: 302, title: SECOND_TASK, version: rows["/projects/12/tasks/302"] })
          : taskDetail({ version: rows["/projects/12/tasks/301"] }),
      ),
    );
  }
  const milestones = /\/projects\/(\d+)\/milestones$/.exec(path);
  if (milestones) {
    return json(200, envelope(milestoneListAt(rows[`/projects/${milestones[1]}/milestones/51` as RowKey])));
  }
  if (/\/tasks$/.test(path)) return json(200, envelope(taskList()));
  if (/\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/activity$/.test(path)) return json(200, envelope(activityList()));
  if (/\/reviews$/.test(path)) return json(200, envelope(reviewList()));
  if (path.endsWith("/platform/projects")) return json(200, envelope(projectList()));
  return json(404, { detail: "Not found" });
}

/** The surface under test — which read carries its record, and what it answers. */
let surface: Surface;
/** That read's answer; replaced per case, and allowed to be a promise. */
let recordRead: () => Response | Promise<Response>;
/** What a write answers. The default enforces each row's own version guard. */
let writeReply: (call: Call) => Response | Promise<Response>;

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
  if (method !== "GET") return writeReply(call);
  if (surface.isRecordRead(call.path)) return recordRead();
  return sideRead(call.path);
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
  rows = { ...START_ROWS };
  recordRead = () => surface.recordAt(rows[surface.row]);
  writeReply = (call) => guarded(call);
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia();
});

afterEach(() => vi.unstubAllGlobals());

/* -------------------------------------------------------------------------- */
/* The screens                                                                  */
/* -------------------------------------------------------------------------- */

/** Controls inside the workspace's own outlet: the route changes, the shell does not. */
function GoTo() {
  const navigate = useNavigate();
  return (
    <>
      <button type="button" onClick={() => navigate("/projects/12/work/301")}>Open the first task</button>
      <button type="button" onClick={() => navigate("/projects/12/work/302")}>Open the second task</button>
      <button type="button" onClick={() => navigate("/projects/12/milestones")}>Open these milestones</button>
      <button type="button" onClick={() => navigate("/projects/13/milestones")}>Open the sibling milestones</button>
    </>
  );
}

function mountAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[path]}>
            <Routes>
              <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
                <Route index element={<GoTo />} />
                <Route path="work/:taskId" element={<><TaskRecordRoute /><GoTo /></>} />
                <Route path="milestones" element={<><ProjectMilestonesRoute /><GoTo /></>} />
              </Route>
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

/* -------------------------------------------------------------------------- */
/* The three edit surfaces, as one table                                        */
/* -------------------------------------------------------------------------- */

interface Surface {
  /** How the case names it. */
  name: string;
  /** The route it lives on. */
  path: string;
  /** The row it edits — a `rows` key, so the start version comes with it. */
  row: RowKey;
  /** Which `GET` carries the record its draft is seeded from. */
  isRecordRead: (path: string) => boolean;
  /** That read's answer, with the row at a version. */
  recordAt: (version: number) => Response;
  /** Resolves once the screen has its records. */
  arrive: () => Promise<unknown>;
  /** Opens the editor; resolves on the dialog, which may have no fields yet. */
  openEditor: () => Promise<unknown>;
  /** The field a seeded draft holds, and what it holds. */
  field: { label: string; value: string };
  /** The control that sends the draft. */
  save: string;
  /**
   * What a *failed* post-save read leaves on screen here, and what re-asks it.
   *
   * Two of the three surfaces render their dialog beside the screen's read
   * state rather than inside it, so the dialog's own stalled notice survives the
   * failure. The task record renders its editor inside `ScreenState`, which
   * replaces the subtree — so there the recovery is the read state's own Retry,
   * and reopening is unnecessary because the dialog comes back with it.
   */
  failure: { message: RegExp; control: string };
}

const DRAFT_STALLED = /The latest version of this record could not be loaded/;

const TASK: Surface = {
  name: "the task record",
  path: "/projects/12/work/301",
  row: "/projects/12/tasks/301",
  isRecordRead: (path) => path.endsWith("/projects/12/tasks/301"),
  recordAt: (version) => json(200, envelope(taskDetail({ version }))),
  arrive: () => screen.findByRole("button", { name: "Edit task" }),
  openEditor: async () => {
    fireEvent.click(await screen.findByRole("button", { name: "Edit task" }));
    return screen.findByRole("form", { name: "Edit task" });
  },
  field: { label: "Title", value: "Daily attendance marks" },
  save: "Save changes",
  failure: { message: /These records are unavailable right now/, control: "Retry" },
};

const MILESTONE: Surface = {
  name: "the milestone editor",
  path: "/projects/12/milestones",
  row: "/projects/12/milestones/51",
  isRecordRead: (path) => path.endsWith("/projects/12/milestones"),
  recordAt: (version) => json(200, envelope(milestoneListAt(version))),
  arrive: () => screen.findByRole("article", { name: MILESTONE_TITLE }),
  openEditor: async () => {
    const card = await screen.findByRole("article", { name: MILESTONE_TITLE });
    fireEvent.click(within(card).getByRole("button", { name: "Edit" }));
    return screen.findByRole("dialog", { name: "Edit milestone" });
  },
  field: { label: "Title", value: MILESTONE_TITLE },
  save: "Save milestone",
  failure: { message: DRAFT_STALLED, control: "Try again" },
};

const PROJECT: Surface = {
  name: "the project editor",
  path: "/projects/12",
  row: "/projects/12",
  isRecordRead: (path) => /\/platform\/projects\/12$/.test(path),
  recordAt: (version) => json(200, envelope(projectDetail({ version })), { ETag: `"${version}"` }),
  arrive: () => screen.findByRole("heading", { name: "Academy Platform" }),
  openEditor: async () => {
    fireEvent.click(await screen.findByRole("button", { name: "Edit project" }));
    return screen.findByRole("dialog", { name: "Edit project" });
  },
  field: { label: "Project name", value: "Academy Platform" },
  save: "Save changes",
  failure: { message: DRAFT_STALLED, control: "Try again" },
};

/* -------------------------------------------------------------------------- */
/* The steps every case is built from                                           */
/* -------------------------------------------------------------------------- */

/** A GET nobody has answered yet — the post-save refetch, still in flight. */
function heldRead() {
  let release!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => { release = resolve; });
  recordRead = () => promise;
  return { release };
}

/** A write nobody has answered yet. */
function heldWrite() {
  let release!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => { release = resolve; });
  writeReply = () => promise;
  return { release };
}

function writesTo(row: RowKey): Call[] {
  return calls.filter((call) => call.method === "PATCH" && call.path.endsWith(row));
}

function ifMatchOf(row: RowKey, nth: number): string | null {
  const call = writesTo(row)[nth];
  return call ? call.headers.get("If-Match") : null;
}

/** Press Save with the refetch it sets off held back, and wait for it to land. */
async function saveHoldingTheRead(s: Surface, sent: number) {
  const held = heldRead();
  fireEvent.click(screen.getByRole("button", { name: s.save }));
  await waitFor(() => expect(writesTo(s.row)).toHaveLength(sent + 1));
  // A landed save closes the dialog, which is what takes the fields away.
  await waitFor(() => expect(screen.queryByLabelText(s.field.label)).toBeNull());
  return held;
}

/** Escape, which every delivery dialog closes on while no write is in flight. */
async function closeEditor(s: Surface) {
  const dialog = screen.queryByRole("dialog");
  if (dialog === null) return;
  fireEvent.keyDown(dialog, { key: "Escape" });
  await waitFor(() => expect(screen.queryByLabelText(s.field.label)).toBeNull());
}

/** The draft has no fields yet: its record is one its own save replaced. */
function expectWaiting() {
  expect(screen.getByText(/Loading the latest version of this record/)).toBeInTheDocument();
}

/* -------------------------------------------------------------------------- */
/* a–d, asked of each surface in turn                                           */
/* -------------------------------------------------------------------------- */

describe.each([TASK, MILESTONE, PROJECT])("the post-save window on $name", (s) => {
  beforeEach(() => {
    surface = s;
  });

  /* ---- a. the read that would end the wait never produces a record -------- */

  it("ends a failed post-save read in an error with a retry that works", async () => {
    mountAt(s.path);
    await s.arrive();
    await s.openEditor();
    expect(screen.getByLabelText(s.field.label)).toHaveValue(s.field.value);

    const held = await saveHoldingTheRead(s, 0);
    expect(ifMatchOf(s.row, 0)).toBe(`"${START_ROWS[s.row]}"`);

    // Straight back in, inside the window: the record this app holds is the one
    // its own save replaced, so there is nothing to edit here yet.
    await s.openEditor();
    expectWaiting();

    // ...and the read that would have ended that wait fails. Before this fix
    // the task record answered that with one sentence and nothing to press: the
    // screen's read state replaced the subtree, and the dialog's own Try again
    // went with it.
    held.release(json(503, UNAVAILABLE));
    const control = await screen.findByRole("button", { name: s.failure.control });
    expect(screen.getByText(s.failure.message)).toBeInTheDocument();

    // Pressing it asks again, and this time the record comes.
    recordRead = () => s.recordAt(rows[s.row]);
    fireEvent.click(control);
    await waitFor(() => expect(screen.getByLabelText(s.field.label)).toBeInTheDocument());

    // And it is the record its own save made: the save that follows names the
    // version the server is actually at, and nothing refuses it.
    fireEvent.click(screen.getByRole("button", { name: s.save }));
    await waitFor(() => expect(writesTo(s.row)).toHaveLength(2));
    expect({ ifMatch: ifMatchOf(s.row, 1), conflicts }).toEqual({
      ifMatch: `"${START_ROWS[s.row] + 1}"`,
      conflicts: 0,
    });
  });

  it("ends a hung post-save read the same way once the wait limit is up", async () => {
    // The read is never answered at all — a proxy holding the connection open.
    // `DRAFT_WAIT_LIMIT_MS` is the only thing that can end this one, so the
    // clock is this case's subject and is driven by hand.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      mountAt(s.path);
      await s.arrive();
      await s.openEditor();
      await saveHoldingTheRead(s, 0);
      await s.openEditor();
      expectWaiting();

      await act(async () => {
        vi.advanceTimersByTime(DRAFT_WAIT_LIMIT_MS + 1);
      });
      const control = await screen.findByRole("button", { name: "Try again" });
      expect(screen.getByText(DRAFT_STALLED)).toBeInTheDocument();

      // The read it replaces is still out, which is the whole point of pressing
      // it: `refetch` cancels the quiet request rather than joining it. A
      // control disabled because "a read is in flight" could never be pressed
      // here at all.
      expect(control).not.toHaveAttribute("aria-disabled", "true");
      recordRead = () => s.recordAt(rows[s.row]);
      fireEvent.click(control);
      await waitFor(() => expect(screen.getByLabelText(s.field.label)).toHaveValue(s.field.value));
    } finally {
      vi.useRealTimers();
    }
  });

  /* ---- b. only a landed write knows a version ----------------------------- */

  it.each([
    { label: "a version conflict", answer: () => json(412, conflictBody(START_ROWS[s.row] + 1)) },
    { label: "an unavailable server", answer: () => json(503, UNAVAILABLE) },
  ])("does not raise the floor on $label", async ({ answer }) => {
    mountAt(s.path);
    await s.arrive();
    await s.openEditor();

    // The post-save read is held here too, so the cache cannot move either: if
    // a refused write published a floor, the reopen below would be waiting for
    // a record that is never coming.
    heldRead();
    writeReply = answer;
    fireEvent.click(screen.getByRole("button", { name: s.save }));
    await waitFor(() => expect(writesTo(s.row)).toHaveLength(1));
    // A refused save keeps its dialog, so this reopen has to close it first.
    await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());
    await closeEditor(s);

    await s.openEditor();
    expect(screen.queryByText(/Loading the latest version of this record/)).toBeNull();
    expect(screen.getByLabelText(s.field.label)).toHaveValue(s.field.value);

    // Nothing moved the row, so the version this draft pinned is still the one
    // the server holds — and this time the save lands.
    writeReply = (call) => guarded(call);
    fireEvent.click(screen.getByRole("button", { name: s.save }));
    await waitFor(() => expect(writesTo(s.row)).toHaveLength(2));
    expect({ ifMatch: ifMatchOf(s.row, 1), conflicts }).toEqual({
      ifMatch: `"${START_ROWS[s.row]}"`,
      conflicts: 0,
    });
  });

  /* ---- c. two saves in a row ---------------------------------------------- */

  it("opens a reopened draft on the newest of two saves in a row", async () => {
    mountAt(s.path);
    await s.arrive();
    await s.openEditor();

    const first = await saveHoldingTheRead(s, 0);
    await s.openEditor();
    expectWaiting();
    first.release(s.recordAt(rows[s.row]));
    await waitFor(() => expect(screen.getByLabelText(s.field.label)).toBeInTheDocument());

    // Save number two, from the draft that reopened on number one's record.
    const second = await saveHoldingTheRead(s, 1);
    expect(ifMatchOf(s.row, 1)).toBe(`"${START_ROWS[s.row] + 1}"`);

    // The cache now holds the record the *first* save made, and the floor is
    // the second's: a floor stuck at the first version would let this draft
    // seed from a record the server has already moved past, and the save below
    // would be refused with a 412 of its own making.
    await s.openEditor();
    expectWaiting();
    second.release(s.recordAt(rows[s.row]));
    await waitFor(() => expect(screen.getByLabelText(s.field.label)).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: s.save }));
    await waitFor(() => expect(writesTo(s.row)).toHaveLength(3));
    expect({ ifMatch: ifMatchOf(s.row, 2), conflicts }).toEqual({
      ifMatch: `"${START_ROWS[s.row] + 2}"`,
      conflicts: 0,
    });
  });

  /* ---- d. somebody else's write, above the floor -------------------------- */

  it("opens normally on a record another writer moved past the floor", async () => {
    mountAt(s.path);
    await s.arrive();
    await s.openEditor();

    const held = await saveHoldingTheRead(s, 0);
    // While this app's refetch is out, somebody else writes the same row twice.
    rows[s.row] += 2;
    await s.openEditor();
    held.release(s.recordAt(rows[s.row]));

    // A record *above* the floor is simply the record: an ordinary draft, on
    // the newest version there is. No wait, no stall, and no conflict notice —
    // the version this draft pinned is the version the record is at.
    await waitFor(() => expect(screen.getByLabelText(s.field.label)).toHaveValue(s.field.value));
    expect(screen.queryByText(/Loading the latest version of this record/)).toBeNull();
    expect(screen.queryByText(DRAFT_STALLED)).toBeNull();
    expect(screen.queryByText(/Someone else changed this record/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: s.save }));
    await waitFor(() => expect(writesTo(s.row)).toHaveLength(2));
    expect({ ifMatch: ifMatchOf(s.row, 1), conflicts }).toEqual({
      ifMatch: `"${START_ROWS[s.row] + 3}"`,
      conflicts: 0,
    });
  });
});

/* -------------------------------------------------------------------------- */
/* e. a save that outlives the record it was pressed on                         */
/* -------------------------------------------------------------------------- */

describe("a save that lands after the screen has moved on", () => {
  it("does not make task A's version the floor task B's editor waits on", async () => {
    surface = TASK;
    // B first, so its record is *cached*: the screens are one component per
    // route pattern, so walking back to it re-renders the same hooks with B's
    // props rather than unmounting the dialog and the write hook inside it.
    const { client } = mountAt("/projects/12/work/302");
    await screen.findByRole("heading", { name: SECOND_TASK });
    fireEvent.click(screen.getByRole("button", { name: "Open the first task" }));
    await screen.findByRole("heading", { name: TASK.field.value });

    // A's save goes out and is not answered: the window this is about is the
    // one between a request leaving and its response landing.
    const answer = heldWrite();
    await TASK.openEditor();
    fireEvent.click(screen.getByRole("button", { name: TASK.save }));
    await waitFor(() => expect(writesTo("/projects/12/tasks/301")).toHaveLength(1));

    // Away to task B while it is still out, then A answers. Version 7 is A's —
    // it is not news about B, whose row is still at 3.
    fireEvent.click(screen.getByRole("button", { name: "Open the second task" }));
    await screen.findByRole("heading", { name: SECOND_TASK });
    answer.release(guarded(writesTo("/projects/12/tasks/301")[0]));
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(rows["/projects/12/tasks/301"]).toBe(START_ROWS["/projects/12/tasks/301"] + 1);

    /* A's save landed on the record this screen has *left*, so nothing of it
       may finish here: B's open editor is still B's editor, holding B's fields.
       This case used to assert the opposite — "a landed save closes the editor
       it was pressed in", and the editor it closed was B's, mid-edit, on a
       record nobody had saved. A superseded answer now reports that there is
       nothing here to finish (`WriteSuperseded`), which is review1's G9
       finding; this is the one assertion in this file that pinned the old
       behaviour. */
    expect(screen.getByLabelText("Title")).toHaveValue(SECOND_TASK);

    // So the draft that matters is the next one opened here: on B's record, not
    // on a wait for a refetch of A's that has already been and gone.
    await closeEditor(TASK);
    await TASK.openEditor();
    expect(screen.queryByText(/Loading the latest version of this record/)).toBeNull();
    expect(screen.getByLabelText("Title")).toHaveValue(SECOND_TASK);

    writeReply = (call) => guarded(call);
    fireEvent.click(screen.getByRole("button", { name: TASK.save }));
    await waitFor(() => expect(writesTo("/projects/12/tasks/302")).toHaveLength(1));
    expect({ ifMatch: ifMatchOf("/projects/12/tasks/302", 0), conflicts }).toEqual({
      ifMatch: `"${START_ROWS["/projects/12/tasks/302"]}"`,
      conflicts: 0,
    });
  });

  it("does not make project A's milestone floor the one project B's editor waits on", async () => {
    surface = MILESTONE;
    const { client } = mountAt("/projects/13/milestones");
    await screen.findByRole("heading", { name: "Sibling Project" });
    await screen.findByRole("article", { name: MILESTONE_TITLE });
    fireEvent.click(screen.getByRole("button", { name: "Open these milestones" }));
    await screen.findByRole("heading", { name: "Academy Platform" });

    const answer = heldWrite();
    await MILESTONE.openEditor();
    fireEvent.click(screen.getByRole("button", { name: MILESTONE.save }));
    await waitFor(() => expect(writesTo("/projects/12/milestones/51")).toHaveLength(1));

    // Away to the sibling project — the same milestone id under another project,
    // which is exactly the collision a floor keyed on the screen's current
    // project rather than on the request's would cause.
    fireEvent.click(screen.getByRole("button", { name: "Open the sibling milestones" }));
    await screen.findByRole("heading", { name: "Sibling Project" });
    answer.release(guarded(writesTo("/projects/12/milestones/51")[0]));
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(rows["/projects/12/milestones/51"]).toBe(START_ROWS["/projects/12/milestones/51"] + 1);

    // A fresh draft on B's row: it opens on the record, not on a wait, and
    // saves at the version B is actually at.
    await closeEditor(MILESTONE);
    await MILESTONE.openEditor();
    expect(screen.queryByText(/Loading the latest version of this record/)).toBeNull();
    expect(screen.getByLabelText("Title")).toHaveValue(MILESTONE_TITLE);

    writeReply = (call) => guarded(call);
    fireEvent.click(screen.getByRole("button", { name: MILESTONE.save }));
    await waitFor(() => expect(writesTo("/projects/13/milestones/51")).toHaveLength(1));
    expect({ ifMatch: ifMatchOf("/projects/13/milestones/51", 0), conflicts }).toEqual({
      ifMatch: `"${START_ROWS["/projects/13/milestones/51"]}"`,
      conflicts: 0,
    });
  });
});
