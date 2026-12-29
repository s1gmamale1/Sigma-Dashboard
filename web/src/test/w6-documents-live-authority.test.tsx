/**
 * W6 — the two findings of the fourth documents review, both about state a
 * notice keeps on purpose and must not keep one moment longer.
 *
 * A retry is held open by design: pressing Try again clears the error it is
 * re-sending, so the notice holds the last message **and its callback** for the
 * length of its own request, or the element the keyboard is on is deleted
 * mid-press. That window is where both findings live.
 *
 * 1. **Live authority, not the authority of the press.** Every control on this
 *    tab is drawn from `allowed_actions` and nothing else (§5.2, §6). A refetch
 *    that withdraws `document.export` / `documents.export` removes the Export
 *    control, and while a retry was in flight the held one stayed in the DOM —
 *    keyboard-focusable, `aria-disabled`, offering an action the server had
 *    taken back. `canRetry` cannot answer for that window: it reads the error's
 *    subject, and the retry cleared the error. So `retryBlocked` is read off the
 *    *held* subject and now asks the live authority as well as the viewport.
 * 2. **A retained message belongs to its record.** One component serves every
 *    `/projects/:projectId/documents/:documentId`, so moving between records is
 *    a prop change, not a remount: the screen resets its writes and the
 *    attachment on that render, but the held message-and-callback pair is the
 *    notice's own state and no caller could reach it, so document 41's "The
 *    document was busy" — and a Try again that would re-send 41's request —
 *    arrived on document 42.
 *
 * Mocking is the repo's fetch-stub pattern, matched on the **whole** pathname,
 * with answers that may be promises and routes whose payload changes between
 * reads: every case here is about what is on screen *while* a request is in
 * flight, and about what the next read says.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { DocumentRecord, ProjectDocuments } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import {
  collectionActions,
  documentActions,
  documentList,
  documentMeta,
  documentRead,
  ineligibleDoc,
  revisionList,
  revisionRead,
  unauthorizedDoc,
} from "./documentFixtures";
import type {
  DocumentActions,
  DocumentCollectionActions,
  DocumentRead,
  RevisionList,
} from "../lib/documentTypes";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
/** The second project, for the navigation case on the collection. */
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

/** The desktop shell: every case here is about authority, not about the window. */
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

/**
 * The record read, answering whatever `actions()` says *at that moment* — which
 * is how a refetch withdraws an action here. The `ETag` is the version the
 * screen guards its writes with, so it tracks the body.
 */
function recordRoutes(
  documentId: number,
  document: DocumentRead,
  history: RevisionList,
  actions: () => DocumentActions = () => document.allowed_actions,
) {
  route(
    api(`/projects/${PROJECT}/documents/${documentId}`),
    () =>
      json(200, envelope({ ...document, allowed_actions: actions() }, documentMeta()), {
        ETag: `"${document.version}"`,
      }),
    "GET",
  );
  route(api(`/projects/${PROJECT}/documents/${documentId}/revisions`), () => json(200, envelope(history)), "GET");
}

function provide(ui: React.ReactElement, initial: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[initial]}>{ui}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { client, ...view };
}

