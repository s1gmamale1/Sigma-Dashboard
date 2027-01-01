/**
 * W6 UI — the two 403s a delivery **write** can be answered with, and the one
 * claim the refusal notice may not make early.
 *
 * Leonardo's ruling, and the whole of this file. The API sends exactly two 403s
 * on a write, and they are about different things:
 *
 * - **`APPROVAL_REQUIRES_HUMAN_SESSION`** (§11 row 8, §5.5) is about the write.
 *   `require_human_session` raises it on the decision route *before any object
 *   is looked up*, so it refuses the credential **kind** and says nothing at all
 *   about the document — which is why a bearer-holding project manager and a
 *   bearer-holding stranger get the identical answer. It therefore takes the
 *   same rule the generic write 404 took in `w6-write-404.test.tsx`: the screen
 *   stays, nothing is buried, nothing navigates, and the named refusal is said
 *   in the shell's `.outlived__item` with its §11 sentence and no Try again.
 *   It had half of that already — the documents tab opted out of the burial
 *   through `conceals` — and the half it was missing is the half that matters:
 *   the sentence lived inside the dialog that the re-read's withdrawal closes.
 * - **`"Account is disabled"`** (§11 row 5, the generic `HTTP_ERROR`) is about
 *   the *account* every cached record was read under, not about this write, so
 *   nothing here answers it a second time. What that leaves it with, stated as
 *   it behaves rather than as the brief described it: `useRefusalHandler` reads
 *   the generic code as an ordinary denial and **conceals**, so the burial
 *   stands and the screen answers with the generic not-found. No sign-out
 *   happens on this path — only a 401 reconciles the session — and whether a
 *   disabled account should be signed out mid-session is a session-layer
 *   decision, raised upward rather than taken here.
 *
 * A **read's** 403 is untouched by either — `w6-documents-states.test.tsx` rows
 * 5, 6 and 8 keep it.
 *
 * The third and fourth sections are the claim: the refusal notice ends by
 * telling the person the controls beside it are current, which is only true once
 * the re-read the refusal set off has *answered*. Section 3 is the wait — it used
 * to be said the instant the refusal arrived, over a screen still drawing the
 * control that had just been refused. Section 4 is the other half: settling is
 * not answering, so a read that came back 503, or one the browser paused
 * offline, leaves that same screen drawing that same control and gets its own
 * sentence. Both are pinned for **both** statuses, because the sentence belongs
 * to the rule rather than to either one.
 *
 * Implemented centrally in `isWriteRefusal` and the one refusal branch of
 * `useDeliveryWrite`, so these surfaces are the proof rather than the fix.
 *
 * jsdom caveat: these renders check the DOM and the requests, not a laid-out
 * window. No spacing, overflow, touch target or contrast is measured here.
 */
import { QueryClient, QueryClientProvider, onlineManager } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { DocumentRecord } from "../components/delivery/documents";
import { ProjectMilestones } from "../components/delivery/project";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  taskList,
} from "./deliveryFixtures";
import { documentMeta, documentRead, revisionList, unauthorizedDoc } from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const DOCUMENT = 41;
/** As `revisionTarget` resolves it, with the row in hand, as the request goes out. */
const REVISION_LABEL = "Statement of work revision 3";
const MILESTONE_TITLE = "Attendance rebuild";

/** §11 row 8's own sentence, from `documents/copy.ts` — the one that explains it. */
const HUMAN_SESSION = /A decision on a revision has to come from a signed-in browser session/;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** §11 row 8: the only coded 403 in the contract. */
const humanSession = () =>
  json(403, {
    data: null,
    meta: {},
    error: { code: "APPROVAL_REQUIRES_HUMAN_SESSION", message: "Human session required" },
  });

/** §11 row 5: the generic 403 `auth.py` raises for a disabled account. */
const accountDisabled = () =>
  json(403, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Account is disabled" } });

/** The generic 404 every authority-refused write carries. */
const REFUSED = "You may not do that.";
const notByYou = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: REFUSED } });

