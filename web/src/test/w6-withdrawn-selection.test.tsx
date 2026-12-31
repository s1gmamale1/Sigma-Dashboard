/**
 * W6 UI — a write dialog closed by an authority withdrawal does not come back
 * on its own.
 *
 * Every write surface in `components/delivery/**` draws its dialog from a
 * **selection** (a milestone `editingId`, the task a board or a queue is
 * deciding on, a scope `intent`, the revision a decision is open on, the flag
 * behind a "New …") *and* the live `allowed_actions` behind it. The second half
 * closes the dialog when a refetch withdraws the action, which every surface
 * already did. What they did not all do was clear the **selection**: hiding the
 * dialog is only the render, so the next read to answer with the action back —
 * a retried read, a return to the tab, the refetch a failed write's own Try
 * again sets off — silently put the dialog back on screen, seeded, for an
 * action nobody re-asked for.
 *
 * Each case here is the same three steps, through the surface's own route:
 *
 *   1. open the dialog on a live action,
 *   2. let a refetch answer with that action withdrawn — the dialog closes,
 *   3. let the next refetch answer with the action back.
 *
 * and then asserts the dialog is **still closed** while the control that opens
 * it is offered again, so the person can reopen it deliberately. On `85cf420`
 * step 3 reopens the dialog in every case marked red in this round's receipt.
 *
 * The documents surfaces shipped this clear in W6's own rounds
 * (`DocumentsList`, `DocumentRecord`); their cases are here as forward guards
 * so the sweep is one table rather than two, and they pass on the baseline.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here, and `matchMedia`
 * is the hook's answer rather than a measured viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { DocumentRecord, ProjectDocuments } from "../components/delivery/documents";
import {
  ProjectMilestones,
  ProjectPortfolio,
  ProjectWorkspace,
  ScopeEditor,
} from "../components/delivery/project";
import { ReviewsQueue } from "../components/delivery/reviews";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  allowed,
  envelope,
  iconDetail,
  memberList,
  milestoneList,
  progressOut,
  projectActions,
  projectDetail,
  projectList,
  reviewList,
  taskActions,
  taskDetail,
  taskList,
  unauthorized,
} from "./deliveryFixtures";
import {
  collectionActions,
  documentList,
  documentMeta,
  documentRead,
  revisionList,
  unauthorizedDoc,
} from "./documentFixtures";
import type { ActionState } from "../lib/deliveryApi";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const PROJECT_NAME = "Academy Platform";
/** The milestone the editor cases open. */
const MILESTONE = 51;
const MILESTONE_TITLE = "Attendance rebuild";
/** An in-review card, so Accept and Reopen are both offered on it. */
const CARD = 303;
const CARD_TITLE = "Weekly summary export";
/** The task record the decision cases are on. */
const TASK = 301;
const TASK_TITLE = "Daily attendance marks";
/** A not-in-scope row, so the scope editor offers "Commit to scope" on it. */
const SCOPE_TASK_TITLE = "Daily attendance marks";
/** The document the create and decision cases are on. */
const DOCUMENT = 41;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

const notFound = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
/* Each read as the *next* answer will have it. A case rewrites one of these and
   then asks the client to refetch, which is how an authority withdrawal and its
   restoration reach the screen here — the same way they reach it in the app,
   where a write's own `invalidate` is what sets the refetch off. */
