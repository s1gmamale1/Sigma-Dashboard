/**
 * W6 — the Document record offers "Upload new revision" exactly when
 * `allowed_actions["document.upload_revision"]` says so, and never otherwise.
 *
 * The contract Leonardo landed makes this route's eligibility a *server*
 * decision with an ordered reason (plan §5.2): `document.upload_revision`
 * publishes `eligible: false` with
 *
 * 1. `DOCUMENT_ARCHIVED` first — an archived document takes no new revisions —
 * 2. then `DOCUMENT_REVISION_LIMIT_REACHED`,
 *
 * and otherwise `eligible: null`, because whether a particular upload is
 * acceptable is a question about the bytes and cannot be answered on a read.
 *
 * Two things are being pinned, and the second is the point:
 *
 * - **The three states render per `shared/actions.tsx`.** `resolveAction` draws
 *   an `eligible: false` control only when its reason is in that module's own
 *   explained set and omits it otherwise, so "not offered" here means *either*
 *   branch: absent from the DOM, or present with `aria-disabled` and the
 *   server's reason as its copy. `expectUploadNotOffered` accepts both and then
 *   presses whatever is there, because the assertion that matters is that no
 *   dialog opens and no `PUT …/revisions` leaves the browser. Which branch a
 *   code lands in is a copy decision that may change; that no upload can be
 *   started is the rule.
 * - **`archived_at` plays no part.** The API is the single source of truth. A
 *   screen that read `record.archived_at` to decide this would be computing
 *   authority, which is the one rule these screens cannot bend — and it would be
 *   a *different* answer, because the backend resolves the state from the live
 *   row and the caller's authority together. The last case below is the positive
 *   form of that: an archived document whose server still says `eligible: null`
 *   keeps its Upload control, which is exactly what an added `archived_at` guard
 *   would break.
 *
 * jsdom caveat, as every file in this suite states it: these renders check the
 * DOM and the requests, not a laid-out window — no spacing, overflow, touch
 * target or contrast is measured here.
 *
 * Mocking is the repo's fetch-stub pattern, matched on the **whole** pathname:
 * `/documents/41` is a prefix of its own `/revisions` children.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { DocumentRecord } from "../components/delivery/documents";
import { reasonText } from "../components/delivery/shared/errors";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import {
  allowedDoc,
  documentActions,
  documentMeta,
  documentRead,
  ineligibleDoc,
  revisionList,
} from "./documentFixtures";
import type { DocumentActionState, DocumentRead, RevisionList } from "../lib/documentTypes";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
const DOCUMENT = 41;

/** The one request an offered Upload control can produce. */
const UPLOAD_PATH = `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}/revisions`;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
let routes: { path: string; method?: string; answer: () => Response }[] = [];

function route(path: string, answer: () => Response, method?: string) {
  routes.unshift({ path, method, answer });
}

