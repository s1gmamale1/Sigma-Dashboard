/**
 * W6 — which read may bury a screen, and which burial may reach the screen a
 * person is standing on.
 *
 * Three rules, each one a thing Raphael's live recheck measured going wrong
 * while every unit test passed.
 *
 * 1. **Only a screen's own record read may answer with the not-found.** Every
 *    delivery read lives in the one `projects` area and is keyed by project, so
 *    a refusal used to bury the project *whatever* had been refused. The server
 *    refuses several reads narrower than it refuses the record —
 *    `GET /projects/{id}/member-candidates` answers the generic 404 wherever
 *    `member.add` is refused, while `GET /projects/{id}` beside it answers
 *    200 — so the picker's own 404 took the whole project screen down with it
 *    ("Page not found" at 303 ms on project edit, 215 ms on members, with the
 *    project read answering 200 on every frame). An auxiliary read now buries
 *    only itself: that part of the UI goes, the screen stays. See
 *    `PRIMARY_RECORD_READS` / `burialOf`.
 *
 * 2. **A refusal that outlived its screen does not bury the screen the person
 *    walked to.** The burial exists so records the server has just refused do
 *    not sit behind an error banner — a sentence about the screen showing them.
 *    One component serves every `:projectId` and every `:documentId`, so the
 *    walk that outlived a write is usually a walk *inside* the project the
 *    burial is keyed on: after a refused accept on `/reviews`, project 1's own
 *    record read was buried under someone reading it, and after a refused
 *    decision on document 6, document 7 was. A walk to a *different* project was
 *    unaffected, which is the burial's own scope showing through. The notice
 *    naming the failure is published either way and is the honest thing to say
 *    to somebody standing somewhere else. The session branches are not waived,
 *    and a press that stays on its own screen buries exactly as before — the
 *    last two cases here are that guard.
 *
 * 3. **A 422 notice says its sentence and prints no raw code under it.** The
 *    W6 document refusals publish their machine reason as `details.reason`,
 *    which `fieldErrors` read as a flat field map and `WriteNotice` rendered as
 *    `<field>: <text>` — so a screen that had just said "That image could not be
 *    read, so nothing was stored." printed `reason: IMAGE_DECODE_FAILED`
 *    underneath it, on four of the nine refusals driven live. §12.3's whole
 *    point is that the raw identifier never reaches a reader; the read path was
 *    already pinned for it (`w6-documents-states`) and the write path was not.
 *
 * jsdom caveat: these renders check the DOM and the requests, not a laid-out
 * window. No spacing, overflow, touch target or contrast is measured here.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { DocumentRecord } from "../components/delivery/documents";
import {
  ProjectOverview,
  ProjectWorkspace,
} from "../components/delivery/project";
import { ReviewsQueue } from "../components/delivery/reviews";
import { ApiError } from "../lib/api";
import { fieldErrors } from "../lib/deliveryApi";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
  taskList,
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
/** The sibling record inside the same project — the walk's destination. */
const OTHER = 42;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function refusal(status: number, code: string, message = "Refused", details?: Record<string, unknown>) {
  return json(status, { data: null, meta: {}, error: { code, message, ...(details ? { details } : {}) } });
}

/** The generic 404 every authority-refused *write* carries. */
const notByYou = () => refusal(404, "HTTP_ERROR", "You may not do that.");
/** The other write 403: §11 row 5, about the account and not about the write. */
const accountDisabled = () => refusal(403, "HTTP_ERROR", "Account is disabled");

let calls: { path: string; method: string }[] = [];
/** Per-path answers, matched on the whole pathname; newest registration wins. */
let routes: { path: string; method?: string; answer: () => Response }[] = [];
/** How every write answers, unless a route overrides the path. */
let writeAnswer: () => Response | Promise<Response>;

function route(path: string, answer: () => Response, method?: string) {
  routes.unshift({ path, method, answer });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.path === path && (entry.method === undefined || entry.method === method));
  if (hit) return hit.answer();
  if (method !== "GET") return writeAnswer();
  return refusal(404, "HTTP_ERROR", "Not found");
});