/** One background refetch of every read on screen — a tab return, a landed write. */
async function refetchReads(client: QueryClient) {
  await act(async () => {
    await client.invalidateQueries();
  });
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
/* 1 — a held retry follows the authority of the latest read                    */
/* -------------------------------------------------------------------------- */

describe("a retry in flight follows the live allowed_actions", () => {
  it("drops a document export's Try again when the refetch withdraws it", async () => {
    let actions = documentActions();
    recordRoutes(DOCUMENT, documentRead({ version: 8 }), revisionList(), () => actions);
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/export`), () => answer(), "GET");
    const { client } = provide(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Export document (ZIP)" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();

    // The one window this finding is about: the notice's own retry is in
    // flight, so the error — and with it `canRetry` — has been cleared, and the
    // keyboard is on the button that is held open through the request.
    answer = () => hang.promise;
    const again = screen.getByRole("button", { name: "Try again" });
    await userEvent.click(again);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(document.activeElement).toBe(again);
    const sent = asked(`/projects/${PROJECT}/documents/${DOCUMENT}/export`);

    // The server takes the action back.
    actions = documentActions({ "document.export": unauthorizedDoc() });
    await refetchReads(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Export document (ZIP)" })).toBeNull());

    // Not disabled, not hidden: absent, so it is out of the tab order too — and
    // the keyboard is parked on the region that still carries the message.
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByText(/The document was busy/)).toBeInTheDocument();
    expect(document.activeElement).toHaveClass("delivery-notice");

    // Nothing was re-sent on the way, and the answer to the request already out
    // changes none of it.
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    await waitFor(() => expect(asked(`/projects/${PROJECT}/documents/${DOCUMENT}/export`)).toBe(sent));
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("drops it for an ineligible withdrawal too, not only an unauthorized one", async () => {
    // `authorized: true, eligible: false` is the other half of §5.2, and
    // `isActionLive` is the one predicate that answers for both.
    let actions = documentActions();
    recordRoutes(DOCUMENT, documentRead({ version: 8 }), revisionList(), () => actions);
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/export`), () => answer(), "GET");
    const { client } = provide(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Export document (ZIP)" }));
    await screen.findByText(/The document was busy/);
    answer = () => hang.promise;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    actions = documentActions({ "document.export": ineligibleDoc("EXPORT_EMPTY") });
    await refetchReads(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Export document (ZIP)" })).toBeNull());
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByText(/The document was busy/)).toBeInTheDocument();

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
  });

  it("drops the whole-project export's Try again on the documents tab", async () => {
    let actions = collectionActions();
    route(
      api(`/projects/${PROJECT}/documents`),
      () => json(200, envelope(documentList({ allowed_actions: actions }), documentMeta())),
      "GET",
    );
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/export`), () => answer(), "GET");
    const { client } = provide(<ProjectDocuments projectId={PROJECT} />, `/projects/${PROJECT}/documents`);

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();

    answer = () => hang.promise;
    const again = screen.getByRole("button", { name: "Try again" });
    await userEvent.click(again);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(document.activeElement).toBe(again);

    actions = collectionActions({ "documents.export": unauthorizedDoc() });
    await refetchReads(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Export all (ZIP)" })).toBeNull());
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByText(/The document was busy/)).toBeInTheDocument();
    expect(document.activeElement).toHaveClass("delivery-notice");

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
  });

  it("keeps a retry the server is still offering through the same refetch", async () => {
    // The gate is the authority, not the refetch: a read that comes back saying
    // the same thing must leave the held control exactly where it was.
    let actions = documentActions();
    recordRoutes(DOCUMENT, documentRead({ version: 8 }), revisionList(), () => actions);
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/export`), () => answer(), "GET");
    const { client } = provide(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Export document (ZIP)" }));
    await screen.findByText(/The document was busy/);
    answer = () => hang.promise;
    const again = screen.getByRole("button", { name: "Try again" });
    await userEvent.click(again);

    actions = documentActions();
    await refetchReads(client);

    expect(screen.getByRole("button", { name: "Export document (ZIP)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(document.activeElement).toBe(again);

    // And once the request settles it is pressable again, against the same
    // subject: §8's export, on this record.
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    answer = busy;
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() => expect(asked(`/projects/${PROJECT}/documents/${DOCUMENT}/export`)).toBe(3));
  });

  it("keeps a single-revision download retryable when only the export is withdrawn", async () => {
    // The capability belongs to the action: `revision.download` is untouched
    // here, so narrowing the held gate must not have taken it with it.
    let actions = documentActions();
    recordRoutes(DOCUMENT, documentRead({ version: 8 }), revisionList(), () => actions);
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/content`), busy, "GET");
    const { client } = provide(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    const rows = await screen.findAllByRole("button", { name: "Download" });
    await userEvent.click(rows[0]);
    await screen.findByText(/The document was busy/);

    actions = documentActions({ "document.export": unauthorizedDoc() });
    await refetchReads(client);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Export document (ZIP)" })).toBeNull());

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(asked(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/content`)).toBe(2),
    );
  });
});

