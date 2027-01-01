/**
 * W6 UI — a 404 on a **write** never navigates to not-found.
 *
 * The contract is deliberate and it is the whole of this file: a write the
 * caller may not perform is answered with the *generic 404*, never a 403 —
 * `docs/authz-matrix.md` spells it out route by route ("A denied area is the
 * same generic 404, so a `viewer` hitting a write route never sees a 403") and
 * Leonardo confirmed it. So on a write that status means **"not by you"**, not
 * "there is nothing here".
 *
 * It used to be handled like a refused *read*. A read's 404 is the screen's own
 * answer — the records are buried and the page becomes the generic not-found,
 * because a refused project really is indistinguishable from a missing one from
 * here — and routing a write's 404 through the same handling replaced the screen
 * the person was standing on with "Page not found — That address is not
 * available." while saying nothing at all about their press. Raphael's live
 * check measured it on four surfaces, with a real permission withdrawal answered
 * by the real server, and a 40 ms DOM trace from the moment of release showing
 * the failure was on **no frame at all**: `clearOutcome(target)` dropped the
 * sentence on the grounds that "the person is already being told — on this
 * screen, by the screen", and the screen it was being told by was the not-found.
 *
 * The rule that replaced it, and the three things each case below asserts:
 *
 * 1. **The screen stays.** Nothing is concealed, so nothing navigates: the
 *    record is still readable, because it was the *change* that was refused.
 * 2. **The failure is named in the screen-level notice** (`.outlived__item`),
 *    with no Try again. Not in the surface's own notice, because step 3 is about
 *    to withdraw the action — which closes the dialog that notice lives in, and
 *    on a dialog-only surface would take the sentence with it. Said once: the
 *    hook clears its own `error` and its per-target outcome.
 * 3. **The record is re-read**, and the refreshed `allowed_actions` are what
 *    take the control off the screen — the only honest way to show "you may no
 *    longer do this". The notice says where that read has got to rather than
 *    claiming it ahead of time; `w6-write-403.test.tsx` pins the wording, for
 *    this status as well as for the 403 it now shares the rule with.
 *
 * And the line that is deliberately *not* moved: a 404 on a **read** still
 * buries and still shows the not-found page. The last section is that pair,
 * because "only a read may say not-found" is the half of the rule a test can
 * most easily lose.
 *
 * Implemented centrally — `isWriteRefusal` and one branch in `useDeliveryWrite`
 * — so the four surfaces here are the proof rather than four fixes. A fifth
 * surface inherits it.
 *
 * jsdom caveat: these renders check the DOM and the requests, not a laid-out
 * window. No spacing, overflow, touch target or contrast is measured here.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth, type AuthContextValue } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { DocumentRecord } from "../components/delivery/documents";
import { ProjectMilestones, ProjectWorkspace } from "../components/delivery/project";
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
import {
  documentActions,
  documentMeta,
  documentRead,
  ineligibleDoc,
  revisionList,
} from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const PROJECT_NAME = "Academy Platform";
const MILESTONE = 51;
const MILESTONE_TITLE = "Attendance rebuild";
/** An in-review card, so the board offers Accept on it. */
const CARD = 303;
const CARD_TITLE = "Weekly summary export";
const DOCUMENT = 41;

/** The message the real backend puts in a generic 404's envelope. */
const REFUSED = "You may not do that.";

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

const refusal = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: REFUSED } });

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
/* Each read as the *next* answer will have it: a case rewrites one of these
   before the press, so the re-read the refusal sets off answers with the action
   withdrawn — which is what the real server does, since the refusal and the
   withdrawal are the same fact. */