let calls: { path: string; method: string }[] = [];
/** How every write answers. */
let writeAnswer: () => Response;
/* The history as the *next* read will have it: a case rewrites it before the
   press, so the re-read the refusal sets off answers with the action withdrawn,
   which is what the real server does. */
let historyAnswer = revisionList();
/**
 * Holds the document re-read open, so a test can read the notice *while* the
 * read the refusal set off is still in flight. Installed only after the first
 * read has answered, or the screen would never render at all.
 */
let heldRead: { gate: Promise<void>; release: () => void; documentId: number } | null = null;
/**
 * How the record read answers once a case has rewritten it.
 *
 * The read a refusal sets off is a read like any other, so it may fail like
 * one — and the notice's closing sentence is a claim about the controls that
 * read was supposed to refresh. Rewritten after the first read has answered, for
 * the same reason `heldRead` is: the screen has to render before it can be the
 * screen a notice is said over.
 */
let recordAnswer: (() => Response) | null = null;

/** The 503 a re-read can come back with — settled, and no answer. */
const readUnavailable = () =>
  json(503, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Service unavailable" } });

/**
 * Hold one document's record read open.
 *
 * Scoped to a single id, because the sibling-record case needs document 42 to
 * answer while 41's re-read is still in flight — that is what makes it a
 * question about *which* read came back rather than about a slow screen.
 */
function holdTheRead(documentId = DOCUMENT) {
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = () => resolve();
  });
  heldRead = { gate, release, documentId };
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeAnswer();
  if (/\/projects\/\d+\/documents\/\d+\/revisions$/.test(path)) return json(200, envelope(historyAnswer));
  if (/\/projects\/\d+\/documents\/\d+$/.test(path)) {
    if (heldRead && heldRead.documentId === Number(path.slice(path.lastIndexOf("/") + 1))) await heldRead.gate;
    if (recordAnswer) return recordAnswer();
    const record = documentRead();
    return json(200, envelope(record, documentMeta()), { ETag: `"${record.version}"` });
  }
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(taskList()), { ETag: '"6"' });
  if (/\/projects\/\d+\/milestones$/.test(path)) return json(200, envelope(milestoneList()));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  if (/\/projects\/\d+\/icon$/.test(path)) return notByYou();
  if (/\/projects\/\d+$/.test(path)) {
    const record = projectDetail();
    return json(200, envelope(record), { ETag: `"${record.version}"` });
  }
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return notByYou();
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
  heldRead = null;
  recordAnswer = null;
  historyAnswer = revisionList();
  writeAnswer = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
  installMedia();
});

