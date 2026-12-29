/**
 * W6 — which screen a documents form, a retry control and a late answer belong
 * to. The three findings of the third documents review.
 *
 * 1. **A create form belongs to its project.** One component serves every
 *    `/projects/:projectId/documents` under a workspace shell that stays
 *    mounted, so moving between projects is a prop change, not a remount: a
 *    dialog holding a title and a file chosen for project 12 stayed open across
 *    a navigation while its submit read the new `projectId` (§5.3 posts to the
 *    project's own collection), and a held message's Try again — the same
 *    request once more — came with it.
 * 2. **A retry control the compact shell draws nothing for is absent from the
 *    DOM.** §5.8/D10 keeps a single-revision download at ≤ 860 px and no export
 *    at all. The notice's read-only gate was per *screen*, so an export's Try
 *    again stayed focusable for as long as its own retry was in flight — the one
 *    window where the error, and with it `canRetry`, is cleared.
 * 3. **An answer belongs to the screen that asked.** Nothing aborts a binary
 *    read, so a navigation leaves one running; published after `reset` it
 *    offered the *next* record a Try again for a subject nobody holds any more,
 *    and left that record's own export control stuck pending.
 *
 * Mocking is the repo's fetch-stub pattern, matched on the **whole** pathname,
 * with answers that may be promises: two of the three findings are about what is
 * on screen *while* a request is in flight.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { DocumentRecord, ProjectDocuments } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import { documentList, documentMeta, documentRead, revisionList, revisionRead } from "./documentFixtures";
import type { DocumentList, DocumentRead, RevisionList } from "../lib/documentTypes";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
/** The second project, for the navigation cases. */
const OTHER_PROJECT = 13;
const DOCUMENT = 41;
/** The second record. */
const OTHER_DOCUMENT = 42;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function refusal(status: number, code: string, message = "Refused") {
  return json(status, { data: null, meta: {}, error: { code, message } });
}

/** 503 `WRITE_CONFLICT_RETRY` — §11's retryable row, in one word. */
const busy = () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy");

/** A request this test settles by hand, which is what "in flight" means here. */
function deferred() {
  let settle!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
let routes: { path: string; method?: string; answer: () => Response | Promise<Response> }[] = [];

function route(path: string, answer: () => Response | Promise<Response>, method?: string) {
  routes.unshift({ path, method, answer });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.path === path && (entry.method === undefined || entry.method === method));
  if (hit) return hit.answer();
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
});

const api = (path: string) => `/api/v1/platform${path}`;
const asked = (path: string, method = "GET") =>
  calls.filter((call) => call.method === method && call.path === api(path)).length;

/** A frozen width, for the cases that are not about the window moving. */
function setViewport(width: number) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("860") && width <= 860,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
}

/** A `matchMedia` whose listeners fire, for the cases that are. */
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

function listRoute(projectId: number, body: DocumentList) {
  route(api(`/projects/${projectId}/documents`), () => json(200, envelope(body, documentMeta())), "GET");
}

function recordRoutes(documentId: number, document: DocumentRead, history: RevisionList) {
  route(
    api(`/projects/${PROJECT}/documents/${documentId}`),
    () => json(200, envelope(document, documentMeta()), { ETag: `"${document.version}"` }),
    "GET",
  );
  route(api(`/projects/${PROJECT}/documents/${documentId}/revisions`), () => json(200, envelope(history)), "GET");
}

function provide(ui: React.ReactElement, initial: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[initial]}>{ui}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

/** A plain link out of the screen under test, as the shell's nav would be. */
function NavigateTo({ to, label }: { to: string; label: string }) {
  const navigate = useNavigate();
  return (
    <button type="button" onClick={() => navigate(to)}>
      {label}
    </button>
  );
}

const PDF = () => new File(["%PDF-1.7"], "for-project-12.pdf", { type: "application/pdf" });