/** A write held in flight, and the answer it is finally given. */
function holdTheWrite() {
  let release: (answer: () => Response) => void = () => {};
  const held = new Promise<Response>((resolve) => {
    release = (answer) => resolve(answer());
  });
  writeAnswer = () => held;
  return {
    /** Let it land, inside `act`, as the server answering would. */
    release: async (answer: () => Response) => {
      await act(async () => {
        release(answer);
        await Promise.resolve();
      });
    },
  };
}

/** A wide shell: every surface here renders its write controls. */
function installMedia() {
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

/** The whole project read set, so a screen that asks for more than it shows
 *  still renders; each test overrides the one payload it is about. */
function projectRoutes(projectId = PROJECT) {
  const base = `/api/v1/platform/projects/${projectId}`;
  route(`${base}/progress`, () => json(200, envelope(progressOut())), "GET");
  route(`${base}/milestones`, () => json(200, envelope(milestoneList())), "GET");
  route(`${base}/members`, () => json(200, envelope(memberList())), "GET");
  route(`${base}/member-candidates`, () => json(200, envelope({ items: [], total: 0 })), "GET");
  route(`${base}/activity`, () => json(200, envelope(activityList({ items: [] }))), "GET");
  route(`${base}/tasks`, () => json(200, envelope(taskList())), "GET");
  route(`${base}/icon`, () => notByYou(), "GET");
  route(base, () => json(200, envelope(projectDetail()), { ETag: '"9"' }), "GET");
  route("/api/v1/platform/projects", () => json(200, envelope(projectList())), "GET");
}

function documentRoutes(documentId: number, title = "Statement of work") {
  const base = `/api/v1/platform/projects/${PROJECT}/documents/${documentId}`;
  const record = documentRead({ id: documentId, title });
  route(`${base}/revisions`, () => json(200, envelope(revisionList({
    items: [revisionRead({ id: 300 + documentId, document_id: documentId })],
    total: 1,
  }))), "GET");
  route(base, () => json(200, envelope(record, documentMeta()), { ETag: `"${record.version}"` }), "GET");
}

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
}

/** The shell's notice region above whatever screen is mounted, as the app has it. */
function mount(ui: React.ReactNode, path: string, shared = client()) {
  const tree = (inner: React.ReactNode, at: string) => (
    <QueryClientProvider client={shared}>
      <AuthProvider>
        {/* Above the router, as the shell has it: the notice region is what
            outlives the screen a refused write was pressed on. */}
        <OutlivedWriteNotices />
        {/* Keyed on the address, because `initialEntries` is read once: a walk
            is a new router over the *same* query client, which is what makes
            the cache the thing under test rather than the mount. */}
        <MemoryRouter key={at} initialEntries={[at]}>
          {inner}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>
  );
  const view = render(tree(ui, path));
  /**
   * The walk: a fresh router at the new address over the *same* query client,
   * which is what makes the cache the thing under test rather than the mount.
   */
  const walkTo = async (next: React.ReactNode, at: string) => {
    await act(async () => {
      view.rerender(tree(next, at));
    });
  };
  return { ...view, client: shared, walkTo };
}

/** The workspace shell on its real route, so `:projectId` is parsed. */
const workspace = (
  <Routes>
    <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
      <Route index element={<ProjectOverview projectId={PROJECT} />} />
    </Route>
  </Routes>
);

/** Every cache key the burial has written its sentinel over. */
function concealedKeys(shared: QueryClient): readonly unknown[][] {
  return shared
    .getQueryCache()
    .getAll()
    .filter((entry) => (entry.state.data as { w3Concealed?: unknown } | undefined)?.w3Concealed === true)
    .map((entry) => [...entry.queryKey]);
}

/**
 * The read family each buried key belongs to.
 *
 * `readScope` prepends six members — namespace, the visitor's id, role and
 * areas, preview, area — so the family name is the seventh. Taken by position
 * rather than by searching for a string, because the visitor's id and role are
 * strings too.
 */
const SCOPE_MEMBERS = 6;
function buriedFamilies(shared: QueryClient): string[] {
  return concealedKeys(shared)
    .map((key) => key[SCOPE_MEMBERS])
    .filter((part): part is string => typeof part === "string");
}