afterEach(async () => {
  // Never leave a gated fetch holding a promise nobody will settle.
  heldRead?.release();
  heldRead = null;
  recordAnswer = null;
  /* A module singleton: a case that goes offline and dies before restoring it
     would take every later file with it. */
  onlineManager.setOnline(true);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(node: React.ReactNode, entry: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const tree = (inner: React.ReactNode) => (
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>
          {/* The shell's own notice region — mounted once, above every delivery
              screen, which is what makes "the screen the person is on" true
              whichever screen that is. */}
          <OutlivedWriteNotices />
          {inner}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>
  );
  const view = render(tree(node));
  /**
   * The person leaves the record, and the shell stays — which is the one thing
   * a `view.unmount()` could not express: the notice region is above the screen,
   * so it outlives it, and the notice under test is read *after* the record's
   * reads have lost their last observer.
   */
  const leave = () => view.rerender(tree(null));
  return { ...view, client, leave };
}

/** Every cache key the burial has written its sentinel over. */
function concealedKeys(client: QueryClient): readonly unknown[][] {
  return client
    .getQueryCache()
    .getAll()
    .filter((entry) => (entry.state.data as { w3Concealed?: unknown } | undefined)?.w3Concealed === true)
    .map((entry) => [...entry.queryKey]);
}

/** How many times a path was asked with a method — the re-read evidence. */
function countOf(suffix: RegExp, method = "GET"): number {
  return calls.filter((call) => call.method === method && suffix.test(call.path)).length;
}

/** The shell notice naming one record, or a thrown error naming what was found. */
async function shellItem(label: string): Promise<HTMLElement> {
  const named = await screen.findByText(label, { selector: ".outlived__record" });
  const item = named.closest(".outlived__item");
  if (item === null) throw new Error(`"${label}" is not inside an .outlived__item`);
  return item as HTMLElement;
}

/** Open the Approve confirmation on the latest revision. */
async function openApproval(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByText("Revision history");
  await user.click(await screen.findByRole("button", { name: "Approve" }));
  return screen.findByRole("dialog", { name: /Approve/ });
}

/* ========================================================================== */
/* 1 — §11 row 8 takes the write-refusal rule                                  */
/* ========================================================================== */

describe("the named write 403 — APPROVAL_REQUIRES_HUMAN_SESSION", () => {
  it("keeps the record, names the revision in the shell with its §11 sentence, and offers nothing to press", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);

    writeAnswer = humanSession;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    /* The host is named rather than "somewhere on screen", because "somewhere"
       is what the dialog's own notice also satisfied — and that notice is
       exactly what the withdrawal below closes over. */
    const item = await shellItem(REVISION_LABEL);
    expect(item).toHaveTextContent(HUMAN_SESSION);
    expect(item).toHaveTextContent(/nothing to try again here/);
    expect(within(item).queryByRole("button", { name: "Try again" })).toBeNull();

    // Nothing buried, so nothing navigated: this 403 is decided before any
    // object is looked up and says nothing about whether the document is
    // visible.
    expect(concealedKeys(client)).toEqual([]);
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(screen.getByText("Statement of work")).toBeInTheDocument();
    expect(screen.getByText("Revision history")).toBeInTheDocument();

    // Said once, and said there: the surface's own notice is cleared, so the
    // sentence is not also sitting under a control the withdrawal is about to
    // remove.
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(1);
    expect(screen.getAllByText(HUMAN_SESSION)).toHaveLength(1);
    expect(within(dialog).getByRole("status")).toHaveAttribute("data-empty", "true");
  });

  it("re-reads the record, and the refreshed authority is what takes Approve away", async () => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);
    const before = countOf(/\/documents\/41$/);

    // The server refuses the decision and, on the next read, no longer offers
    // it — the refusal and the withdrawal being the same fact.
    writeAnswer = humanSession;
    historyAnswer = revisionList({
      items: revisionList().items.map((item) =>
        item.revision_no === 3
          ? {
              ...item,
              allowed_actions: {
                ...item.allowed_actions,
                "revision.approve": unauthorizedDoc(),
                "revision.reject": unauthorizedDoc(),
              },
            }
          : item,
      ),
    });
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));
    await shellItem(REVISION_LABEL);

    await waitFor(() => expect(countOf(/\/documents\/41$/)).toBeGreaterThan(before));
    // Which is the only honest way to show "you may no longer do this": the
    // control goes, and the dialog drawn from the same live authority with it.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).toBeNull());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // The explanation survives the dialog that was holding it.
    expect(await shellItem(REVISION_LABEL)).toHaveTextContent(HUMAN_SESSION);
  });
});

/* ========================================================================== */
/* 2 — the other write 403 is the session layer's, and still buries            */
/* ========================================================================== */