/* -------------------------------------------------------------------------- */
/* 2 — a retained message belongs to the record it was about                     */
/* -------------------------------------------------------------------------- */

describe("a held message does not cross a record change", () => {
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

  it("takes a pending export retry with it", async () => {
    mountTwoRecords();
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/export`), () => answer(), "GET");
    await screen.findByText("Statement of work");

    await userEvent.click(screen.getByRole("button", { name: "Export document (ZIP)" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    answer = () => hang.promise;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_DOCUMENT}` }));
    await screen.findByText("Signed addendum");

    // 41's sentence is not 42's news, and the Try again under it would have
    // re-sent 41's request from a screen showing 42.
    expect(screen.queryByText(/The document was busy/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByRole("button", { name: "Export document (ZIP)" })).toBeInTheDocument();

    // The request 41 left running still settles; it simply has nowhere to
    // report, and nothing it says reaches 42.
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    expect(screen.queryByText(/The document was busy/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("takes a pending archive retry with it", async () => {
    /*
     * The same retained state, on a write path: every panel notice on this
     * screen holds its own pair, so the reset has to answer for all of them.
     *
     * What this case covers is the *arrival* on 42 — the held sentence and its
     * Try again are gone the moment the record under them changes. It does not
     * cover what `useDeliveryWrite` does when the POST 41's retry left running
     * finally answers: that hook has no generation of its own (the binary read
     * grew one in review 3's Minor 1), so a late refusal still publishes. That
     * is a separate defect of the same family, in a hook shared with every W5
     * surface, and this round is scoped to the two findings of review 4 — it is
     * reported rather than fixed, so the settle below is only the cleanup that
     * keeps the request out of the next test.
     */
    mountTwoRecords();
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/${DOCUMENT}/archive`), () => answer(), "POST");
    await screen.findByText("Statement of work");

    await userEvent.click(screen.getByRole("button", { name: "Archive" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    answer = () => hang.promise;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_DOCUMENT}` }));
    await screen.findByText("Signed addendum");

    expect(screen.queryByText(/The document was busy/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // Nothing was sent against 42 on the way out.
    expect(asked(`/projects/${PROJECT}/documents/${OTHER_DOCUMENT}/archive`, "POST")).toBe(0);

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
  });
});

describe("a held message does not cross a project change", () => {
  function DocumentsByParam() {
    return <ProjectDocuments projectId={Number(useParams().projectId)} />;
  }

  function listRoute(projectId: number, actions: () => DocumentCollectionActions = collectionActions) {
    route(
      api(`/projects/${projectId}/documents`),
      () =>
        json(
          200,
          envelope(
            documentList({
              items: [
                documentRead({
                  id: projectId === PROJECT ? DOCUMENT : 71,
                  project_id: projectId,
                  title: projectId === PROJECT ? "Statement of work" : "Change order",
                  latest_revision: revisionRead({ id: projectId === PROJECT ? 301 : 701 }),
                }),
              ],
              allowed_actions: actions(),
            }),
            documentMeta(),
          ),
        ),
      "GET",
    );
  }

  it("takes a pending export-all retry with it", async () => {
    listRoute(PROJECT);
    listRoute(OTHER_PROJECT);
    const hang = deferred();
    let answer: () => Response | Promise<Response> = busy;
    route(api(`/projects/${PROJECT}/documents/export`), () => answer(), "GET");
    provide(
      <>
        <NavigateTo to={`/projects/${OTHER_PROJECT}/documents`} label={`open-${OTHER_PROJECT}`} />
        <Routes>
          <Route path="/projects/:projectId/documents" element={<DocumentsByParam />} />
        </Routes>
      </>,
      `/projects/${PROJECT}/documents`,
    );

    await screen.findByRole("row", { name: /Statement of work/ });
    await userEvent.click(screen.getByRole("button", { name: "Export all (ZIP)" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    answer = () => hang.promise;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_PROJECT}` }));
    await screen.findByRole("row", { name: /Change order/ });

    expect(screen.queryByText(/The document was busy/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    expect(screen.queryByText(/The document was busy/)).toBeNull();
  });
});