beforeEach(() => {
  calls = [];
  routes = [];
  writeAnswer = () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy");
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
  installMedia();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* ========================================================================== */
/* 1 — an auxiliary read's refusal hides its own part, never the screen        */
/* ========================================================================== */

describe("a secondary read refused on its own", () => {
  it("leaves the project screen standing when the member picker's read answers 404", async () => {
    projectRoutes();
    route(`/api/v1/platform/projects/${PROJECT}/member-candidates`, () => notByYou(), "GET");
    const { client: shared } = mount(workspace, `/projects/${PROJECT}`);

    // The screen the refusal is not about: its own record read answered 200 and
    // it stays on screen, picker and all going quiet beneath it.
    expect(await screen.findByRole("heading", { name: "Academy Platform", level: 1 })).toBeInTheDocument();
    await waitFor(() => expect(buriedFamilies(shared)).toContain("member-candidates"));
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Academy Platform", level: 1 })).toBeInTheDocument();

    // Only the picker. Not the project, not its members, not its milestones —
    // each of those is a read the server refused nothing about.
    expect(new Set(buriedFamilies(shared))).toEqual(new Set(["member-candidates"]));
    // ...and the part that was refused is the part that went: the account
    // chooser is not on screen offering a list nobody may read.
    expect(screen.queryByLabelText("Account")).toBeNull();
    expect(screen.getByText("Add a member")).toBeInTheDocument();
  });

  it("still answers the project's *own* 404 with the generic not-found", async () => {
    projectRoutes();
    route(`/api/v1/platform/projects/${PROJECT}`, () => notByYou(), "GET");
    const { client: shared } = mount(workspace, `/projects/${PROJECT}`);

    // The rule that is kept: a refused project is indistinguishable from a
    // missing one by contract, and the record read is the screen's own answer.
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    // And this one does bury the project around it, as it always has.
    await waitFor(() => expect(buriedFamilies(shared)).toContain("project"));
    expect(buriedFamilies(shared).length).toBeGreaterThan(1);
  });

  it("leaves the document record standing when the revision history answers 404", async () => {
    documentRoutes(DOCUMENT);
    route(`/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`, () => notByYou(), "GET");
    const { client: shared } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    expect(await screen.findByText("Statement of work")).toBeInTheDocument();
    await waitFor(() => expect(buriedFamilies(shared)).toContain("revisions"));
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(screen.getByText("Statement of work")).toBeInTheDocument();
    expect(new Set(buriedFamilies(shared))).toEqual(new Set(["revisions"]));
  });

  it("still answers the document's *own* 404 with the generic not-found", async () => {
    documentRoutes(DOCUMENT);
    route(`/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}`, () => notByYou(), "GET");
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });
});

/* ========================================================================== */
/* 2 — a refusal that outlived its screen does not bury the one in front of it */
/* ========================================================================== */

describe("a refused write that outlived its screen", () => {
  /** Open the queue's Accept confirmation on the first row. */
  async function openAcceptFromQueue(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: /Weekly summary export/ }));
    const panel = screen.getByRole("region", { name: "Selected review" });
    await user.click(within(panel).getByRole("button", { name: "Accept" }));
    return screen.getByRole("dialog");
  }

  it("keeps the project record the person walked to inside the same project", async () => {
    const user = userEvent.setup();
    projectRoutes();
    route("/api/v1/platform/reviews", () => json(200, envelope(reviewList())), "GET");
    const { client: shared, walkTo } = mount(<ReviewsQueue />, "/reviews");

    const dialog = await openAcceptFromQueue(user);
    const held = holdTheWrite();
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    // G10's shape exactly: the walk happens first, and the refusal lands on
    // somebody who is already reading another record of the same project.
    await walkTo(workspace, `/projects/${PROJECT}`);
    expect(await screen.findByRole("heading", { name: "Academy Platform", level: 1 })).toBeInTheDocument();
    await held.release(accountDisabled);

    // The failure is still reported, where it survives the screen it was made
    // on — and the screen the person is on is not answered with the not-found
    // over records nothing refused.
    const named = await screen.findByText(/manager-submitted sample|Weekly summary export/, {
      selector: ".outlived__record",
    });
    expect(named.closest(".outlived__item")).toHaveTextContent(/You have since left that record/);
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Academy Platform", level: 1 })).toBeInTheDocument();
    expect(concealedKeys(shared)).toEqual([]);
  });

  it("keeps the sibling document record the person walked to", async () => {
    const user = userEvent.setup();
    documentRoutes(DOCUMENT);
    documentRoutes(OTHER, "Signed addendum");
    const { client: shared, walkTo } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Revision history");
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    const dialog = await screen.findByRole("dialog", { name: /Approve/ });
    const held = holdTheWrite();
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    // G11's shape: /projects/12/documents/41 → /projects/12/documents/42, then
    // the refusal.
    await walkTo(
      <DocumentRecord projectId={PROJECT} documentId={OTHER} />,
      `/projects/${PROJECT}/documents/${OTHER}`,
    );
    expect(await screen.findByText("Signed addendum")).toBeInTheDocument();
    await held.release(accountDisabled);

    await waitFor(() => expect(document.querySelectorAll(".outlived__item").length).toBe(1));
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(screen.getByText("Signed addendum")).toBeInTheDocument();
    expect(concealedKeys(shared)).toEqual([]);
  });

  /* ---------------------------------------------------------------------- */
  /* The guard: the waiver is about the screen being gone, nothing else       */
  /* ---------------------------------------------------------------------- */

  it("still buries when the press is answered on the screen it was made on", async () => {
    const user = userEvent.setup();
    documentRoutes(DOCUMENT);
    const { client: shared } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Revision history");
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    const dialog = await screen.findByRole("dialog", { name: /Approve/ });

    // §11 row 5, with the person still standing on the record: the burial is
    // the screen's own answer and nothing here waives it. KNOWN and unchanged —
    // whether a disabled account should be signed out mid-session is the
    // session layer's call (`w6-write-403.test.tsx`).
    writeAnswer = accountDisabled;
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    await waitFor(() => expect(concealedKeys(shared).length).toBeGreaterThan(0));
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
  });

  it("still buries the session when a 401 outlives the screen", async () => {
    const user = userEvent.setup();
    documentRoutes(DOCUMENT);
    documentRoutes(OTHER, "Signed addendum");
    const { client: shared, walkTo } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Revision history");
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    const dialog = await screen.findByRole("dialog", { name: /Approve/ });
    const held = holdTheWrite();
    await user.click(within(dialog).getByRole("button", { name: "Record approval" }));

    await walkTo(
      <DocumentRecord projectId={PROJECT} documentId={OTHER} />,
      `/projects/${PROJECT}/documents/${OTHER}`,
    );
    await screen.findByText("Signed addendum");
    // Not a sentence about one record: the session every cached read was made
    // under is gone, wherever the person now stands.
    await held.release(() => refusal(401, "HTTP_ERROR", "Invalid session"));

    await waitFor(() => expect(concealedKeys(shared).length).toBeGreaterThan(0));
  });
});