describe("a disabled account is not a refusal of this write", () => {
  it("still buries, and says nothing of its own in the shell", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText(MILESTONE_TITLE);

    const row = screen.getByText(MILESTONE_TITLE).closest("li") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit milestone" });

    writeAnswer = accountDisabled;
    await user.click(within(dialog).getByRole("button", { name: "Save milestone" }));

    await waitFor(() => expect(concealedKeys(client).length).toBeGreaterThan(0));
    // The screen answers it, as it always has, by replacing the records it may
    // no longer show — and this region stays silent rather than saying it twice.
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
  });

  it("is told from §11 row 8 by its code, on the same surface", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);

    writeAnswer = accountDisabled;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    await waitFor(() => expect(concealedKeys(client).length).toBeGreaterThan(0));
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
  });
});

/* ========================================================================== */
/* 3 — the notice may not claim a re-read it is still waiting for             */
/* ========================================================================== */

describe("the refusal notice waits for the re-read before claiming it", () => {
  /**
   * The sentence under a refused write ends in a claim about the controls
   * beside it: the refreshed `allowed_actions` are what take the refused action
   * off the screen, and that is the only honest way to show "you may no longer
   * do this". It was written the moment the refusal arrived, though — so for as
   * long as the re-read took to answer, the notice said the record *had been*
   * re-read and the controls were current, over a screen still drawing the
   * control the person had just been refused.
   */
  it.each([
    ["the generic 404", () => notByYou(), REFUSED],
    ["§11 row 8's 403", humanSession, "A decision on a revision has to come from a signed-in browser session."],
  ])("says the read is in flight for %s, and only then that it has answered", async (_label, answer, sentence) => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);

    // The re-read the refusal is about to set off will not answer until this
    // test lets it.
    holdTheRead();
    writeAnswer = answer;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    const item = await shellItem(REVISION_LABEL);
    // What did happen is named; what has not happened yet is not.
    expect(item).toHaveTextContent(sentence);
    expect(item).toHaveTextContent(/nothing to try again here/);
    expect(item).toHaveTextContent(/being re-read/);
    expect(item).not.toHaveTextContent(/has been re-read/);
    expect(within(item).queryByRole("button", { name: "Try again" })).toBeNull();

    const held = heldRead;
    heldRead = null;
    await act(async () => {
      held?.release();
    });

    await waitFor(() => expect(item).toHaveTextContent(/has been re-read/));
    expect(item).not.toHaveTextContent(/being re-read/);
    // And the refusal itself is still the sentence it always was.
    expect(item).toHaveTextContent(sentence);
  });
});

/* ========================================================================== */
/* 4 — a re-read that did not answer is not a re-read                          */
/* ========================================================================== */

