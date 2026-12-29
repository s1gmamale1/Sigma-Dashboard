/**
 * W6 UI — write identity, review round 6: a notice excluded on a *selection*
 * is excluded for a dialog nobody can see.
 *
 * Every panel notice in this area leaves a write's outcome out while the dialog
 * that owns it is open, so the sentence is not said twice. Round 6's finding is
 * about *what that exclusion is keyed on*. The Milestones panel excluded the
 * editor's patch on `editingId === null` — the selection — while the editor is
 * drawn from `canEdit`, the row's **live** `milestone.update`. A refetch that
 * withdraws the edit closes the editor and leaves the selection behind, so the
 * exclusion stayed on for a dialog that had gone: fail milestone 51's save,
 * press Try again, let that 503's own refetch withdraw the edit, and the second
 * failure was filed and drawn nowhere. Neither the panel nor the shell said a
 * word, and the milestone was still on screen.
 *
 * The same shape, swept across the area: a create whose only notice lived
 * inside an always-mounted dialog (milestones, the board, the portfolio), the
 * project editor, the document record's three dialogs behind `held`, and the
 * icon panel's disclosure, which an authority withdrawal or the compact shell
 * hides together with the notice inside it. Each gate is now the expression the
 * dialog is *drawn* with, named once and passed to both.
 *
 * Every case here was run against `61847a6` with the fixed sources restored
 * from that commit; which were red there and which are forward guards is in the
 * round's receipt.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here, and `matchMedia`
 * below is the hook's answer rather than a measured viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { DocumentRecord } from "../components/delivery/documents";
import { ProjectMilestones, ProjectPortfolio, ProjectWorkspace } from "../components/delivery/project";
import { WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectActions,
  projectDetail,
  projectList,
  taskList,
  unauthorized,
} from "./deliveryFixtures";
import { documentMeta, documentRead, revisionList } from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const PROJECT_NAME = "Academy Platform";
/** The milestone the editor cases save. */
const MILESTONE = 51;
const MILESTONE_TITLE = "Attendance rebuild";
/** What the panel calls that milestone's save — the project *and* the row. */
const MILESTONE_LABEL = `${PROJECT_NAME} — ${MILESTONE_TITLE}`;
/** A card on the board, so the board is known to have loaded. */
const CARD_TITLE = "Weekly summary export";
/** The document record the held-window case is on. */
const DOCUMENT = 41;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

const notFound = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });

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
/** The documents vocabulary's row for the same answer (§11). */
const DOCUMENT_BUSY = /document was busy/;

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
/** The milestone list as the next read will answer it. */
let milestoneRows = milestoneList();
/** The project record as the next read will answer it. */
let projectRecord = projectDetail();
/** The portfolio as the next read will answer it. */
let projects = projectList();
/** The document record as the next read will answer it. */
let documentRecord = documentRead();
/** When set, the document record read is held instead of answered. */
let holdDocumentRead: (() => Promise<Response>) | null = null;
let answerWrite: (path: string, method: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(path, method);
  if (/\/projects\/\d+\/documents\/\d+\/revisions$/.test(path)) return json(200, envelope(revisionList()));
  if (/\/projects\/\d+\/documents\/\d+$/.test(path)) {
    if (holdDocumentRead) return holdDocumentRead();
    return json(200, envelope(documentRecord, documentMeta()), { ETag: `"${documentRecord.version}"` });
  }
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(taskList()), { ETag: '"6"' });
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
  milestoneRows = milestoneList();
  projectRecord = projectDetail();
  projects = projectList();
  documentRecord = documentRead();
  holdDocumentRead = null;
  answerWrite = () => busy();
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia(1440);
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

/** The workspace shell on its real route, so `:projectId` is parsed. */
function mountWorkspace() {
  return mount(
    <Routes>
      <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
        <Route index element={null} />
      </Route>
    </Routes>,
    `/projects/${PROJECT}`,
  );
}

/** The panel notice a sentence ended up on, with its own entries. */
function noticeHolding(text: HTMLElement, host = ".delivery-notice"): HTMLElement {
  const found = text.closest(host);
  if (found === null) throw new Error(`the sentence is not on a ${host}`);
  return found as HTMLElement;
}

/* ========================================================================== */
/* G6 — the milestones panel                                                   */
/* ========================================================================== */

