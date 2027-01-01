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
 * Three faults per surface — the three ways a read ends with nobody having
 * answered it: a dropped connection (`route.abort('failed')`, here a rejected
 * fetch), a 500 `INTERNAL_ERROR` (§11 row 31) and the deadline this client
 * imposes on itself (`DELIVERY_TIMEOUT_MS`, raised as the neutral
 * `408 delivery_timeout`). What none of them may show is a sentence about
 * something being saved, unsaved or safe to re-apply.
 *
 * What each shows instead is the one sentence the W5 screens beside this tab
 * show for all three: *"These records are unavailable right now."*, or the
 * surface's own `fallback` where it has one ("That download is unavailable
 * right now."). The first fix kept each fault's *cause* on screen and cut only
 * the claim off it ("Something went wrong on the server.", "The server did not
 * answer in time."); the gate asked for parity instead — `i4-review2`
 * Important 2 for the 500, `i4-review3` Important for the timeout — because
 * naming a fault the reader can do nothing about gives them nothing the
 * fallback and the Retry beside it do not already give. §12.3's "an
 * unexplained blank panel is the failure these prevent" is answered by the
 * *state* copy, each of §11's rows stating its own read sentence, and not by
 * reporting which way the connection died.
 *
 * What is **not** changed, and is pinned here too: the same 500 on a *write*
 * keeps §11's unknown-outcome copy, because there the outcome really is
 * unknown.
 *
 * The review of the first fix (`i4-review1`) found the guard had been applied to
 * the headline and the hint only, which left two ways round it — and a guard
 * with a way round it is not one. Both are pinned below, at the level each is
 * reachable at:
 *
 * - the **error's own sentence**, preferred over the table in the `not_sent`
 *   branch, which is minted with the write wording for the write hook
 *   (`deliveryApi.ts:3077-3092`) — a classification-level case, since no surface
 *   today hands a read's `describe` a write's self-refusal;
 * - the **per-field messages**, which `WriteNotice` draws as a line each under
 *   the sentence — driven through a refused download as well as swept.
 *
 * The same review asked for the binary reads to be swept completely rather than
 * by example: both `useAttachment` instances (the list's and the record's) and
 * all four controls they serve (a revision download from either screen, a
 * project export, one document's export from its row and from its record).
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
import { CODE_COPY, REJECTED_COPY, STATUS_COPY, type Copy } from "../components/delivery/documents/copy";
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

/**
 * The cause a read with no answer may not name.
 *
 * Neither sentence claims a change, so `CLAIMS_A_CHANGE` passes them both —
 * which is how "The server did not answer in time." survived the first two
 * rounds of this fix on a read. The rule the gate settled on is parity, not
 * honesty: all three no-answer faults say what the W5 screens say.
 */
const NAMES_THE_FAULT = /did not answer in time|Something went wrong on the server/i;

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
/**
 * The deadline this client imposes on itself, as the reads see it.
 *
 * `deliveryApi.timedOut` and `fetchAttachment` both raise `408 delivery_timeout`
 * with "The request took too long to answer." — deliberately a neutral status,
 * so it is never read as a refusal and never buries a record. Driven as a 408
 * answer rather than by holding a request past `DELIVERY_TIMEOUT_MS`, because
 * both paths build the identical `ApiError` (status, code, message) and the
 * classification is the whole subject here; the real deadline is pinned by
 * `w5-delivery-api.test.ts:168`.
 */
const timedOut = () => refusal(408, "delivery_timeout", "The request took too long to answer.");

const FAULTS = [
  { label: "a dropped connection", answer: dropped, shows: READ_FALLBACK },
  /**
   * §11 row 31 on a read, answered the way W5 answers it.
   *
   * The first fix kept the server's own failure on screen ("Something went
   * wrong on the server.") and cut only the unknown outcome off it. The gate
   * asked for W5 parity instead (`i4-review2`, Important 2): the three W5
   * screens beside this tab answer the identical 500 with "These records are
   * unavailable right now.", and a reader gets nothing from "the server failed"
   * that the fallback and the Retry beside it do not already give them. One
   * server, one fault, one sentence.
   */
  { label: "a 500 INTERNAL_ERROR", answer: internal, shows: READ_FALLBACK },
  /**
   * The third no-answer fault (`i4-review3`, Important).
   *
   * A neutral `408` carries no code any table here owns, so it fell through to
   * the shared classifier's unknown-outcome branch — the write's own — and the
   * guard on top of it cut the claim and left the cause: *"The server did not
   * answer in time."*, on a read, beside W5 screens saying "These records are
   * unavailable right now." for the same deadline. A read has no outcome to be
   * unsure about, so that branch has no read face at all.
   */
  { label: "a 408 delivery_timeout", answer: timedOut, shows: READ_FALLBACK },
] as const;

/** The server-failure sentence §11 row 31 keeps **on a write** and nowhere else. */
const SERVER_FAILED = /Something went wrong on the server/;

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
      expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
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
      expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
    });

    it("answers the revision history read as a read, not as a change", async () => {
      setViewport(width);
      route(recordPath, () => json(200, envelope(documentRead(), documentMeta()), { ETag: '"4"' }), "GET");
      route(historyPath, answer, "GET");
      mountRecord();

      expect(await screen.findByText(shows)).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
      expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
    });

    it("answers a refused revision download as a read, not as a change", async () => {
      setViewport(width);
      listRoute();
      route(contentPath, answer, "GET");
      mountList();

      await userEvent.click(await screen.findByRole("button", { name: /^Download r/ }));
      await waitFor(() => expect(document.body.textContent).toMatch(shows));
      expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
      expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
    });

    /* The same binary read, pressed from the record screen. It is a surface of
       its own — its own `useAttachment`, its own notice, its own `describe` —
       and §5.8/D10 keeps a single-revision download at every width, so it is
       driven at all three like the list's. */
    it("answers a refused revision download from the record as a read", async () => {
      setViewport(width);
      route(recordPath, () => json(200, envelope(documentRead(), documentMeta()), { ETag: '"4"' }), "GET");
      route(historyPath, () => json(200, envelope(revisionList())), "GET");
      route(contentPath, answer, "GET");
      mountRecord();

      const downloads = await screen.findAllByRole("button", { name: "Download" });
      await userEvent.click(downloads[0]);
      await waitFor(() => expect(document.body.textContent).toMatch(shows));
      expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
      expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
    });
  });
});