beforeEach(() => {
  calls = [];
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setViewport(1440);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* -------------------------------------------------------------------------- */
/* 1 — the create form is bound to its project                                  */
/* -------------------------------------------------------------------------- */

describe("the documents tab is bound to its project", () => {
  function DocumentsByParam() {
    return <ProjectDocuments projectId={Number(useParams().projectId)} />;
  }

  function mountTwoProjects() {
    listRoute(PROJECT, documentList());
    listRoute(
      OTHER_PROJECT,
      documentList({
        items: [
          documentRead({
            id: 71,
            project_id: OTHER_PROJECT,
            title: "Change order",
            latest_revision: revisionRead({ id: 701, document_id: 71 }),
          }),
        ],
      }),
    );
    return provide(
      <>
        <NavigateTo to={`/projects/${PROJECT}/documents`} label={`open-${PROJECT}`} />
        <NavigateTo to={`/projects/${OTHER_PROJECT}/documents`} label={`open-${OTHER_PROJECT}`} />
        <Routes>
          <Route path="/projects/:projectId/documents" element={<DocumentsByParam />} />
        </Routes>
      </>,
      `/projects/${OTHER_PROJECT}/documents`,
    );
  }

  /**
   * Both collections in the cache, standing on 12 — which is the state this
   * finding needs, and the state the shell's own project nav leaves behind.
   *
   * A destination whose read is still in flight answers no `allowed_actions`,
   * so the "is the server still offering this create" gate closes the dialog by
   * itself; the one reached from the cache answers immediately and the dialog
   * survives the navigation it should not have survived.
   */
  async function standOnProject12() {
    mountTwoProjects();
    await screen.findByRole("row", { name: /Change order/ });
    await userEvent.click(screen.getByRole("button", { name: `open-${PROJECT}` }));
    await screen.findByRole("row", { name: /Statement of work/ });
  }

  it("closes the create dialog when the project under it changes", async () => {
    await standOnProject12();

    await userEvent.click(screen.getByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), PDF());
    expect(screen.getByRole("button", { name: "Create document" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_PROJECT}` }));
    await screen.findByRole("row", { name: /Change order/ });

    // The form went with the project: there is no submit left to press, so the
    // file chosen on 12 cannot be POSTed to 13's collection.
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "Create document" })).toBeNull();
    expect(asked(`/projects/${OTHER_PROJECT}/documents`, "POST")).toBe(0);
    expect(asked(`/projects/${PROJECT}/documents`, "POST")).toBe(0);
  });

  it("opens the next project's form empty, holding no earlier file", async () => {
    await standOnProject12();
    await userEvent.click(screen.getByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), PDF());

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_PROJECT}` }));
    await screen.findByRole("row", { name: /Change order/ });
    await userEvent.click(screen.getByRole("button", { name: "New document" }));

    const dialog = within(screen.getByRole("dialog"));
    expect((dialog.getByLabelText("Title") as HTMLInputElement).value).toBe("");
    const file = dialog.getByLabelText("File") as HTMLInputElement;
    expect(file.value).toBe("");
    expect(file.files?.length ?? 0).toBe(0);
    // Nothing to send, so §5.3's one required field refuses the press.
    expect(dialog.getByRole("button", { name: "Create document" })).toHaveAttribute("aria-disabled", "true");
  });

  it("does not carry a failed create's message to the next project", async () => {
    route(api(`/projects/${PROJECT}/documents`), busy, "POST");
    await standOnProject12();

    await userEvent.click(screen.getByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), PDF());
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_PROJECT}` }));
    await screen.findByRole("row", { name: /Change order/ });

    // A sentence about project 12, and a Try again that would re-send project
    // 12's request, have no place on project 13.
    expect(screen.queryByText(/The document was busy/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* 2 — a retry the compact shell draws nothing for leaves the DOM               */
/* -------------------------------------------------------------------------- */

describe("an export retry in flight goes with the window (§5.8, D10)", () => {
  it("drops it from the documents tab the moment the shell turns compact", async () => {
    const media = installMedia(1440);
    listRoute(PROJECT, documentList());
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/export`), () => answer(), "GET");
    provide(<ProjectDocuments projectId={PROJECT} />, `/projects/${PROJECT}/documents`);

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();

    // The retry this notice starts itself, held open: the keyboard is on the
    // button and the error it was drawn from has been cleared.
    answer = () => hang.promise;
    const again = screen.getByRole("button", { name: "Try again" });
    await userEvent.click(again);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(document.activeElement).toBe(again);
    const sent = asked(`/projects/${PROJECT}/documents/export`);

    media.resize(860);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Export all (ZIP)" })).toBeNull());

    // Not disabled, not hidden: absent, so it is out of the tab order too — and
    // the keyboard is parked on the region that still carries the message.
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByText(/The document was busy/)).toBeInTheDocument();
    expect(document.activeElement).toHaveClass("delivery-notice");

    // The answer this shell may not act on changes none of that.
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    await waitFor(() => expect(asked(`/projects/${PROJECT}/documents/export`)).toBe(sent));
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("drops it from a document record too", async () => {
    const media = installMedia(1440);
    recordRoutes(DOCUMENT, documentRead({ version: 8 }), revisionList());
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/export`), () => answer(), "GET");
    provide(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Export document (ZIP)" }));
    await screen.findByText(/The document was busy/);
    answer = () => hang.promise;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    media.resize(860);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Export document (ZIP)" })).toBeNull());
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByText(/The document was busy/)).toBeInTheDocument();

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("still keeps a single-revision download retryable down there", async () => {
    // The capability belongs to the action, not to the viewport: §5.8 keeps this
    // one, so narrowing the notice's gate must not have taken it.
    installMedia(390);
    listRoute(PROJECT, documentList());
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/content`), busy, "GET");
    provide(<ProjectDocuments projectId={PROJECT} />, `/projects/${PROJECT}/documents`);

    await userEvent.click(await screen.findByRole("button", { name: "Download r3" }));
    await screen.findByText(/The document was busy/);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(asked(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/content`)).toBe(2),
    );
  });
});

/* -------------------------------------------------------------------------- */
/* 3 — a late answer belongs to the screen that asked                           */
/* -------------------------------------------------------------------------- */

describe("a download that answers after the screen moved on", () => {
  function RecordByParam() {
    return <DocumentRecord projectId={PROJECT} documentId={Number(useParams().documentId)} />;
  }

  function mountTwoRecords() {
    recordRoutes(DOCUMENT, documentRead({ version: 8 }), revisionList());
    recordRoutes(
      OTHER_DOCUMENT,
      documentRead({ id: OTHER_DOCUMENT, title: "Signed addendum", version: 2 }),
      revisionList({ items: [revisionRead({ id: 401, document_id: OTHER_DOCUMENT })], total: 1 }),
    );
    return provide(
      <>
        <NavigateTo to={`/projects/${PROJECT}/documents/${OTHER_DOCUMENT}`} label={`open-${OTHER_DOCUMENT}`} />
        <Routes>
          <Route path="/projects/:projectId/documents/:documentId" element={<RecordByParam />} />
        </Routes>
      </>,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
  }

  it("publishes nothing on the record that replaced it", async () => {
    const hang = deferred();
    mountTwoRecords();
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/export`), () => hang.promise, "GET");
    await screen.findByText("Statement of work");
    await userEvent.click(screen.getByRole("button", { name: "Export document (ZIP)" }));

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_DOCUMENT}` }));
    await screen.findByText("Signed addendum");

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });

    // 41's failure is not 42's news, and the Try again it offered would have
    // re-sent a subject this screen no longer holds — against 42.
    expect(screen.queryByText(/The document was busy/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("leaves the next record's own export pressable while it is still in flight", async () => {
    const hang = deferred();
    mountTwoRecords();
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/export`), () => hang.promise, "GET");
    route(api(`/projects/${PROJECT}/documents/${OTHER_DOCUMENT}/export`), busy, "GET");
    await screen.findByText("Statement of work");
    await userEvent.click(screen.getByRole("button", { name: "Export document (ZIP)" }));

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_DOCUMENT}` }));
    await screen.findByText("Signed addendum");

    // A read left running by the record before it neither marks this control
    // pending nor holds the one-at-a-time guard against it.
    const control = screen.getByRole("button", { name: "Export document (ZIP)" });
    expect(control).not.toHaveAttribute("aria-disabled");
    await userEvent.click(control);
    await waitFor(() => expect(asked(`/projects/${PROJECT}/documents/${OTHER_DOCUMENT}/export`)).toBe(1));

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
  });
});