/* ========================================================================== */
/* 3 — a 422 notice carries no raw code                                        */
/* ========================================================================== */

describe("the 422 notices", () => {
  it("says §11 row 27's sentence and prints no reason code under it", async () => {
    const user = userEvent.setup();
    documentRoutes(DOCUMENT);
    const { container } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Revision history");
    await user.click(screen.getByRole("button", { name: "Upload new revision" }));
    await user.upload(
      screen.getByLabelText("File"),
      new File(["\u0000not-an-image"], "broken.png", { type: "image/png" }),
    );
    writeAnswer = () => refusal(422, "DOCUMENT_REJECTED", "Rejected", { reason: "IMAGE_DECODE_FAILED" });
    await user.click(screen.getByRole("button", { name: "Upload revision" }));

    // The sentence, and the one actionable thing about it.
    expect(await screen.findByText(/That image could not be read/)).toBeInTheDocument();
    expect(screen.getByText(/Re-save it as a PNG, JPEG or WebP/)).toBeInTheDocument();
    // And nothing else: the raw identifier §12.3 keeps off the screen is not
    // printed as a field line under it.
    expect(container.textContent ?? "").not.toContain("IMAGE_DECODE_FAILED");
    expect(screen.queryByText(/^reason:/)).toBeNull();
  });

  it("drops a machine code from the field map and keeps every sentence", () => {
    const error = (details: Record<string, unknown>) =>
      new ApiError("m", { status: 422, code: "DOCUMENT_REJECTED", details });

    // The flat map the W6 refusals publish their reason in: a code, not a field
    // anybody can go and fix.
    expect(fieldErrors(error({ reason: "IMAGE_DECODE_FAILED" }))).toEqual({});
    expect(fieldErrors(error({ reason: "PDF_MALFORMED", weight: "must be positive" }))).toEqual({
      weight: "must be positive",
    });
    // The API's own validation messages are sentences and are untouched.
    expect(
      fieldErrors(error({ errors: [{ loc: ["body", "title"], msg: "Field required" }] })),
    ).toEqual({ title: "Field required" });
    expect(
      fieldErrors(error({ errors: [{ loc: ["body", "title"], msg: "TITLE_REQUIRED" }] })),
    ).toEqual({});
  });
});

