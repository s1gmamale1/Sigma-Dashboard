/**
 * W6 UI — write identity, review round 3.
 *
 * Three findings, all of them one sentence apart from each other: **the thing a
 * late answer acts on has to be the thing it was pressed on**, and a generation
 * only knows that if it was opened by something that really happened.
 *
 * 1. **A generation opened by a render that never committed.** `useDeliveryWrite`
 *    bumped its generation ref *during* the render that first saw a new record.
 *    React throws renders away: start saving record 41, begin a transition to 42
 *    that suspends, abandon it and stay on 41 — the ref had moved, nothing else
 *    had, and 41's own answer came back to a hook that discarded it as
 *    superseded. `status` stayed `pending` for good, with Save disabled on a
 *    record nothing was saving. The number is now allocated in the render and
 *    *published* in a layout effect, which runs when that render commits and not
 *    otherwise.
 * 2. **An old create closed another milestone's editor.** The create was keyed on
 *    the project alone, and its `onSuccess` is `onClose()` — which closes
 *    whichever selection this one dialog is serving. Press Create milestone, let
 *    the compact breakpoint close the editor, widen, open milestone 51 and type:
 *    the create lands and the editor goes, with the draft in it. The symmetrical
 *    case (a save closing a *create* dialog) was round 2's finding 2; this is the
 *    same dialog from the other side.
 * 3. **A task's scope change closed the baseline dialog.** `"baseline"` was
 *    mapped to `null` in the task write's key, and `null` means *nothing is
 *    selected*, which the hook reads as unchanged — so a commit pressed on task
 *    311 stayed live while the dialog moved to the baseline, and `closeDialog()`
 *    took the reason the person was writing with it.
 *
 * §4 is the sibling sweep those two findings ask for: `DocumentRecord` has three
 * writes closing **one** dialog that serves three operations, and its keys see a
 * move only *within* an operation. The remedy there is the completion guard
 * rather than another key member, because on that screen the key is also what
 * holds a refusal's sentence on the panel notice — see `stillOpenOn`.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here; `matchMedia` is
 * stubbed, so "the compact shell" below is the hook's answer and not a measured
 * viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Suspense, startTransition, useState } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth } from "../lib/auth";
import { guardKeys, useDeliveryWrite } from "../lib/deliveryApi";
import type { DeliveryResponse, ProgressOut } from "../lib/deliveryApi";
import { ProjectMilestones } from "../components/delivery/project";
import { ScopeEditor } from "../components/delivery/project/ScopeEditor";
import { DocumentRecord } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  allowed,
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  taskActions,
  taskDetail,
  taskList,
  taskRefs,
} from "./deliveryFixtures";
import { documentMeta, documentRead, revisionList, revisionRead } from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const DOCUMENT = 41;
const PROGRESS: ProgressOut = progressOut();

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** A request this test settles by hand, which is what "in flight" means here. */
function deferred<T>() {
  let settle!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
let answerGet: (path: string) => Response | Promise<Response>;
let answerWrite: (path: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const path = new URL(url, "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(path);
  return answerGet(path);
});

/** Every write this test made, in order. */
const writesSent = () => calls.filter((call) => call.method !== "GET");

/** A `matchMedia` whose listeners fire, so the compact breakpoint can move. */
function installMedia(width: number) {
  let current = width;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (text: string) => ({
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
  }));
  return {
    resize(next: number) {
      current = next;
      act(() => {
        for (const listener of [...listeners]) listener();
      });
    },
  };
}

