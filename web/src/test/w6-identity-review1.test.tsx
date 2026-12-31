/**
 * W6 — the seven findings of the identity review (`id-review1.log`, `69ae0ae`),
 * and the five gap groups that had no regression of their own.
 *
 * `w6-write-identity.test.tsx` proved that `useDeliveryWrite` closes a
 * generation when its record changes, and walked G1, G6, G8, G9, G10 and G11
 * through their own screens. The review found that a required option proves
 * *caller participation*, not *correct target selection* — four places where the
 * record a surface names is not the record a press is about:
 *
 * 1. **The held notice is the notice's own state.** No caller can reach it, so a
 *    Try again in flight on project 41 carried 41's sentence, and 41's callback,
 *    into 42's editor (finding 1, G1; the same hole on the decision dialogs,
 *    the icon panel, the add-member picker and the scope editor).
 * 2. **A superseded success still answered `ok: true`.** The decision dialogs
 *    take no success callback: they `await` the press and close on `.ok`. So
 *    suppressing the hook's `onSuccess` left 302's dialog closing on 301's
 *    answer (finding 2, G9).
 * 3. **An unmounted owner is not a changed record.** The generation answers "has
 *    this screen moved"; a panel that has *gone* keeps its generation, so its
 *    refusal passed the guard and was set into a tree React had thrown away —
 *    a write that failed in silence (finding 3).
 * 4. **A refusal that outlived its screen is not answered by that screen.**
 *    Burying project 41's records tells somebody reading 41; this person is
 *    reading 42 (finding 4 — the case it changes lives in §3 of
 *    `w6-write-identity.test.tsx`, where the claim it replaces was written).
 * 5. **Two writes under one screen-level notice.** Which one it is about was
 *    derived from which one was *carrying* an error — the thing a retry clears,
 *    and, where both hold one, simply the first in the expression: a failed role
 *    change for member 31 under a failed removal of member 32 offered one Try
 *    again, and it patched 31 (findings 5 and 6, G6 and G3).
 *
 * §1–§5 below are those five. §6–§10 are the groups the review found untested:
 * G2 (the icon panel), G3 (members), G4 (the add-member picker), G5 (the scope
 * editor) and G7 (milestone creation). Every one of them goes through a closure
 * that does **not** call `reset()` — an unkeyed prop change, the compact
 * breakpoint, or a picker moving inside one project — because a case that went
 * through Cancel would pass on the handler the screen already had.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here; `matchMedia` is
 * stubbed, so "the compact shell" below means the hook's answer and not a
 * measured viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider } from "../lib/auth";
import { guardKeys, projectReadKeys, useDeliveryWrite, type DeliveryResponse } from "../lib/deliveryApi";
import type { MemberCandidateList, MemberList, ProgressOut } from "../lib/deliveryApi";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { ProjectMilestones } from "../components/delivery/project";
import { AddMemberForm } from "../components/delivery/project/AddMemberForm";
import { IconPanel } from "../components/delivery/project/IconPanel";
import { MembersPanel } from "../components/delivery/project/Members";
import { ProjectEditDialog } from "../components/delivery/project/ProjectEditDialog";
import { ScopeEditor } from "../components/delivery/project/ScopeEditor";
import { TaskRecord } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  allowed,
  envelope,
  iconDetail,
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

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/**
 * 503 `WRITE_CONFLICT_RETRY` — the one refusal whose outcome is unknown, so an
 * intent is held and a Try again is offered. That offer is the thing every case
 * below is about.
 */
const busy = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });

/** A request this test settles by hand, which is what "in flight" means here. */
function deferred<T>() {
  let settle!: (value: T) => void;
  let fail!: (reason: unknown) => void;
  const promise = new Promise<T>((resolve, reject) => {
    settle = resolve;
    fail = reject;
  });
  return { promise, settle, fail };
}

interface Call {
  url: string;
  path: string;
  method: string;
}