/* ========================================================================== */
/* 4 — the reads rule 1 did not reach: the binary ones, and the two whose key   */
/*     names no project                                                        */
/* ========================================================================== */

/**
 * Rule 1 classified every *cached* read of a named project. Two kinds of read
 * fell outside that and kept the old project-wide burial, and Codex's review
 * reproduced each one against this build:
 *
 * - A **download or export** is not a React Query read at all — no cache entry,
 *   no key — so `useAttachment` had nothing to be classified by and handed the
 *   refusal the project. One revision answering 404 then buried `document` and
 *   `revisions` and replaced a record `GET /documents/{id}` was answering 200
 *   for with the generic not-found. The same hole covered the project icon's
 *   bytes, which `IconPanel` had to pick the session statuses out of by hand.
 * - A read whose key **names no project** (`projects`, `reviews`) fell through
 *   to the area default, which is every delivery read there is. Reviews uses
 *   `GET /projects` as its project filter-options list, so a 404 for those
 *   options buried the queue rendering them.
 *
 * Both are auxiliary reads and both now go through `burialOf` off their own
 * key — `deliveryKeys.revisionContent` / `documentExport` / `projectExport` /
 * `icon` for the binary ones, which hold no cache entry, so their burial
 * reaches nothing and the screen stays standing.
 */
