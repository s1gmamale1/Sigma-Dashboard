/**
 * W6 — the §12.3 tab gate: **every** forceable error state, in the DOM.
 *
 * Plan §12.3 holds the Documents tab to the 43 states of §11 (its 33 rows minus
 * row 27, plus row 27's 11 `DOCUMENT_REJECTED` reasons) at **1440 / 390 / 320 px**,
 * **light and dark**, "each driven by a mocked response carrying that exact
 * status, code and `details.reason`", because "an unexplained blank panel is the
 * failure these prevent".
 *
 * **What these 258 renders are, and are not.** What varies across them is what
 * this environment can vary: the width is the media query the read-only rule
 * asks — a stubbed `matchMedia`, not a laid-out window — and the theme is the
 * `data-theme` attribute. jsdom computes no layout and paints no pixel, so not
 * one of them is a check on spacing, overflow, touch targets or contrast. That
 * half is the headless-Chrome capture (`capture.mjs` in the receipts), which
 * lays the screens out at 1440×900, 1280×800, 390×844 and 320×640 and measures
 * them. What *is* proved here, and is what §12.3 asks for, is that each of the
 * 43 reaches the DOM through a surface a reader can be standing on, carries the
 * reader's sentence, never shows the raw identifier, and is swallowed by neither
 * a width nor a theme.
 *
 * `w6-documents-api.test.ts` proves the *copy* exists for all 43 and that no two
 * of the eleven reasons share a sentence.
 *
 * **How each state is forced.** Every row is driven through the surface that is
 * reachable at *all three widths*, because at ≤ 860 px this tab renders no write
 * control at all (§5.8, D10) and a matrix that forced an upload refusal there
 * would be testing a control that is absent by design:
 *
 * - **The list read** carries 42 of the 43. A read refusal's body is parsed for
 *   every status except the three eager ones (401/403/404, `EAGER_REFUSAL_STATUSES`),
 *   so the code and `details.reason` arrive exactly as §11 writes them.
 * - **The single-revision download** carries row 8, whose code sits *on* a 403:
 *   on an eagerly-refused read the status is the whole answer and the body is
 *   never parsed, so `APPROVAL_REQUIRES_HUMAN_SESSION` could not arrive that
 *   way. A download is the one write-adjacent action the compact shell keeps
 *   (§5.8), and `fetchAttachment` does parse its refusal body.
 *
 *   Forcing it there is what *hid* a defect: row 8 is a refusal the decision
 *   route raises before it looks the document up (§5.5), and on its own route it
 *   was being treated as concealment, which replaced the record with the generic
 *   not-found and took this very sentence off the screen. A state driven through
 *   a surface that is not its own proves the copy, not the screen. Row 8 is now
 *   also forced through `POST …/revisions/{id}/decision` in
 *   `w6-documents-authority.test.tsx`, where it belongs; this entry stays for
 *   the width and theme sweep.
 *
 * **Seventeen rows are a write's and are driven here through a read**
 * (`writeOnly` below). Their sentences describe a change, or the request that
 * carried one, and no `GET` can produce them — the header, the key, the
 * validator or the upload they are about is only ever sent by a write. What this
 * surface shows for them is the read answer, at all three widths, which is
 * finding W6-I4's fix: before it, a dropped list read told a reader "it is not
 * known whether this change was saved", and after the first fix a forced one
 * still told them "the whole upload was larger than the server accepts"
 * (`i4-review2`). Each one names the test that pins its §11 sentence on the
 * surface it can arrive on, so §12.3's "every state, in words" is still covered
 * and still traceable.
 *
 * Rows 5 and 6 are two different facts the server tells apart by its own
 * sentence, which an eagerly-refused read never receives — so on this surface
 * both render the generic 403 state, which is the honest screen for "the server
 * refused this and did not say why". Row 7 is not copy at all: the
 * password-change 403 is recognised from `X-Sigma-Auth-State` and routed away
 * before any sentence is chosen, so its forced state is that obligation being
 * recorded, which the probe below reads off the auth context.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth } from "../lib/auth";
import { DOCUMENT_REJECTED_REASONS } from "../lib/documentTypes";
import { ProjectDocuments } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import { documentList, documentMeta } from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
/** The fixture's only document and the id of its latest revision. */
const REVISION = 301;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

let routes: { path: string; method?: string; answer: () => Response }[] = [];

