/**
 * W6 — what a documents dialog is *about*, and what a refusal does to the
 * screen around it.
 *
 * Four rules, each one a thing a review round found this tab getting wrong:
 *
 * 1. **A dialog belongs to the record it was opened on.** One component serves
 *    every `/documents/:documentId`, so a dialog holding a chosen file survived
 *    a navigation while its submit read the *new* id and the *new* `If-Match`.
 * 2. **An open dialog is rendered from live authority** (§5.2, §6). The write
 *    hook refuses the request as it goes out; that is the server's protection,
 *    not the screen's, and a confirmation still offering "Record approval" after
 *    a refetch withdrew it is a control drawn from authority the server took
 *    back.
 * 3. **The 403 of §11 row 8 conceals nothing.** `require_human_session` raises
 *    it before any object is looked up (§5.5), so it refuses the *credential
 *    kind*, not the document. Treated as a denial it buried the project's reads
 *    and replaced the record with the generic not-found — which took the one
 *    sentence §12.3 lists for that row with it. Leonardo's write-403 ruling then
 *    moved where that sentence is *said* — to the shell notice, which outlives
 *    the dialog the re-read's withdrawal closes — and the other write 403,
 *    `"Account is disabled"`, keeps the burial it always had: the generic code
 *    is read as an ordinary denial and concealed, with no sign-out on that path
 *    (only a 401 reconciles the session).
 *    `w6-write-403.test.tsx` owns the rule; this file keeps the tab's half.
 * 4. **"The history has been reloaded" is a claim.** The copy table marks the
 *    states that leave this screen's reads stale (§11); before this the write
 *    hook refetched only for 412, 428 and an unknown outcome, so every 409
 *    conflict said it without doing it.
 *
 * Mocking is the repo's fetch-stub pattern, matched on the **whole** pathname:
 * `/documents/41` is a prefix of its own `/revisions` children.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { DocumentRecord, ProjectDocuments } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import {
  allowedDoc,
  collectionActions,
  documentList,
  documentMeta,
  documentRead,
  ineligibleDoc,
  revisionActions,
  revisionList,
  revisionRead,
  unauthorizedDoc,
} from "./documentFixtures";
import type { DocumentList, DocumentRead, RevisionList } from "../lib/documentTypes";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const DOCUMENT = 41;
/** The second record, for the navigation case. */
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

interface Call {
  path: string;
  method: string;
  headers: Headers;
}

let calls: Call[] = [];
let routes: { path: string; method?: string; answer: () => Response }[] = [];

function route(path: string, answer: () => Response, method?: string) {
  routes.unshift({ path, method, answer });
}

/** How many times a path was asked with a method — the refetch evidence. */
function countOf(path: string, method = "GET"): number {
  return calls.filter((call) => call.method === method && call.path === `/api/v1/platform${path}`).length;
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method, headers: new Headers(init?.headers as HeadersInit) });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.path === path && (entry.method === undefined || entry.method === method));
  if (hit) return hit.answer();
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
});

/** The media query the read-only rule reads. jsdom has no matchMedia at all. */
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

function listRoute(body: DocumentList = documentList()) {
  route(`/api/v1/platform/projects/${PROJECT}/documents`, () => json(200, envelope(body, documentMeta())), "GET");
}

function recordRoutes(
  documentId: number,
  document: DocumentRead = documentRead(),
  history: RevisionList = revisionList(),
) {
  route(
    `/api/v1/platform/projects/${PROJECT}/documents/${documentId}`,
    () => json(200, envelope(document, documentMeta()), { ETag: `"${document.version}"` }),
    "GET",
  );
  route(
    `/api/v1/platform/projects/${PROJECT}/documents/${documentId}/revisions`,
    () => json(200, envelope(history)),
    "GET",
  );
}

/** The mount hands back the client so a test can force a refetch itself. */
function mount(ui: React.ReactElement, initial: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[initial]}>
          {/* The shell's own notice region, as the real shell mounts it: a
              refused *write* is reported there rather than inside a dialog the
              re-read's withdrawal is about to close. See `w6-write-403`. */}
          <OutlivedWriteNotices />
          <Routes>
            <Route path="/projects/:projectId/documents/*" element={ui} />
            <Route path="*" element={ui} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/** A refetch of everything, the way a landed write's invalidation reaches it. */
