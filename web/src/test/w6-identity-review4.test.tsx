/**
 * W6 UI — write identity, review round 4.
 *
 * Three findings, and the first two are the same sentence from two sides: **a
 * screen may only act on, and may only stay silent about, the record it is
 * actually showing.**
 *
 * 1. **Callbacks published by a render that never committed.** The generation
 *    waited for the commit phase; `runRef`, `onSuccessRef`, `authorityRef`,
 *    `guardsRef` and the rest were written during the render itself. React
 *    throws renders away — a transition render that suspends is abandoned — so
 *    with record 41 still on screen, a walk to 42 that never arrived left Save
 *    sending **42's** request, and the write already in flight on 41 completing
 *    through **42's** `onSuccess`. Nothing of 42 was ever drawn. The options now
 *    travel with the generation, in one commit-phase effect.
 * 2. **An outcome with nowhere to be said.** Two surfaces close their decision
 *    dialog by themselves: the reviews queue closes it when the row leaves the
 *    queue (which every write's own refetch is what causes), and the scope
 *    editor closes it when the window narrows past the compact breakpoint.
 *    Closing leaves the hook's identity *unchanged* — deliberately, so a refusal
 *    that withdrew its own action keeps its explanation — so the failure was not
 *    routed to the shell's outlived notice either. It was filed, and drawn
 *    nowhere. Both screens now carry the shared `WriteNoticeList`, which names
 *    the row each outcome is about and offers a re-send only while that row's
 *    own action is still live.
 * 3. **Reject replaying an Approve body.** `DocumentRecord` keyed a decision on
 *    the revision alone, so Approve r3 → Reject r3 was no move at all: the
 *    Reject dialog inherited Approve's sentence under a Try again that re-sent
 *    `{decision: "approved"}`. The decision kind is part of the selection.
 *
 * Every test here was run against `852e17d` with the fixed sources restored from
 * that commit; which ones were red there, and which are forward guards, is in
 * the round's receipt.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here, and `matchMedia`
 * below is the hook's answer rather than a measured viewport.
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
import { ScopeEditor } from "../components/delivery/project/ScopeEditor";
import { DocumentRecord } from "../components/delivery/documents";
import { ReviewsQueue } from "../components/delivery/reviews";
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
  reviewList,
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

/** A write this test settles by hand, which is what "in flight" means here. */
function deferred<T>() {
  let settle!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

/** A 5xx: not a refusal, so the burial leaves the screen alone and the outcome stands. */
function busy() {
  return json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
}

/** The sentence `deliveryMessage` gives a 5xx — the change may or may not have landed. */
const UNCONFIRMED = /could not be confirmed/;
/** The §11 documents vocabulary's own sentence for the same answer. */
const DOC_BUSY = /The document was busy/;

interface Call {
  path: string;
  method: string;
  body: string | null;
}

let calls: Call[] = [];
let answerGet: (path: string) => Response | Promise<Response>;
let answerWrite: (path: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const path = new URL(url, "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method, body: typeof init?.body === "string" ? init.body : null });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(path);
  return answerGet(path);
});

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
  answerWrite = () => busy();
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
/* 1 — the options belong to the render that committed                        */
/* ========================================================================== */

/**
 * The repro needs a render that runs and is then thrown away, which is what a
 * **suspended transition** is: React renders the new tree, hits a component that
 * is not ready, and keeps the committed one on screen. The hook's body runs with
 * record 42 in hand; nothing of 42 is ever shown.
 *
 * `held` never resolves, so the walk never happens — the person is still reading
 * 41, which is the state the reviewer's two probes both end in.
 */
const held = new Promise<void>(() => {});

function Suspender({ id }: { id: number }) {
  if (id !== 41) throw held;
  return <span data-testid="showing">{id}</span>;
}

describe("the call and the callbacks a press runs are the committed record's", () => {
  /** Which record each `run` and each `onSuccess` believed it was acting on. */
  let sent: number[] = [];
  let landed: number[] = [];
  let inFlight: ReturnType<typeof deferred<DeliveryResponse<{ id: number }>>>[] = [];

  beforeEach(() => {
    sent = [];
    landed = [];
    inFlight = [];
  });

  function AbandonedWalk() {
    const { user } = useAuth();
    const [id, setId] = useState(41);
    const write = useDeliveryWrite<null, { id: number }>({
      /* Every option here closes over `id`, which is what a real screen's
         options do — the version in `If-Match`, the row the body names, the
         dialog `onSuccess` closes. */
      run: () => {
        sent.push(id);
        const pending = deferred<DeliveryResponse<{ id: number }>>();
        inFlight.push(pending);
        return pending.promise;
      },
      identity: { key: guardKeys.document(PROJECT, id), label: `Document ${id}` },
      authority: () => allowed(),
      guards: () => guardKeys.document(PROJECT, id),
      invalidate: () => [],
      projectId: PROJECT,
      onSuccess: () => landed.push(id),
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

  it("sends 41's request from 41's screen after an abandoned transition to 42", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<AbandonedWalk />);
    await waitFor(() => expect(screen.getByTestId("signed-in")).toHaveTextContent("yes"));

    // The walk is started and never arrives: 42's render ran, 42 was never
    // shown, and the person is still looking at 41.
    await user.click(screen.getByRole("button", { name: "Walk to 42" }));
    expect(screen.getByTestId("showing")).toHaveTextContent("41");

    await user.click(screen.getByRole("button", { name: "Save" }));

    // The press was made on 41, under 41's `If-Match`, naming 41's row.
    expect(sent).toEqual([41]);
  });

  it("completes 41's in-flight write through 41's own onSuccess", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<AbandonedWalk />);
    await waitFor(() => expect(screen.getByTestId("signed-in")).toHaveTextContent("yes"));

    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByTestId("status")).toHaveTextContent("pending");
    expect(inFlight).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "Walk to 42" }));
    expect(screen.getByTestId("showing")).toHaveTextContent("41");

    await act(async () => {
      inFlight[0].settle({ data: { id: 41 }, meta: {}, version: 8, replayed: false });
      await Promise.resolve();
    });

    // `onSuccess` closes a dialog, clears a form or navigates — all of it about
    // the record the press was made on, which is the one still on screen.
    expect(screen.getByTestId("status")).toHaveTextContent("success");
    expect(landed).toEqual([41]);
  });
});

