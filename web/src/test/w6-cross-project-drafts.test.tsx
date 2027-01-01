/**
 * W6 UI — a draft belongs to the record it was typed about, and a walk to
 * another record re-seeds it.
 *
 * Every delivery screen is **one mounted component per route pattern**: the
 * workspace shell stays mounted across its five tabs and across every
 * `/projects/:projectId`, the task record across every `/work/:taskId`. So
 * moving to an already-cached sibling is a prop change, not a remount — nothing
 * unmounts, no `useState` is re-initialised — and before this round every
 * screen's drafts, reasons, picker choices and filters simply stayed, now
 * sitting above the *new* record's write.
 *
 * Raphael's live check drove the consequence end to end: a New-milestone draft
 * typed on one project, the dialog left open across the walk, one press — and
 * the milestone was created on the **other** project and read back from the API.
 * The baseline reason dialog carried the same way. The control that showed those
 * two were a real difference rather than a framework-wide one is
 * `ProjectEditDialog`, which re-seeds because its draft is keyed on the project
 * (`usePinnedDraft`'s `identity`), and whose case is the last one here.
 *
 * ## Re-seeded, not closed
 *
 * Every case asserts the dialog **stays open** with the new record's own values
 * — empty for a create or a reason. Two pinned contracts require that:
 * `w6-identity-review1` finding 2 keeps a task record's Reopen dialog open
 * across a route change, and G7 keeps the milestone create dialog open across a
 * sibling-project walk. Closing would also be worse than the defect for anyone
 * who meant to walk: the form they opened disappears. See
 * `useReseedWhenRecordChanges`.
 *
 * ## What is asserted
 *
 * The field, and then the request. The field is what the person can see; the
 * request is the defect — "Create" on project 13's screen posts to project 13,
 * whatever is in the box. A case that only read the field would pass on a build
 * that cleared it in an effect one frame late, which is the frame a press lands
 * in.
 *
 * jsdom caveat, as every file in this suite states it: these renders check the
 * DOM and the requests, not a laid-out window — no spacing, overflow, touch
 * target or contrast is measured here.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { ProjectMilestones, ProjectWorkspace, ScopeEditor } from "../components/delivery/project";
import { AddMemberForm } from "../components/delivery/project/AddMemberForm";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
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
  taskDetail,
  taskList,
} from "./deliveryFixtures";
import type { MemberCandidateList } from "../lib/deliveryApi";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

/** The project the draft is typed on, and the one the walk lands on. */
const A = 12;
const B = 13;
const A_NAME = "Academy Platform";
const B_NAME = "Sibling Project";

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

interface Call {
  path: string;
  method: string;
  body: string | null;
}

let calls: Call[] = [];

/** Which project a path names, for the per-project answers below. */
function projectOf(path: string): number | null {
  const found = /\/projects\/(\d+)/.exec(path);
  return found ? Number(found[1]) : null;
}

/**
 * Both projects, readable, with the same authority on each.
 *
 * Every case needs B to be **cached and authorized**: a project nobody could
 * write to would close the dialog through `useClearWhenWithdrawn` and hide the
 * carry-over behind a closure that is already correct.
 */
const candidates: MemberCandidateList = {
  items: [
    { user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true },
    { user_id: 9, username: "bek.n", display_name: "Bek Normurodov", can_manage: false },
  ],
  total: 2,
};

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method, body: typeof init?.body === "string" ? init.body : null });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  // A write is held at 503 — an unknown outcome, so nothing closes the dialog on
  // it. What these cases are about is the path and the body of the request, and
  // both are recorded above before any answer is chosen.
  if (method !== "GET") {
    return json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
  }
  const project = projectOf(path);
  if (/\/member-candidates$/.test(path)) return json(200, envelope(candidates));
  if (/\/projects\/\d+\/tasks\/\d+$/.test(path)) {
    const taskId = Number(/\/tasks\/(\d+)$/.exec(path)?.[1]);
    return json(
      200,
      envelope(taskDetail({ id: taskId, project_id: project ?? A, title: `Task ${taskId}` })),
      { ETag: '"6"' },
    );
  }
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(taskList()), { ETag: '"6"' });
  if (/\/projects\/\d+\/milestones$/.test(path)) return json(200, envelope(milestoneList()));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  // No icon bytes: the monogram stands in, as it does wherever object URLs are absent.
  if (/\/projects\/\d+\/icon$/.test(path)) return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
  if (/\/projects\/\d+$/.test(path)) {
    return json(
      200,
      envelope(projectDetail(project === B ? { id: B, slug: "sibling", name: B_NAME } : {})),
      { ETag: '"10"' },
    );
  }
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
});