/** Matched on the whole pathname: `/documents` is a prefix of its own children. */
function route(path: string, answer: () => Response, method?: string) {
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

/** What the auth context recorded, for the one state that is not a sentence. */
function AuthProbe() {
  const { passwordChangeRequired } = useAuth();
  return <p data-testid="auth-probe">{passwordChangeRequired ? "password-change-owed" : "no-obligation"}</p>;
}

function mount(theme: string) {
  document.documentElement.setAttribute("data-theme", theme);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents`]}>
          <Routes>
            <Route path="*" element={<ProjectDocuments projectId={PROJECT} />} />
          </Routes>
        </MemoryRouter>
        <AuthProbe />
      </AuthProvider>
    </QueryClientProvider>,
  );
}

/* -------------------------------------------------------------------------- */
/* The 43 states of §11                                                         */
/* -------------------------------------------------------------------------- */

interface StateRow {
  /** The §11 row, so a failure names the line of the plan it broke. */
  row: string;
  status: number;
  code: string;
  details?: Record<string, unknown>;
  headers?: Record<string, string>;
  /** `read` (default) or the single-revision download the compact shell keeps. */
  via?: "download";
  /** The sentence a reader must see, or `password-change` for row 7. */
  shows: RegExp | "password-change";
  /**
   * This state is a **write's**, and the surface driven here is a read.
   *
   * Seventeen of the rows describe a change or the request that carried one — an
   * `If-Match` the request did not carry, a key already spent, a version the
   * server has moved past, a field it would not accept, a file it weighed, a
   * multipart body it could not parse. A `GET` carries none of those, so the
   * server cannot answer a read with them, and finding W6-I4 is what it costs to
   * say them anyway: a dropped list read reported "it is not known whether this
   * change was saved" about a change nobody attempted. The read surface answers
   * these with the read sentence at all three widths (which is what this matrix
   * sweeps), and the §11 sentence itself is pinned on the surface the state can
   * actually arrive on — named here, so the coverage §12.3 asks for is traceable
   * rather than assumed.
   */
  writeOnly?: string;
}

/**
 * The read answer `asReadFailure` leaves when a §11 state has nothing left to
 * say to somebody whose records did not arrive (`shared/errors.ts`).
 */
const READ_FALLBACK = /These records are unavailable right now\./;

const REASON_COPY: Record<(typeof DOCUMENT_REJECTED_REASONS)[number], RegExp> = {
  EMPTY_FILE: /That file is empty/,
  TYPE_MISMATCH: /do not match the kind of file it was sent as/,
  TEXT_NOT_UTF8: /not valid UTF-8/,
  TEXT_CONTAINS_NUL: /contains a NUL byte/,
  IMAGE_DECODE_FAILED: /That image could not be read/,
  IMAGE_TOO_MANY_PIXELS: /too many pixels to process/,
  IMAGE_ANIMATED: /more than one frame/,
  PDF_MALFORMED: /damaged or incomplete/,
  PDF_ACTIVE_CONTENT: /carries active content/,
  PDF_ENCRYPTED: /That PDF is encrypted/,
  PDF_UNINSPECTABLE: /Part of that PDF could not be inspected/,
};

const STATES: StateRow[] = [
  {
    row: "1",
    status: 400,
    code: "IF_MATCH_INVALID",
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — WRITE_STATES "400 IF_MATCH_INVALID"',
  },
  {
    row: "2",
    status: 400,
    code: "IDEMPOTENCY_KEY_REQUIRED",
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — WRITE_STATES "400 IDEMPOTENCY_KEY_REQUIRED"',
  },
  {
    row: "3",
    status: 400,
    code: "IDEMPOTENCY_KEY_INVALID",
    details: { max_length: 200 },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — WRITE_STATES "400 IDEMPOTENCY_KEY_INVALID"',
  },
  /* Rows 4, 5, 6 and 9 are the eagerly-refused statuses: the body is never
     parsed and a denial does not fail the query — `useScopedQuery` buries the
     records and answers `concealed`. The screen says they were refused, which
     is all the client is told; "no documents on this project" was the false
     claim this matrix found. */
  { row: "4", status: 401, code: "HTTP_ERROR", shows: /These documents are not available/ },
  { row: "5", status: 403, code: "HTTP_ERROR", shows: /These documents are not available/ },
  { row: "6", status: 403, code: "HTTP_ERROR", shows: /These documents are not available/ },
  {
    row: "7",
    status: 403,
    code: "HTTP_ERROR",
    headers: { "X-Sigma-Auth-State": "password-change-required" },
    shows: "password-change",
  },
  {
    row: "8",
    status: 403,
    code: "APPROVAL_REQUIRES_HUMAN_SESSION",
    via: "download",
    shows: /signed-in browser session/,
  },
  { row: "9", status: 404, code: "HTTP_ERROR", shows: /These documents are not available/ },
  {
    row: "10",
    status: 408,
    code: "DOCUMENT_UPLOAD_TIMEOUT",
    details: { max_seconds: 30 },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — UPLOAD_STATES "408 DOCUMENT_UPLOAD_TIMEOUT", and the same-key retry case',
  },
  { row: "11", status: 409, code: "DOCUMENT_ARCHIVED", shows: /This document is archived/ },
  {
    row: "12",
    status: 409,
    code: "DOCUMENT_NOT_ARCHIVED",
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — WRITE_STATES "409 DOCUMENT_NOT_ARCHIVED"',
  },
  { row: "13", status: 409, code: "DOCUMENT_REVISION_LIMIT_REACHED", details: { max_revisions: 500 }, shows: /as many revisions as it can hold/ },
  { row: "14", status: 409, code: "REVISION_NOT_LATEST", shows: /only be recorded on the latest revision/ },
  { row: "15", status: 409, code: "REVISION_ALREADY_DECIDED", shows: /already carries a decision/ },
  { row: "16", status: 409, code: "REVISION_ALREADY_LATEST", shows: /already the latest/ },
  { row: "17", status: 409, code: "SELF_APPROVAL_FORBIDDEN", shows: /a revision you uploaded yourself/ },
  {
    row: "18",
    status: 409,
    code: "REVISION_SEQUENCE_CONFLICT",
    shows: READ_FALLBACK,
    writeOnly:
      'w6-documents-authority.test.tsx — "refetches the record and its history after REVISION_SEQUENCE_CONFLICT"',
  },
  { row: "19", status: 409, code: "EXPORT_EMPTY", shows: /nothing here to export/ },
  {
    row: "20",
    status: 409,
    code: "IDEMPOTENCY_KEY_REUSED",
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — WRITE_STATES "409 IDEMPOTENCY_KEY_REUSED"',
  },
  {
    row: "21",
    status: 409,
    code: "IDEMPOTENCY_IN_PROGRESS",
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — WRITE_STATES "409 IDEMPOTENCY_IN_PROGRESS"',
  },
  {
    row: "22",
    status: 412,
    code: "VERSION_CONFLICT",
    details: { current_version: 7 },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — "names the version the server moved to on a 412 and re-asks the read"',
  },
  {
    row: "23",
    status: 413,
    code: "DOCUMENT_TOO_LARGE",
    details: { max_bytes: 1_048_576 },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — UPLOAD_STATES "413 DOCUMENT_TOO_LARGE"',
  },
  {
    row: "23b",
    status: 413,
    code: "REQUEST_TOO_LARGE",
    details: { request_max_bytes: 21_037_056 },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — UPLOAD_STATES "413 REQUEST_TOO_LARGE"',
  },
  {
    row: "24",
    status: 413,
    code: "DOCUMENT_REENCODE_TOO_LARGE",
    details: { max_bytes: 20_971_520 },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — UPLOAD_STATES "413 DOCUMENT_REENCODE_TOO_LARGE"',
  },
  {
    row: "25",
    status: 413,
    code: "EXPORT_TOO_LARGE",
    details: { max_documents: 500, max_revisions: 500, max_bytes: 524_288_000 },
    shows: /larger than the server will assemble/,
  },
  {
    row: "26",
    status: 415,
    code: "DOCUMENT_TYPE_UNSUPPORTED",
    details: { allowed_media_types: ["text/plain", "application/pdf"] },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — UPLOAD_STATES "415 DOCUMENT_TYPE_UNSUPPORTED"',
  },
  ...DOCUMENT_REJECTED_REASONS.map((reason): StateRow => ({
    row: `27/${reason}`,
    status: 422,
    code: "DOCUMENT_REJECTED",
    details: { reason, ...(reason === "PDF_ACTIVE_CONTENT" ? { found: "/JavaScript" } : {}) },
    shows: REASON_COPY[reason],
  })),
  {
    row: "28",
    status: 422,
    code: "MULTIPART_INVALID",
    details: { errors: [] },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — UPLOAD_STATES "422 MULTIPART_INVALID"',
  },
  {
    row: "29",
    status: 422,
    code: "VALIDATION_ERROR",
    details: { errors: [] },
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents-read-copy.test.tsx — "still says a create\'s own fields could not be saved on a 422"',
  },
  {
    row: "30",
    status: 428,
    code: "IF_MATCH_REQUIRED",
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — "reports a 428 as a precondition the request did not carry"',
  },
  {
    row: "31",
    status: 500,
    code: "INTERNAL_ERROR",
    shows: READ_FALLBACK,
    writeOnly: 'w6-documents.test.tsx — WRITE_STATES "500 INTERNAL_ERROR"',
  },
  { row: "32", status: 503, code: "WRITE_CONFLICT_RETRY", details: { attempts: 3 }, shows: /The document was busy/ },
];

it("counts the 43 states §12.3 holds this tab to", () => {
  // 33 rows (1–32 plus 23b) minus row 27, plus row 27's 11 reasons.
  expect(STATES).toHaveLength(43);
  expect(new Set(STATES.map((state) => state.row)).size).toBe(43);
});

it("names every state a read cannot be answered with, and where its sentence is pinned", () => {
  /* Fixed deliberately. These seventeen are the §11 states a read has no answer
     for at all (`Copy.read === null`), in two families: the request protocol —
     the `If-Match` pair, the three idempotency states, the version conflict, the
     field validation — and the upload itself: the deadline, the three weights,
     the unsupported type, the malformed multipart body, the revision race, and
     row 31, whose unknown outcome is a write's and whose read answer is W5's
     (`i4-review2`, Important 2). Row 12 is here because what is left of it
     once "nothing to unarchive" goes explains nothing to somebody whose records
     did not arrive.

     An eighteenth appearing here means either a new state was given change copy,
     or a read sentence a reader is owed has been dropped; both are worth
     stopping on. Each names the test that pins its §11 sentence on a surface the
     state can really arrive on, so §12.3's "every state, in words" is still
     covered. */
  expect(STATES.filter((state) => state.writeOnly).map((state) => state.row)).toEqual([
    "1",
    "2",
    "3",
    "10",
    "12",
    "18",
    "20",
    "21",
    "22",
    "23",
    "23b",
    "24",
    "26",
    "28",
    "29",
    "30",
    "31",
  ]);
  for (const state of STATES) {
    if (state.writeOnly) expect(state.shows).toBe(READ_FALLBACK);
  }
});

/* -------------------------------------------------------------------------- */
/* The matrix: 43 states x 3 viewports x 2 themes = 258 screens                 */
/* -------------------------------------------------------------------------- */

const VIEWPORTS = [1440, 390, 320];
const THEMES = ["light", "dark"];

const combinations = VIEWPORTS.flatMap((width) => THEMES.map((theme) => ({ width, theme })));

beforeEach(() => {
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  // A blob URL and a synthetic click are what `saveBlob` does; jsdom has
  // neither, and a refused download never reaches them anyway.
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  document.documentElement.removeAttribute("data-theme");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe.each(combinations)("§11 states at $width px, $theme", ({ width, theme }) => {
  it.each(STATES)("row $row — $status $code", async (state: StateRow) => {
    setViewport(width);
    const answer = () =>
      json(
        state.status,
        { data: null, meta: {}, error: { code: state.code, message: "Refused", ...(state.details ? { details: state.details } : {}) } },
        state.headers ?? {},
      );

    if (state.via === "download") {
      route(`/api/v1/platform/projects/${PROJECT}/documents`, () => json(200, envelope(documentList(), documentMeta())), "GET");
      route(`/api/v1/platform/projects/${PROJECT}/documents/41/revisions/${REVISION}/content`, answer, "GET");
      mount(theme);
      const download = await screen.findByRole("button", { name: `Download r3` });
      download.click();
    } else {
      route(`/api/v1/platform/projects/${PROJECT}/documents`, answer, "GET");
      mount(theme);
    }

    if (state.shows === "password-change") {
      // Not a sentence: the obligation is recorded and the router sends the
      // visitor to /change-password before any documents copy is chosen.
      await waitFor(() => expect(screen.getByTestId("auth-probe")).toHaveTextContent("password-change-owed"));
      return;
    }

    const said = await screen.findByText(state.shows);
    expect(said).toBeInTheDocument();
    // The raw identifier never reaches a reader — the §12.3 failure is an
    // unexplained panel, and a code dump is the other half of that.
    const body = document.body.textContent ?? "";
    expect(body).not.toContain(state.code);
    const reason = state.details?.reason;
    if (typeof reason === "string") expect(body).not.toContain(reason);
  });
});