function countOf(path: string, method = "GET"): number {
  return calls.filter((call) => call.method === method && call.path === path).length;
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

/** The media query the ≤860 read-only rule reads. jsdom has no matchMedia. */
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

function recordRoutes(document: DocumentRead, history: RevisionList = revisionList()) {
  route(
    `/api/v1/platform/projects/${PROJECT}/documents/${DOCUMENT}`,
    () => json(200, envelope(document, documentMeta()), { ETag: `"${document.version}"` }),
    "GET",
  );
  route(`${UPLOAD_PATH}`, () => json(200, envelope(history)), "GET");
}

function mountRecord() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents/${DOCUMENT}`]}>
          <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

/** One record whose upload action is exactly `state`, whatever else `over` sets. */
function recordWithUpload(state: DocumentActionState, over: Partial<DocumentRead> = {}) {
  return documentRead({
    ...over,
    allowed_actions: documentActions({ ...over.allowed_actions, "document.upload_revision": state }),
  });
}

/**
 * The control is not offered: absent, or drawn refusing with the server's own
 * reason — and in neither case can an upload be started from it.
 *
 * The first line is the one that makes the rest mean anything. "Revision
 * history" is the *history* panel's heading and it renders off the revisions
 * read, so it is on screen while the document read is still in flight — and
 * `actions` is `readOnly || !record ? null : …`, so for that whole window there
 * is no action row at all and `queryByRole` finds nothing whatever the server
 * said. Waiting on a sibling control from the same row is what proves the row
 * was rendered from a loaded record: `document.export` is `allowedDoc()` in
 * every fixture here, so its button is the row's own presence, asserted rather
 * than assumed. (Found by probe: with the upload action rewritten to come from
 * `archived_at`, the `DOCUMENT_REVISION_LIMIT_REACHED` case passed on a build
 * that offered the control, because it had asserted an empty row.)
 */
async function expectUploadNotOffered(reason: string) {
  await screen.findByRole("button", { name: "Export document (ZIP)" });
  const button = screen.queryByRole("button", { name: /Upload new revision/ });
  if (button !== null) {
    // `shared/actions.tsx`'s other branch: `aria-disabled`, never `disabled`
    // (disabling the focused element blurs it), with the shared copy for the
    // code the server named — never a sentence this screen invented.
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveTextContent(reasonText(reason));
    expect(button).toHaveAttribute("data-reason", reason);
    await userEvent.click(button);
  }
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(countOf(UPLOAD_PATH, "PUT")).toBe(0);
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

describe("document.upload_revision — the server decides, and only the server", () => {
  it("does not offer the upload when the server answers DOCUMENT_ARCHIVED", async () => {
    // The whole record wears the archived state the server published: the
    // refusal reason *and* `archived_at`, which is how a real archived document
    // reads. The reason is what the control is drawn from.
    recordRoutes(
      recordWithUpload(ineligibleDoc("DOCUMENT_ARCHIVED"), {
        archived_at: "2026-12-28T11:00:00+00:00",
        allowed_actions: documentActions({
          "document.upload_revision": ineligibleDoc("DOCUMENT_ARCHIVED"),
          "document.archive": ineligibleDoc("DOCUMENT_ARCHIVED"),
          "document.unarchive": allowedDoc(),
        }),
      }),
    );
    mountRecord();

    await screen.findByText("Revision history");
    await expectUploadNotOffered("DOCUMENT_ARCHIVED");
  });

  it("does not offer the upload when the server answers DOCUMENT_REVISION_LIMIT_REACHED", async () => {
    recordRoutes(recordWithUpload(ineligibleDoc("DOCUMENT_REVISION_LIMIT_REACHED")));
    mountRecord();

    await screen.findByText("Revision history");
    await expectUploadNotOffered("DOCUMENT_REVISION_LIMIT_REACHED");
  });

  /**
   * Which of the two "not offered" branches the revision ceiling lands in — and
   * here it is a copy decision with an answer, not a free choice.
   *
   * `expectUploadNotOffered` above accepts either branch because the rule it
   * states is "no upload can be started". This case is narrower: the control has
   * to be **drawn, disabled, with the §11 sentence**. Raphael's live check found
   * it simply absent, which leaves a visitor looking at a document that has
   * reached its ceiling with no Upload control and no reason for its absence
   * anywhere on the screen — nothing on this record counts revisions against a
   * limit, so there is no cue beside the control to read it off. The §11
   * sentence names what they can do ("Start a new document instead"), which is
   * `shared/actions.tsx`'s own rule for its explained set.
   *
   * The reason copy is read from `reasonText` rather than written again: a test
   * that restated the sentence would pass while the two drifted apart.
   */
  it("draws the upload disabled, with the limit sentence, at the revision ceiling", async () => {
    recordRoutes(recordWithUpload(ineligibleDoc("DOCUMENT_REVISION_LIMIT_REACHED")));
    mountRecord();

    // The row is rendered from a loaded record — see `expectUploadNotOffered`.
    await screen.findByRole("button", { name: "Export document (ZIP)" });
    const button = screen.getByRole("button", { name: /Upload new revision/ });
    // `aria-disabled`, never `disabled`: disabling the focused element blurs it.
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).not.toHaveAttribute("disabled");
    expect(button).toHaveAttribute("data-reason", "DOCUMENT_REVISION_LIMIT_REACHED");
    expect(button).toHaveTextContent(reasonText("DOCUMENT_REVISION_LIMIT_REACHED"));
    // Which is §11's own sentence, in reason form.
    expect(button).toHaveTextContent("This document has as many revisions as it can hold.");
    // And it is still refused: a disabled control is not a live one.
    await userEvent.click(button);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(countOf(UPLOAD_PATH, "PUT")).toBe(0);
  });

  /**
   * The deliberate line beside it: `DOCUMENT_ARCHIVED` stays **omitted**.
   *
   * The record wears an Archived chip beside its title and an Unarchive control
   * under it, so a disabled Upload restating the same fact would be the noise
   * `EXPLAINED_REASONS` exists to avoid. Asserted so that widening the set again
   * is a decision somebody makes rather than one that drifts in.
   */
  it("leaves the archived refusal unexplained — the chip beside the title says it", async () => {
    recordRoutes(
      recordWithUpload(ineligibleDoc("DOCUMENT_ARCHIVED"), {
        archived_at: "2026-12-28T11:00:00+00:00",
        allowed_actions: documentActions({
          "document.upload_revision": ineligibleDoc("DOCUMENT_ARCHIVED"),
          "document.archive": ineligibleDoc("DOCUMENT_ARCHIVED"),
          "document.unarchive": allowedDoc(),
        }),
      }),
    );
    mountRecord();

    await screen.findByRole("button", { name: "Export document (ZIP)" });
    expect(screen.queryByRole("button", { name: /Upload new revision/ })).toBeNull();
    // The cue that makes omitting it honest: the chip beside the title, and the
    // control that answers it.
    expect(screen.getByText(/^Archived /)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Unarchive" })).toBeInTheDocument();
  });

  it("offers it when eligible is null — the bytes are the answer, not the read", async () => {
    recordRoutes(recordWithUpload(allowedDoc(null)));
    mountRecord();

    await screen.findByText("Revision history");
    const button = await screen.findByRole("button", { name: "Upload new revision" });
    // Live, not merely present: no `aria-disabled`, no reason copy riding it.
    expect(button).not.toHaveAttribute("aria-disabled");
    expect(button).not.toHaveAttribute("data-reason");

    await userEvent.click(button);
    expect(await screen.findByRole("dialog", { name: "Upload new revision" })).toBeInTheDocument();
  });

  /**
   * The point of the other three, stated the only way a test can state it.
   *
   * `archived_at` is set and the server still says `eligible: null` — a
   * combination the backend need never produce, which is exactly why it belongs
   * here: it is unreachable through the API and reachable only through a
   * frontend that stopped believing the API. An `archived_at` guard added to
   * this control would pass the three cases above and fail this one.
   */
  it("reads the action, not archived_at: an archived record whose action is live keeps it", async () => {
    recordRoutes(
      recordWithUpload(allowedDoc(null), {
        archived_at: "2026-12-28T11:00:00+00:00",
      }),
    );
    mountRecord();

    await screen.findByText("Revision history");
    const button = await screen.findByRole("button", { name: "Upload new revision" });
    expect(button).not.toHaveAttribute("aria-disabled");

    await userEvent.click(button);
    expect(await screen.findByRole("dialog", { name: "Upload new revision" })).toBeInTheDocument();
  });

  /**
   * The mirror of the case above, and the half an `archived_at` guard would get
   * *right* for the wrong reason.
   *
   * `archived_at: null` with `reason: "DOCUMENT_ARCHIVED"` is the server
   * refusing a record that does not look archived from here — a window a
   * concurrent archive opens for real: this screen's copy of the document was
   * read before the archive landed, and the next read is what closes it. A
   * screen deriving the refusal from `archived_at` would offer the upload
   * through that window and answer the press with a 409 the person had no way
   * to see coming.
   */
  it("refuses on the reason alone, even where archived_at says the record is live", async () => {
    recordRoutes(recordWithUpload(ineligibleDoc("DOCUMENT_ARCHIVED"), { archived_at: null }));
    mountRecord();

    await screen.findByText("Revision history");
    // The record really is showing as live: no Archived chip beside the title.
    expect(screen.queryByText("Archived")).toBeNull();
    await expectUploadNotOffered("DOCUMENT_ARCHIVED");
  });
});