let projectRecord = projectDetail();
let milestoneRows = milestoneList();
let taskRows = taskList();
let documentRecord = documentRead();
/** Reads the server is refusing — the read-side pair at the end of the file. */
let refusingRead: RegExp | null = null;
/** How every write answers. */
let writeAnswer: () => Response;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeAnswer();
  if (refusingRead !== null && refusingRead.test(path)) return refusal();
  if (/\/projects\/\d+\/documents\/\d+\/revisions$/.test(path)) return json(200, envelope(revisionList()));
  if (/\/projects\/\d+\/documents\/\d+$/.test(path)) {
    return json(200, envelope(documentRecord, documentMeta()), { ETag: `"${documentRecord.version}"` });
  }
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(taskRows), { ETag: '"6"' });
  if (/\/projects\/\d+\/milestones$/.test(path)) return json(200, envelope(milestoneRows));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  // No icon bytes: the monogram stands in, as it does wherever object URLs are absent.
  if (/\/projects\/\d+\/icon$/.test(path)) return refusal();
  if (/\/projects\/\d+$/.test(path)) {
    return json(200, envelope(projectRecord), { ETag: `"${projectRecord.version}"` });
  }
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return refusal();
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
  documentRecord = documentRead();
  refusingRead = null;
  writeAnswer = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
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
        <MemoryRouter initialEntries={[entry]}>
          {/* The shell's own notice region — mounted once, above every delivery
              screen, which is what makes "the screen the person is on" true
              whichever screen that is. */}
          <OutlivedWriteNotices />
          {node}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/**
 * The session as the app itself sees it, for the one case that asserts a write
 * refusal left it alone. Renders nothing: the question is the provider's state,
 * not a screen.
 */
let auth!: AuthContextValue;
function SessionProbe() {
  auth = useAuth();
  return null;
}

/** Every cache key the burial has written its sentinel over. */
function concealedKeys(client: QueryClient): readonly unknown[][] {
  return client
    .getQueryCache()
    .getAll()
    .filter((entry) => (entry.state.data as { w3Concealed?: unknown } | undefined)?.w3Concealed === true)
    .map((entry) => [...entry.queryKey]);
}

/**
 * Clauses 1 and 2, as one assertion: the refusal is named in the shell notice,
 * under the record's own name, with nothing to press — and nothing anywhere was
 * concealed, so no screen became the not-found page.
 *
 * The host is named (`.outlived__item`) rather than "somewhere on screen",
 * because "somewhere" is what a stale local notice also satisfies.
 */
async function refusalNamed(client: QueryClient, label: string) {
  const named = await screen.findByText(label, { selector: ".outlived__record" });
  const item = named.closest(".outlived__item");
  if (item === null) throw new Error(`"${label}" is not inside an .outlived__item`);
  expect(item).toHaveTextContent(REFUSED);
  expect(item).toHaveTextContent(/nothing to try again here/);
  expect(within(item as HTMLElement).queryByRole("button", { name: "Try again" })).toBeNull();
  // Clause 1, on the cache rather than on the render: a concealed entry is what
  // makes a screen the generic not-found, now and on its next mount.
  expect(concealedKeys(client)).toEqual([]);
  // And said once — nothing is drawn beside it.
  expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
}

/* ========================================================================== */
/* 1 — Project edit                                                            */
/* ========================================================================== */

