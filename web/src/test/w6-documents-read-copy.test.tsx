/**
 * W6-I4 — a failed Documents **read** may not speak about a change.
 *
 * The gate found both documents screens answering a failed *read* with the
 * write vocabulary: *"The change could not be confirmed, so it is not known
 * whether it was saved."* and *"Retrying is safe — it will not apply the change
 * twice."*, under a Retry, when **no change was attempted** — reproduced at
 * 1440, 390 and 320 px, while the three W5 screens driven through the same
 * harness used the read fallback (`documents/copy.ts:241`,
 * `shared/errors.ts:241-242`; Raphael's `e2e-desktop/d2-read-copy.json` and
 * `e2e-mobile/c-forced-error.json`).
 *
 * Every read surface this tab has is swept here, because the defect was in the
 * classification both screens share rather than in one panel:
 *
 * 1. the list read — `GET …/documents`;
 * 2. the record read — `GET …/documents/{id}`;
 * 3. the revision history read — `GET …/documents/{id}/revisions`;
 * 4. a single-revision download — `GET …/revisions/{id}/content`, the one
 *    read-adjacent control the compact shell keeps (§5.8, D10);
 * 5. an export — `GET …/documents/export`, which that shell renders no control
 *    for, so it is driven at 1440 only.
 *
 * Two faults per surface, the two the gate's own probe and §11 row 31 produce:
 * a dropped connection (`route.abort('failed')`, here a rejected fetch) and a
 * 500 `INTERNAL_ERROR`. What none of them may show is a sentence about
 * something being saved, unsaved or safe to re-apply. What each shows instead
 * is the read answer it has: a dropped connection has nothing to report beyond
 * "these records could not be had", which is the W5 fallback; a 500 does — the
 * server itself failed — and §12.3 asks for that to be said, so the sentence
 * keeps its cause and loses only its claim about a change ("Something went
 * wrong on the server." and no more).
 *
 * What is **not** changed, and is pinned here too: the same 500 on a *write*
 * keeps §11's unknown-outcome copy, because there the outcome really is
 * unknown.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider } from "../lib/auth";
import {
  DOWNLOAD_FAILURE_MESSAGE,
  DocumentRecord,
  ProjectDocuments,
  documentMessage,
  documentReadMessage,
} from "../components/delivery/documents";
import { READ_FAILURE_MESSAGE, deliveryMessage } from "../components/delivery/shared";
import { DOCUMENT_ERROR_CODES, DOCUMENT_REJECTED_REASONS } from "../lib/documentTypes";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import { documentList, documentMeta, documentRead, revisionList } from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const DOCUMENT = 41;
const REVISION = 301;

const listPath = `/api/v1/platform/projects/${PROJECT}/documents`;
const recordPath = `${listPath}/${DOCUMENT}`;
const historyPath = `${recordPath}/revisions`;
const contentPath = `${recordPath}/revisions/${REVISION}/content`;
const exportPath = `${listPath}/export`;

/**
 * Every phrase that is about a change. A read attempted none, so not one of
 * them may appear on a screen whose read failed.
 */
const CLAIMS_A_CHANGE =
  /not known whether|could not be confirmed|Retrying is safe|apply the change twice|nothing was (?:saved|stored|uploaded|added|changed|sent)/i;

/** The read answer the W5 screens already give (`project/parts.tsx:104`). */
const READ_FALLBACK = /unavailable right now/i;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function refusal(status: number, code: string, message: string) {
  return json(status, { data: null, meta: {}, error: { code, message } });
}

let routes: { path: string; method?: string; answer: () => Response | Promise<Response> }[] = [];

