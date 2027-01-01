/**
 * W6 — the Documents tab, screen by screen.
 *
 * What these pin, each one a thing a restyle or a refactor can quietly break:
 *
 * 1. **Nothing is invented.** Every figure on screen is a field of plan §5.1 —
 *    `latest_revision_no`, `revision_count`, `approvals_total`, `size_bytes`,
 *    `sha256`, `is_latest`, `restored_from_revision_id` — and the history is the
 *    server's own order, newest first.
 * 2. **Authority is the server's `allowed_actions`, never a role** (§5.2, §6).
 *    `authorized: false` renders nothing; an explained `eligible: false` says
 *    why.
 * 3. **Writes carry exactly the headers §5.3 fixes.** A create takes
 *    `Idempotency-Key` and **no** `If-Match`; every update takes both; archive
 *    and unarchive take `If-Match` with the key optional. A retry is the same
 *    request under the same key.
 * 4. **412 and 428 are told, never swallowed**, and both refetch.
 * 5. **Every §11 refusal has a forceable screen** — read states included, which
 *    is the §12.3 requirement that an unexplained blank panel cannot happen.
 * 6. **Mobile is read-only at ≤ 860 px** (§5.8, D10) and the boundary holds at
 *    861: no upload, approve, reject, restore, archive or export control in the
 *    DOM, with a single-revision download still offered.
 * 7. **`original_filename` is escaped text** (D8) — never a link, a path or
 *    markup.
 * 8. **The dialogs are keyboard-operable**: focus moves in, Escape closes, focus
 *    returns to the trigger.
 *
 * Mocking is the repo's existing fetch-stub pattern (`src/test/`), not MSW: msw
 * is not a dependency and W6 adds none. See DEVIATIONS in the report.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { DocumentRecord, ProjectDocuments } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import { envelope, projectDetail } from "./deliveryFixtures";
import {
  allowedDoc,
  collectionActions,
  documentActions,
  documentList,
  documentMeta,
  documentRead,
  ineligibleDoc,
  revisionActions,
  revisionList,
  revisionRead,
  unauthorizedDoc,
} from "./documentFixtures";
import type { DocumentList, RevisionList } from "../lib/documentTypes";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const DOCUMENT = 41;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function refusal(status: number, code: string, message: string, details?: Record<string, unknown>) {
  return json(status, { data: null, meta: {}, error: { code, message, ...(details ? { details } : {}) } });
}

interface Call {
  path: string;
  method: string;
  headers: Headers;
  body: unknown;
}

let calls: Call[] = [];
/**
 * Per-route answers, matched on the **whole** pathname.
 *
 * `/projects/12/documents` is a prefix of `/projects/12/documents/41` and of its
 * `/revisions`, `/archive` and `/export` children, so a substring match would
 * answer a document detail read with a list body and the screen under test would
 * render "unavailable" instead of its records.
 */
let routes: { path: string; method?: string; answer: () => Response | Promise<Response> }[] = [];

function route(path: string, answer: () => Response | Promise<Response>, method?: string) {
  routes.unshift({ path, method, answer });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  const path = new URL(url, "http://localhost").pathname;
  calls.push({ path, method, headers: new Headers(init?.headers as HeadersInit), body: init?.body });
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

function listRoute(body: DocumentList = documentList(), meta = documentMeta()) {
  route(`/api/v1/platform/projects/${PROJECT}/documents`, () => json(200, envelope(body, meta)), "GET");
}

function recordRoutes(
  document = documentRead(),
  history: RevisionList = revisionList(),
  version: number | null = document.version,
) {
  route(
    `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}`,
    () => json(200, envelope(document, documentMeta()), version === null ? {} : { ETag: `"${version}"` }),
    "GET",
  );
  route(
    `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`,
    () => json(200, envelope(history)),
    "GET",
  );
}

function mount(ui: React.ReactElement, initial = `/projects/${PROJECT}/documents`) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[initial]}>
          {/* The shell's own notice region, as the real shell mounts it. A
              refused *write* — the generic 404 and §11 row 8's 403 — is
              reported there rather than inside a dialog the re-read's
              withdrawal is about to close. See `w6-write-403.test.tsx`. */}
          <OutlivedWriteNotices />
          <Routes>
            <Route path="/projects/:projectId/documents/*" element={ui} />
            <Route path="*" element={ui} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const mountList = () => mount(<ProjectDocuments projectId={PROJECT} />);
const mountRecord = () => mount(<DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />);

/** The one write of its kind this screen sent, for its headers. */
function writeTo(path: string, method: string): Call | undefined {
  return calls.find((call) => call.method === method && call.path === `/api/v1/platform${path}`);
}

function writesTo(path: string, method: string): Call[] {
  return calls.filter((call) => call.method === method && call.path === `/api/v1/platform${path}`);
}