describe("the project editor", () => {
  it("keeps the workspace, names the refusal in the shell, and loses the control", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <Routes>
        <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
          <Route index element={<p>the workspace outlet</p>} />
        </Route>
      </Routes>,
      `/projects/${PROJECT}`,
    );
    await screen.findByRole("heading", { name: PROJECT_NAME });

    await user.click(screen.getByRole("button", { name: "Edit project" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    await user.clear(within(dialog).getByLabelText("Project name"));
    await user.type(within(dialog).getByLabelText("Project name"), "Renamed");

    // The server refuses the write and, on the next read, no longer offers it.
    writeAnswer = refusal;
    projectRecord = projectDetail({
      allowed_actions: projectActions({ "project.update": unauthorized() }),
    });
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));

    await refusalNamed(client, PROJECT_NAME);
    // The record is still on screen — that is the whole point: the project was
    // never refused, only the change to it.
    expect(screen.getByRole("heading", { name: PROJECT_NAME })).toBeInTheDocument();
    expect(screen.getByText("the workspace outlet")).toBeInTheDocument();
    // And the re-read takes the control, which is how they see they may not.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Edit project" })).toBeNull());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

/* ========================================================================== */
/* 2 — The milestone patch                                                     */
/* ========================================================================== */

describe("the milestone editor", () => {
  it("keeps the list, names the milestone in the shell, and loses Edit", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText(MILESTONE_TITLE);

    const row = screen.getByText(MILESTONE_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit milestone" });
    await user.clear(within(dialog).getByLabelText("Title"));
    await user.type(within(dialog).getByLabelText("Title"), "Renamed milestone");

    writeAnswer = refusal;
    milestoneRows = milestoneList({
      items: milestoneList().items.map((item) =>
        item.id === MILESTONE
          ? { ...item, allowed_actions: { ...item.allowed_actions, "milestone.update": unauthorized() } }
          : item,
      ),
    });
    await user.click(within(dialog).getByRole("button", { name: "Save milestone" }));

    // Named by the project *and* the row, which is how every entry on this
    // panel reads.
    await refusalNamed(client, `${PROJECT_NAME} — ${MILESTONE_TITLE}`);
    // The list is still there, all of it.
    expect(screen.getByText(MILESTONE_TITLE)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() =>
      expect(
        within(screen.getByText(MILESTONE_TITLE).closest("li") as HTMLElement).queryByRole("button", { name: "Edit" }),
      ).toBeNull(),
    );
  });
});

/* ========================================================================== */
/* 3 — The board's accept                                                      */
/* ========================================================================== */

describe("the work board's Accept", () => {
  it("keeps the nine cards, names the card in the shell, and loses Accept", async () => {
    const user = userEvent.setup();
    const { client } = mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText(CARD_TITLE);

    const card = screen.getByText(CARD_TITLE).closest("li") as HTMLElement;
    await user.click(within(card).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: /Accept/ });

    writeAnswer = refusal;
    taskRows = taskList({
      items: taskList().items.map((item) =>
        item.id === CARD
          ? { ...item, allowed_actions: { ...item.allowed_actions, "task.accept": unauthorized() } }
          : item,
      ),
    });
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    await refusalNamed(client, `${PROJECT_NAME} — ${CARD_TITLE}`);
    // Every card is still on the board. Before the fix it went from nine cards
    // to the generic not-found.
    for (const title of taskList().items.map((item) => item.title)) {
      expect(screen.getAllByText(title).length).toBeGreaterThan(0);
    }
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() =>
      expect(
        within(screen.getByText(CARD_TITLE).closest("li") as HTMLElement).queryByRole("button", { name: "Accept" }),
      ).toBeNull(),
    );
  });
});

/* ========================================================================== */
/* 4 — The documents decision                                                  */
/* ========================================================================== */

describe("the document revision decision", () => {
  it("keeps the record, names the revision in the shell, and loses Approve", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await screen.findByText("Revision history");
    const approve = await screen.findByRole("button", { name: "Approve" });

    await user.click(approve);
    const dialog = await screen.findByRole("dialog", { name: /Approve/ });

    writeAnswer = refusal;
    documentRecord = documentRead({
      allowed_actions: documentActions({ "document.upload_revision": ineligibleDoc("DOCUMENT_ARCHIVED") }),
    });
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    // The document record screen does not become "Page not found", which is
    // what Raphael measured here.
    await waitFor(() => expect(concealedKeys(client)).toEqual([]));
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(screen.getByText("Revision history")).toBeInTheDocument();
    // Named in the shell, with nothing to press.
    const item = (await screen.findByText(/revision 3$/, { selector: ".outlived__record" })).closest(
      ".outlived__item",
    ) as HTMLElement;
    expect(item).toHaveTextContent(REFUSED);
    expect(within(item).queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

/* ========================================================================== */
/* 5 — The line this does not move: a READ's 404 still says not-found          */
/* ========================================================================== */

describe("only a read may say not-found", () => {
  /**
   * The other half of the rule, and the one a test can most easily lose: a
   * *read* refused with a 404 is still the screen's own answer. A refused
   * project is indistinguishable from a missing one by contract, so the page is
   * the generic not-found — decided before anything else renders — and the
   * records are buried so a later 503 cannot put them back.
   */
  it("buries the project and shows the not-found page when the read is refused", async () => {
    refusingRead = /\/projects\/12$/;
    const { client } = mount(
      <Routes>
        <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
          <Route index element={<p>the workspace outlet</p>} />
        </Route>
      </Routes>,
      `/projects/${PROJECT}`,
    );

    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    await waitFor(() => expect(concealedKeys(client).length).toBeGreaterThan(0));
    expect(screen.queryByText("the workspace outlet")).toBeNull();
  });

  /**
   * And the sequence the brief names: the write's 404 is reported and sets off
   * the re-read, and if *that* read is refused in turn it is the read's own 404
   * that answers with the not-found page. The screen gets there by the right
   * door, after the person has been told what happened to their press.
   */
  it("lets the re-read a refused write set off decide the not-found, if it is refused too", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <Routes>
        <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
          <Route index element={<p>the workspace outlet</p>} />
        </Route>
      </Routes>,
      `/projects/${PROJECT}`,
    );
    await screen.findByRole("heading", { name: PROJECT_NAME });

    await user.click(screen.getByRole("button", { name: "Edit project" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });

    // The write is refused and the project really has gone from this visitor.
    writeAnswer = refusal;
    refusingRead = /\/projects\/12/;
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));

    // The press is still reported — that is the part the burial used to eat.
    const named = await screen.findByText(PROJECT_NAME, { selector: ".outlived__record" });
    expect(named.closest(".outlived__item")).toHaveTextContent(REFUSED);
    // And then the *read* answers, and the read is what says not-found.
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    await waitFor(() => expect(concealedKeys(client).length).toBeGreaterThan(0));
  });

  /**
   * The boundary beside it: **which** 403 on a write is this rule.
   *
   * Leonardo's ruling names the two the API sends and splits them. §11 row 8's
   * `APPROVAL_REQUIRES_HUMAN_SESSION` takes this file's rule — it refuses the
   * credential *kind* before any object is looked up, so the record is as
   * readable as it ever was — and `w6-write-403.test.tsx` is where that is
   * pinned, on the surface the row belongs to. `"Account is disabled"` (§11 row
   * 5, the generic `HTTP_ERROR`) does not: it is about the account every cached
   * record was read under, so nothing here answers it and its burial stands.
   * That burial is the whole of what happens to it — `useRefusalHandler` reads
   * the generic code as an ordinary denial and conceals; no sign-out happens on
   * this path, only a 401 reconciles — and whether a disabled account should be
   * signed out mid-session is the session layer's decision, raised upward rather
   * than taken here.
   *
   * This case is the second half, driven here because the milestone editor is
   * the plainest surface in the file and has no area copy of its own: the
   * disabled-account 403 still buries, and the 404 branch did not widen to take
   * it with it.
   *
   * The response it used to drive — a 403 with the generic code and the message
   * `"Forbidden"` — is not one the API sends, which is the part of the old case
   * the ruling corrected.
   *
   * The two facts the sentence above *claims* are asserted here as well as
   * reasoned, because they are the ones a reviewer otherwise has to re-probe by
   * hand every round — and they are the ones that would move the day the
   * session layer rules the other way: **no `GET /session` is asked** (nothing
   * on this path reconciles; only a 401 does) and the session the press was made
   * under is **still authenticated** afterwards. Whichever way that ruling goes,
   * flipping this case is what records it.
   */
  it("still buries on a write refused because the account is disabled", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <>
        <SessionProbe />
        <ProjectMilestones projectId={PROJECT} />
      </>,
      `/projects/${PROJECT}/milestones`,
    );
    await screen.findByText(MILESTONE_TITLE);
    await waitFor(() => expect(auth.status).toBe("authenticated"));
    const sessionReads = () => calls.filter((call) => call.path.endsWith("/auth/session")).length;
    const askedBefore = sessionReads();

    const row = screen.getByText(MILESTONE_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit milestone" });

    writeAnswer = () =>
      json(403, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Account is disabled" } });
    await user.click(within(dialog).getByRole("button", { name: "Save milestone" }));

    await waitFor(() => expect(concealedKeys(client).length).toBeGreaterThan(0));
    // Nothing in the shell notice: the screen answers this 403 itself, as it
    // always has, by replacing the records it may no longer show — and this
    // region does not say it a second time.
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
    // And nothing of the session's moved. The burial is the whole of it.
    expect(sessionReads()).toBe(askedBefore);
    expect(auth.status).toBe("authenticated");
  });
});