async function refetchAll(client: QueryClient) {
  await act(async () => {
    await client.invalidateQueries();
  });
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
/* 1 — a dialog belongs to the record it was opened on                          */
/* -------------------------------------------------------------------------- */

describe("a dialog is bound to its record", () => {
  /** Both records, and a control that navigates between them. */
  function RecordByParam() {
    const { documentId } = useParams();
    return <DocumentRecord projectId={PROJECT} documentId={Number(documentId)} />;
  }

  function NavigateTo({ id }: { id: number }) {
    const navigate = useNavigate();
    return (
      <button type="button" onClick={() => navigate(`/projects/${PROJECT}/documents/${id}`)}>
        open-{id}
      </button>
    );
  }

  function mountTwoRecords() {
    recordRoutes(DOCUMENT, documentRead({ version: 8 }));
    recordRoutes(
      OTHER,
      documentRead({ id: OTHER, title: "Signed addendum", version: 2 }),
      revisionList({ items: [revisionRead({ id: 401, document_id: OTHER })], total: 1 }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents/${DOCUMENT}`]}>
            <NavigateTo id={OTHER} />
            <Routes>
              <Route path="/projects/:projectId/documents/:documentId" element={<RecordByParam />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
  }

  it("closes an upload dialog when the record under it changes", async () => {
    mountTwoRecords();
    await screen.findByText("Statement of work");

    await userEvent.click(screen.getByRole("button", { name: "Upload new revision" }));
    await userEvent.upload(
      screen.getByLabelText("File"),
      new File(["%PDF-1.7"], "for-document-41.pdf", { type: "application/pdf" }),
    );
    expect(screen.getByRole("button", { name: "Upload revision" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER}` }));
    await screen.findByText("Signed addendum");

    // The dialog went with the record: there is no submit left to press, so the
    // file chosen for 41 cannot reach 42 under 42's `If-Match`.
    expect(screen.queryByRole("button", { name: "Upload revision" })).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(countOf(`/projects/${PROJECT}/documents/${OTHER}/revisions`, "PUT")).toBe(0);
    expect(countOf(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions`, "PUT")).toBe(0);
  });

  it("opens the next record's dialog empty, holding no earlier file", async () => {
    mountTwoRecords();
    await screen.findByText("Statement of work");
    await userEvent.click(screen.getByRole("button", { name: "Upload new revision" }));
    await userEvent.upload(
      screen.getByLabelText("File"),
      new File(["%PDF-1.7"], "for-document-41.pdf", { type: "application/pdf" }),
    );

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER}` }));
    await screen.findByText("Signed addendum");
    await userEvent.click(screen.getByRole("button", { name: "Upload new revision" }));

    const file = screen.getByLabelText("File") as HTMLInputElement;
    expect(file.value).toBe("");
    expect(file.files?.length ?? 0).toBe(0);
    // And the description names the record it is actually on.
    expect(screen.getByText(/A new revision of “Signed addendum”/)).toBeInTheDocument();
  });

  it("closes a decision dialog when the record under it changes", async () => {
    mountTwoRecords();
    await screen.findByText("Statement of work");
    await userEvent.click((await screen.findAllByRole("button", { name: "Approve" }))[0]);
    expect(screen.getByRole("button", { name: "Record approval" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER}` }));
    await screen.findByText("Signed addendum");

    expect(screen.queryByRole("button", { name: "Record approval" })).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* 2 — an open dialog is rendered from live authority                           */
/* -------------------------------------------------------------------------- */

describe("an open dialog follows the server's authority", () => {
  it("closes the create dialog when a refetch withdraws document.create", async () => {
    let authorized = true;
    route(
      `/api/v1/platform/projects/${PROJECT}/documents`,
      () =>
        json(
          200,
          envelope(
            documentList({
              allowed_actions: collectionActions({
                "document.create": authorized ? allowedDoc(null) : unauthorizedDoc(),
              }),
            }),
            documentMeta(),
          ),
        ),
      "GET",
    );
    const { client } = mount(<ProjectDocuments projectId={PROJECT} />, `/projects/${PROJECT}/documents`);

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    expect(screen.getByRole("button", { name: "Create document" })).toBeInTheDocument();

    authorized = false;
    await refetchAll(client);

    // Not merely disabled: a control the server no longer offers is not rendered
    // at all, so it cannot hold focus either (§5.2).
    await waitFor(() => expect(screen.queryByRole("button", { name: "Create document" })).toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "New document" })).toBeNull();
  });

  it("closes the decision dialog when a refetch withdraws revision.approve", async () => {
    let decided = false;
    recordRoutes(DOCUMENT);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`,
      () =>
        json(
          200,
          envelope(
            revisionList({
              items: [
                revisionRead({
                  allowed_actions: revisionActions(
                    decided
                      ? {
                          "revision.approve": ineligibleDoc("REVISION_ALREADY_DECIDED"),
                          "revision.reject": ineligibleDoc("REVISION_ALREADY_DECIDED"),
                        }
                      : {},
                  ),
                }),
              ],
              total: 1,
            }),
          ),
        ),
      "GET",
    );
    const { client } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(screen.getByRole("button", { name: "Record approval" })).toBeInTheDocument();

    decided = true;
    await refetchAll(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Record approval" })).toBeNull());
  });

  it("closes the restore dialog when the named revision leaves the history", async () => {
    let listed = true;
    recordRoutes(DOCUMENT);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`,
      () =>
        json(
          200,
          envelope(
            revisionList({
              items: listed
                ? [
                    revisionRead(),
                    revisionRead({
                      id: 300,
                      revision_no: 2,
                      is_latest: false,
                      allowed_actions: revisionActions({ "revision.restore": allowedDoc() }),
                    }),
                  ]
                : [revisionRead()],
              total: listed ? 2 : 1,
            }),
          ),
        ),
      "GET",
    );
    const { client } = mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    // Only r2 offers a restore: restoring the latest is `REVISION_ALREADY_LATEST`,
    // which the screen omits rather than restating the Latest chip beside it.
    await userEvent.click(await screen.findByRole("button", { name: "Restore this revision" }));
    expect(screen.getByRole("button", { name: "Restore as r4" })).toBeInTheDocument();

    listed = false;
    await refetchAll(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Restore as r4" })).toBeNull());
  });
});

/* -------------------------------------------------------------------------- */
/* 3 — §11 row 8 refuses the credential, not the record                         */
/* -------------------------------------------------------------------------- */

describe("the human-session 403 (§11 row 8, §5.5)", () => {
  /**
   * Where the sentence is said moved with Leonardo's write-403 ruling, and the
   * reason it had to is the second half of this row's problem. Not burying kept
   * the record on screen, but the explanation was drawn inside the decision
   * dialog — and the re-read the refusal sets off withdraws the action, which
   * closes that dialog and takes the sentence with it. So the refusal is
   * published to the shell's `.outlived__item`, where it outlives the control,
   * and the surface's own notice is cleared so it is said once. That rule is
   * `w6-write-403.test.tsx`; this case pins the part that is this tab's — the
   * record is not concealed, and the words are §11 row 8's own.
   */
  it("explains itself over the record instead of concealing it", async () => {
    recordRoutes(DOCUMENT);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/decision`,
      () => refusal(403, "APPROVAL_REQUIRES_HUMAN_SESSION", "Refused"),
      "POST",
    );
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await userEvent.click(screen.getByRole("button", { name: "Record approval" }));

    const named = await screen.findByText(/revision 3$/, { selector: ".outlived__record" });
    const item = named.closest(".outlived__item") as HTMLElement;
    expect(item).toHaveTextContent(/A decision on a revision has to come from a signed-in browser session/);
    // Both halves of the row's copy: the hint is the only actionable thing
    // about this refusal.
    expect(item).toHaveTextContent(/an API token cannot approve or reject/);
    // The record is still a record: this 403 is decided before any object is
    // looked up, so it says nothing about whether this document is visible.
    expect(screen.queryByText("Page not found")).toBeNull();
    expect(screen.getByText("Statement of work")).toBeInTheDocument();
    expect(screen.getByText(/Newest first/)).toBeInTheDocument();
    /* And the record is re-read exactly once more. Not because this row leaves
       the reads stale — §11 row 8 carries no `details` and `documentReadsStale`
       answers false for it, which is what the third case in this file pins — but
       because clause 3 of the write-refusal rule re-reads whatever the refused
       write named: the refreshed `allowed_actions` are the only honest way to
       show "you may no longer do this", and the notice above now says where
       that read has got to. */
    await waitFor(() => expect(countOf(`/projects/${PROJECT}/documents/${DOCUMENT}`)).toBe(2));
    expect(item).toHaveTextContent(/has been re-read/);
  });

  it("leaves the other write 403 — a disabled account — to the ordinary denial handling, which conceals", async () => {
    recordRoutes(DOCUMENT);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/decision`,
      () => refusal(403, "HTTP_ERROR", "Account is disabled"),
      "POST",
    );
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await userEvent.click(screen.getByRole("button", { name: "Record approval" }));

    expect(await screen.findByText("Page not found")).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* 4 — a conflict that says the reads were reloaded, reloads them               */
/* -------------------------------------------------------------------------- */

describe("conflicts that leave this screen's reads stale (§11)", () => {
  it("refetches the record and its history after REVISION_SEQUENCE_CONFLICT", async () => {
    recordRoutes(DOCUMENT);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`,
      () => refusal(409, "REVISION_SEQUENCE_CONFLICT"),
      "PUT",
    );
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await screen.findByText("Statement of work");
    expect(countOf(`/projects/${PROJECT}/documents/${DOCUMENT}`)).toBe(1);
    expect(countOf(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions`)).toBe(1);

    await userEvent.click(screen.getByRole("button", { name: "Upload new revision" }));
    await userEvent.upload(screen.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));
    await userEvent.click(screen.getByRole("button", { name: "Upload revision" }));

    expect(await screen.findByText(/Another revision landed first/)).toBeInTheDocument();
    expect(screen.getByText(/The history has been reloaded/)).toBeInTheDocument();
    // The sentence is a claim, and this is it being true.
    await waitFor(() => expect(countOf(`/projects/${PROJECT}/documents/${DOCUMENT}`)).toBe(2));
    await waitFor(() => expect(countOf(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions`)).toBe(2));
  });

  it("refetches the list after a 409 DOCUMENT_ARCHIVED on archive", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/archive`,
      () => refusal(409, "DOCUMENT_ARCHIVED"),
      "POST",
    );
    mount(<ProjectDocuments projectId={PROJECT} />, `/projects/${PROJECT}/documents`);

    await screen.findByRole("row", { name: /Statement of work/ });
    expect(countOf(`/projects/${PROJECT}/documents`)).toBe(1);

    await userEvent.click(screen.getByRole("button", { name: "Archive" }));

    expect(await screen.findByText(/This document is archived/)).toBeInTheDocument();
    await waitFor(() => expect(countOf(`/projects/${PROJECT}/documents`)).toBe(2));
  });

  it("leaves the reads alone for a refusal that says nothing about them", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents`,
      () => refusal(415, "DOCUMENT_TYPE_UNSUPPORTED", "Refused", { allowed_media_types: ["text/plain"] }),
      "POST",
    );
    mount(<ProjectDocuments projectId={PROJECT} />, `/projects/${PROJECT}/documents`);

    await screen.findByRole("row", { name: /Statement of work/ });
    await userEvent.click(screen.getByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));

    expect(await screen.findByText(/not accepted here/)).toBeInTheDocument();
    // A 415 refused the bytes; the list it was sent from did not move (§11 row
    // 26 carries no stale-reads flag).
    expect(countOf(`/projects/${PROJECT}/documents`)).toBe(1);
  });
});