describe("the refusal notice does not claim a re-read that failed", () => {
  /**
   * Waiting for the read was only half of the claim. `refetchQueries` swallows
   * every individual failure by default (`promise.catch(noop)`), so the
   * aggregate promise the notice waited on resolved identically whether the
   * record came back or every key answered 503 — and the notice then said the
   * controls were current over a screen still drawing the refused control, which
   * is the early claim one step later rather than a fixed one.
   *
   * The refreshed `allowed_actions` are the only thing that takes a refused
   * action off the screen, so a re-read that did not answer leaves the person
   * looking at the authority their refused press was made under — which the
   * `Approve` assertion below is: the revision history still offers the decision
   * the server has just refused.
   *
   * Pinned for **both** statuses, like the wait itself, because the sentence
   * belongs to the rule rather than to either one.
   */
  it.each([
    ["the generic 404", () => notByYou(), REFUSED],
    ["§11 row 8's 403", humanSession, "A decision on a revision has to come from a signed-in browser session."],
  ])("says so when the re-read comes back 503, for %s", async (_label, answer, sentence) => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);
    const before = countOf(/\/documents\/41$/);

    // Held so the in-flight sentence can be read first, and failing when it is
    // let go: the read is asked, and answers with nothing.
    holdTheRead();
    recordAnswer = readUnavailable;
    writeAnswer = answer;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    const item = await shellItem(REVISION_LABEL);
    expect(item).toHaveTextContent(/being re-read/);

    const held = heldRead;
    heldRead = null;
    await act(async () => {
      held?.release();
    });

    // The read was made — this is a failure, not an absence.
    await waitFor(() => expect(countOf(/\/documents\/41$/)).toBeGreaterThan(before));
    await waitFor(() => expect(item).toHaveTextContent(/could not be re-read/));
    expect(item).not.toHaveTextContent(/has been re-read/);
    expect(item).not.toHaveTextContent(/being re-read/);
    // The refusal's own sentence is untouched, and there is still nothing to
    // press: a 503 on the read says nothing about how the write would answer.
    expect(item).toHaveTextContent(sentence);
    expect(item).toHaveTextContent(/nothing to try again here/);
    expect(within(item).queryByRole("button", { name: "Try again" })).toBeNull();
    // And the reason the sentence is worded the way it is: the control the
    // server refused is still on screen, drawn from the authority the press was
    // made under.
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
  });

  /**
   * The other way a settled re-read is not an answered one.
   *
   * query-core returns `Promise.resolve()` for a fetch that was *paused* at the
   * start (`isPaused ? Promise.resolve() : promise`), so with the browser
   * offline the invalidation resolves without a request having left at all —
   * indistinguishable, through the promise alone, from a record that came back.
   * The hook does not name `fetchStatus` for it: it judges the readers each key
   * had **when the ask went out**, by `queryHash` and by `dataUpdateCount`
   * advancing, and a paused fetch writes no data — so the count has not moved
   * and the key reads as lost. Which is also why the sentence does not change
   * when the browser comes back and the same read finally answers: the evidence
   * is about the ask the notice was published for.
   *
   * Only one status here: the paused branch is in `refetch`, below the point
   * where the two refusals have already become one rule — the pair above is
   * what pins that they share it.
   */
  it("says so when the browser is offline and the re-read never leaves", async () => {
    const user = userEvent.setup();
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);
    const before = countOf(/\/documents\/41$/);

    // The write itself is a plain `fetch` and still goes out; only the reads
    // React Query owns are paused.
    onlineManager.setOnline(false);
    writeAnswer = humanSession;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    const item = await shellItem(REVISION_LABEL);
    await waitFor(() => expect(item).toHaveTextContent(/could not be re-read/));
    expect(item).not.toHaveTextContent(/has been re-read/);
    expect(item).not.toHaveTextContent(/being re-read/);
    expect(item).toHaveTextContent(HUMAN_SESSION);
    // Nothing was asked, which is the whole difference from the 503 above.
    expect(countOf(/\/documents\/41$/)).toBe(before);

    /* Restored inside `act`, because coming back online resumes the paused
       reads. The notice keeps the sentence it settled on — `rereadSettled` only
       moves a notice that is still pending — and the sentence stays true, since
       it claims only that the controls *may* still offer the refused change. */
    await act(async () => {
      onlineManager.setOnline(true);
    });
    await waitFor(() => expect(countOf(/\/documents\/41$/)).toBeGreaterThan(before));
    expect(item).toHaveTextContent(/could not be re-read/);
  });
});

/* ========================================================================== */
/* 5 — a re-read nobody stayed for is not a re-read                            */
/* ========================================================================== */