/* -------------------------------------------------------------------------- */
/* The binary reads the compact shell renders no control for                    */
/* -------------------------------------------------------------------------- */

describe.each(FAULTS)("a refused export on $label", ({ answer, shows }) => {
  /* Export is absent from the DOM at ≤ 860 px (§5.8, D10), so 1440 is the only
     width these surfaces exist at to be driven. All three of them: the project
     archive, one document's archive from its row in the list, and the same
     document's archive from its own record — three controls, three subjects,
     two `useAttachment` instances. */
  it("answers a project export as a read, not as a change", async () => {
    listRoute();
    route(exportPath, answer, "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export all (ZIP)" }));
    await waitFor(() => expect(document.body.textContent).toMatch(shows));
    expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
    expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
  });

  it("answers a single document's export from the list as a read", async () => {
    listRoute();
    route(`${recordPath}/export`, answer, "GET");
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: "Export" }));
    await waitFor(() => expect(document.body.textContent).toMatch(shows));
    expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
    expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
  });

  it("answers a document's export from the record as a read", async () => {
    route(recordPath, () => json(200, envelope(documentRead(), documentMeta()), { ETag: '"4"' }), "GET");
    route(historyPath, () => json(200, envelope(revisionList())), "GET");
    route(`${recordPath}/export`, answer, "GET");
    mountRecord();

    await userEvent.click(await screen.findByRole("button", { name: "Export document (ZIP)" }));
    await waitFor(() => expect(document.body.textContent).toMatch(shows));
    expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
    expect(document.body.textContent).not.toMatch(NAMES_THE_FAULT);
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
    /* The same four codes as the *write* hook's own refusals are minted with
       (`deliveryApi.ts:3077-3092`). They reach a read surface because the code
       is the only thing that separates them from `useAttachment`'s — and the
       sentence they carry is the write's, which the `not_sent` branch preferred
       over the table verbatim. A read surface sharing a notice with a write is
       all it takes: `deliveryMessage(error, "read")` answered "This change is
       already being saved." (review i4-review1, Important 1). */
    ...[
      "This change is already being saved.",
      "There is nothing to retry.",
      "This change is no longer available to you.",
      "This screen is read-only on a small screen.",
    ].flatMap((message) =>
      ["write_in_flight", "no_intent", "action_withdrawn", "read_only_surface"].map((code) => ({
        label: `a write this client refused itself — ${code} / "${message}"`,
        error: new ApiError(message, { status: 0, code }),
      })),
    ),
    /* A refusal whose **per-field** messages speak about a change. `WriteNotice`
       draws one `<field>: <text>` line each, so they are copy a person reads
       exactly like the headline — and they reached them unguarded while the
       headline above was sanitized (review i4-review1, Important 2). Row 27 /
       `TYPE_MISMATCH` is the carrier because its own sentence *survives* the
       guard ("The file's contents do not match the kind of file it was sent
       as."), which is the only shape in which a field line is drawn at all. */
    {
      label: "a 422 whose own field messages speak about a change",
      error: new ApiError("Rejected", {
        status: 422,
        code: "DOCUMENT_REJECTED",
        details: {
          reason: "TYPE_MISMATCH",
          errors: [
            {
              type: "value_error",
              loc: ["body", "file"],
              msg: "The change could not be confirmed, so it is not known whether it was saved.",
            },
            { type: "value_error", loc: ["body", "note"], msg: "Nothing was saved." },
          ],
        },
      }),
    },
    {
      label: "a 422 whose field messages are a flat map speaking about a change",
      error: new ApiError("Rejected", {
        status: 422,
        code: "DOCUMENT_REJECTED",
        details: { reason: "TYPE_MISMATCH", title: "That title was not saved." },
      }),
    },
    { label: "something that is not an ApiError at all", error: new Error("boom") },
    /* The two transports' own deadline, which carries no code any table here
       owns and so reaches the shared classifier's write-only branch
       (`i4-review3`). Both spellings, since a server 408 would say `HTTP_ERROR`
       where the client says `delivery_timeout`. */
    ...["delivery_timeout", "HTTP_ERROR"].map((code) => ({
      label: `a neutral 408 ${code}`,
      error: new ApiError("The request took too long to answer.", { status: 408, code }),
    })),
  ];

  it.each(CASES)("$label", ({ error }) => {
    for (const detail of [documentReadMessage(error), documentReadMessage(error, DOWNLOAD_FAILURE_MESSAGE), deliveryMessage(error, "read")]) {
      if (detail === null) continue;
      expect(detail.kind).not.toBe("unknown");
      // Nor the cause of a fault nobody can act on — parity with W5, which is
      // the other half of the rule and the half `CLAIMS_A_CHANGE` passes.
      expect(detail.message).not.toMatch(NAMES_THE_FAULT);
      expect(detail.hint ?? "").not.toMatch(NAMES_THE_FAULT);
      expect(detail.message).not.toMatch(CLAIMS_A_CHANGE);
      expect(detail.message).not.toMatch(/\bchanges?\b|\bchanged\b/i);
      expect(detail.hint ?? "").not.toMatch(CLAIMS_A_CHANGE);
      expect(detail.hint ?? "").not.toMatch(/\bchanges?\b|\bchanged\b/i);
      // The per-field lines are copy too — `WriteNotice` draws one each, as
      // `<field>: <text>`, under the sentence above.
      for (const [field, text] of Object.entries(detail.fields)) {
        expect(`${field}: ${text}`).not.toMatch(CLAIMS_A_CHANGE);
        expect(`${field}: ${text}`).not.toMatch(/\bchanges?\b|\bchanged\b/i);
      }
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
/* What the guard must not cost: everything that is about the read survives     */
/* -------------------------------------------------------------------------- */

/**
 * The two bypasses above are fixed by putting the error's own sentence and the
 * per-field messages through the same cut the headline gets — not by dropping
 * them. These pin the other side of each, so "delete the copy" is not a way to
 * make the sweep green.
 */
describe("the read guard keeps what is about the read", () => {
  /** `useAttachment`'s own sentences for the codes it raises. */
  it("prefers the read surface's own wording over the shared table", () => {
    const withdrawn = documentReadMessage(
      new ApiError("This download is no longer available to you.", { status: 0, code: "action_withdrawn" }),
      DOWNLOAD_FAILURE_MESSAGE,
    );
    expect(withdrawn?.message).toBe("This download is no longer available to you.");
    expect(withdrawn?.hint).toBe("Check the screen — this may no longer be offered.");
    const compact = documentReadMessage(
      new ApiError("This screen is read-only on a small screen.", { status: 0, code: "read_only_surface" }),
      DOWNLOAD_FAILURE_MESSAGE,
    );
    expect(compact?.message).toBe("This screen is read-only on a small screen.");
    expect(compact?.hint).toBe("Open the project on a wider screen.");
  });

  /** The write's own wording for the same codes is untouched — see below. */
  it("leaves the write's own refusals alone", () => {
    const inFlight = deliveryMessage(new ApiError("This change is already being saved.", { status: 0, code: "write_in_flight" }));
    expect(inFlight?.message).toBe("This change is already being saved.");
    expect(inFlight?.hint).toBe("Wait for it to finish.");
  });

  it("keeps a field message that is about the request rather than a change", () => {
    const detail = deliveryMessage(
      new ApiError("Taken", {
        status: 422,
        code: "SLUG_TAKEN",
        details: {
          errors: [
            { type: "int_parsing", loc: ["query", "limit"], msg: "Input should be less than or equal to 100" },
            { type: "value_error", loc: ["body", "note"], msg: "Nothing was saved." },
          ],
        },
      }),
      "read",
    );
    // The honest one stays, word for word: this app does not own the server's
    // wording for a field and has nothing of its own to put in its place.
    expect(detail?.fields).toEqual({ limit: "Input should be less than or equal to 100" });
    // And the hint that points at the fields below is still true of that one.
    expect(detail?.hint).toBe("Check the fields marked below.");
  });

  it("drops the hint that points at fields once none of them survived", () => {
    const detail = deliveryMessage(
      new ApiError("Taken", {
        status: 422,
        code: "SLUG_TAKEN",
        details: { errors: [{ type: "value_error", loc: ["body", "note"], msg: "Nothing was saved." }] },
      }),
      "read",
    );
    expect(detail?.message).toBe("That short name is already in use.");
    expect(detail?.fields).toEqual({});
    // "Check the fields marked below." over nothing marked below.
    expect(detail?.hint).toBeNull();
  });

  it("keeps the finding about the file when the fields go", () => {
    const detail = documentReadMessage(
      new ApiError("Rejected", {
        status: 422,
        code: "DOCUMENT_REJECTED",
        details: { reason: "TYPE_MISMATCH", errors: [{ type: "value_error", loc: ["body", "file"], msg: "Nothing was saved." }] },
      }),
      DOWNLOAD_FAILURE_MESSAGE,
    );
    // §11 row 27's finding is about the file the records carry, which is a fact
    // §12.3 asks to be said rather than swallowed.
    expect(detail?.message).toBe("The file's contents do not match the kind of file it was sent as.");
    expect(detail?.fields).toEqual({});
    /* Its hint, though, is "Send it as the type it actually is." — advice for
       sending a file, which a read did not do. It was kept by the first fix
       because the phrase filter found nothing about a change in it, which is
       exactly the gap `i4-review2` named: an upload instruction is a claim that
       there was an upload. Every row-27 hint is one of these, so none of the
       eleven survives into a read. */
    expect(detail?.hint).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* `i4-review2` — read copy is selected, not filtered out of the write's        */
/* -------------------------------------------------------------------------- */

/**
 * The second review found three §11 sentences still reaching a reader whose
 * `GET` failed, because the guard subtracted *claims about a change* and these
 * are claims about an **upload**: nothing in them says anything was saved, and
 * all three describe a request this read never made. A filter that has to
 * recognise every phrasing is a filter with a next phrasing; the fix is that
 * each state now declares its own read answer (`Copy.read`), and the ones with
 * none say what the surface could not get.
 */
describe("no read surface repeats a §11 sentence about an upload (i4-review2)", () => {
  /** The exact headlines and hint the review reproduced, plus their siblings. */
  const UPLOAD_CLAIM =
    /whole upload was larger than the server accepts|not formed the way the server expects|Try the upload again|history has been reloaded|larger than this document type accepts|the type you chose|re-encoded as PNG|upload it again|Save it smaller|Send it as the type|not accepted here|request key|Choose the file again|Choose a file with content|single still frame|Re-export it|Remove the password protection|Start a new document instead|Decide on that one|record the decision there/i;

  /** Every code that has one, at the status §11 gives it. */
  const FORCED: { label: string; status: number; code: string; details?: Record<string, unknown> }[] = [
    { label: "row 23b — 413 REQUEST_TOO_LARGE", status: 413, code: "REQUEST_TOO_LARGE", details: { request_max_bytes: 21_037_056 } },
    { label: "row 28 — 422 MULTIPART_INVALID", status: 422, code: "MULTIPART_INVALID", details: { errors: [] } },
    { label: "row 18 — 409 REVISION_SEQUENCE_CONFLICT", status: 409, code: "REVISION_SEQUENCE_CONFLICT" },
    { label: "row 3 — 400 IDEMPOTENCY_KEY_INVALID", status: 400, code: "IDEMPOTENCY_KEY_INVALID", details: { max_length: 200 } },
    { label: "row 12 — 409 DOCUMENT_NOT_ARCHIVED", status: 409, code: "DOCUMENT_NOT_ARCHIVED" },
    { label: "row 13 — 409 DOCUMENT_REVISION_LIMIT_REACHED", status: 409, code: "DOCUMENT_REVISION_LIMIT_REACHED", details: { max_revisions: 500 } },
    { label: "row 15 — 409 REVISION_ALREADY_DECIDED", status: 409, code: "REVISION_ALREADY_DECIDED" },
    { label: "row 23 — 413 DOCUMENT_TOO_LARGE", status: 413, code: "DOCUMENT_TOO_LARGE", details: { max_bytes: 1_048_576 } },
    { label: "row 24 — 413 DOCUMENT_REENCODE_TOO_LARGE", status: 413, code: "DOCUMENT_REENCODE_TOO_LARGE", details: { max_bytes: 20_971_520 } },
    { label: "row 26 — 415 DOCUMENT_TYPE_UNSUPPORTED", status: 415, code: "DOCUMENT_TYPE_UNSUPPORTED", details: { allowed_media_types: ["text/plain"] } },
    { label: "row 27 — 422 DOCUMENT_REJECTED / IMAGE_DECODE_FAILED", status: 422, code: "DOCUMENT_REJECTED", details: { reason: "IMAGE_DECODE_FAILED" } },
    { label: "row 31 — 500 INTERNAL_ERROR", status: 500, code: "INTERNAL_ERROR" },
  ];

  it.each(FORCED)("$label says nothing about an upload on a read", ({ status, code, details }) => {
    const error = new ApiError("Refused", { status, code, details });
    for (const detail of [
      documentReadMessage(error),
      documentReadMessage(error, DOWNLOAD_FAILURE_MESSAGE),
      deliveryMessage(error, "read"),
    ]) {
      if (detail === null) continue;
      const lines = [detail.message, detail.hint ?? "", ...Object.values(detail.fields)];
      for (const line of lines) expect(line).not.toMatch(UPLOAD_CLAIM);
    }
  });

  /** The three the review reproduced, named one by one. */
  it("answers the three headlines the review reproduced with the read fallback", () => {
    const forced = (status: number, code: string, details?: Record<string, unknown>) =>
      documentReadMessage(new ApiError("Refused", { status, code, details }));
    expect(forced(413, "REQUEST_TOO_LARGE", { request_max_bytes: 21_037_056 })?.message).toBe(READ_FAILURE_MESSAGE);
    expect(forced(422, "MULTIPART_INVALID", { errors: [] })?.message).toBe(READ_FAILURE_MESSAGE);
    const sequence = forced(409, "REVISION_SEQUENCE_CONFLICT");
    expect(sequence?.message).toBe(READ_FAILURE_MESSAGE);
    expect(sequence?.hint).toBeNull();
    // And through the shared classifier, which answers a 409 by its code alone.
    expect(deliveryMessage(new ApiError("Refused", { status: 409, code: "REQUEST_TOO_LARGE" }), "read")?.message).toBe(
      READ_FAILURE_MESSAGE,
    );
  });

  /** Important 2: the same 500 as the W5 screens, in the same words. */
  it("answers a 500 with W5's read sentence and keeps §11 row 31 for a write", () => {
    const error = new ApiError("Refused", { status: 500, code: "INTERNAL_ERROR" });
    expect(documentReadMessage(error)?.message).toBe(READ_FAILURE_MESSAGE);
    expect(documentReadMessage(error)?.message).not.toMatch(SERVER_FAILED);
    expect(documentReadMessage(error, DOWNLOAD_FAILURE_MESSAGE)?.message).toBe(DOWNLOAD_FAILURE_MESSAGE);
    // Still re-askable, and nothing behind the screen moved.
    expect(documentReadMessage(error)?.retryable).toBe(true);
    expect(documentReadMessage(error)?.refetch).toBe(false);
    // The write keeps the unknown outcome: there, the outcome really is unknown.
    expect(documentMessage(error)?.message).toMatch(SERVER_FAILED);
    expect(documentMessage(error)?.kind).toBe("unknown");
  });

  /**
   * `i4-review3`, Important: the same for the deadline.
   *
   * A neutral timeout names no §11 state, so every table here passes it down to
   * the shared classifier, whose unknown-outcome branch is the **write's** —
   * "The server did not answer in time, so it is not known whether this change
   * was saved." The guard cut the claim and left the cause standing on a read.
   * There is no read face of that branch to write: a read attempted nothing, so
   * it has no outcome to be unsure about, and what it has instead is the
   * fallback its surface named.
   *
   * Driven on both spellings a 408 reaches a screen as: the code the two
   * transports mint (`delivery_timeout`) and the generic `HTTP_ERROR` a server
   * 408 would carry — the status is the whole answer either way.
   */
  it.each(["delivery_timeout", "HTTP_ERROR"])("answers a neutral 408 %s with the read fallback", (code) => {
    const error = new ApiError("The request took too long to answer.", { status: 408, code });
    for (const read of [documentReadMessage(error), deliveryMessage(error, "read")]) {
      expect(read?.message).toBe(READ_FAILURE_MESSAGE);
      expect(read?.hint).toBeNull();
      // A read carries no key and cannot land twice, and nothing behind the
      // screen moved — the same two facts every other read failure carries.
      expect(read?.retryable).toBe(true);
      expect(read?.refetch).toBe(false);
      // `unknown` is a write's kind by construction (`DeliveryErrorKind`).
      expect(read?.kind).toBe("unavailable");
    }
    // The surface that knows better than "these records" keeps its own words.
    expect(documentReadMessage(error, DOWNLOAD_FAILURE_MESSAGE)?.message).toBe(DOWNLOAD_FAILURE_MESSAGE);
    expect(deliveryMessage(error, "read", DOWNLOAD_FAILURE_MESSAGE)?.message).toBe(DOWNLOAD_FAILURE_MESSAGE);

    // And the write, where the outcome really is unknown, is untouched.
    for (const write of [documentMessage(error), deliveryMessage(error)]) {
      expect(write?.kind).toBe("unknown");
      expect(write?.message).toMatch(/did not answer in time, so it is not known whether this change was saved/);
      expect(write?.hint).toMatch(/Retrying is safe/);
      expect(write?.retryable).toBe(true);
      expect(write?.refetch).toBe(true);
    }
  });

  it("shows the 500 read fallback on the list and on a download, at every width", async () => {
    for (const width of [1440, 390, 320]) {
      setViewport(width);
      route(listPath, internal, "GET");
      const view = mountList();
      expect(await screen.findByText(READ_FALLBACK)).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(SERVER_FAILED);
      view.unmount();
      routes = [];
    }
    setViewport(1440);
    listRoute();
    route(contentPath, internal, "GET");
    mountList();
    await userEvent.click(await screen.findByRole("button", { name: /^Download r/ }));
    await waitFor(() => expect(document.body.textContent).toMatch(/That download is unavailable right now\./));
    expect(document.body.textContent).not.toMatch(SERVER_FAILED);
  });

  /**
   * The mechanism, not the cases: every §11 state has to *declare* its read
   * answer. `Copy.read` is a required field, so the compiler asks for one on the
   * next state the contract adds — this is the runtime half, that each declared
   * answer is either a sentence with no claim about a change in it or an honest
   * `null`.
   */
  it("declares a read answer for every state, and none of them is a write's", () => {
    const entries: Copy[] = [...Object.values(CODE_COPY), ...Object.values(REJECTED_COPY), ...Object.values(STATUS_COPY)];
    // 27 coded rows + 11 reasons + 3 generic statuses.
    expect(entries).toHaveLength(41);
    for (const entry of entries) {
      if (entry.read === null) continue;
      expect(entry.read.message).not.toMatch(CLAIMS_A_CHANGE);
      expect(entry.read.message).not.toMatch(UPLOAD_CLAIM);
      expect(entry.read.message).not.toMatch(/\bchanges?\b|\bchanged\b/i);
      expect(entry.read.hint ?? "").not.toMatch(CLAIMS_A_CHANGE);
      expect(entry.read.hint ?? "").not.toMatch(UPLOAD_CLAIM);
    }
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

  /**
   * The headline is only the first line of a notice.
   *
   * `WriteNotice` draws the server's per-field messages under it, one
   * `<field>: <text>` line each — and on a read they reached the screen without
   * the guard: this download's notice showed the sanitized sentence with *"The
   * change could not be confirmed, so it is not known whether it was saved."*
   * printed beneath it (review i4-review1, Important 2).
   */
  it("says nothing about a change in the field lines under the sentence", async () => {
    listRoute();
    route(
      contentPath,
      () =>
        json(422, {
          data: null,
          meta: {},
          error: {
            code: "DOCUMENT_REJECTED",
            message: "Rejected",
            details: {
              reason: "TYPE_MISMATCH",
              errors: [
                {
                  type: "value_error",
                  loc: ["body", "file"],
                  msg: "The change could not be confirmed, so it is not known whether it was saved.",
                },
              ],
            },
          },
        }),
      "GET",
    );
    mountList();

    await userEvent.click(await screen.findByRole("button", { name: /^Download r/ }));
    // The cause still arrives — §12.3's whole point is that a blank panel is
    // the failure these sentences prevent.
    expect(await screen.findByText(/do not match the kind of file it was sent as/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(CLAIMS_A_CHANGE);
    expect(screen.queryByText(/^file:/)).toBeNull();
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