let calls: Call[] = [];
let answerGet: (path: string, url: string) => Response | Promise<Response>;
let answerWrite: (path: string, url: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const path = new URL(url, "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ url, path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(path, url);
  return answerGet(path, url);
});

/** Every write this test made, in order — a retry names its own target. */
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
  answerWrite = busy;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia(1440);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** The project reads every screen below shares, for whichever project asks. */
function projectReads(path: string): Response {
  const milestones = /\/projects\/(\d+)\/milestones$/.exec(path);
  if (milestones) {
    return json(200, envelope(milestoneList({ items: milestoneList().items.map((row) => ({ ...row, project_id: Number(milestones[1]) })) })));
  }
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(scopeTasks()), { ETag: '"6"' });
  if (/\/projects\/\d+\/tasks\/\d+$/.test(path)) {
    const id = Number(path.split("/tasks/")[1]);
    return json(
      200,
      envelope(taskDetail({ id, title: id === 301 ? "Daily attendance marks" : "Chase state transitions" })),
      { ETag: '"6"' },
    );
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

/** Two uncommitted tasks, so the scope editor has an X and a Y. */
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
          {/* Where the shell renders it, above whichever screen is current. */}
          <OutlivedWriteNotices />
          {node}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/* ========================================================================== */
/* 1 — finding 1 (G1): a held Try again does not travel to the next record     */
/* ========================================================================== */

describe("finding 1 — the project editor's retained notice belongs to one project", () => {
  const SETTLED = { pending: false, failed: false, retry: () => {} };

  /**
   * The workspace renders this dialog **without a key**, so a walk to a cached
   * sibling re-renders it with the sibling's record. The hook drops its own
   * `error` on that change; what it cannot reach is the notice's held
   * message-and-callback pair, which exists so the focused Try again survives
   * its own request — and which therefore survives the navigation too.
   *
   * The retry is deliberately left *in flight* across the change: that is the
   * only window in which the pair is what is on screen.
   */
  it("drops 41's held sentence and its Try again when the dialog re-renders on 42", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (project: ReturnType<typeof projectDetail>) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${project.id}`]}>
            <OutlivedWriteNotices />
            <ProjectEditDialog open project={project} version={3} refresh={SETTLED} onClose={() => {}} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(projectDetail({ id: 41, name: "Academy Platform" })));
    await screen.findByRole("dialog", { name: "Edit project" });

    // X: archive 41, refused with the one retryable row.
    await user.click(screen.getByRole("button", { name: "Archive project" }));
    const retry = await screen.findByRole("button", { name: "Try again" });

    // The retry is pressed and left hanging. From here the sentence on screen is
    // the *held* pair's: the hook cleared its own error to go pending.
    const hang = deferred<Response>();
    answerWrite = () => hang.promise;
    await user.click(retry);
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    expect(screen.getByText(/could not be confirmed/)).toBeInTheDocument();

    // Y: the cached sibling arrives as a prop. No remount, no reset().
    rerender(wrap(projectDetail({ id: 42, name: "Parent Portal" })));
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });

    expect(within(dialog).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();

    // And 41's request, still out, reports nowhere on 42 when it answers.
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    expect(within(screen.getByRole("dialog", { name: "Edit project" })).queryByRole("button", { name: "Try again" })).toBeNull();
    // Both of them were 41's: 42 was never written to off the back of that state.
    expect(writesSent().every((call) => call.path.endsWith("/projects/41"))).toBe(true);
  });
});

/* ========================================================================== */
/* 2 — finding 2 (G9): a superseded success finishes nothing here              */
/* ========================================================================== */

describe("finding 2 — a decision that lands after the route moved closes no dialog", () => {
  /**
   * `AcceptDialog`/`ReopenDialog` take no success callback: they `await` the
   * press and close on `.ok`. So suppressing the hook's `onSuccess` for a
   * superseded result was only half of it — the promise the dialog is waiting on
   * still resolved `ok: true`, and the dialog it closed was the replacement's,
   * mid-decision, with no decision taken on it at all.
   *
   * `TaskRecord` keeps its dialog booleans across a route change (one mounted
   * component, a prop change), which is exactly the shape of the repro: the
   * dialog on screen when 301's answer lands is 302's.
   */
  it("leaves 302's reopen dialog open when 301's reopen succeeds behind it", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const hang = deferred<Response>();
    answerWrite = () => hang.promise;
    const view = mount(<TaskRecord projectId={PROJECT} taskId={301} />, `/projects/${PROJECT}/work/301`);
    await screen.findByRole("heading", { name: /Daily attendance marks/ });

    await user.click(screen.getByRole("button", { name: /Reopen/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("textbox"));
    await user.keyboard("Missing the chase column.");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Reopen" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    // The route moves. One component, so the dialog is not remounted — it is
    // now 302's dialog, named for 302.
    view.rerender(
      <QueryClientProvider client={view.client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}/work/302`]}>
            <OutlivedWriteNotices />
            <TaskRecord projectId={PROJECT} taskId={302} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole("heading", { name: /Chase state transitions/ });
    await waitFor(() =>
      expect(screen.getByRole("dialog")).toHaveAccessibleDescription(/Chase state transitions/),
    );

    // 301's reopen lands, successfully. It may raise 301's floor and refetch;
    // what it may not do is finish a decision nobody took on 302.
    await act(async () => {
      hang.settle(json(200, envelope(taskDetail({ id: 301, status: "in_progress" })), { ETag: '"7"' }));
      await Promise.resolve();
    });
    await waitFor(() => expect(view.client.isFetching()).toBe(0));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAccessibleDescription(/Chase state transitions/);
    expect(within(dialog).getByRole("button", { name: "Reopen" })).toBeInTheDocument();
  });
});