describe("the refusal notice does not claim a re-read that was abandoned", () => {
  /**
   * The third way a settled re-read is not an answered one, and the one that
   * resolves rather than rejecting.
   *
   * query-core cancels a fetch whose last observer goes with `revert: true` when
   * the query function consumed `signal` (`removeObserver`), and `Query.fetch`
   * **resolves** such a fetch with the restored data instead of rejecting it
   * (`error.revert` → `return this.state.data`). So leaving the record while the
   * refusal's re-read was in flight settled the invalidation with the cache
   * untouched and nothing asked a second time — and the cancelled query is no
   * longer *active*, so the list the hook read its evidence from was empty.
   * `[].every(…)` is `true`: "nothing came back" was read as "everything came
   * back", and the notice told the person the record had been re-read and the
   * controls were current, having received no answer at all.
   *
   * The shell is where the notice lives, so it stays mounted — this is a person
   * walking off the record, not a tab closing.
   *
   * Pinned for **both** statuses, like the wait and the failure above, because
   * the sentence belongs to the rule rather than to either one.
   */
  it.each([
    ["the generic 404", () => notByYou(), REFUSED],
    ["§11 row 8's 403", humanSession, "A decision on a revision has to come from a signed-in browser session."],
  ])("says so when the person leaves the record mid-re-read, for %s", async (_label, answer, sentence) => {
    const user = userEvent.setup();
    const { leave } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);

    // The re-read will not answer on its own: this case is about what happens
    // when nobody is left waiting for it.
    holdTheRead();
    writeAnswer = answer;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    const item = await shellItem(REVISION_LABEL);
    expect(item).toHaveTextContent(/being re-read/);

    // The record's reads lose their last observer here, which is what cancels
    // the one in flight.
    await act(async () => {
      leave();
    });

    await waitFor(() => expect(item).toHaveTextContent(/could not be re-read/));
    expect(item).not.toHaveTextContent(/has been re-read/);
    expect(item).not.toHaveTextContent(/being re-read/);
    // The refusal itself is untouched, and still has nothing to press: a
    // re-read that was abandoned says nothing about how the write would answer.
    expect(item).toHaveTextContent(sentence);
    expect(item).toHaveTextContent(/nothing to try again here/);
    expect(within(item).queryByRole("button", { name: "Try again" })).toBeNull();

    /* Let the abandoned request go, inside `act`, rather than leaving it for the
       teardown to settle after the tree has been taken down. */
    const held = heldRead;
    heldRead = null;
    await act(async () => {
      held?.release();
    });
    // And it is still the same sentence: a read that lands with nobody waiting
    // for it does not retroactively become the re-read this notice is about.
    expect(item).toHaveTextContent(/could not be re-read/);
  });

  /**
   * The same abandonment, one record sideways rather than out of the screen —
   * and the one that cannot be answered by counting.
   *
   * One component serves every `:documentId`, so walking to a sibling is a prop
   * change: the record read's key moves, the old key's last observer goes with
   * it, and the re-read the refusal set off is abandoned exactly as above. But
   * the key the write invalidates is the project's (`document`, 12), so the
   * sibling's read is a *newcomer under the same prefix* — a reader that went
   * and a reader that arrived are the same number of readers, and document 42
   * answering says nothing about document 41, which is the record this notice
   * names. So only 41's read is held open here; 42's answers normally.
   *
   * Only one status, for the reason the offline case gives: by this point the
   * two refusals are one rule, and the pair above is what pins that.
   */
  it("says so when the person walks to a sibling record mid-re-read", async () => {
    const user = userEvent.setup();
    const { rerender, client } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    const dialog = await openApproval(user);

    holdTheRead(DOCUMENT);
    writeAnswer = humanSession;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    const item = await shellItem(REVISION_LABEL);
    expect(item).toHaveTextContent(/being re-read/);

    const SIBLING = 42;
    await act(async () => {
      rerender(
        <QueryClientProvider client={client}>
          <AuthProvider>
            <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents/${SIBLING}`]}>
              <OutlivedWriteNotices />
              <DocumentRecord projectId={PROJECT} documentId={SIBLING} />
            </MemoryRouter>
          </AuthProvider>
        </QueryClientProvider>,
      );
    });

    // The sibling's record read answers, under the same key prefix — and the
    // notice still may not claim the record it names was re-read.
    await waitFor(() => expect(countOf(/\/documents\/42$/)).toBeGreaterThan(0));
    await waitFor(() => expect(item).toHaveTextContent(/could not be re-read/));
    expect(item).not.toHaveTextContent(/has been re-read/);
    expect(item).toHaveTextContent(HUMAN_SESSION);
  });
});
