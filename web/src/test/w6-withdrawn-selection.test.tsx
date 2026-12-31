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
 * ## The second section: a refused read is an answer too
 *
 * The predicate's middle term — "the read behind the selection has not answered"
 * — was written as `query.data === undefined`, and that is two facts rather than
 * one: a read in flight, and a read the server **refused**. A 403/404 buries the
 * records and withholds `data` exactly as a pending read does, so the loading
 * term was swallowing the refusal and the dialog came back by that door instead.
 * Those cases are at the end of this file, with the two boundary cases that say
 * what is deliberately *not* a withdrawal (a read still out, and a read that
 * answered 5xx). See `readAnswered`.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here, and `matchMedia`
 * is the hook's answer rather than a measured viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

/**
 * The reads the server is **refusing** right now, for the concealment section at
 * the end of this file.
 *
 * A 404, which is what a 403 looks like to this app by contract — a refused
 * object and a missing one are indistinguishable — and what buries every cached
 * record in the refusal's scope (`conceal`, `w3Api`). The screen a burial leaves
 * is the generic not-found or the area's own refusal sentence; what those cases
 * are about is whether the *selection* behind the closed dialog survived it.
 */
let refusing: RegExp | null = null;
/** The same read answered as a 5xx: settled, but nothing refused, nothing buried. */
let failing: RegExp | null = null;
/**
 * A read held open by the test — what "has not answered yet" means here.
 *
 * Only a read whose **key** changes can be without `data` while it is in flight
 * (a refetch keeps the previous answer on screen), so the case that uses this
 * moves a filter and holds the new key's request.
 */