/* -------------------------------------------------------------------------- */
/* The explanation survives the dialog that showed it                           */
/* -------------------------------------------------------------------------- */

describe("a refusal that withdraws the action it refused", () => {
  it("keeps its sentence on the record after the dialog closes", async () => {
    let decided = false;
    recordRoutes(DOCUMENT);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`,
      () =>
        json(
          200,
          envelope(
            revisionList({
              items: [
                revisionRead({
                  allowed_actions: revisionActions(
                    decided
                      ? {
                          "revision.approve": ineligibleDoc("REVISION_ALREADY_DECIDED"),
                          "revision.reject": ineligibleDoc("REVISION_ALREADY_DECIDED"),
                        }
                      : {},
                  ),
                }),
              ],
              total: 1,
            }),
          ),
        ),
      "GET",
    );
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/decision`,
      () => {
        decided = true;
        return refusal(409, "REVISION_ALREADY_DECIDED");
      },
      "POST",
    );
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await userEvent.click(screen.getByRole("button", { name: "Record approval" }));

    // The refusal leaves the reads stale, the refetch answers with the revision
    // decided, and that withdraws `revision.approve` — so the dialog closes.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Record approval" })).toBeNull());
    // The sentence is what happened, and it is still readable — on the record,
    // outside the dialog that is gone.
    expect(screen.queryByRole("dialog")).toBeNull();
    const said = screen.getByText(/already carries a decision/);
    expect(said.closest('[role="dialog"]')).toBeNull();
    expect(within(screen.getByRole("region", { name: "Document record" })).getByText(/already carries a decision/)).toBe(
      said,
    );
  });
});