let projectRecord = projectDetail();
let milestoneRows = milestoneList();
let taskRows = taskList();
let taskRecord = taskDetail();
let reviews = reviewList();
let projects = projectList();
let documents = documentList();
let documentRecord = documentRead();
let revisions = revisionList();

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  // No case here presses a write: this file is about what a *read* does to an
  // open dialog. A write that did go out would be a defect of its own.
  if (method !== "GET") return json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
  if (path.endsWith("/reviews")) return json(200, envelope(reviews));
  if (/\/projects\/\d+\/documents\/\d+\/revisions$/.test(path)) return json(200, envelope(revisions));
  if (/\/projects\/\d+\/documents\/\d+$/.test(path)) {
    return json(200, envelope(documentRecord, documentMeta()), { ETag: `"${documentRecord.version}"` });
  }
  if (/\/projects\/\d+\/documents$/.test(path)) return json(200, envelope(documents, documentMeta()));
  if (/\/projects\/\d+\/tasks\/\d+$/.test(path)) return json(200, envelope(taskRecord), { ETag: `"${taskRecord.version}"` });
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(taskRows), { ETag: '"6"' });
  if (/\/projects\/\d+\/milestones$/.test(path)) return json(200, envelope(milestoneRows));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  // No icon bytes: the monogram stands in, as it does wherever object URLs are absent.
  if (/\/projects\/\d+\/icon$/.test(path)) return notFound();
  if (/\/projects\/\d+$/.test(path)) return json(200, envelope(projectRecord), { ETag: `"${projectRecord.version}"` });
  if (path.endsWith("/projects")) return json(200, envelope(projects));
  return notFound();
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
  projectRecord = projectDetail();
  milestoneRows = milestoneList();
  taskRows = taskList();
  taskRecord = taskDetail();
  reviews = reviewList();
  projects = projectList();
  documents = documentList();
  documentRecord = documentRead();
  revisions = revisionList();
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(node: React.ReactNode, entry: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>{node}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/**
 * What a refetch is here: every active read asks again and the fixtures above
 * answer. The app gets there through a write's `invalidate`, a tab return, or a
 * Try again's own refetch — this is the same event without a write in it, so
 * nothing but the authority moves.
 */
async function refetch(client: QueryClient) {
  await act(async () => {
    await client.invalidateQueries();
  });
}

/** The `<li>` a card or a row is drawn in, found by its own title. */
function cardRow(title: string): HTMLElement {
  const row = screen.getByText(title).closest("li");
  if (row === null) throw new Error(`no row for ${title}`);
  return row as HTMLElement;
}

/** A milestone list with one row's `milestone.update` as given. */
const milestonesWithUpdate = (state: ActionState) =>
  milestoneList({
    items: milestoneList().items.map((row) =>
      row.id === MILESTONE ? { ...row, allowed_actions: { ...row.allowed_actions, "milestone.update": state } } : row,
    ),
  });

/** A board list with one card's action as given. */
const tasksWithAction = (action: "task.accept" | "task.reopen", state: ActionState) =>
  taskList({
    items: taskList().items.map((row) =>
      row.id === CARD ? { ...row, allowed_actions: { ...row.allowed_actions, [action]: state } } : row,
    ),
  });

/** The reviews queue with the first row's decision as given. */
const reviewsWithAction = (action: "task.accept" | "task.reopen", state: ActionState) =>
  reviewList({
    items: reviewList().items.map((item, index) =>
      index === 0
        ? { ...item, task: { ...item.task, allowed_actions: { ...item.task.allowed_actions, [action]: state } } }
        : item,
    ),
  });

/* ========================================================================== */
/* Milestones — `editingId`                                                    */
/* ========================================================================== */

describe("Milestones", () => {
  const milestones = () => mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);

  it("does not reopen the editor when a later read offers milestone.update again", async () => {
    const user = userEvent.setup();
    const { client } = milestones();
    await screen.findByText(MILESTONE_TITLE);

    const card = () => screen.getByRole("article", { name: MILESTONE_TITLE });
    await user.click(within(card()).getByRole("button", { name: "Edit" }));
    await screen.findByRole("dialog", { name: "Edit milestone" });

    // The edit is withdrawn — handed to someone else, or this visitor demoted.
    milestoneRows = milestonesWithUpdate(unauthorized());
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // And handed back. The *card's* Edit returns; the dialog must not.
    milestoneRows = milestonesWithUpdate(allowed());
    await refetch(client);
    await waitFor(() => expect(within(card()).queryByRole("button", { name: "Edit" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();

    // Still reachable the way it is meant to be: by pressing Edit.
    await user.click(within(card()).getByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("dialog", { name: "Edit milestone" })).toBeInTheDocument();
  });

  it("does not reopen the create form when a later read offers milestone.create again", async () => {
    const user = userEvent.setup();
    const { client } = milestones();
    await screen.findByText(MILESTONE_TITLE);

    await user.click(screen.getByRole("button", { name: "New milestone" }));
    await screen.findByRole("dialog", { name: "New milestone" });

    projectRecord = projectDetail({ allowed_actions: projectActions({ "milestone.create": unauthorized() }) });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    projectRecord = projectDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "New milestone" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

/* ========================================================================== */
/* The work board — `acceptingId`, `reopeningId`, `creating`                   */
/* ========================================================================== */

describe("The work board", () => {
  const board = () => mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);

  it("does not reopen the Accept confirmation when a later read offers task.accept again", async () => {
    const user = userEvent.setup();
    const { client } = board();
    await screen.findByText(CARD_TITLE);

    const row = () => cardRow(CARD_TITLE);
    await user.click(within(row()).getByRole("button", { name: "Accept" }));
    await screen.findByRole("dialog", { name: /Accept/ });

    taskRows = tasksWithAction("task.accept", unauthorized());
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    taskRows = tasksWithAction("task.accept", allowed());
    await refetch(client);
    await waitFor(() => expect(within(row()).queryByRole("button", { name: "Accept" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the Reopen confirmation when a later read offers task.reopen again", async () => {
    const user = userEvent.setup();
    const { client } = board();
    await screen.findByText(CARD_TITLE);

    const row = () => cardRow(CARD_TITLE);
    await user.click(within(row()).getByRole("button", { name: "Reopen" }));
    await screen.findByRole("dialog", { name: /Reopen/ });

    taskRows = tasksWithAction("task.reopen", unauthorized());
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    taskRows = tasksWithAction("task.reopen", allowed());
    await refetch(client);
    await waitFor(() => expect(within(row()).queryByRole("button", { name: "Reopen" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the new-task dialog when a later read offers task.create again", async () => {
    const user = userEvent.setup();
    const { client } = board();
    await screen.findByText(CARD_TITLE);

    await user.click(screen.getByRole("button", { name: "Add a task" }));
    await screen.findByRole("dialog", { name: "New task" });

    projectRecord = projectDetail({ allowed_actions: projectActions({ "task.create": unauthorized() }) });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    projectRecord = projectDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Add a task" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

/* ========================================================================== */
/* The task record — `accepting`, `reopening`, `editing`, `scoping`             */
/* ========================================================================== */

describe("The task record", () => {
  const record = () => mount(<TaskRecord projectId={PROJECT} taskId={TASK} />, `/projects/${PROJECT}/work/${TASK}`);

  /** The task detail with one action as given. */
  const detailWith = (over: Partial<Record<string, ActionState>>) =>
    taskDetail({ allowed_actions: taskActions(over) });

  it("does not reopen the Accept confirmation when a later read offers task.accept again", async () => {
    const user = userEvent.setup();
    const { client } = record();
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Accept" }));
    await screen.findByRole("dialog", { name: /Accept/ });

    taskRecord = detailWith({ "task.accept": unauthorized() });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    taskRecord = taskDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Accept" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the Reopen confirmation when a later read offers task.reopen again", async () => {
    const user = userEvent.setup();
    const { client } = record();
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Reopen" }));
    await screen.findByRole("dialog", { name: /Reopen/ });

    taskRecord = detailWith({ "task.reopen": unauthorized() });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    taskRecord = taskDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Reopen" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  /**
   * The editor is the one dialog on this screen that really is *unmounted* by a
   * withdrawal (`editing && !readOnly && live.update ? … : null`), which is the
   * removal path the class file drives. Unmounting still leaves the flag.
   */
  it("does not reopen the task editor when a later read offers task.update again", async () => {
    const user = userEvent.setup();
    const { client } = record();
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Edit task" }));
    await screen.findByRole("dialog", { name: "Edit task" });

    taskRecord = detailWith({ "task.update": unauthorized() });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    taskRecord = taskDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Edit task" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  /** The scope dialog reads whichever of commit/uncommit the record is for. */
  it("does not reopen the scope dialog when a later read offers the scope action again", async () => {
    const user = userEvent.setup();
    const { client } = record();
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    // The fixture's task is committed, so the offered action is `task.uncommit`.
    await user.click(screen.getByRole("button", { name: "Take out of scope" }));
    await screen.findByRole("dialog");

    taskRecord = detailWith({ "task.uncommit": unauthorized() });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    taskRecord = taskDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Take out of scope" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

/* ========================================================================== */
/* The reviews queue — `acceptingTaskId`, `reopeningTaskId`                     */
/* ========================================================================== */

describe("The reviews queue", () => {
  const queue = () => mount(<ReviewsQueue />, "/reviews");

  it("does not reopen the Accept confirmation when a later read offers task.accept again", async () => {
    const user = userEvent.setup();
    const { client } = queue();
    await screen.findByRole("button", { name: /Accept/ });

    await user.click(screen.getByRole("button", { name: /^Accept$/ }));
    await screen.findByRole("dialog", { name: /Accept/ });

    reviews = reviewsWithAction("task.accept", unauthorized());
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    reviews = reviewsWithAction("task.accept", allowed());
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Accept$/ })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the Reopen confirmation when a later read offers task.reopen again", async () => {
    const user = userEvent.setup();
    const { client } = queue();
    await screen.findByRole("button", { name: /^Reopen$/ });

    await user.click(screen.getByRole("button", { name: /^Reopen$/ }));
    await screen.findByRole("dialog", { name: /Reopen/ });

    reviews = reviewsWithAction("task.reopen", unauthorized());
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    reviews = reviewsWithAction("task.reopen", allowed());
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Reopen$/ })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

/* ========================================================================== */
/* The scope editor — `intent`                                                 */
/* ========================================================================== */

describe("The scope editor", () => {
  const editor = () => mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />, `/projects/${PROJECT}`);

  it("does not reopen a task's reason dialog when a later read offers the change again", async () => {
    const user = userEvent.setup();
    const { client } = editor();
    await screen.findByText(SCOPE_TASK_TITLE);

    const row = () => cardRow(SCOPE_TASK_TITLE);
    await user.click(within(row()).getByRole("button", { name: "Commit to scope" }));
    await screen.findByRole("dialog");

    taskRows = taskList({
      items: taskList().items.map((task) =>
        task.id === TASK
          ? { ...task, allowed_actions: { ...task.allowed_actions, "task.commit": unauthorized() } }
          : task,
      ),
    });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    taskRows = taskList();
    await refetch(client);
    await waitFor(() => expect(within(row()).queryByRole("button", { name: "Commit to scope" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the baseline dialog when a later read offers scope.baseline_set again", async () => {
    const user = userEvent.setup();
    const { client } = editor();
    await screen.findByText(SCOPE_TASK_TITLE);

    await user.click(screen.getByRole("button", { name: "Set baseline" }));
    await screen.findByRole("dialog");

    projectRecord = projectDetail({ allowed_actions: projectActions({ "scope.baseline_set": unauthorized() }) });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    projectRecord = projectDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Set baseline" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

/* ========================================================================== */
/* The portfolio and the workspace shell — `creating`, `editing`                */
/* ========================================================================== */

describe("The portfolio", () => {
  it("does not reopen the create dialog when a later read offers project.create again", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectPortfolio />, "/projects");
    await screen.findByText(PROJECT_NAME);

    await user.click(screen.getByRole("button", { name: "New project" }));
    await screen.findByRole("dialog", { name: "New project" });

    projects = projectList({ allowed_actions: { "project.create": unauthorized() } });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    projects = projectList();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "New project" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("The workspace shell", () => {
  const workspace = () =>
    mount(
      <Routes>
        <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
          <Route index element={null} />
        </Route>
      </Routes>,
      `/projects/${PROJECT}`,
    );

  it("does not reopen the project editor when a later read offers project.update again", async () => {
    const user = userEvent.setup();
    const { client } = workspace();
    await screen.findByRole("heading", { name: PROJECT_NAME });

    await user.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });

    projectRecord = projectDetail({ allowed_actions: projectActions({ "project.update": unauthorized() }) });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    projectRecord = projectDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Edit project" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  /**
   * The icon's disclosure is not a dialog, but it is the same state: `open`
   * outlived `controlsOffered`, so a read that offered `icon.upload` again put
   * a file picker on screen under a trigger nobody pressed.
   */
  it("does not reopen the icon disclosure when a later read offers icon.upload again", async () => {
    const user = userEvent.setup();
    const { client } = workspace();
    await screen.findByRole("heading", { name: PROJECT_NAME });

    await user.click(await screen.findByRole("button", { name: "Project icon" }));
    expect(screen.getByLabelText("Replace the project icon")).toBeInTheDocument();

    /* Both of the disclosure's actions: it is offered while *either* is live,
       and the project's icon can still be deleted when a new one may not be
       uploaded. `icon.delete` lives on the icon record, not on the project's
       own action map. */
    projectRecord = projectDetail({
      allowed_actions: projectActions({ "icon.upload": unauthorized() }),
      icon: iconDetail({ allowed_actions: { "icon.delete": unauthorized() } }),
    });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Project icon" })).toBeNull());

    projectRecord = projectDetail();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Project icon" })).not.toBeNull());
    expect(screen.queryByLabelText("Replace the project icon")).toBeNull();
  });
});

/* ========================================================================== */
/* The documents surfaces — forward guards                                      */
/* ========================================================================== */

describe("The documents tab (forward guards — shipped in W6's own rounds)", () => {
  it("does not reopen the upload dialog when a later read offers document.create again", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <ProjectDocuments projectId={PROJECT} />,
      `/projects/${PROJECT}/documents`,
    );
    await screen.findByText("Statement of work");

    await user.click(screen.getByRole("button", { name: "New document" }));
    await screen.findByRole("dialog");

    documents = documentList({ allowed_actions: collectionActions({ "document.create": unauthorizedDoc() }) });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    documents = documentList();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "New document" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the decision dialog when a later read offers revision.approve again", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await screen.findByRole("button", { name: "Approve" });

    await user.click(screen.getByRole("button", { name: "Approve" }));
    await screen.findByRole("button", { name: "Record approval" });

    const withdrawn = revisionList();
    revisions = revisionList({
      items: withdrawn.items.map((item, index) =>
        index === 0
          ? { ...item, allowed_actions: { ...item.allowed_actions, "revision.approve": unauthorizedDoc() } }
          : item,
      ),
    });
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Record approval" })).toBeNull());

    revisions = revisionList();
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).not.toBeNull());
    expect(screen.queryByRole("button", { name: "Record approval" })).toBeNull();
  });
});