/** A wide shell: every surface here renders its write controls. */
function installMedia() {
  vi.stubGlobal("matchMedia", (text: string) => ({
    matches: false,
    media: text,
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
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** Every write this screen has sent, newest last. */
function writes() {
  return calls.filter((call) => call.method !== "GET");
}

/**
 * One screen, rendered for a project and then re-rendered for another — the
 * **prop change** every case here is about.
 *
 * `rerender` rather than a route change, because that is the narrower claim: a
 * route change is one of the ways a screen is handed a new id, and the screen
 * must not depend on which one it was.
 *
 * It starts on **B** and walks to A before handing the screen back, which is the
 * step that makes every case below mean anything. B's reads have to be in the
 * cache when the walk happens: a project nobody has read yet answers with `data`
 * undefined, so `canCreate` is false for that window, the dialog closes on its
 * own and its draft is re-seeded by the closure — on *any* build. Three of these
 * cases passed on the broken baseline for exactly that reason before the prime
 * was added. `startOnSiblingThenMain` in `w5ui-floor-navigation` does the same
 * thing for the same reason.
 */
function mountForProject(ui: (projectId: number) => React.ReactNode, ready: () => Promise<unknown>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const wrap = (projectId: number) => (
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/projects/${projectId}`]}>{ui(projectId)}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>
  );
  const view = render(wrap(B));
  const walkTo = (projectId: number) => view.rerender(wrap(projectId));
  return {
    ...view,
    client,
    walkTo,
    /** B is cached; the screen is now on A, ready to be typed into. */
    async start() {
      await ready();
      walkTo(A);
      await ready();
    },
  };
}

/* ========================================================================== */
/* 1 — The milestone create draft: the defect Raphael executed                 */
/* ========================================================================== */

describe("the New milestone draft", () => {
  /**
   * The named defect, with the press included.
   *
   * `usePinnedDraft`'s identity for a create was `"new"` — the same value on
   * every project — so the walk changed nothing about the dialog and the title
   * typed for A was still in the box. `create.submit` reads the *current*
   * `projectId`, so one press put it on B. Raphael created a milestone on the
   * wrong project this way and read it back off the API.
   */
  it("re-seeds empty on a sibling project, and creates nothing on it", async () => {
    const user = userEvent.setup();
    const view = mountForProject(
      (projectId) => <ProjectMilestones projectId={projectId} />,
      () => screen.findByRole("button", { name: "New milestone" }),
    );
    await view.start();
    const { walkTo } = view;

    await user.click(screen.getByRole("button", { name: "New milestone" }));
    const dialog = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(dialog).getByLabelText("Title"), "Exam window");
    await user.type(within(dialog).getByLabelText("Description"), "For project A only");
    expect(within(dialog).getByLabelText("Title")).toHaveValue("Exam window");

    walkTo(B);
    // G7: the dialog is still open. It is the *draft* that is new.
    const moved = await screen.findByRole("dialog", { name: "New milestone" });
    expect(within(moved).getByLabelText("Title")).toHaveValue("");
    expect(within(moved).getByLabelText("Description")).toHaveValue("");

    // And the press that follows the walk cannot carry A's title to B.
    await user.type(within(moved).getByLabelText("Title"), "For B");
    await user.click(within(moved).getByRole("button", { name: "Create milestone" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0].path).toBe(`/api/v1/platform/projects/${B}/milestones`);
    expect(writes()[0].body).toContain("For B");
    expect(writes()[0].body).not.toContain("Exam window");
  });
});

/* ========================================================================== */
/* 2 — The baseline reason: the other named defect                             */
/* ========================================================================== */

describe("the scope baseline reason", () => {
  /**
   * The baseline dialog's `open` is `intentLive`, which reads the **new**
   * project's own `scope.baseline_set` — so where the visitor manages both, the
   * dialog stayed on screen holding the reason they wrote about the project they
   * left, and Save baseline recorded it against the one they are on. The reason
   * is the whole payload of this write: it is what every later "scope changed by"
   * statement is measured against, so it is the field that must not travel.
   */
  it("empties the reason on a sibling project and records nothing of A's", async () => {
    const user = userEvent.setup();
    const view = mountForProject(
      (projectId) => <ScopeEditor projectId={projectId} progress={progressOut()} />,
      () => screen.findByRole("button", { name: "Set baseline" }),
    );
    await view.start();
    const { walkTo } = view;

    await user.click(screen.getByRole("button", { name: "Set baseline" }));
    const dialog = await screen.findByRole("dialog", { name: "Set the scope baseline" });
    await user.type(within(dialog).getByLabelText("Reason"), "Scope agreed with A's sponsor");
    expect(within(dialog).getByLabelText("Reason")).toHaveValue("Scope agreed with A's sponsor");

    walkTo(B);
    const moved = await screen.findByRole("dialog", { name: "Set the scope baseline" });
    expect(within(moved).getByLabelText("Reason")).toHaveValue("");

    await user.click(within(moved).getByRole("button", { name: "Save baseline" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0].path).toBe(`/api/v1/platform/projects/${B}/scope/baseline`);
    expect(writes()[0].body).not.toContain("A's sponsor");
  });
});

/* ========================================================================== */
/* 3 — The rest of the sweep                                                   */
/* ========================================================================== */

describe("the New task draft", () => {
  /**
   * The same shape one tab over, and the one the brief's "sweep every dialog"
   * is about: nothing in Raphael's run pressed it, and it was carrying exactly
   * as hard. Its milestone and assignee choices are worse than stale — they are
   * rows of the project that has left, which is what `ASSIGNEE_NOT_MEMBER`
   * exists to refuse.
   */
  it("re-seeds on a sibling project and posts none of A's values", async () => {
    const user = userEvent.setup();
    const view = mountForProject(
      (projectId) => <WorkBoard projectId={projectId} />,
      () => screen.findByRole("button", { name: "Add a task" }),
    );
    await view.start();
    const { walkTo } = view;

    await user.click(screen.getByRole("button", { name: "Add a task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    await user.type(within(dialog).getByLabelText("Title"), "A's new task");
    await user.clear(within(dialog).getByLabelText("Weight"));
    await user.type(within(dialog).getByLabelText("Weight"), "8");

    walkTo(B);
    const moved = await screen.findByRole("dialog", { name: "New task" });
    expect(within(moved).getByLabelText("Title")).toHaveValue("");
    // Back to the default the dialog opens with, not to A's 8.
    expect(within(moved).getByLabelText("Weight")).toHaveValue(1);

    await user.type(within(moved).getByLabelText("Title"), "B's own task");
    await user.click(within(moved).getByRole("button", { name: "Create task" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0].path).toBe(`/api/v1/platform/projects/${B}/tasks`);
    expect(writes()[0].body).not.toContain("A's new task");
  });
});

describe("the add-member picker", () => {
  /**
   * The candidate lists differ by project by construction — `member.candidates`
   * excludes accounts that already hold a membership row — so a pick carried
   * across is an account chosen *because* they were not a member of the project
   * that has left.
   */
  it("drops the chosen candidate when the project changes", async () => {
    const user = userEvent.setup();
    const view = mountForProject(
      (projectId) => (
        <AddMemberForm projectId={projectId} action={allowed()} projectName={projectId === B ? B_NAME : A_NAME} />
      ),
      () => screen.findByRole("option", { name: /Shirin Tosheva/ }),
    );
    await view.start();
    const { walkTo } = view;

    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "4");
    expect(screen.getByRole("combobox", { name: "Account" })).toHaveValue("4");

    walkTo(B);
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Account" })).toHaveValue(""));

    // Nothing is chosen, so the form has nothing to send: the press that would
    // have added Shirin to B does nothing at all.
    await user.click(screen.getByRole("button", { name: "Add member" }));
    expect(writes()).toHaveLength(0);
  });
});

/* ========================================================================== */
/* 4 — The same rule one route down: the task record                           */
/* ========================================================================== */

/**
 * One mounted task record, re-rendered for another task — a prop change.
 *
 * Primed on 302 first, for the reason `mountForProject` is: `ScreenState`
 * replaces the subtree while a record's read is in flight, so a walk to a task
 * nobody has read unmounts the dialog and its `useState("")` is fresh on the
 * remount — which both of these cases passed on, green, before the prime.
 * `w6-identity-review1` finding 2 pins what happens with 302 *cached*: the
 * dialog stays, and it is 302's.
 */
function mountForTask() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const wrap = (taskId: number) => (
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/projects/${A}/work/${taskId}`]}>
          <Routes>
            <Route path="/projects/:projectId/work/:taskId" element={<TaskRecord projectId={A} taskId={taskId} />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>
  );
  const view = render(wrap(302));
  const walkTo = (taskId: number) => view.rerender(wrap(taskId));
  return {
    ...view,
    walkTo,
    /** 302 is cached; the screen is now on 301. */
    async start() {
      await screen.findByRole("heading", { name: /Task 302/ });
      walkTo(301);
      await screen.findByRole("heading", { name: /Task 301/ });
    },
  };
}

describe("the task record's decision and scope reasons", () => {
  /**
   * `w6-identity-review1` finding 2 pins that the Reopen dialog **stays open**
   * across this walk — one component, a prop change, and the dialog on screen
   * when 301's answer lands is 302's. The reason inside it was cleared only when
   * `open` changed, and `open` does not change here: the flag is kept on purpose
   * and the new record offers the same decision. So the reason written about 301
   * was in the textarea when Reopen was pressed on 302, and it went into 302's
   * history under 302's own `If-Match`.
   */
  it("empties the reopen reason when the record changes under the open dialog", async () => {
    const user = userEvent.setup();
    const view = mountForTask();
    await view.start();
    const { walkTo } = view;

    await user.click(screen.getByRole("button", { name: "Reopen" }));
    const dialog = await screen.findByRole("dialog", { name: /Reopen/ });
    await user.type(within(dialog).getByRole("textbox"), "301 is missing the chase column.");
    expect(within(dialog).getByRole("textbox")).toHaveValue("301 is missing the chase column.");

    walkTo(302);
    await screen.findByRole("heading", { name: /Task 302/ });
    // Still open — the finding-2 contract — and about 302 now.
    const moved = await screen.findByRole("dialog", { name: /Reopen/ });
    expect(moved).toHaveAccessibleDescription(/Task 302/);
    expect(within(moved).getByRole("textbox")).toHaveValue("");

    // The reason is required, so an emptied one also stops the press: nothing
    // of 301's goes into 302's history either way.
    await user.click(within(moved).getByRole("button", { name: "Reopen" }));
    expect(writes()).toHaveLength(0);
  });

  it("empties the scope reason when the record changes under the open dialog", async () => {
    const user = userEvent.setup();
    const view = mountForTask();
    await view.start();
    const { walkTo } = view;

    await user.click(screen.getByRole("button", { name: /scope/i }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Reason"), "301 is out of this release");

    walkTo(302);
    await screen.findByRole("heading", { name: /Task 302/ });
    const moved = await screen.findByRole("dialog");
    expect(within(moved).getByLabelText("Reason")).toHaveValue("");

    await user.click(within(moved).getByRole("button", { name: /scope/i }));
    expect(writes()).toHaveLength(0);
  });
});

/* ========================================================================== */
/* 5 — The control                                                             */
/* ========================================================================== */

describe("the project editor — the control the live check measured against", () => {
  /**
   * A forward guard, and the reason the two defects above were readable as
   * defects rather than as "that is how this framework behaves". The project
   * edit draft is keyed on the project, so the walk re-seeds the fields from
   * B's own record — and this is what every other draft now does too.
   */
  it("re-seeds from the sibling project's own record", async () => {
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    function GoTo() {
      const navigate = useNavigate();
      return (
        <button type="button" onClick={() => navigate(`/projects/${B}`)}>
          Walk to the sibling
        </button>
      );
    }
    render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${B}`, `/projects/${A}`]} initialIndex={1}>
            <Routes>
              <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
                <Route index element={<GoTo />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole("heading", { name: A_NAME });

    await user.click(screen.getByRole("button", { name: "Edit project" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    await user.clear(within(dialog).getByLabelText("Project name"));
    await user.type(within(dialog).getByLabelText("Project name"), "CARRY-PROBE-A-ONLY");

    await act(async () => {
      await user.click(screen.getByRole("button", { name: "Walk to the sibling" }));
    });
    await screen.findByRole("heading", { name: B_NAME });

    const moved = await screen.findByRole("dialog", { name: "Edit project" });
    expect(within(moved).getByLabelText("Project name")).toHaveValue(B_NAME);
  });
});