/** Matched on the whole pathname: `/documents` is a prefix of its children. */
function route(path: string, answer: () => Response | Promise<Response>, method?: string) {
  routes.unshift({ path, method, answer });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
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

function mount(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents`]}>
          <Routes>
            <Route path="*" element={ui} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const mountList = () => mount(<ProjectDocuments projectId={PROJECT} />);
const mountRecord = () => mount(<DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />);

/** A dropped connection, the fault the gate's probe injected. */
const dropped = () => Promise.reject(new TypeError("Failed to fetch"));
/** §11 row 31 on a read. */
const internal = () => refusal(500, "INTERNAL_ERROR", "Something went wrong. Try again.");

const FAULTS = [
  { label: "a dropped connection", answer: dropped, shows: READ_FALLBACK },
  { label: "a 500 INTERNAL_ERROR", answer: internal, shows: /Something went wrong on the server\./ },
] as const;

function listRoute() {
  route(listPath, () => json(200, envelope(documentList(), documentMeta())), "GET");
}

beforeEach(() => {
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setViewport(1440);
  // A blob URL and a synthetic click are what `saveBlob` does; jsdom has
  // neither, and a refused download never reaches them anyway.
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* -------------------------------------------------------------------------- */
/* The cached reads: the list, the record, the revision history                 */
/* -------------------------------------------------------------------------- */

describe.each([1440, 390, 320])("a failed documents read at %i px", (width) => {
  describe.each(FAULTS)("on $label", ({ answer, shows }) => {
    it("answers the list read as a read, not as a change", async () => {
      setViewport(width);
      route(listPath, answer, "GET");
      mountList();

      expect(await screen.findByText(shows)).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
      // Recovery is kept: the read is re-askable from the panel it failed on.
      expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    });

    it("answers the record read as a read, not as a change", async () => {
      setViewport(width);
      route(recordPath, answer, "GET");
      route(historyPath, () => json(200, envelope(revisionList())), "GET");
      mountRecord();

      expect(await screen.findByText(shows)).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
    });

    it("answers the revision history read as a read, not as a change", async () => {
      setViewport(width);
      route(recordPath, () => json(200, envelope(documentRead(), documentMeta()), { ETag: '"4"' }), "GET");
      route(historyPath, answer, "GET");
      mountRecord();

      expect(await screen.findByText(shows)).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
    });

    it("answers a refused revision download as a read, not as a change", async () => {
      setViewport(width);
      listRoute();
      route(contentPath, answer, "GET");
      mountList();

      await userEvent.click(await screen.findByRole("button", { name: /^Download r/ }));
      await waitFor(() => expect(document.body.textContent).toMatch(shows));
      expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
    });
  });
});

/* -------------------------------------------------------------------------- */
/* The binary reads the compact shell renders no control for                    */
/* -------------------------------------------------------------------------- */

describe.each(FAULTS)("a refused export on $label", ({ answer, shows }) => {
  /* Export is absent from the DOM at ≤ 860 px (§5.8, D10), so 1440 is the only
     width this surface exists at to be driven. */
  it("answers as a read, not as a change", async () => {
    listRoute();
    route(exportPath, answer, "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    await waitFor(() => expect(document.body.textContent).toMatch(shows));
    expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
  });
});

/* -------------------------------------------------------------------------- */
/* What the read copy must not cost: the write vocabulary stays                 */
/* -------------------------------------------------------------------------- */

describe("a write whose outcome nobody can confirm keeps §11's words", () => {
  it("still says an archive may or may not have been saved on a 500", async () => {
    listRoute();
    route(`${recordPath}/archive`, internal, "POST");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByText(/not known whether this change was saved/)).toBeInTheDocument();
    expect(screen.getByText(/Retrying is safe/)).toBeInTheDocument();
  });

  /**
   * §11 row 29 on the surface it can arrive on.
   *
   * The state matrix drives 42 of the 43 states through the list read, and that
   * is where row 29's sentence used to be asserted — but "some of what was
   * entered could not be saved" is about a change, so on a read it is now the
   * read answer (see `writeOnly` in `w6-documents-states.test.tsx`). A create is
   * where something really was entered.
   */
  it("still says a create's own fields could not be saved on a 422", async () => {
    listRoute();
    route(
      listPath,
      () => json(422, { data: null, meta: {}, error: { code: "VALIDATION_ERROR", message: "Invalid", details: { errors: [] } } }),
      "POST",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));

    expect(await screen.findByText(/could not be saved/)).toBeInTheDocument();
  });

  it("still says a create may or may not have landed on a dropped connection", async () => {
    listRoute();
    route(listPath, dropped, "POST");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "New document" }));
    await userEvent.type(screen.getByLabelText("Title"), "Scope note");
    await userEvent.upload(screen.getByLabelText("File"), new File(["x"], "a.txt", { type: "text/plain" }));
    await userEvent.click(screen.getByRole("button", { name: "Create document" }));

    expect(await screen.findByText(/could not be confirmed/)).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* The classification itself, over every state the contract publishes           */
/* -------------------------------------------------------------------------- */

/**
 * The screens above prove the five surfaces. This proves the rule behind them:
 * **no** input produces change copy on a read, including the states no `GET` can
 * return today — so a sixth surface, or a server that starts answering a read
 * with a write's code, cannot reintroduce the finding.
 */
describe("nothing in the documents vocabulary can describe a read as a change", () => {
  /** The §11 statuses, plus the two a read raises with no code at all. */
  const STATUSES = [0, 400, 401, 403, 404, 408, 409, 412, 413, 415, 422, 428, 500, 503];

  const CASES: { label: string; error: unknown }[] = [
    ...DOCUMENT_ERROR_CODES.flatMap((code) =>
      STATUSES.map((status) => ({
        label: `${status} ${code}`,
        error: new ApiError("Refused", {
          status,
          code,
          details: { reason: "EMPTY_FILE", max_bytes: 1024, max_revisions: 500, max_length: 200, current_version: 7 },
        }),
      })),
    ),
    ...DOCUMENT_REJECTED_REASONS.map((reason) => ({
      label: `422 DOCUMENT_REJECTED / ${reason}`,
      error: new ApiError("Rejected", { status: 422, code: "DOCUMENT_REJECTED", details: { reason, found: "/JavaScript" } }),
    })),
    ...STATUSES.map((status) => ({
      label: `${status} with no code this build knows`,
      error: new ApiError("Refused", { status, code: "HTTP_ERROR" }),
    })),
    { label: "a dropped connection", error: new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" }) },
    {
      label: "a withdrawn download",
      error: new ApiError("This download is no longer available to you.", { status: 0, code: "action_withdrawn" }),
    },
    {
      label: "an export on the compact shell",
      error: new ApiError("This screen is read-only on a small screen.", { status: 0, code: "read_only_surface" }),
    },
    { label: "something that is not an ApiError at all", error: new Error("boom") },
  ];

  it.each(CASES)("$label", ({ error }) => {
    for (const detail of [documentReadMessage(error), documentReadMessage(error, DOWNLOAD_FAILURE_MESSAGE), deliveryMessage(error, "read")]) {
      if (detail === null) continue;
      expect(detail.kind).not.toBe("unknown");
      expect(detail.message).not.toMatch(CLAIMS_A_CHANGE);
      expect(detail.message).not.toMatch(/\bchanges?\b|\bchanged\b/i);
      expect(detail.hint ?? "").not.toMatch(CLAIMS_A_CHANGE);
      expect(detail.hint ?? "").not.toMatch(/\bchanges?\b|\bchanged\b/i);
      // A read is always safe to re-ask, and nothing it failed at left a write
      // behind for the screen to refetch around.
      expect(detail.refetch).toBe(false);
    }
  });

  it("keeps the write vocabulary for the same inputs", () => {
    // The mirror of the sweep above: this is the copy W6-I4 is *not* about, and
    // removing it would be the other way to make that suite green.
    const unknown = documentMessage(new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" }));
    expect(unknown?.kind).toBe("unknown");
    expect(unknown?.message).toMatch(/not known whether it was saved/);
    expect(unknown?.hint).toMatch(/Retrying is safe/);
    expect(documentMessage(new ApiError("Refused", { status: 500, code: "INTERNAL_ERROR" }))?.message).toMatch(
      /not known whether this change was saved/,
    );
  });

  it("names what could not be had, per surface", () => {
    const dropped = new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" });
    expect(documentReadMessage(dropped)?.message).toBe(READ_FAILURE_MESSAGE);
    expect(documentReadMessage(dropped, DOWNLOAD_FAILURE_MESSAGE)?.message).toBe(DOWNLOAD_FAILURE_MESSAGE);
    // Both still offer the re-ask: a read carries no key and cannot land twice.
    expect(documentReadMessage(dropped)?.retryable).toBe(true);
  });
});

/* -------------------------------------------------------------------------- */
/* The read states that are about the records keep their own sentence           */
/* -------------------------------------------------------------------------- */

describe("a read failure that has something to say still says it", () => {
  it("keeps the server's own 503 sentence on a refused export", async () => {
    listRoute();
    route(exportPath, () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy"), "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
  });

  it("keeps §11 row 25 on an export the server will not assemble", async () => {
    listRoute();
    route(
      exportPath,
      () =>
        json(413, {
          data: null,
          meta: {},
          error: { code: "EXPORT_TOO_LARGE", message: "Too large", details: { max_bytes: 524_288_000 } },
        }),
      "GET",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    expect(await screen.findByText(/larger than the server will assemble/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
  });
});