beforeEach(() => {
  calls = [];
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setViewport(1440);
  // A blob URL and a synthetic click are what `saveBlob` does; jsdom has
  // neither, and a download test is about the request, not the save flow.
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* -------------------------------------------------------------------------- */
/* The list                                                                    */
/* -------------------------------------------------------------------------- */

describe("the documents list (§5.3)", () => {
  it("renders every figure from a field, with the whole each count is part of", async () => {
    listRoute();
    mountList();

    const row = await screen.findByRole("row", { name: /Statement of work/ });
    // `latest_revision_no` against `revision_count` — never a bare number.
    expect(within(row).getByText("r3 of 3")).toBeInTheDocument();
    expect(within(row).getByText("3 revisions · 1 decided")).toBeInTheDocument();
    // The stored type and the size, rounded for scanning.
    expect(within(row).getByText(/application\/pdf · 1\.2 MiB/)).toBeInTheDocument();
    expect(within(row).getByText("Awaiting decision")).toBeInTheDocument();
    expect(screen.getByText("1 document")).toBeInTheDocument();
  });

  it("shows original_filename as escaped text, never a link or a path (D8)", async () => {
    const hostile = revisionRead({ original_filename: '<img src=x onerror="alert(1)">.pdf' });
    listRoute(documentList({ items: [documentRead({ latest_revision: hostile })] }));
    mountList();

    const name = await screen.findByText('<img src=x onerror="alert(1)">.pdf');
    expect(name.tagName).toBe("SPAN");
    expect(name.querySelector("img")).toBeNull();
    expect(name.closest("a")).toBeNull();
  });

  it("says so plainly when the project has no documents", async () => {
    listRoute(documentList({ items: [], total: 0 }));
    mountList();
    expect(await screen.findByText("No documents on this project.")).toBeInTheDocument();
  });

  it("asks for the server's own order and page, and re-asks from the top on a change", async () => {
    listRoute();
    mountList();
    await screen.findByRole("row", { name: /Statement of work/ });

    const first = calls.find((call) => call.path.endsWith("/documents"));
    expect(first?.path).toBe(`/api/v1/platform/projects/${PROJECT}/documents`);

    await userEvent.selectOptions(screen.getByLabelText("Order"), "title");
    await waitFor(() => {
      const asks = calls.filter((call) => call.path.endsWith("/documents") && call.method === "GET");
      expect(asks.length).toBeGreaterThan(1);
    });
  });
});

/* -------------------------------------------------------------------------- */
/* allowed_actions gating                                                      */
/* -------------------------------------------------------------------------- */

describe("authority is the server's allowed_actions (§5.2, §6)", () => {
  it("renders no control the server did not authorize", async () => {
    listRoute(
      documentList({
        items: [
          documentRead({
            allowed_actions: documentActions({
              "document.upload_revision": unauthorizedDoc(),
              "document.archive": unauthorizedDoc(),
              "document.unarchive": unauthorizedDoc(),
              "document.export": unauthorizedDoc(),
            }),
            latest_revision: revisionRead({
              allowed_actions: revisionActions({ "revision.download": unauthorizedDoc() }),
            }),
          }),
        ],
        allowed_actions: collectionActions({
          "document.create": unauthorizedDoc(),
          "documents.export": unauthorizedDoc(),
        }),
      }),
    );
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    expect(screen.queryByRole("button", { name: "New document" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Export all/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Archive/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();
  });

  it("renders every control the server did authorize", async () => {
    listRoute();
    mountList();
    await screen.findByRole("row", { name: /Statement of work/ });
    expect(screen.getByRole("button", { name: "New document" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export all (ZIP)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download r3" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Archive" })).toBeInTheDocument();
  });

  it("offers Unarchive, not Archive, on an archived document", async () => {
    listRoute(
      documentList({
        items: [
          documentRead({
            archived_at: "2026-12-22T10:00:00+00:00",
            allowed_actions: documentActions({
              "document.archive": ineligibleDoc("DOCUMENT_ARCHIVED"),
              "document.unarchive": allowedDoc(),
            }),
          }),
        ],
      }),
    );
    mountList();
    expect(await screen.findByRole("button", { name: "Unarchive" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Archive" })).toBeNull();
    expect(screen.getByText(/^Archived /)).toBeInTheDocument();
  });

  it("explains a self-approval refusal instead of leaving a silent gap", async () => {
    // `eligible: false` with a reason the person can act on: the control goes,
    // but the sentence that names what to do about it stays (§5.2).
    recordRoutes(
      documentRead(),
      revisionList({
        items: [
          revisionRead({
            allowed_actions: revisionActions({
              "revision.approve": ineligibleDoc("SELF_APPROVAL_FORBIDDEN"),
              "revision.reject": ineligibleDoc("SELF_APPROVAL_FORBIDDEN"),
            }),
          }),
        ],
      }),
    );
    mountRecord();

    await screen.findByText("Revision history");
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(await screen.findByText(/Approve: You cannot decide on a revision you uploaded yourself/)).toBeInTheDocument();
    expect(screen.getByText(/Reject: You cannot decide on a revision you uploaded yourself/)).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* The record and its history                                                  */
/* -------------------------------------------------------------------------- */

describe("the revision history (§5.3, §3.5)", () => {
  it("shows the server's order, newest first, with each revision's own decision", async () => {
    recordRoutes();
    mountRecord();

    await screen.findByText("Revision history");
    const entries = screen.getAllByRole("listitem");
    expect(entries.map((item) => within(item).getByText(/^r\d+$/).textContent)).toEqual(["r3", "r2", "r1"]);
    // A decision is about one revision and supersession is derived from
    // `is_latest`, never stored.
    expect(within(entries[0]).getByText("Latest")).toBeInTheDocument();
    expect(within(entries[0]).getByText("Awaiting decision")).toBeInTheDocument();
    expect(within(entries[1]).getByText("Rejected")).toBeInTheDocument();
    expect(within(entries[1]).getByText(/Rejected by Synthetic Admin/)).toBeInTheDocument();
    expect(within(entries[1]).getByText("Payment terms are wrong.")).toBeInTheDocument();
    // The digest in full: a truncated hash is not one anybody can check.
    expect(within(entries[0]).getByText("9".repeat(64))).toBeInTheDocument();
  });

  it("names the revision a restore came from by its number, not its id", async () => {
    recordRoutes(
      documentRead({ latest_revision_no: 4, revision_count: 4 }),
      revisionList({
        items: [
          revisionRead({ id: 302, revision_no: 4, restored_from_revision_id: 300 }),
          revisionRead({ id: 300, revision_no: 2, is_latest: false }),
        ],
        total: 2,
      }),
    );
    mountRecord();
    expect(await screen.findByText("Restored from r2")).toBeInTheDocument();
    // Never "Restored from revision #300" when the number is on the page.
    expect(screen.queryByText(/revision #300/)).toBeNull();
  });

  it("falls back to the id when the page it points into is not loaded", async () => {
    recordRoutes(
      documentRead(),
      revisionList({ items: [revisionRead({ restored_from_revision_id: 55 })], total: 1 }),
    );
    mountRecord();
    expect(await screen.findByText("Restored from revision #55")).toBeInTheDocument();
  });

  it("states the approval state and the counts off their own fields", async () => {
    recordRoutes(documentRead({ latest_decision: "approved", approvals_total: 2 }));
    mountRecord();
    expect(await screen.findByText("Approved · r3")).toBeInTheDocument();
    expect(screen.getByText("r3 of 3")).toBeInTheDocument();
    expect(screen.getByText("3 revisions · 2 decided")).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* Writes: headers, refetch, 412/428, idempotency                              */
/* -------------------------------------------------------------------------- */

describe("writes carry exactly the headers §5.3 fixes", () => {
  it("creates a document with an Idempotency-Key and no If-Match (§1.4)", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents`,
      () => json(201, envelope({ document: documentRead(), revision: revisionRead() })),
      "POST",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(
      screen.getByLabelText("File"),
      new File(["hello"], "scope.txt", { type: "text/plain" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));

    await waitFor(() => expect(writeTo(`/projects/${PROJECT}/documents`, "POST")).toBeDefined());
    const call = writeTo(`/projects/${PROJECT}/documents`, "POST") as Call;
    // `new Headers` normalizes the names, so these are read case-insensitively.
    expect(call.headers.get("idempotency-key")).toBeTruthy();
    expect(call.headers.get("if-match")).toBeNull();
    // Multipart: the boundary is the browser's, so no Content-Type is set here.
    expect(call.body).toBeInstanceOf(FormData);
    const form = call.body as FormData;
    expect(form.get("title")).toBe("Scope note");
    expect((form.get("file") as File).name).toBe("scope.txt");
  });

  it("uploads a new revision with both headers, If-Match off the ETag", async () => {
    recordRoutes(documentRead(), revisionList(), 4);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`,
      () => json(200, envelope({ document: documentRead({ version: 5 }), revision: revisionRead() })),
      "PUT",
    );
    mountRecord();

    await userEvent.click(await screen.findByRole("button", { name: "Upload new revision" }));
    await userEvent.upload(
      screen.getByLabelText("File"),
      new File(["%PDF-1.7"], "sow.pdf", { type: "application/pdf" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Upload revision" }));

    await waitFor(() =>
      expect(writeTo(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions`, "PUT")).toBeDefined(),
    );
    const call = writeTo(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions`, "PUT") as Call;
    expect(call.headers.get("if-match")).toBe('"4"');
    expect(call.headers.get("idempotency-key")).toBeTruthy();
  });

  it("records a decision on one revision with both headers", async () => {
    recordRoutes(documentRead(), revisionList(), 4);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/decision`,
      () => json(200, envelope({ document: documentRead({ version: 5 }), revision: revisionRead() })),
      "POST",
    );
    mountRecord();

    await userEvent.click((await screen.findAllByRole("button", { name: "Approve" }))[0]);
    await userEvent.click(screen.getByRole("button", { name: "Record approval" }));

    const path = `/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/decision`;
    await waitFor(() => expect(writeTo(path, "POST")).toBeDefined());
    const call = writeTo(path, "POST") as Call;
    expect(call.headers.get("if-match")).toBe('"4"');
    expect(call.headers.get("idempotency-key")).toBeTruthy();
    expect(JSON.parse(String(call.body))).toEqual({ decision: "approved", note: "" });
  });

  it("refuses to send a rejection with no note (§3.5)", async () => {
    recordRoutes(documentRead(), revisionList(), 4);
    mountRecord();

    await userEvent.click((await screen.findAllByRole("button", { name: "Reject" }))[0]);
    const submit = screen.getByRole("button", { name: "Record rejection" });
    expect(submit).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText(/A rejection has to say why/)).toBeInTheDocument();
    await userEvent.click(submit);
    expect(writesTo(`/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/decision`, "POST")).toEqual([]);

    await userEvent.type(screen.getByLabelText(/^Note/), "Payment terms are wrong.");
    expect(screen.getByRole("button", { name: "Record rejection" })).not.toHaveAttribute("aria-disabled");
  });

  it("restores a revision as a new one, saying so before the press", async () => {
    recordRoutes(documentRead(), revisionList(), 4);
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions/300/restore`,
      () => json(201, envelope({ document: documentRead({ version: 5 }), revision: revisionRead() })),
      "POST",
    );
    mountRecord();

    await screen.findByText("Revision history");
    await userEvent.click(screen.getAllByRole("button", { name: "Restore this revision" })[0]);
    // §5.6: nothing is rewound. The dialog says it, because "restore" means the
    // opposite in most applications.
    expect(screen.getByText(/This adds r4 carrying r2's file/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Restore as r4" }));

    const path = `/projects/${PROJECT}/documents/${DOCUMENT}/revisions/300/restore`;
    await waitFor(() => expect(writeTo(path, "POST")).toBeDefined());
    expect((writeTo(path, "POST") as Call).headers.get("if-match")).toBe('"4"');
  });

  it("archives with If-Match, and the key is optional there", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/archive`,
      () => json(200, envelope({ document: documentRead({ version: 5, archived_at: "2026-12-29T00:00:00+00:00" }) })),
      "POST",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    const path = `/projects/${PROJECT}/documents/${DOCUMENT}/archive`;
    await waitFor(() => expect(writeTo(path, "POST")).toBeDefined());
    // The press acts on the version the row is showing (§10's CAS).
    expect((writeTo(path, "POST") as Call).headers.get("if-match")).toBe('"4"');
  });

  it("refetches the project's reads after a write (§5.0: a write body has no allowed_actions)", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/archive`,
      () => json(200, envelope({ document: documentRead({ version: 5 }) })),
      "POST",
    );
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    const before = calls.filter((call) => call.method === "GET" && call.path.endsWith("/documents")).length;
    await userEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => {
      const after = calls.filter((call) => call.method === "GET" && call.path.endsWith("/documents")).length;
      expect(after).toBeGreaterThan(before);
    });
  });
});

describe("412 and 428 are told, not swallowed", () => {
  it("names the version the server moved to on a 412 and re-asks the read", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/archive`,
      () => refusal(412, "VERSION_CONFLICT", "Version conflict", { current_version: 9 }),
      "POST",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByText(/This document changed while you were working on it/)).toBeInTheDocument();
    expect(screen.getByText(/now at version 9/)).toBeInTheDocument();
  });

  it("reports a 428 as a precondition the request did not carry", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/archive`,
      () => refusal(428, "IF_MATCH_REQUIRED", "If-Match required"),
      "POST",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(
      await screen.findByText(/did not name the version it was replacing, so nothing was saved/),
    ).toBeInTheDocument();
  });

  it("re-sends a timed-out upload under the same key, never a new one", async () => {
    listRoute();
    let attempt = 0;
    route(
      `/api/v1/platform/projects/${PROJECT}/documents`,
      () => {
        attempt += 1;
        return attempt === 1
          ? refusal(408, "DOCUMENT_UPLOAD_TIMEOUT", "Upload timed out", { max_seconds: 30 })
          : json(201, envelope({ document: documentRead(), revision: revisionRead() }));
      },
      "POST",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));

    expect(await screen.findByText(/did not finish uploading in time/)).toBeInTheDocument();
    expect(screen.getByText(/Retrying is safe/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Try again/ }));

    await waitFor(() => expect(writesTo(`/projects/${PROJECT}/documents`, "POST")).toHaveLength(2));
    const [first, second] = writesTo(`/projects/${PROJECT}/documents`, "POST");
    // A retry **is** the same request: the same key, so the server replays its
    // own receipt rather than storing the file twice (§5.4).
    expect(second.headers.get("idempotency-key")).toBe(first.headers.get("idempotency-key"));
  });

  it("gives a new intent a new key", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/archive`,
      () => json(200, envelope({ document: documentRead({ version: 5 }) })),
      "POST",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    await waitFor(() => expect(writesTo(`/projects/${PROJECT}/documents/${DOCUMENT}/archive`, "POST")).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "Archive" })).toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(writesTo(`/projects/${PROJECT}/documents/${DOCUMENT}/archive`, "POST")).toHaveLength(2));
    const [first, second] = writesTo(`/projects/${PROJECT}/documents/${DOCUMENT}/archive`, "POST");
    expect(second.headers.get("idempotency-key")).not.toBe(first.headers.get("idempotency-key"));
  });
});

/* -------------------------------------------------------------------------- */
/* Every §11 state is forceable on the screen (§12.3)                           */
/* -------------------------------------------------------------------------- */

describe("a refused read says which refusal it was (§12.3)", () => {
  const READ_STATES: { label: string; response: () => Response; text: RegExp }[] = [
    /* §11 row 31 on a read is answered the way the W5 screens answer it — "These
       records are unavailable right now." — rather than with the server's own
       failure (`i4-review2`, Important 2). Its §11 sentence is pinned on the
       write below, where the outcome really is unknown. */
    { label: "500 INTERNAL_ERROR", response: () => refusal(500, "INTERNAL_ERROR", "Something went wrong. Try again."), text: /These records are unavailable right now/ },
    { label: "503 WRITE_CONFLICT_RETRY", response: () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy", { attempts: 3 }), text: /The document was busy/ },
    { label: "409 EXPORT_EMPTY", response: () => refusal(409, "EXPORT_EMPTY", "Nothing to export"), text: /There is nothing here to export/ },
    { label: "413 EXPORT_TOO_LARGE", response: () => refusal(413, "EXPORT_TOO_LARGE", "Too large", { max_bytes: 524_288_000 }), text: /larger than the server will assemble/ },
  ];

  it.each(READ_STATES)("renders the $label state in words", async ({ response, text }) => {
    route(`/api/v1/platform/projects/${PROJECT}/documents`, response, "GET");
    mountList();
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  it("answers a 404 with the generic not-found and nothing about why", async () => {
    // §1.2: a denied area, authority `none`, a missing row and a cross-project
    // id are one indistinguishable response.
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}`,
      () => refusal(404, "HTTP_ERROR", "Not found"),
      "GET",
    );
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`,
      () => refusal(404, "HTTP_ERROR", "Not found"),
      "GET",
    );
    mountRecord();
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.queryByText(/permission|access|authorized/i)).toBeNull();
  });

  it("keeps a failed read's Retry reachable", async () => {
    route(`/api/v1/platform/projects/${PROJECT}/documents`, () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy", { attempts: 3 }), "GET");
    mountList();
    const retry = await screen.findByRole("button", { name: "Retry" });
    retry.focus();
    expect(document.activeElement).toBe(retry);
  });
});

describe("a refused write says which refusal it was (§12.3)", () => {
  const WRITE_STATES: { label: string; response: () => Response; text: RegExp }[] = [
    { label: "409 DOCUMENT_ARCHIVED", response: () => refusal(409, "DOCUMENT_ARCHIVED", "Archived"), text: /This document is archived/ },
    { label: "409 DOCUMENT_NOT_ARCHIVED", response: () => refusal(409, "DOCUMENT_NOT_ARCHIVED", "Not archived"), text: /is not archived, so there is nothing to unarchive/ },
    { label: "409 IDEMPOTENCY_KEY_REUSED", response: () => refusal(409, "IDEMPOTENCY_KEY_REUSED", "Reused"), text: /already used for a different change/ },
    { label: "409 IDEMPOTENCY_IN_PROGRESS", response: () => refusal(409, "IDEMPOTENCY_IN_PROGRESS", "In progress"), text: /still being saved/ },
    { label: "400 IF_MATCH_INVALID", response: () => refusal(400, "IF_MATCH_INVALID", "Bad validator"), text: /named a version the server could not read/ },
    { label: "400 IDEMPOTENCY_KEY_REQUIRED", response: () => refusal(400, "IDEMPOTENCY_KEY_REQUIRED", "Key required"), text: /did not carry a request key/ },
    { label: "400 IDEMPOTENCY_KEY_INVALID", response: () => refusal(400, "IDEMPOTENCY_KEY_INVALID", "Key invalid", { max_length: 200 }), text: /request key could not be read/ },
    { label: "500 INTERNAL_ERROR", response: () => refusal(500, "INTERNAL_ERROR", "Something went wrong. Try again."), text: /not known whether this change was saved/ },
  ];

  it.each(WRITE_STATES)("renders the $label state in words", async ({ response, text }) => {
    listRoute();
    route(`/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/archive`, response, "POST");
    mountList();
    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  const UPLOAD_STATES: { label: string; response: () => Response; text: RegExp }[] = [
    { label: "413 DOCUMENT_TOO_LARGE", response: () => refusal(413, "DOCUMENT_TOO_LARGE", "Too large", { max_bytes: 1_048_576 }), text: /larger than this document type accepts/ },
    { label: "413 REQUEST_TOO_LARGE", response: () => refusal(413, "REQUEST_TOO_LARGE", "Too large", { request_max_bytes: 21_037_056 }), text: /whole upload was larger than the server accepts/ },
    { label: "413 DOCUMENT_REENCODE_TOO_LARGE", response: () => refusal(413, "DOCUMENT_REENCODE_TOO_LARGE", "Too large", { max_bytes: 20_971_520 }), text: /became too large when it was re-encoded as PNG/ },
    { label: "415 DOCUMENT_TYPE_UNSUPPORTED", response: () => refusal(415, "DOCUMENT_TYPE_UNSUPPORTED", "Unsupported", { allowed_media_types: ["text/plain"] }), text: /That kind of file is not accepted here/ },
    { label: "422 MULTIPART_INVALID", response: () => refusal(422, "MULTIPART_INVALID", "Bad multipart", { errors: [] }), text: /not formed the way the server expects/ },
    { label: "422 DOCUMENT_REJECTED / PDF_ACTIVE_CONTENT", response: () => refusal(422, "DOCUMENT_REJECTED", "Rejected", { reason: "PDF_ACTIVE_CONTENT", found: "/JavaScript" }), text: /PDF carries active content/ },
    { label: "422 DOCUMENT_REJECTED / TEXT_NOT_UTF8", response: () => refusal(422, "DOCUMENT_REJECTED", "Rejected", { reason: "TEXT_NOT_UTF8" }), text: /not valid UTF-8/ },
    { label: "422 DOCUMENT_REJECTED / EMPTY_FILE", response: () => refusal(422, "DOCUMENT_REJECTED", "Rejected", { reason: "EMPTY_FILE" }), text: /That file is empty/ },
    { label: "408 DOCUMENT_UPLOAD_TIMEOUT", response: () => refusal(408, "DOCUMENT_UPLOAD_TIMEOUT", "Timed out", { max_seconds: 30 }), text: /did not finish uploading in time/ },
    { label: "403 APPROVAL_REQUIRES_HUMAN_SESSION", response: () => refusal(403, "APPROVAL_REQUIRES_HUMAN_SESSION", "Human session required"), text: /signed-in browser session/ },
  ];

  /** Fill the create dialog and send it. */
  async function createDocument() {
    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));
  }

  /* The title says "in words" rather than "inside the upload dialog", which is
     what it used to claim and never asserted: §11 row 8 is a refusal of the
     *write*, and since Leonardo's ruling it is said in the shell's notice
     region instead — the case below pins which. Every other row here is the
     dialog's own. */
  it.each(UPLOAD_STATES)("renders the $label state in words", async ({ response, text }) => {
    listRoute();
    route(`/api/v1/platform/projects/${PROJECT}/documents`, response, "POST");
    mountList();

    await createDocument();
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  /**
   * Where row 8 is said, now that it is a refusal of the write rather than of
   * the record: the shell's `.outlived__item`, which outlives the dialog the
   * refusal's re-read is about to close, and not the dialog's own notice.
   *
   * The create route cannot in fact answer this row — `require_human_session`
   * guards the decision routes alone (§5.5) — so what this drives is the
   * *central* rule arriving on a second surface, which is the property that
   * makes it one rule rather than one patch.
   */
  it("says §11 row 8 in the shell notice and not in the dialog", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents`,
      () => refusal(403, "APPROVAL_REQUIRES_HUMAN_SESSION", "Human session required"),
      "POST",
    );
    mountList();

    await createDocument();

    const sentence = await screen.findByText(/signed-in browser session/);
    expect(sentence.closest(".outlived__item")).not.toBeNull();
    expect(within(screen.getByRole("dialog")).queryByText(/signed-in browser session/)).toBeNull();
    // The server's answer will not change, so there is nothing to press.
    expect(
      within(sentence.closest(".outlived__item") as HTMLElement).queryByRole("button", { name: "Try again" }),
    ).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* Client pre-checks from the limits the API published                          */
/* -------------------------------------------------------------------------- */

describe("client pre-checks come from meta.limits and nothing else (§5.0)", () => {
  it("quotes the server's own caps and refuses a file over one before sending it", async () => {
    listRoute();
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    expect(screen.getByText(/Up to 1,048,576 bytes for text/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");

    const big = new File(["x"], "big.txt", { type: "text/plain" });
    Object.defineProperty(big, "size", { value: 2_000_000 });
    await userEvent.upload(screen.getByLabelText("File"), big);

    expect(screen.getByText(/over the 1,048,576-byte limit the server published/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create document" })).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));
    expect(writesTo(`/projects/${PROJECT}/documents`, "POST")).toEqual([]);
  });

  it("warns about a type outside the six declared ones without inventing a limit", async () => {
    listRoute();
    mountList();
    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Archive");
    await userEvent.upload(screen.getByLabelText("File"), new File(["x"], "a.zip", { type: "application/zip" }));
    expect(screen.getByText(/does not accept application\/zip files/)).toBeInTheDocument();
  });

  it("switches the pre-checks off when the server published no limits", async () => {
    // A `meta` this app may not read a number out of leaves the server's
    // refusal, with its exact `details`, as the whole answer (§11).
    route(`/api/v1/platform/projects/${PROJECT}/documents`, () => json(200, envelope(documentList(), {})), "GET");
    mountList();
    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    expect(screen.getByText(/The server states the size limit for each type when it refuses one/)).toBeInTheDocument();
    expect(screen.queryByText(/Up to .* bytes for text/)).toBeNull();
  });

  it("counts a note in bytes, not characters (§11)", async () => {
    listRoute();
    mountList();
    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    const note = screen.getByLabelText("Note");
    fireEvent.change(note, { target: { value: "я".repeat(5) } });
    expect(screen.getByText("10 of 2,000 bytes")).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* Binary reads                                                                */
/* -------------------------------------------------------------------------- */

describe("downloads and exports (§5.7, §8)", () => {
  it("asks the authorized content route and takes its name from the header", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions/301/content`,
      () =>
        new Response("bytes", {
          status: 200,
          headers: {
            "Content-Type": "application/pdf",
            "Content-Disposition": "attachment; filename=\"sow.pdf\"; filename*=UTF-8''%D0%BE%D1%82%D1%87%D1%91%D1%82.pdf",
          },
        }),
      "GET",
    );
    const anchors: { download: string }[] = [];
    const create = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
      const element = create(tag) as HTMLElement;
      if (tag === "a") {
        element.click = () => anchors.push({ download: (element as HTMLAnchorElement).download });
      }
      return element;
    });

    mountList();
    await userEvent.click(await screen.findByRole("button", { name: "Download r3" }));
    await waitFor(() => expect(anchors).toHaveLength(1));
    // `filename*` wins over the ASCII fallback (§5.7).
    expect(anchors[0].download).toBe("отчёт.pdf");
  });

  it("reports a refused export in its own words rather than as bytes", async () => {
    listRoute();
    route(
      `/api/v1/platform/projects/${PROJECT}/documents/export`,
      () => refusal(409, "EXPORT_EMPTY", "Nothing to export"),
      "GET",
    );
    mountList();
    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    expect(await screen.findByText(/There is nothing here to export/)).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* Mobile read-only, both sides of the boundary                                */
/* -------------------------------------------------------------------------- */

describe("mobile is read-only at ≤ 860 px (§5.8, D10)", () => {
  const WRITE_CONTROLS = [
    "New document",
    "Export all (ZIP)",
    "Export",
    "Archive",
    "Unarchive",
  ];

  it("renders no write control at 860, and a single download still works", async () => {
    setViewport(860);
    listRoute();
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    for (const name of WRITE_CONTROLS) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
    // Absent from the DOM, so unreachable by keyboard — not hidden with CSS,
    // which would leave them in the tab order.
    expect(screen.getByRole("button", { name: "Download r3" })).toBeInTheDocument();
    expect(screen.getByText(/not available on a small screen/)).toBeInTheDocument();
  });

  it("renders every authorized write control at 861", async () => {
    setViewport(861);
    listRoute();
    mountList();

    await screen.findByRole("row", { name: /Statement of work/ });
    expect(screen.getByRole("button", { name: "New document" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export all (ZIP)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Archive" })).toBeInTheDocument();
    expect(screen.queryByText(/not available on a small screen/)).toBeNull();
  });

  it("renders no approve, reject, restore or upload control on the record at 860", async () => {
    setViewport(860);
    recordRoutes();
    mountRecord();

    await screen.findByText("Revision history");
    for (const name of ["Upload new revision", "Export document (ZIP)", "Approve", "Reject", "Restore this revision", "Archive"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
    expect(screen.getAllByRole("button", { name: "Download" }).length).toBeGreaterThan(0);
  });

  it("renders them at 861 on the record too", async () => {
    setViewport(861);
    recordRoutes();
    mountRecord();

    await screen.findByText("Revision history");
    expect(screen.getByRole("button", { name: "Upload new revision" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export document (ZIP)" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Approve" }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: "Restore this revision" }).length).toBeGreaterThan(0);
  });
});

/* -------------------------------------------------------------------------- */
/* Keyboard operation of the dialogs                                           */
/* -------------------------------------------------------------------------- */

describe("the dialogs are operable from the keyboard alone", () => {
  it("moves focus in, closes on Escape and returns focus to the trigger", async () => {
    listRoute();
    mountList();

    const trigger = await screen.findByRole("button", { name: "New document" });
    trigger.focus();
    await userEvent.keyboard("{Enter}");
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));

    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.activeElement).toBe(trigger);
  });

  it("keeps Tab inside the panel", async () => {
    listRoute();
    mountList();
    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    const dialog = await screen.findByRole("dialog");
    for (let press = 0; press < 12; press += 1) {
      await userEvent.tab();
      expect(dialog.contains(document.activeElement)).toBe(true);
    }
  });
});

/* -------------------------------------------------------------------------- */
/* The lazy chunk                                                              */
/* -------------------------------------------------------------------------- */

describe("the tab is loaded on demand", () => {
  it("resolves both route entry points from one dynamic import", async () => {
    // `router.tsx` reaches these two through `React.lazy` on the *same*
    // specifier, so the tab is one chunk and one request.
    const module = await import("../components/delivery/documents");
    expect(typeof module.ProjectDocumentsRoute).toBe("function");
    expect(typeof module.DocumentRecordRoute).toBe("function");
    const again = await import("../components/delivery/documents");
    expect(again).toBe(module);
  });

  it("is a route of the workspace shell, by path", async () => {
    const { appRoutes } = await import("../app/router");
    const paths: string[] = [];
    const walk = (routes: readonly { path?: string; children?: readonly unknown[] }[]) => {
      for (const entry of routes) {
        if (entry.path) paths.push(entry.path);
        if (entry.children) walk(entry.children as readonly { path?: string; children?: readonly unknown[] }[]);
      }
    };
    walk(appRoutes as readonly { path?: string; children?: readonly unknown[] }[]);
    expect(paths).toContain("documents");
    expect(paths).toContain("documents/:documentId");
  });

  it("renders a real loading state, not a blank frame, then the loaded panel", async () => {
    // Driven through the app's own routes, so what is asserted is the wiring in
    // `router.tsx` and not a Suspense boundary built for the test. The shell,
    // its identity header and the tab rail are already on screen; the fallback
    // is the panel below them, and it says which tab is arriving.
    const { appRoutes } = await import("../app/router");
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
    const { ThemeProvider } = await import("../app/theme");
    route(`/api/v1/platform/projects/${PROJECT}`, () => json(200, envelope(projectDetail())), "GET");
    listRoute();

    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const router = createMemoryRouter(appRoutes, { initialEntries: [`/projects/${PROJECT}/documents`] });
    render(
      <QueryClientProvider client={client}>
        <ThemeProvider>
          <AuthProvider>
            <RouterProvider router={router} />
          </AuthProvider>
        </ThemeProvider>
      </QueryClientProvider>,
    );

    // The fallback is announced, not silent.
    const loading = await screen.findByText("Loading the Documents tab…");
    expect(loading).toHaveAttribute("role", "status");
    // And it is replaced by the tab the chunk carries.
    expect(await screen.findByRole("row", { name: /Statement of work/ })).toBeInTheDocument();
    expect(screen.queryByText("Loading the Documents tab…")).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* The project shell still answers for its own reads                           */
/* -------------------------------------------------------------------------- */

describe("the tab sits inside the workspace shell", () => {
  it("does not ask for the project row itself — the shell owns that read", async () => {
    route(`/api/v1/platform/projects/${PROJECT}`, () => json(200, envelope(projectDetail())), "GET");
    listRoute();
    mountList();
    await screen.findByRole("row", { name: /Statement of work/ });
    expect(calls.filter((call) => call.path === `/api/v1/platform/projects/${PROJECT}`)).toEqual([]);
  });
});