/* ========================================================================== */
/* 3 — finding 3: an owner that has gone is reported, not silenced             */
/* ========================================================================== */

describe("finding 3 — a write whose owner unmounted is still reported", () => {
  /**
   * A disclosure closed, a tab left, a row that stopped matching a filter: the
   * panel goes and its generation does not change, so the refusal passed the
   * guard and was published with `setError` into a tree React had already thrown
   * away. No notice anywhere — a write that failed in silence.
   *
   * The owner here is a child that can be unmounted while the shell's region
   * stays, which is what a panel inside a screen is.
   */
  function Owner() {
    const write = useDeliveryWrite<null, { id: number }>({
      run: () => {
        const pending = deferred<DeliveryResponse<{ id: number }>>();
        inFlight.push(pending);
        return pending.promise;
      },
      identity: { key: guardKeys.project(41), label: "Academy Platform" },
      authority: () => allowed(null),
      guards: () => guardKeys.project(41),
      invalidate: () => projectReadKeys(41),
      projectId: 41,
    });
    return (
      <>
        <button type="button" onClick={() => void write.submit(null)}>Save 41</button>
        {write.error ? <p>the panel says it failed</p> : null}
      </>
    );
  }

  let inFlight: ReturnType<typeof deferred<DeliveryResponse<{ id: number }>>>[] = [];

  function Harness() {
    const [shown, setShown] = useState(true);
    return (
      <>
        <button type="button" onClick={() => setShown(false)}>close the panel</button>
        {shown ? <Owner /> : null}
      </>
    );
  }

  beforeEach(() => {
    inFlight = [];
  });

  it("publishes the failure to the shell once the panel that owns it has gone", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<Harness />);
    await screen.findByRole("button", { name: "Save 41" });

    await user.click(screen.getByRole("button", { name: "Save 41" }));
    await waitFor(() => expect(inFlight).toHaveLength(1));

    // The panel goes while its request is out. Nothing aborts a write.
    await user.click(screen.getByRole("button", { name: "close the panel" }));
    expect(screen.queryByRole("button", { name: "Save 41" })).toBeNull();

    await act(async () => {
      inFlight[0].fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });

    const notice = await screen.findByRole("status", { name: "Changes that could not be saved" });
    expect(notice).toHaveTextContent("Academy Platform");
    // Nothing to press: the record it was for is not on screen.
    expect(within(notice).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says nothing at all for a success the panel that owns it never saw", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<Harness />);
    await screen.findByRole("button", { name: "Save 41" });
    await user.click(screen.getByRole("button", { name: "Save 41" }));
    await waitFor(() => expect(inFlight).toHaveLength(1));
    await user.click(screen.getByRole("button", { name: "close the panel" }));

    await act(async () => {
      inFlight[0].settle({ data: { id: 41 }, meta: {}, version: 9, replayed: false });
      await Promise.resolve();
    });

    // A landed write is not a failure, so the failure region stays empty.
    expect(screen.getByRole("status", { name: "Changes that could not be saved" })).toHaveAttribute(
      "data-empty",
      "true",
    );
  });
});