let holding: { match: RegExp; gate: Promise<void> } | null = null;
/** What a write answers. See the `method !== "GET"` branch below. */
let writeAnswer: () => Response;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  // Almost no case here presses a write: this file is about what a *read* does
  // to an open dialog, so a write that went out would be a defect of its own
  // and the default answer makes it visible. The reviews-selection pair at the
  // end is the exception — "a decision of this person's own" is only
  // expressible by one landing — and it sets `writeAnswer` for itself.
  if (method !== "GET") return writeAnswer();
  if (holding !== null && holding.match.test(path)) await holding.gate;
  if (refusing !== null && refusing.test(path)) return notFound();
  if (failing !== null && failing.test(path)) {
    return json(503, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Unavailable" } });
  }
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
  refusing = null;
  failing = null;
  holding = null;
  writeAnswer = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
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
/* The reviews queue — `selectedTaskId`                                        */
/* ========================================================================== */

/**
 * The selection *behind* the dialog, which this queue fills by itself.
 *
 * The detail panel is a column of the screen, so an empty one is a column of
 * nothing: the oldest review is selected as soon as a page answers, and a
 * selection the page no longer holds falls to the new first row. That is the
 * queue-working flow — accept a review, the row leaves, the next one is already
 * in front of you.
 *
 * It is the wrong answer for a **withdrawal**. `/reviews` returns only tasks in
 * projects where the caller resolves to admin or manager
 * (`docs/authz-matrix.md`), so a demotion takes every one of that project's rows
 * out of the queue at once — and the panel walked the person onto a *different*
 * project's review, with its own live Accept, as if they had chosen it.
 * Raphael's live check watched exactly that (`E2E task — review the queue
 * layout` → `E2E task — awaiting review A`).
 *
 * The two cases below are that pair: a row that *left* clears the panel and
 * leaves it clear, while a row this person **decided** still hands them the next
 * review. Which of the two it was is the only thing that tells them apart, so it
 * is the only thing the queue records.
 */
describe("The reviews queue clears a withdrawn selection", () => {
  const queue = () => mount(<ReviewsQueue />, "/reviews");
  /** The panel's own region — always mounted; empty, it says what to do. */
  const panel = () => screen.getByRole("region", { name: "Selected review" });
  /** Is a review being shown in it? */
  const showing = () => panel().querySelector("h2.d-card__title") !== null;
  /** Project 18's row alone: what a demotion on project 12 leaves behind. */
  const onlyOtherProject = () => reviewList({ items: [reviewList().items[1]] });

  it("empties the panel when a demotion takes the selected row out of the queue", async () => {
    const { client } = queue();
    // The queue selects the oldest review for them; the panel is showing it.
    await waitFor(() => expect(showing()).toBe(true));
    expect(within(panel()).getByText(CARD_TITLE)).toBeInTheDocument();

    // The demotion: project 12's rows are gone from the queue and project 18's
    // stay. Nothing was refused — this is a 200 with a shorter list.
    reviews = onlyOtherProject();
    await refetch(client);

    await waitFor(() => expect(showing()).toBe(false));
    // And it stays empty: the next read is not an invitation to choose for them.
    await refetch(client);
    expect(showing()).toBe(false);
    // Specifically not the other project's review, which is what it walked to —
    // nothing of it is in the panel, and its Accept is not under the cursor.
    expect(within(panel()).queryByText("Guardian login")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Accept$/ })).toBeNull();
    // The panel says what to do instead of standing blank.
    expect(within(panel()).getByText(/Choose a review from the queue/)).toBeInTheDocument();
    // The row is still listed — it was the *selection* that was withdrawn, not
    // the queue — so they can choose it themselves, and that ends the hold.
    await userEvent.setup().click(screen.getByRole("button", { name: /Guardian login/ }));
    await waitFor(() => expect(showing()).toBe(true));
  });

  it("still hands them the next review when their own decision drained the row", async () => {
    const user = userEvent.setup();
    queue();
    await waitFor(() => expect(showing()).toBe(true));
    expect(within(panel()).getByText(CARD_TITLE)).toBeInTheDocument();

    // Their own Accept lands, and the refetch it sets off answers with the row
    // gone — the same shorter list as the case above, by a different cause.
    writeAnswer = () => json(200, envelope(taskRows.items[0]), { ETag: '"7"' });
    reviews = onlyOtherProject();
    await user.click(within(panel()).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    // The panel moves on to the review that is now oldest, as it always has.
    await waitFor(() => expect(within(panel()).queryByText("Guardian login")).not.toBeNull());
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

/* ========================================================================== */
/* A refused read is an answer — the other door the dialog came back through    */
/* ========================================================================== */

/**
 * The same defect, arriving as a **concealment** rather than as a narrower
 * `allowed_actions`.
 *
 * Every predicate above is "nothing is selected, **or** the read has not
 * answered, **or** the action is live", and the middle term was written as
 * `query.data === undefined`. An absent `data` is two facts: a read in flight,
 * and a read the server *refused*. A 403/404 over the object (or a session-wide
 * 401) buries every cached record in its scope and withholds `data` from the
 * page exactly as a pending read does — so the loading term was swallowing the
 * refusal, which is the strongest withdrawal there is. The screen is the generic
 * not-found, the records are gone, and the selection stayed: the next read to
 * answer authorized — the retry the unavailable state offers, a tab return, the
 * refetch a failed write sets off — put the dialog back, seeded, over records
 * the visitor had just been told they may not see.
 *
 * Each case is the same four steps, through the surface's own route:
 *
 *   1. open the dialog on a live action,
 *   2. let the read behind it be **refused** — the dialog closes with the
 *      records,
 *   3. let the next read answer authorized,
 *   4. assert the dialog is still closed while the control that opens it is
 *      back, so the person can reopen it deliberately.
 *
 * `readAnswered` is that middle term named once. It reads `concealed` rather
 * than `denied`, because `denied` is only "the refusal is the server's *latest*
 * word" — a 503 arriving after it takes `denied` away while the records stay
 * buried.
 *
 * The two boundary cases at the end are the other half of the claim, and they
 * are forward guards rather than red-then-green: a read that genuinely has not
 * answered, and one that answered with a 5xx, must both leave the selection
 * alone. The first is what two pinned route-change contracts are about
 * (`w6-identity-review1` finding 2, G7); the second is a deliberate line —
 * nothing was refused and nothing was buried there, so there is no withdrawal
 * to honour, and the person's own Retry is what asks again.
 */
describe("A read the server refused is an answer, not a wait", () => {
  /** What the project's own reads are, as one pattern: the burial's scope. */
  const PROJECT_MILESTONES = /\/projects\/\d+\/milestones$/;
  const PROJECT_TASKS = /\/projects\/\d+\/tasks$/;
  const PROJECT_RECORD = /\/projects\/\d+$/;
  const TASK_RECORD = /\/projects\/\d+\/tasks\/\d+$/;

  it("does not reopen the milestone editor after the list is refused and then allowed", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText(MILESTONE_TITLE);

    const card = () => screen.getByRole("article", { name: MILESTONE_TITLE });
    await user.click(within(card()).getByRole("button", { name: "Edit" }));
    await screen.findByRole("dialog", { name: "Edit milestone" });

    // Refused: the rows are buried and the row behind the dialog is gone.
    refusing = PROJECT_MILESTONES;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // And allowed again — the Edit button comes back; the dialog must not.
    refusing = null;
    await refetch(client);
    await waitFor(() => expect(within(card()).queryByRole("button", { name: "Edit" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();

    await user.click(within(card()).getByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("dialog", { name: "Edit milestone" })).toBeInTheDocument();
  });

  it("does not reopen the milestone create form after the project record is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText(MILESTONE_TITLE);

    await user.click(screen.getByRole("button", { name: "New milestone" }));
    await screen.findByRole("dialog", { name: "New milestone" });

    /* `milestone.create` is read off the **project** record, so that is the read
       whose refusal withdraws it — a different branch of `selectionOffered`. */
    refusing = PROJECT_RECORD;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "New milestone" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the board's Accept confirmation after the board is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    await user.click(within(cardRow(CARD_TITLE)).getByRole("button", { name: "Accept" }));
    await screen.findByRole("dialog", { name: /Accept/ });

    refusing = PROJECT_TASKS;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(within(cardRow(CARD_TITLE)).queryByRole("button", { name: "Accept" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the new-task dialog after the project record is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    await user.click(screen.getByRole("button", { name: "Add a task" }));
    await screen.findByRole("dialog", { name: "New task" });

    // `task.create` is the project's action, so `projectAnswered` is the term.
    refusing = PROJECT_RECORD;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Add a task" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the task record's Accept confirmation after the record is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<TaskRecord projectId={PROJECT} taskId={TASK} />, `/projects/${PROJECT}/work/${TASK}`);
    await screen.findByRole("heading", { name: new RegExp(TASK_TITLE) });

    await user.click(screen.getByRole("button", { name: "Accept" }));
    await screen.findByRole("dialog", { name: /Accept/ });

    refusing = TASK_RECORD;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Accept" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the queue's Accept confirmation after the queue is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ReviewsQueue />, "/reviews");
    await screen.findByRole("button", { name: /^Accept$/ });

    await user.click(screen.getByRole("button", { name: /^Accept$/ }));
    await screen.findByRole("dialog", { name: /Accept/ });

    refusing = /\/reviews$/;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Accept$/ })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the scope editor's reason dialog after the task list is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />, `/projects/${PROJECT}`);
    await screen.findByText(SCOPE_TASK_TITLE);

    await user.click(within(cardRow(SCOPE_TASK_TITLE)).getByRole("button", { name: "Commit to scope" }));
    await screen.findByRole("dialog");

    refusing = PROJECT_TASKS;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() =>
      expect(within(cardRow(SCOPE_TASK_TITLE)).queryByRole("button", { name: "Commit to scope" })).not.toBeNull(),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the baseline dialog after the project record is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ScopeEditor projectId={PROJECT} progress={progressOut()} />, `/projects/${PROJECT}`);
    await screen.findByText(SCOPE_TASK_TITLE);

    await user.click(screen.getByRole("button", { name: "Set baseline" }));
    await screen.findByRole("dialog");

    refusing = PROJECT_RECORD;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Set baseline" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not reopen the portfolio's create dialog after the list is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectPortfolio />, "/projects");
    await screen.findByText(PROJECT_NAME);

    await user.click(screen.getByRole("button", { name: "New project" }));
    await screen.findByRole("dialog", { name: "New project" });

    /* The portfolio is the one read with no project to scope a burial to: a
       refused `GET /projects` buries the whole delivery namespace. */
    refusing = /\/projects$/;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "New project" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  /**
   * The workspace shell answers a refused project with the generic not-found —
   * decided before anything else renders — so here the person is looking at
   * "page not found" with `editing` still `true` behind it.
   */
  it("does not reopen the project editor after the project record is refused", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <Routes>
        <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
          <Route index element={null} />
        </Route>
      </Routes>,
      `/projects/${PROJECT}`,
    );
    await screen.findByRole("heading", { name: PROJECT_NAME });

    await user.click(screen.getByRole("button", { name: "Edit project" }));
    await screen.findByRole("dialog", { name: "Edit project" });

    refusing = PROJECT_RECORD;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    refusing = null;
    await refetch(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Edit project" })).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  /* ------------------------------------------------------------------------ */
  /* The boundary: what is *not* a withdrawal                                   */
  /* ------------------------------------------------------------------------ */

  /**
   * A read that genuinely has not answered leaves the selection where it is.
   *
   * This is the term the fix had to keep: a refetch holds its previous answer,
   * so the only way to be without `data` while a request is out is for the
   * **key** to change — a filter here, a `:projectId` on the screens one
   * component serves. Clearing there is what closed the dialogs two contracts
   * pin open across a route change.
   *
   * The dialog is not *drawn* while the new key is in flight — there is no
   * `project.create` to be live, which is the render half this file's other
   * cases rely on — so what the selection surviving looks like is the dialog
   * coming back when the held read answers, with nothing pressed in between.
   */
  it("brings the create dialog back when a held filter read answers", async () => {
    const user = userEvent.setup();
    mount(<ProjectPortfolio />, "/projects");
    await screen.findByText(PROJECT_NAME);

    await user.click(screen.getByRole("button", { name: "New project" }));
    await screen.findByRole("dialog", { name: "New project" });

    // A new query key, and its request held open: `data` is undefined, and no
    // `allowed_actions` with it.
    let release!: () => void;
    holding = {
      match: /\/projects$/,
      gate: new Promise<void>((resolve) => {
        release = resolve;
      }),
    };
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "active" } });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    holding = null;
    await act(async () => {
      release();
      await Promise.resolve();
    });

    expect(await screen.findByRole("dialog", { name: "New project" })).toBeInTheDocument();
  });

  /**
   * And a read that answered with a 5xx is not a withdrawal either: nothing was
   * refused and nothing was buried, the server has taken no authority back, and
   * the screen offers a Retry the person presses themselves. So the selection
   * stands, and the dialog returns when the read recovers.
   *
   * This is the deliberate line rather than a proof of a defect — `readAnswered`
   * asks `concealed`, not "did this read error" — and it is the one open
   * question in this round: a settled-but-unavailable read is neither a refusal
   * nor a wait, and treating it as a withdrawal would also be defensible.
   */
  it("brings the create dialog back when a failed filter read recovers", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectPortfolio />, "/projects");
    await screen.findByText(PROJECT_NAME);

    await user.click(screen.getByRole("button", { name: "New project" }));
    await screen.findByRole("dialog", { name: "New project" });

    failing = /\/projects$/;
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "active" } });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    failing = null;
    await refetch(client);

    expect(await screen.findByRole("dialog", { name: "New project" })).toBeInTheDocument();
  });
});