describe("G6 — a milestone dialog's outcome survives the dialog closing on its own", () => {
  const milestones = () => mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);

  /**
   * The round's finding, verbatim: fail 51's save, press Try again, answer 503
   * again, and let the refetch that answer sets off withdraw `milestone.update`.
   * The editor closes — on `canEdit`, the live action — while `editingId` is
   * still 51, so an exclusion keyed on `editingId === null` kept the panel
   * silent about a save that had now failed twice.
   */
  it("keeps a failed save on the panel, named, once a refetch withdraws the edit", async () => {
    const user = userEvent.setup();
    milestones();
    await screen.findByText(MILESTONE_TITLE);

    const card = screen.getByRole("article", { name: MILESTONE_TITLE });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog", { name: "Edit milestone" });
    await user.click(within(editor).getByRole("button", { name: "Save milestone" }));
    await within(editor).findByText(UNCONFIRMED);
    expect(writesSent()).toHaveLength(1);

    /* The list as the retry's own refetch will answer it: 51 is still there,
       with the edit withdrawn — handed to someone else, or a demotion. That is
       what closes the editor, and `editingId` stays 51. */
    milestoneRows = milestoneList({
      items: milestoneList().items.map((row) =>
        row.id === MILESTONE
          ? { ...row, allowed_actions: { ...row.allowed_actions, "milestone.update": unauthorized() } }
          : row,
      ),
    });
    await user.click(within(editor).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // The milestone itself is still on screen; only the edit went.
    expect(screen.getByRole("article", { name: MILESTONE_TITLE })).toBeInTheDocument();
    expect(within(screen.getByRole("article", { name: MILESTONE_TITLE })).queryByRole("button", { name: "Edit" })).toBeNull();

    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    // Named — the project and the row, like every neighbour on this list.
    expect(within(host).getByText(MILESTONE_LABEL)).toBeInTheDocument();
    // The server no longer offers the edit this would re-send: sentence stays, button goes.
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  /**
   * The create is the same dialog's other write, and it used to live *inside*
   * the dialog component — which stays mounted when it closes, so a failure
   * there had no notice left to be drawn by.
   */
  it("keeps a failed create on the panel once a refetch withdraws milestone.create", async () => {
    const user = userEvent.setup();
    milestones();
    await screen.findByText(MILESTONE_TITLE);

    await user.click(screen.getByRole("button", { name: "New milestone" }));
    const dialog = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(dialog).getByLabelText("Title"), "Exam window");
    await user.click(within(dialog).getByRole("button", { name: "Create milestone" }));
    await within(dialog).findByText(UNCONFIRMED);
    expect(writesSent()).toHaveLength(1);

    /* The project record as the retry's refetch will answer it: the create
       withdrawn. The dialog closes on it, with `editingId` still `"new"`. */
    projectRecord = projectDetail({ allowed_actions: projectActions({ "milestone.create": unauthorized() }) });
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    // A create has no row: it is named by the collection it was creating into.
    expect(within(host).getByText(PROJECT_NAME)).toBeInTheDocument();
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
    // And nothing was created off the back of it.
    expect(writesSent()).toHaveLength(2);
  });

  /** One voice: while the editor is open the sentence belongs in it alone. */
  it("says it in the editor, and only there, while the editor is open", async () => {
    const user = userEvent.setup();
    milestones();
    await screen.findByText(MILESTONE_TITLE);

    const card = screen.getByRole("article", { name: MILESTONE_TITLE });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog", { name: "Edit milestone" });
    await user.click(within(editor).getByRole("button", { name: "Save milestone" }));

    await within(editor).findByText(UNCONFIRMED);
    expect(screen.getAllByText(UNCONFIRMED)).toHaveLength(1);
  });
});

/* ========================================================================== */
/* G8 — the board's create                                                     */
/* ========================================================================== */

describe("G8 — a board create's outcome survives its dialog closing", () => {
  /**
   * The board's list carried its patch, submit and both decisions — never the
   * create, whose only notice was inside `CreateTaskDialog`. The compact shell
   * closes that dialog with the retry still out.
   */
  it("keeps a failed create on the board, named, once the compact shell closes the dialog", async () => {
    const user = userEvent.setup();
    const media = installMedia(1440);
    mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    await user.click(screen.getByRole("button", { name: "Add a task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    await user.type(within(dialog).getByLabelText("Title"), "Chase column");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await within(dialog).findByText(UNCONFIRMED);

    const retry = deferred<Response>();
    answerWrite = () => retry.promise;
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    await act(async () => {
      retry.settle(busy());
      await Promise.resolve();
    });

    const host = noticeHolding(await screen.findByText(UNCONFIRMED), ".delivery-work__notice");
    expect(within(host).getByText(PROJECT_NAME)).toBeInTheDocument();
    // A retry is a write, and this shell draws no write control.
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

/* ========================================================================== */
/* The document record — `held`                                                */
/* ========================================================================== */

describe("the document record's dialogs behind a wait of its own making", () => {
  /**
   * The record's notices were excluded on `dialog === null` while each dialog
   * is drawn from `dialog?.kind === … && !held && offered`. `held` is the
   * window after a landed write of this screen's own, for the length of the
   * refetch it set off: press Archive, open Approve on r3 beside it, fail the
   * decision, and when the archive lands the decision dialog is shut by `held`
   * with `dialog` still naming it — so its failure was shown nowhere until the
   * record read came back, which a slow proxy can hold for the whole wait.
   */
  it("keeps a failed decision on the panel while a landed archive holds its dialog shut", async () => {
    const user = userEvent.setup();
    mount(<DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />, `/projects/${PROJECT}/documents/${DOCUMENT}`);
    await screen.findByRole("button", { name: "Archive" });

    const archive = deferred<Response>();
    answerWrite = (path) => (path.endsWith("/archive") ? archive.promise : busy());
    await user.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    // Only the latest revision offers a decision, so this is r3's.
    await user.click(screen.getByRole("button", { name: "Approve" }));
    const dialog = await screen.findByRole("dialog", { name: "Approve r3" });
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));
    await within(dialog).findByText(DOCUMENT_BUSY);
    expect(writesSent()).toHaveLength(2);

    /* The archive lands at version 5. The record read that sets off is held —
       this is the window: the cached record is at 4, the floor is 5, and every
       dialog is shut until the read answers. */
    holdDocumentRead = () => new Promise<Response>(() => {});
    await act(async () => {
      // `POST …/archive` answers a `{ document }` envelope (§5.3), with the
      // `ETag` carrying the version the floor is raised to.
      archive.settle(
        json(
          200,
          envelope({ document: { ...documentRecord, version: 5, archived_at: "2026-12-29T10:00:00+00:00" } }),
          { ETag: '"5"' },
        ),
      );
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // The decision's own failure is still readable, on the panel the dialog was opened from.
    const host = noticeHolding(await screen.findByText(DOCUMENT_BUSY));
    expect(host).toHaveAttribute("role", "status");
  });
});

/* ========================================================================== */
/* The portfolio's create                                                      */
/* ========================================================================== */

describe("the portfolio create's outcome survives its dialog closing", () => {
  /**
   * `CreateProjectDialog` owns its hook and drew its only notice, and the
   * portfolio keeps the component mounted while driving `open` — so a refetch
   * that withdraws `project.create` closed the dialog over a failure nothing
   * else could draw.
   */
  it("keeps a failed create on the screen once a refetch withdraws project.create", async () => {
    const user = userEvent.setup();
    mount(<ProjectPortfolio />, "/projects");
    await screen.findByRole("button", { name: "New project" });

    await user.click(screen.getByRole("button", { name: "New project" }));
    const dialog = await screen.findByRole("dialog", { name: "New project" });
    await user.type(within(dialog).getByLabelText("Name"), "Exam Portal");
    await user.type(within(dialog).getByLabelText("Short name"), "exam-portal");
    await user.click(within(dialog).getByRole("button", { name: "Create project" }));
    await within(dialog).findByText(UNCONFIRMED);

    projects = projectList({ allowed_actions: { "project.create": unauthorized() } });
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    expect(within(host).getByText("New project")).toBeInTheDocument();
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

/* ========================================================================== */
/* The workspace header — the project editor and the icon                      */
/* ========================================================================== */

describe("the workspace header's outcomes survive their surface closing", () => {
  it("keeps a failed project save on the screen once a refetch withdraws project.update", async () => {
    const user = userEvent.setup();
    mountWorkspace();
    await screen.findByRole("button", { name: "Edit project" });

    await user.click(screen.getByRole("button", { name: "Edit project" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    await user.type(within(dialog).getByLabelText("Project name"), " 2");
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await within(dialog).findByText(UNCONFIRMED);

    projectRecord = projectDetail({ allowed_actions: projectActions({ "project.update": unauthorized() }) });
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    expect(within(host).getByText(PROJECT_NAME)).toBeInTheDocument();
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  /**
   * The icon's notice lived inside the disclosure, and the disclosure goes with
   * the shell's write controls: the compact breakpoint took the sentence with
   * the picker, and the retry that was still out had nowhere to report.
   */
  it("keeps a failed icon upload on the screen once the compact shell takes the disclosure", async () => {
    const user = userEvent.setup();
    const media = installMedia(1440);
    mountWorkspace();
    await user.click(await screen.findByRole("button", { name: "Project icon" }));

    const png = new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" });
    await user.upload(screen.getByLabelText("Replace the project icon"), png);
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    await screen.findByText(UNCONFIRMED);

    const retry = deferred<Response>();
    answerWrite = () => retry.promise;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    media.resize(390);
    // The disclosure went with every other write control.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Project icon" })).toBeNull());

    await act(async () => {
      retry.settle(busy());
      await Promise.resolve();
    });

    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    expect(within(host).getByText(`${PROJECT_NAME} — project icon`)).toBeInTheDocument();
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });
});