/* ========================================================================== */
/* 2 — an outcome outlives the dialog that closed itself                      */
/* ========================================================================== */

describe("G10 — a review decision's outcome survives its row leaving the queue", () => {
  /** The queue as the next read will answer it. */
  let queue = reviewList();

  function reviewReads(path: string): Response {
    if (path.endsWith("/reviews")) return json(200, envelope(queue));
    return projectReads(path);
  }

  /** The queue with task 303 decided away — the shape every write's refetch may return. */
  const withoutTask303 = () =>
    reviewList({
      items: reviewList().items.filter((item) => item.task.id !== 303),
    });

  beforeEach(() => {
    queue = reviewList();
  });

  it("keeps the failure on screen, naming its task, with no retry aimed elsewhere", async () => {
    const user = userEvent.setup();
    answerGet = reviewReads;
    mount(<ReviewsQueue />, "/reviews");
    await screen.findByRole("button", { name: /Weekly summary export/ });

    // The queue selects its first row on a wide shell, so the decision is the
    // panel's. 303 is "Weekly summary export".
    const panel = screen.getByRole("region", { name: "Selected review" });
    await user.click(within(panel).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog");

    answerWrite = () => busy();
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    /* The retry is started, and while it is in flight the queue answers without
       303 — the decided, refused or handed-over row is exactly the row a write's
       own refetch stops returning. */
    const retry = deferred<Response>();
    answerWrite = () => retry.promise;
    queue = withoutTask303();
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    await act(async () => {
      retry.settle(busy());
      await Promise.resolve();
    });

    // The row has left the queue, so its dialog closed by itself — and the
    // sentence is still here, under the name of the task it is about.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const notice = await screen.findByText(UNCONFIRMED);
    const host = notice.closest(".delivery-notice");
    expect(host).not.toBeNull();
    expect(within(host as HTMLElement).getByText("Weekly summary export")).toBeInTheDocument();
    // The queue no longer holds that row, so the only place the title appears is
    // the notice: nothing here is a row the person could press.
    expect(screen.queryByRole("button", { name: /Weekly summary export/ })).toBeNull();
    // And no re-send: the server is no longer offering `task.accept` on 303,
    // which is the same fact that closed the dialog.
    expect(within(host as HTMLElement).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says it in the dialog, and only there, while the dialog is open", async () => {
    const user = userEvent.setup();
    answerGet = reviewReads;
    mount(<ReviewsQueue />, "/reviews");
    await screen.findByRole("button", { name: /Weekly summary export/ });

    const panel = screen.getByRole("region", { name: "Selected review" });
    await user.click(within(panel).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    // One voice: the row is still in the queue, so the decision surface is still
    // on screen and the panel notice says nothing a second time.
    await within(dialog).findByText(UNCONFIRMED);
    expect(screen.getAllByText(UNCONFIRMED)).toHaveLength(1);
  });
});

describe("G5 — a scope change's outcome survives the compact breakpoint", () => {
  const rowFor = (title: string) => {
    const row = screen.getByText(title).closest("li");
    if (row === null) throw new Error(`no row for ${title}`);
    return row as HTMLElement;
  };

  it("keeps the failure on screen, naming its task, once the dialog is closed for it", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    answerWrite = () => busy();
    const media = installMedia(1440);
    mount(<ScopeEditor projectId={PROJECT} progress={PROGRESS} />);
    await screen.findByText("Attendance marks");

    await user.click(within(rowFor("Attendance marks")).getByRole("button", { name: "Commit to scope" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Save change" }));
    await within(dialog).findByText(UNCONFIRMED);

    // `useCloseWhenReadOnly` closes the dialog; nothing resets the write, and
    // the identity member it leaves behind is `null`, which is read as
    // unchanged — so this is not the shell's outlived notice's case either.
    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const notice = await screen.findByText(UNCONFIRMED);
    const host = notice.closest(".delivery-notice");
    expect(host).not.toBeNull();
    // The row and the project, because a bare project name is true of every
    // press this editor makes — and the row list itself is gone at this width.
    expect(within(host as HTMLElement).getByText("Project 12 — Attendance marks")).toBeInTheDocument();
    // A retry is a write, and this shell draws no write control.
    expect(within(host as HTMLElement).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says it in the dialog, and only there, while the dialog is open", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    answerWrite = () => busy();
    installMedia(1440);
    mount(<ScopeEditor projectId={PROJECT} progress={PROGRESS} />);
    await screen.findByText("Attendance marks");

    await user.click(within(rowFor("Attendance marks")).getByRole("button", { name: "Commit to scope" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Save change" }));

    await within(dialog).findByText(UNCONFIRMED);
    expect(screen.getAllByText(UNCONFIRMED)).toHaveLength(1);
  });
});

/* ========================================================================== */
/* 3 — Reject is not Approve                                                   */
/* ========================================================================== */

describe("G11 — a decision's identity names which decision it is", () => {
  function recordReads(path: string): Response {
    if (path.endsWith(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions`)) {
      return json(200, envelope(revisionList({ items: [revisionRead()] })));
    }
    if (path.endsWith(`/projects/${PROJECT}/documents/${DOCUMENT}`)) {
      return json(200, envelope(documentRead(), documentMeta()), { ETag: '"4"' });
    }
    return projectReads(path);
  }

  /** Approve r3, fail it, and let the compact breakpoint close the dialog. */
  async function failApproveThenCloseDialog(user: ReturnType<typeof userEvent.setup>) {
    const media = installMedia(1440);
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await screen.findByRole("heading", { name: /Statement of work/ });

    await user.click((await screen.findAllByRole("button", { name: "Approve" }))[0]);
    const approve = await screen.findByRole("dialog", { name: "Approve r3" });
    await user.click(within(approve).getByRole("button", { name: "Record approval" }));
    await within(approve).findByText(DOC_BUSY);
    expect(JSON.parse(writesSent()[0].body ?? "{}")).toMatchObject({ decision: "approved" });

    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);
    return media;
  }

  it("does not offer Approve's retry inside Reject's dialog", async () => {
    const user = userEvent.setup();
    answerGet = recordReads;
    answerWrite = () => busy();
    await failApproveThenCloseDialog(user);

    await user.click((await screen.findAllByRole("button", { name: "Reject" }))[0]);
    const reject = await screen.findByRole("dialog", { name: "Reject r3" });

    // Opening the opposite decision on the same revision is a move, so the
    // sentence and the re-send it belonged to are gone: a Try again here would
    // have sent `{decision: "approved"}` from a dialog titled Reject r3.
    expect(within(reject).queryByText(DOC_BUSY)).toBeNull();
    expect(within(reject).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("sends a rejection when the rejection is what was pressed", async () => {
    const user = userEvent.setup();
    answerGet = recordReads;
    answerWrite = () => busy();
    await failApproveThenCloseDialog(user);

    await user.click((await screen.findAllByRole("button", { name: "Reject" }))[0]);
    const reject = await screen.findByRole("dialog", { name: "Reject r3" });
    // A rejection has to say why, so the control is refused until it does.
    await user.type(within(reject).getByLabelText(/Note/), "Figures do not match the register.");
    await user.click(within(reject).getByRole("button", { name: "Record rejection" }));

    await waitFor(() => expect(writesSent()).toHaveLength(2));
    expect(JSON.parse(writesSent()[1].body ?? "{}")).toMatchObject({ decision: "rejected" });
  });
});