describe("a refused binary read", () => {
  /**
   * Has the refusal been answered — one way or the other?
   *
   * A burial and a notice both land a tick after the press, so waiting on the
   * notice alone makes a *buried* screen fail on the timeout rather than on the
   * defect. This resolves on either outcome, which leaves the assertion after it
   * free to say which one the build chose.
   */
  function settledRefusal(sentence: RegExp): boolean {
    return (
      screen.queryByText(sentence) !== null ||
      screen.queryByRole("heading", { name: "Page not found" }) !== null
    );
  }

  /** `documentRoutes` keys the history on `300 + documentId`. */
  const REVISION = 300 + DOCUMENT;
  const contentPath = `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions/${REVISION}/content`;
  const exportPath = `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/export`;

  it("leaves the document record standing when a revision download answers 404", async () => {
    const user = userEvent.setup();
    documentRoutes(DOCUMENT);
    route(contentPath, () => notByYou(), "GET");
    const { client: shared } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Revision history");
    await user.click(await screen.findByRole("button", { name: "Download" }));

    // Wait for the refusal to have been *answered* either way — said beside the
    // record, or said by replacing it — so the assertion below is about which of
    // the two happened rather than about a race.
    await waitFor(() => expect(settledRefusal(/That document is not available/)).toBe(true));
    // It is reported *beside* the record, not instead of it: the server refused
    // the bytes of one revision and answered 200 for everything else.
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(await screen.findByText(/That document is not available/)).toBeInTheDocument();
    expect(screen.getByText("Statement of work")).toBeInTheDocument();
    expect(screen.getByText("Revision history")).toBeInTheDocument();
    // Nothing is buried at all: a download holds no cache entry to bury.
    expect(concealedKeys(shared)).toEqual([]);
    // Named explicitly, because these two are what the probe found buried.
    expect(buriedFamilies(shared)).not.toContain("document");
    expect(buriedFamilies(shared)).not.toContain("revisions");
  });

  it("leaves the document record standing when its export answers 404", async () => {
    const user = userEvent.setup();
    documentRoutes(DOCUMENT);
    route(exportPath, () => notByYou(), "GET");
    const { client: shared } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Revision history");
    await user.click(await screen.findByRole("button", { name: "Export document (ZIP)" }));

    await waitFor(() => expect(settledRefusal(/That document is not available/)).toBe(true));
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(await screen.findByText(/That document is not available/)).toBeInTheDocument();
    expect(screen.getByText("Statement of work")).toBeInTheDocument();
    expect(concealedKeys(shared)).toEqual([]);
  });

  /* The guard: only the *records* burial is narrowed. A 401 is about the
     session every cached read was made under, wherever it was answered. */
  it("still buries the session when a download answers 401", async () => {
    const user = userEvent.setup();
    documentRoutes(DOCUMENT);
    route(contentPath, () => refusal(401, "HTTP_ERROR", "Invalid session"), "GET");
    const { client: shared } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Revision history");
    await user.click(await screen.findByRole("button", { name: "Download" }));

    await waitFor(() => expect(concealedKeys(shared).length).toBeGreaterThan(0));
  });

  /* The icon's bytes, the third binary read — `projectRoutes` already answers
     its route 404, so this is the whole project screen standing over one. It is
     the case `IconPanel` used to keep by hand, picking the session statuses out
     of the error before forwarding it; the classification keeps it now. */
  it("leaves the project screen standing when the icon's bytes answer 404", async () => {
    projectRoutes();
    const { client: shared } = mount(workspace, `/projects/${PROJECT}`);

    expect(await screen.findByRole("heading", { name: "Academy Platform", level: 1 })).toBeInTheDocument();
    // Asked and refused, with the monogram standing in for the image.
    await waitFor(() =>
      expect(calls.some((entry) => entry.path.endsWith(`/projects/${PROJECT}/icon`))).toBe(true),
    );
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    // Nothing buried: nothing is cached under `deliveryKeys.icon`, so an
    // auxiliary burial of that key reaches no entry at all.
    expect(concealedKeys(shared)).toEqual([]);
  });
});

describe("a refused read whose key names no project", () => {
  it("leaves the reviews queue standing when its project filter options answer 404", async () => {
    route("/api/v1/platform/reviews", () => json(200, envelope(reviewList())), "GET");
    // §5 of the queue reads `GET /projects` for the project filter's options.
    // It is a secondary read: the options a row needs are folded in from the
    // rows themselves, so the queue is usable without it.
    route("/api/v1/platform/projects", () => notByYou(), "GET");
    const { client: shared } = mount(<ReviewsQueue />, "/reviews");

    // The queue answered 200 and is on screen.
    expect(await screen.findByRole("button", { name: /Weekly summary export/ })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    // Only the options list is buried — the burial used to fall through to the
    // area, which is every delivery read there is, the queue among them.
    await waitFor(() => expect(buriedFamilies(shared)).toContain("projects"));
    expect(new Set(buriedFamilies(shared))).toEqual(new Set(["projects"]));
  });

  it("buries every page and filter of the refused list, and nothing beside it", async () => {
    // Two cache entries under one family: the queue's own options page, and the
    // portfolio's first page. A refusal of that read is a refusal of all of it.
    route("/api/v1/platform/reviews", () => json(200, envelope(reviewList())), "GET");
    route("/api/v1/platform/projects", () => notByYou(), "GET");
    const { client: shared } = mount(<ReviewsQueue />, "/reviews");

    await screen.findByRole("button", { name: /Weekly summary export/ });
    await waitFor(() => expect(buriedFamilies(shared)).toContain("projects"));
    // `readIdentity` stops at the params object, so the page and the filter are
    // inside the burial rather than beside it.
    expect(
      concealedKeys(shared).every((key) => key[SCOPE_MEMBERS] === "projects"),
    ).toBe(true);
    expect(buriedFamilies(shared)).not.toContain("reviews");
  });
});