/* ========================================================================== */
/* 4 — finding 5 (G6): a card's press is not the open editor's                 */
/* ========================================================================== */

describe("finding 5 — a milestone card's Close reports on the panel, not in another row's editor", () => {
  /**
   * `editingId` names the row the *dialog* is open on, which is the patch's
   * whole write target only while the dialog's own Save is the only press going
   * through that hook. A card's Close/Reopen is not a selection — it **is** the
   * press, on a row nothing has selected — so it went out under whichever row
   * the dialog had last been open on, and its refusal came back as that row's.
   *
   * A write target the surface cannot name does not belong in a keyed hook, so
   * the card press has a hook of its own, named by the project like every other
   * direct action on this screen, reporting on the panel notice beside them.
   */
  it("keeps 52's refusal off 51's editor, and off 51's Try again", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText("Attendance rebuild");

    // 51's editor is opened and cancelled — which leaves `editingId` at 51 for
    // exactly as long as it takes to close, and resets only the create.
    const first = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(first).getByRole("button", { name: "Edit" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel" }));

    // Now Close milestone 52 from its card, and have it refused.
    const second = screen.getByRole("article", { name: "Parent notifications" });
    await user.click(within(second).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0].path).toMatch(/\/milestones\/52$/);
    // Explained where the press was made: the panel's own notice.
    const panel = await screen.findByText(/could not be confirmed/);
    expect(panel).toBeInTheDocument();

    // 51's editor opens. It is a different milestone, and 52's sentence — with a
    // Try again that re-sends 52's `PATCH` under 52's key — is not 51's to show.
    await user.click(within(screen.getByRole("article", { name: "Attendance rebuild" })).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog", { name: "Edit milestone" });

    expect(within(editor).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(editor).queryByRole("button", { name: "Try again" })).toBeNull();
    // Still explained on the panel, where the press was: nothing was erased.
    expect(screen.getByText(/could not be confirmed/)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/* 5 — finding 6 (G3): one notice, two writes, and the row it names            */
/* ========================================================================== */

/** Both rows fully actionable: this case needs a patch *and* a removal. */
function bothActionable(): MemberList {
  return memberList({
    items: memberList().items.map((row) => ({
      ...row,
      allowed_actions: { "member.update": allowed(), "member.delete": allowed() },
    })),
  });
}

describe("finding 6 — the members notice is about the press that was made", () => {
  /**
   * `error={patch.error ?? remove.error}` reads the thing a retry clears, and
   * where both writes hold an error it answers the first in the expression
   * regardless of which press the person is waiting on. Fail a role change for
   * member 31, then fail a removal of member 32, press the one Try again — and
   * member 31 was patched again. The sentence on screen had been 31's all along
   * and nothing on it said so.
   *
   * Each target now keeps its own outcome, named by its own row and re-sent by
   * its own Try again (review 2, finding 3), so this case asks for both halves:
   * 32's control re-sends 32's removal, *and* 31's failure is still on the panel
   * beside it. A notice with one voice, whichever of the two writes it picked,
   * could only ever have lost the other.
   */
  it("re-sends member 32's removal, not member 31's patch", async () => {
    const user = userEvent.setup();
    answerGet = (path) => (/\/members$/.test(path) ? json(200, envelope(bothActionable())) : projectReads(path));
    mount(<MembersPanel projectId={PROJECT} addAction={undefined} projectName="Academy Platform" />);
    await screen.findByText("Anna Karimova");

    const rowFor = (name: string) => {
      const head = screen.getByRole("rowheader", { name });
      const row = head.closest("tr");
      if (row === null) throw new Error(`no row for ${name}`);
      return row as HTMLElement;
    };

    // Member 31's role change is refused.
    await user.click(within(rowFor("Anna Karimova")).getByRole("button", { name: "Make member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0]).toMatchObject({ method: "PATCH" });

    // Then member 32's removal is refused. This is the press the person is
    // waiting on, so this is the one the notice is about.
    await user.click(within(rowFor("Davron Saidov")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    expect(writesSent()[1]).toMatchObject({ method: "DELETE" });

    /* Two outcomes, each under the row it is about — and each with its own
       control, so neither press is answered by the other's. */
    const subjects = screen
      .getAllByRole("button", { name: "Try again" })
      .map((button) => document.getElementById(button.getAttribute("aria-describedby") ?? "")?.textContent);
    expect(subjects).toEqual(["Academy Platform — Anna Karimova", "Academy Platform — Davron Saidov"]);

    const retry = screen.getAllByRole("button", { name: "Try again" })[1];
    await user.click(retry);
    await waitFor(() => expect(writesSent()).toHaveLength(3));

    expect(writesSent()[2].method).toBe("DELETE");
    expect(writesSent()[2].path).toMatch(/\/members\/32$/);
  });
});

/* ========================================================================== */
/* 6 — G2: the icon panel                                                      */
/* ========================================================================== */

describe("G2 — the icon panel's notice names the operation and the project", () => {
  const ICON = iconDetail();

  function panel(projectId: number) {
    return (
      <IconPanel
        projectId={projectId}
        projectName={projectId === 41 ? "Academy Platform" : "Parent Portal"}
        icon={ICON}
        projectVersion={3}
        uploadAction={allowed()}
        readOnly={false}
      />
    );
  }

  async function openControls(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "Project icon" }));
  }

  const png = () => new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" });

  /**
   * The two refusals say different things on purpose.
   *
   * The baseline chose the *retry* from the subject it recorded but the
   * *message* from `upload.error ?? remove.error`, so the two disagreed: the
   * sentence on screen was the older upload's 413 — which is not retryable, so
   * the notice drew no control at all — while the delete that had just failed
   * with an unknown outcome had an intent waiting and nothing offering it.
   *
   * Each operation now keeps its own outcome (review 2, finding 3) — the icon
   * routes guard the same object, so the entry key carries the operation too —
   * which is why the upload's 413 is still readable beside the delete's. The one
   * thing this case has always been about holds either way: the Try again on
   * screen is the delete's, because the upload's refusal offers none.
   */
  it("explains the delete that failed, and re-sends that one", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    answerWrite = (_path, url) =>
      url.endsWith("/icon") && writesSent()[writesSent().length - 1]?.method === "PUT"
        ? json(413, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Too large" } })
        : busy();
    mount(panel(PROJECT));
    await openControls(user);

    // The upload is refused first, with a refusal of its own that offers no
    // retry: "that file is larger than the server accepts".
    await user.upload(screen.getByLabelText("Replace the project icon"), png());
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0].method).toBe("PUT");
    expect(await screen.findByText(/larger than the server accepts/)).toBeInTheDocument();

    // …then the delete, with an unknown outcome — so this one does have an
    // intent to re-send, and this is the press the person is waiting on.
    await user.click(screen.getByRole("button", { name: "Remove icon" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    expect(writesSent()[1].method).toBe("DELETE");

    expect(await screen.findByText(/could not be confirmed/)).toBeInTheDocument();
    /* Not lost: a failed upload is still a failed upload after a delete fails
       beside it, and the person was never told otherwise. */
    expect(screen.getByText(/larger than the server accepts/)).toBeInTheDocument();
    /* One control, and it is the delete's: a 413 is refused outright, so the
       upload's entry offers nothing to press. */
    expect(screen.getAllByRole("button", { name: "Try again" })).toHaveLength(1);

    await user.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(3));
    expect(writesSent()[2].method).toBe("DELETE");
  });

  it("drops 41's held sentence when the panel re-renders on 42", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}`]}>
            <OutlivedWriteNotices />
            {panel(projectId)}
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(41));
    await openControls(user);
    await user.click(screen.getByRole("button", { name: "Remove icon" }));
    const retry = await screen.findByRole("button", { name: "Try again" });

    // Left in flight across the change, so the sentence on screen is the held
    // pair's — the half of this no caller can reach.
    const hang = deferred<Response>();
    answerWrite = () => hang.promise;
    await user.click(retry);
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    expect(screen.getByText(/could not be confirmed/)).toBeInTheDocument();

    /* The disclosure is this panel's own state and the panel is not remounted,
       so it is still open on 42 — re-pressing "Project icon" would *close* it
       and hide the notice, which is a pass this case must not be able to take. */
    rerender(wrap(42));
    expect(screen.getByRole("button", { name: "Remove icon" })).toBeInTheDocument();

    expect(screen.queryByText(/could not be confirmed/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(writesSent().every((call) => call.path.includes("/projects/41/"))).toBe(true);
  });
});

/* ========================================================================== */
/* 7 — G4: the add-member picker                                               */
/* ========================================================================== */

function candidates(): MemberCandidateList {
  return {
    items: [
      { user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true },
      { user_id: 9, username: "bek.n", display_name: "Bek Normurodov", can_manage: false },
    ],
    total: 2,
  };
}

describe("G4 — the add-member form's notice belongs to the candidate it was for", () => {
  /**
   * A create has no row of its own, so navigation is what usually changes its
   * record — but inside one project this form is re-pointed by its own picker,
   * and "that person is already a member" is not a sentence about the next
   * candidate. Picking another candidate is a change of record with no
   * navigation and no close handler anywhere near it.
   *
   * **Leo's G4 ruling reverses what that change does.** Dropping the sentence is
   * one way to stop it being read as a sentence about candidate 9, and it is the
   * way that loses the add: an unknown outcome ("this may have landed") left no
   * sentence, no Try again and no way to re-send under the key it was minted
   * with. The sentence belongs to candidate 4, so it is **named** for candidate 4
   * and kept — which is what the panel notice beside the members table has always
   * done for its own rows. What the pick may still not do is move the retry onto
   * candidate 9, and the key is what proves it.
   */
  it("keeps candidate 4's refusal, named and re-sendable, when candidate 9 is picked", async () => {
    const user = userEvent.setup();
    answerGet = (path) =>
      /\/member-candidates$/.test(path) ? json(200, envelope(candidates())) : projectReads(path);
    mount(<AddMemberForm projectId={PROJECT} action={allowed()} projectName="Academy Platform" />);
    await screen.findByRole("combobox", { name: "Account" });

    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "4");
    await user.click(screen.getByRole("button", { name: "Add member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    const retry = await screen.findByRole("button", { name: "Try again" });

    // Held across the change, so this covers the notice's own state as well as
    // the hook's.
    const hang = deferred<Response>();
    answerWrite = () => hang.promise;
    await user.click(retry);
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    expect(screen.getByText(/could not be confirmed/)).toBeInTheDocument();

    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "9");
    expect(screen.getByRole("combobox", { name: "Account" })).toHaveValue("9");

    // The sentence is still there, and it still says who it is about.
    const notice = screen.getByText(/could not be confirmed/).closest(".delivery-notice");
    if (notice === null) throw new Error("the sentence is not in a notice");
    expect(within(notice as HTMLElement).getByText("Academy Platform — Shirin Tosheva")).toBeInTheDocument();
    // Its own retry is still in flight, so its button refuses a repeat — and the
    // pick sent nothing of its own.
    expect(screen.getByRole("button", { name: "Try again" })).toHaveAttribute("aria-disabled", "true");
    expect(writesSent()).toHaveLength(2);

    // And candidate 4's request, settling under candidate 9's selection, reports
    // against candidate 4.
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Try again" })).not.toHaveAttribute("aria-disabled"));
    expect(screen.getByText("Academy Platform — Shirin Tosheva")).toBeInTheDocument();
    expect(writesSent().every((call) => call.path.endsWith(`/projects/${PROJECT}/members`))).toBe(true);
  });
});

/* ========================================================================== */
/* 8 — G5: the scope editor                                                    */
/* ========================================================================== */

describe("G5 — a scope dialog shows nothing of the task before it", () => {
  const PROGRESS: ProgressOut = progressOut();

  /**
   * The audit's repro, and the one closure that bypasses this screen's own
   * resets: Cancel calls `baseline.reset()` and `scopeTask.reset()` by hand, but
   * the compact breakpoint closes the dialog through `useCloseWhenReadOnly`,
   * which only clears the intent. Fail a commit for task 311, narrow, widen, and
   * open task 312's dialog — and 312's dialog carried 311's sentence over a Try
   * again that re-sends 311's request.
   */
  it("drops task 311's refusal when 312's dialog opens after a rotation", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const media = installMedia(1440);
    mount(<ScopeEditor projectId={PROJECT} progress={PROGRESS} />);
    await screen.findByText("Attendance marks");

    const rowFor = (title: string) => {
      const label = screen.getByText(title);
      const row = label.closest("li");
      if (row === null) throw new Error(`no row for ${title}`);
      return row as HTMLElement;
    };

    await user.click(within(rowFor("Attendance marks")).getByRole("button", { name: "Commit to scope" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save change" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0].path).toMatch(/\/tasks\/311\/commit$/);
    expect(within(screen.getByRole("dialog")).getByText(/could not be confirmed/)).toBeInTheDocument();

    // The shell goes compact: the dialog closes with no reset of either write.
    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);
    await screen.findByText("Chase transitions");

    await user.click(within(rowFor("Chase transitions")).getByRole("button", { name: "Commit to scope" }));
    const dialog = await screen.findByRole("dialog");

    expect(within(dialog).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
    // Nothing was re-sent for 311 off the back of that state.
    expect(writesSent()).toHaveLength(1);
  });
});

/* ========================================================================== */
/* 9 — G7: milestone creation                                                  */
/* ========================================================================== */

describe("G7 — a milestone draft does not carry its refusal to the next project", () => {
  /**
   * The dialog is mounted for as long as the screen is — `Dialog` returns `null`
   * when closed, so only its contents come and go — and `ProjectMilestones` is
   * one mounted component per route pattern. Open New milestone on project 12,
   * have the create refused, then walk to a cached project 13: the dialog
   * receives the new `projectId` and `"new"` is still the draft's identity, so
   * nothing about the dialog itself has changed.
   */
  it("drops project 12's create refusal when the screen re-renders on 13", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}/milestones`]}>
            <OutlivedWriteNotices />
            <ProjectMilestones projectId={projectId} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(PROJECT));
    await screen.findByText("Attendance rebuild");

    await user.click(screen.getByRole("button", { name: "New milestone" }));
    const dialog = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(dialog).getByLabelText("Title"), "Exam window");
    await user.click(within(dialog).getByRole("button", { name: "Create milestone" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0].path).toMatch(/\/projects\/12\/milestones$/);
    expect(within(screen.getByRole("dialog")).getByText(/could not be confirmed/)).toBeInTheDocument();

    // The cached sibling arrives as a prop. No remount, no reset().
    rerender(wrap(13));
    const moved = await screen.findByRole("dialog", { name: "New milestone" });

    expect(within(moved).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(moved).queryByRole("button", { name: "Try again" })).toBeNull();
    expect(writesSent()).toHaveLength(1);
  });
});