beforeEach(() => {
  calls = [];
  answerGet = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
  answerWrite = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia(1440);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** Two tasks the scope editor can commit, plus the project's own reads. */
function projectReads(path: string): Response {
  if (/\/projects\/\d+\/milestones$/.test(path)) return json(200, envelope(milestoneList()));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(scopeTasks()), { ETag: '"6"' });
  if (/\/projects\/\d+\/tasks\/\d+$/.test(path)) {
    const id = Number(path.split("/tasks/")[1]);
    return json(200, envelope(taskDetail({ id, title: `Task ${id}` })), { ETag: '"6"' });
  }
  const project = /\/projects\/(\d+)$/.exec(path);
  if (project) {
    return json(200, envelope(projectDetail({ id: Number(project[1]), name: `Project ${project[1]}` })), {
      ETag: '"3"',
    });
  }
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
}

function scopeTasks() {
  return taskList({
    items: [
      taskRefs({ id: 311, title: "Attendance marks", committed: false, status: "todo", allowed_actions: taskActions() }),
      taskRefs({ id: 312, title: "Chase transitions", committed: false, status: "todo", allowed_actions: taskActions() }),
    ],
  });
}

function mount(node: React.ReactNode, entry = `/projects/${PROJECT}`) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>
          <Routes>
            <Route path="/projects/:projectId/*" element={<>{node}</>} />
            <Route path="*" element={<>{node}</>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/* ========================================================================== */
/* 1 — a generation belongs to a render that committed                         */
/* ========================================================================== */

/**
 * The repro needs a render that runs and is then thrown away, which is what a
 * **suspended transition** is: React renders the new tree, hits a component that
 * is not ready, and keeps the committed one on screen. The hook's body runs with
 * record 42 in hand; nothing of 42 is ever shown.
 *
 * `held` never resolves, so the walk never happens — the person is still reading
 * 41, which is the state the reviewer's probe ends in.
 */
const held = new Promise<void>(() => {});

function Suspender({ id }: { id: number }) {
  if (id !== 41) throw held;
  return <span data-testid="showing">{id}</span>;
}

describe("a save survives a transition to another record that never commits", () => {
  function AbandonedWalk({
    inFlight,
    onLanded,
  }: {
    inFlight: ReturnType<typeof deferred<DeliveryResponse<{ id: number }>>>[];
    onLanded: () => void;
  }) {
    const { user } = useAuth();
    const [id, setId] = useState(41);
    const write = useDeliveryWrite<null, { id: number }>({
      run: () => {
        const pending = deferred<DeliveryResponse<{ id: number }>>();
        inFlight.push(pending);
        return pending.promise;
      },
      identity: { key: guardKeys.document(PROJECT, id), label: `Document ${id}` },
      authority: () => allowed(),
      guards: () => guardKeys.document(PROJECT, id),
      invalidate: () => [],
      projectId: PROJECT,
      onSuccess: onLanded,
    });
    return (
      <>
        <span data-testid="signed-in">{user === null ? "no" : "yes"}</span>
        <span data-testid="status">{write.status}</span>
        <button type="button" onClick={() => void write.submit(null)}>
          Save
        </button>
        {/* A transition, because that is the update React is allowed to hold. */}
        <button type="button" onClick={() => startTransition(() => setId(42))}>
          Walk to 42
        </button>
        <Suspense fallback={<span data-testid="showing">loading</span>}>
          <Suspender id={id} />
        </Suspense>
      </>
    );
  }

  it("publishes 41's answer after an abandoned transition to 42", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const inFlight: ReturnType<typeof deferred<DeliveryResponse<{ id: number }>>>[] = [];
    const onLanded = vi.fn();
    mount(<AbandonedWalk inFlight={inFlight} onLanded={onLanded} />);
    await waitFor(() => expect(screen.getByTestId("signed-in")).toHaveTextContent("yes"));

    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByTestId("status")).toHaveTextContent("pending");
    expect(inFlight).toHaveLength(1);

    // The walk is started and never arrives: 42's render ran, 42 was never
    // shown, and the person is still looking at 41.
    await user.click(screen.getByRole("button", { name: "Walk to 42" }));
    expect(screen.getByTestId("showing")).toHaveTextContent("41");

    await act(async () => {
      inFlight[0].settle({ data: { id: 41 }, meta: {}, version: 8, replayed: false });
      await Promise.resolve();
    });

    // The answer is 41's and 41 is what is on screen, so it is published here —
    // and `onSuccess`, which is what closes a dialog or clears a form, runs.
    expect(screen.getByTestId("status")).toHaveTextContent("success");
    expect(onLanded).toHaveBeenCalledTimes(1);
  });

  it("still closes the generation once a walk to 42 really commits", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const inFlight: ReturnType<typeof deferred<DeliveryResponse<{ id: number }>>>[] = [];
    const onLanded = vi.fn();
    /* The same host, with nothing to suspend on: the transition commits, which
       is the case the generation exists for. Without this the fix above could
       be "never supersede anything" and nothing here would notice. */
    function CommittedWalk() {
      const { user: signedIn } = useAuth();
      const [id, setId] = useState(41);
      const write = useDeliveryWrite<null, { id: number }>({
        run: () => {
          const pending = deferred<DeliveryResponse<{ id: number }>>();
          inFlight.push(pending);
          return pending.promise;
        },
        identity: { key: guardKeys.document(PROJECT, id), label: `Document ${id}` },
        authority: () => allowed(),
        guards: () => guardKeys.document(PROJECT, id),
        invalidate: () => [],
        projectId: PROJECT,
        onSuccess: onLanded,
      });
      return (
        <>
          <span data-testid="signed-in">{signedIn === null ? "no" : "yes"}</span>
          <span data-testid="status">{write.status}</span>
          <span data-testid="showing">{id}</span>
          <button type="button" onClick={() => void write.submit(null)}>
            Save
          </button>
          <button type="button" onClick={() => setId(42)}>
            Walk to 42
          </button>
        </>
      );
    }
    mount(<CommittedWalk />);
    await waitFor(() => expect(screen.getByTestId("signed-in")).toHaveTextContent("yes"));

    await user.click(screen.getByRole("button", { name: "Save" }));
    await user.click(screen.getByRole("button", { name: "Walk to 42" }));
    expect(screen.getByTestId("showing")).toHaveTextContent("42");
    expect(screen.getByTestId("status")).toHaveTextContent("idle");

    await act(async () => {
      inFlight[0].settle({ data: { id: 41 }, meta: {}, version: 8, replayed: false });
      await Promise.resolve();
    });

    // 41's success wears nothing of 42: no data, no status, and no `onSuccess`,
    // which here would close 42's dialog over 42's reader.
    expect(screen.getByTestId("status")).toHaveTextContent("idle");
    expect(onLanded).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/* 2 — an old create does not close another milestone's editor                 */
/* ========================================================================== */

describe("G7 — a create belongs to the dialog it was pressed in", () => {
  it("leaves milestone 51's editor open when an old create lands", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const create = deferred<Response>();
    answerWrite = (path) => (/\/milestones$/.test(path) ? create.promise : json(500, {}));
    const media = installMedia(1440);
    mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText("Attendance rebuild");

    // The create goes out and stays out.
    await user.click(screen.getByRole("button", { name: "New milestone" }));
    const dialog = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(dialog).getByLabelText("Title"), "Final handover");
    await user.click(within(dialog).getByRole("button", { name: "Create milestone" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    /* The editor is closed by something that is not the person: the compact
       breakpoint, through `useCloseWhenReadOnly`. Nothing resets the create. */
    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);

    // They widen the window again and start editing a milestone instead.
    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog", { name: "Edit milestone" });
    await user.clear(within(editor).getByLabelText("Title"));
    await user.type(within(editor).getByLabelText("Title"), "Attendance rebuild, phase 2");

    // And the create they had given up on lands.
    await act(async () => {
      create.settle(json(201, envelope({ ...milestoneList().items[0], id: 53, title: "Final handover" })));
      await Promise.resolve();
    });

    const open = await screen.findByRole("dialog", { name: "Edit milestone" });
    expect(within(open).getByLabelText("Title")).toHaveValue("Attendance rebuild, phase 2");
  });

  it("still closes the create dialog when the create it was pressed in lands", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    answerWrite = (path) =>
      /\/milestones$/.test(path)
        ? json(201, envelope({ ...milestoneList().items[0], id: 53, title: "Final handover" }))
        : json(500, {});
    mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText("Attendance rebuild");

    await user.click(screen.getByRole("button", { name: "New milestone" }));
    const dialog = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(dialog).getByLabelText("Title"), "Final handover");
    await user.click(within(dialog).getByRole("button", { name: "Create milestone" }));

    // The plain case: this is the dialog the press was made in, so it closes.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

/* ========================================================================== */
/* 3 — a scope change and a baseline are two selections of one dialog          */
/* ========================================================================== */

describe("G5 — the scope editor's two writes answer for the dialog they were pressed in", () => {
  const rowFor = (title: string) => {
    const row = screen.getByText(title).closest("li");
    if (row === null) throw new Error(`no row for ${title}`);
    return row as HTMLElement;
  };

  it("leaves the baseline dialog open when task 311's commit lands", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const commit = deferred<Response>();
    answerWrite = (path) => (/\/tasks\/311\/commit$/.test(path) ? commit.promise : json(500, {}));
    const media = installMedia(1440);
    mount(<ScopeEditor projectId={PROJECT} progress={PROGRESS} />);
    await screen.findByText("Attendance marks");

    await user.click(within(rowFor("Attendance marks")).getByRole("button", { name: "Commit to scope" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save change" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    // The breakpoint closes the dialog without resetting the write; the window
    // is widened again and the baseline is what they open now.
    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);
    await user.click(screen.getByRole("button", { name: "Set baseline" }));
    await screen.findByRole("dialog", { name: "Set the scope baseline" });

    await act(async () => {
      commit.settle(json(200, envelope(taskRefs({ id: 311, title: "Attendance marks", committed: true }))));
      await Promise.resolve();
    });

    // 311's answer closes 311's dialog, which is not this one.
    expect(await screen.findByRole("dialog", { name: "Set the scope baseline" })).toBeInTheDocument();
  });

  /**
   * The mirror of that finding — a baseline left hanging, then a task's reason
   * dialog opened on top of it — is **not reachable from this screen**, and the
   * reason is worth pinning rather than asserting around.
   *
   * The two launch controls read different pending flags: each row's button
   * takes `pending`, which is *either* write, while Set baseline takes
   * `baseline.pending` alone. So a task write in flight leaves Set baseline live
   * (which is the finding above), and a baseline in flight refuses every row.
   * `baselineIdentity` carries the dialog selection all the same, because the
   * asymmetry is one prop and the rule is the same rule — but it is a forward
   * guard, and this is the test that says so: if a later round gives the rows
   * their own pending flag, the mirror becomes reachable and the key is already
   * there to answer it.
   */
  it("refuses every row while a baseline is in flight, which is what makes the mirror unreachable", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const baseline = deferred<Response>();
    answerWrite = (path) => (/\/scope\/baseline$/.test(path) ? baseline.promise : json(500, {}));
    mount(<ScopeEditor projectId={PROJECT} progress={PROGRESS} />);
    await screen.findByText("Attendance marks");

    await user.click(screen.getByRole("button", { name: "Set baseline" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save baseline" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    for (const title of ["Attendance marks", "Chase transitions"]) {
      expect(within(rowFor(title)).getByRole("button", { name: "Commit to scope" })).toHaveAttribute(
        "aria-disabled",
        "true",
      );
    }

    await act(async () => {
      baseline.settle(json(200, envelope({ id: 7, project_id: PROJECT, sequence: 3 })));
      await Promise.resolve();
    });
  });

  it("still closes the dialog the press was made in", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    answerWrite = (path) =>
      /\/tasks\/311\/commit$/.test(path)
        ? json(200, envelope(taskRefs({ id: 311, title: "Attendance marks", committed: true })))
        : json(500, {});
    mount(<ScopeEditor projectId={PROJECT} progress={PROGRESS} />);
    await screen.findByText("Attendance marks");

    await user.click(within(rowFor("Attendance marks")).getByRole("button", { name: "Commit to scope" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save change" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

/* ========================================================================== */
/* 4 — the sibling sweep: one documents dialog, three writes                   */
/* ========================================================================== */

describe("the documents record closes only the dialog a write was pressed in", () => {
  /** The record and its history, with r3 decidable and the upload offered. */
  function recordReads(path: string): Response {
    if (path.endsWith(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions`)) {
      return json(200, envelope(revisionList({ items: [revisionRead()] })));
    }
    if (path.endsWith(`/projects/${PROJECT}/documents/${DOCUMENT}`)) {
      return json(200, envelope(documentRead(), documentMeta()), { ETag: '"4"' });
    }
    return projectReads(path);
  }

  it("leaves a decision dialog open when an old upload lands", async () => {
    const user = userEvent.setup();
    answerGet = recordReads;
    const upload = deferred<Response>();
    answerWrite = (path) => (/\/revisions$/.test(path) ? upload.promise : json(500, {}));
    const media = installMedia(1440);
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await screen.findByRole("heading", { name: /Statement of work/ });

    await user.click(screen.getByRole("button", { name: "Upload new revision" }));
    const dialog = await screen.findByRole("dialog", { name: "Upload new revision" });
    await user.upload(
      within(dialog).getByLabelText("File"),
      new File(["%PDF-1.7"], "sow-v4.pdf", { type: "application/pdf" }),
    );
    await user.click(within(dialog).getByRole("button", { name: "Upload revision" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    // The breakpoint closes it; the window is widened and they decide on r3.
    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);
    await user.click((await screen.findAllByRole("button", { name: "Approve" }))[0]);
    await screen.findByRole("dialog", { name: "Approve r3" });

    /* The same version the record already holds, so the landed write's floor
       does not put this screen into its superseded wait — that would close the
       dialog for another reason and prove nothing about this one. */
    await act(async () => {
      upload.settle(
        json(200, envelope({ document: documentRead(), revision: revisionRead({ id: 302, revision_no: 4 }) }), {
          ETag: '"4"',
        }),
      );
      await Promise.resolve();
    });

    expect(await screen.findByRole("dialog", { name: "Approve r3" })).toBeInTheDocument();
  });

  it("still closes the upload dialog the upload was pressed in", async () => {
    const user = userEvent.setup();
    answerGet = recordReads;
    answerWrite = (path) =>
      /\/revisions$/.test(path)
        ? json(200, envelope({ document: documentRead(), revision: revisionRead({ id: 302, revision_no: 4 }) }), {
            ETag: '"4"',
          })
        : json(500, {});
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await screen.findByRole("heading", { name: /Statement of work/ });

    await user.click(screen.getByRole("button", { name: "Upload new revision" }));
    const dialog = await screen.findByRole("dialog", { name: "Upload new revision" });
    await user.upload(
      within(dialog).getByLabelText("File"),
      new File(["%PDF-1.7"], "sow-v4.pdf", { type: "application/pdf" }),
    );
    await user.click(within(dialog).getByRole("button", { name: "Upload revision" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});
