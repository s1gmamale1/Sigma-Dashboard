/**
 * W6 — a write that settles after the screen it was pressed on has moved on.
 *
 * Two overlaps, both of them "an answer belongs to the generation that asked":
 *
 * 1. **`useDeliveryWrite` had no generation at all.** Nothing aborts a write
 *    (a POST that has left the browser is one the server may be acting on), and
 *    one component serves every `/projects/:projectId/documents/:documentId`,
 *    so moving between records is a prop change: the screen resets its writes
 *    during the render that first sees the new id and the request pressed on
 *    the old one is still in flight. Published afterwards it put record 41's
 *    refusal on top of record 42. The hook now captures a generation as the
 *    request goes out, `reset()` opens a new one, and a superseded answer
 *    publishes nothing — while the version floor, the burial and the
 *    invalidation, which are facts about the object the request *named*, all
 *    still run. Every W5/W6 write surface shares this hook, which is why the
 *    rule is pinned on the hook as well as on the screen. The key half of the
 *    same report — "its Try again would send an archive for record 42 under
 *    record 41's `Idempotency-Key`" — is pinned in §1b, where it turns out to
 *    be structurally impossible rather than newly fixed: a key and the call
 *    that sends it are captured into one `WriteIntent` and never travel apart,
 *    so a retry re-sends 41's archive keyed for 41 and 42's first press mints
 *    its own. §1b is the regression guard on that, not a repro.
 * 2. **`WriteNotice` reset `retrying` but not the retry that set it.** The
 *    completion callback of the retry started on record A survived the identity
 *    change, so A settling after B's own retry had started cleared B's flag:
 *    B's message and its Try again went, with the keyboard on that button, and
 *    came back only when B's own request answered. The flag is now raised per
 *    retry and lowered only by the retry that raised it.
 *
 * What each level proves, and does not: §2 drives the real record screen
 * through its own route (the repro as reported), §1 pins the library rule
 * underneath it, and §3 drives `WriteNotice` directly — two retries overlapping
 * is reachable through that component's props but not through one hook, whose
 * own in-flight guard refuses the second press. None of this is a rendered
 * window: no spacing, contrast or touch target is checked here.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider, useAuth } from "../lib/auth";
import {
  guardKeys,
  projectReadKeys,
  useDeliveryWrite,
  useVersionFloor,
  type DeliveryResponse,
} from "../lib/deliveryApi";
import { DocumentRecord } from "../components/delivery/documents";
import { WriteNotice } from "../components/delivery/project";
import { serverAreas } from "./serverFixtures";
import { allowed, envelope } from "./deliveryFixtures";
import { documentMeta, documentRead, revisionList, revisionRead } from "./documentFixtures";
import type { DocumentRead, RevisionList } from "../lib/documentTypes";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;
/** The record the write is pressed on. */
const DOCUMENT = 41;
/** The record the screen has moved to by the time it answers. */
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

/** 503 `WRITE_CONFLICT_RETRY` — §11's retryable row. */
const busy = () => refusal(503, "WRITE_CONFLICT_RETRY", "Busy");

/** A request this test settles by hand, which is what "in flight" means here. */
function deferred<T>() {
  let settle!: (value: T) => void;
  let fail!: (reason: unknown) => void;
  const promise = new Promise<T>((resolve, reject) => {
    settle = resolve;
    fail = reject;
  });
  return { promise, settle, fail };
}

interface Call {
  path: string;
  method: string;
  /** `apiFetch` normalises header names, so this is read case-insensitively. */
  key: string | null;
}

let calls: Call[] = [];
let routes: { path: string; method?: string; answer: () => Response | Promise<Response> }[] = [];

function route(path: string, answer: () => Response | Promise<Response>, method?: string) {
  routes.unshift({ path, method, answer });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method, key: new Headers(init?.headers as HeadersInit).get("idempotency-key") });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.path === path && (entry.method === undefined || entry.method === method));
  if (hit) return hit.answer();
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
});

const api = (path: string) => `/api/v1/platform${path}`;
const sent = (path: string, method = "GET") => calls.filter((c) => c.method === method && c.path === api(path));

/** A frozen desktop width: none of these cases is about the window moving. */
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

/* ========================================================================== */
/* 1 — the rule in the hook every delivery write goes through                  */
/* ========================================================================== */

describe("useDeliveryWrite publishes only into the generation that asked", () => {
  let client: QueryClient;

  function wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <AuthProvider>{children}</AuthProvider>
      </QueryClientProvider>
    );
  }

  const response = (version: number): DeliveryResponse<{ id: number }> => ({
    data: { id: DOCUMENT },
    meta: {},
    version,
    replayed: false,
  });

  /**
   * The hook as the documents record screen wires it: guarded on the document,
   * invalidating the project's reads. `onSuccess` is the callback a screen uses
   * to close its dialog — the one thing a superseded answer must never run.
   */
  function mountWrite(run: (vars: null, ctx: { idempotencyKey: string }) => Promise<DeliveryResponse<{ id: number }>>) {
    const onSuccess = vi.fn();
    const view = renderHook(
      () => ({
        auth: useAuth(),
        write: useDeliveryWrite<null, { id: number }>({
          run,
          identity: { key: guardKeys.document(PROJECT, DOCUMENT), label: "Statement of work" },
          authority: () => allowed(null),
          guards: () => guardKeys.document(PROJECT, DOCUMENT),
          invalidate: () => projectReadKeys(PROJECT),
          projectId: PROJECT,
          onSuccess,
        }),
        floor: useVersionFloor(guardKeys.document(PROJECT, DOCUMENT)),
      }),
      { wrapper },
    );
    return { ...view, onSuccess };
  }

  /** The session settles before anything is pressed: the scope keys the floor. */
  async function signedIn(view: ReturnType<typeof mountWrite>) {
    await waitFor(() => expect(view.result.current.auth.user).not.toBeNull());
  }

  beforeEach(() => {
    client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  });

  it("drops a refusal that answers after reset", async () => {
    const hang = deferred<DeliveryResponse<{ id: number }>>();
    const view = mountWrite(() => hang.promise);
    await signedIn(view);

    let outcome: unknown;
    act(() => {
      void view.result.current.write.submit(null).then((value) => {
        outcome = value;
      });
    });
    expect(view.result.current.write.pending).toBe(true);

    // The screen moved to another record: it resets its writes in that render.
    act(() => view.result.current.write.reset());
    await act(async () => {
      hang.fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });

    expect(view.result.current.write.status).toBe("idle");
    expect(view.result.current.write.error).toBeNull();
    // Nothing to re-send either: the intent went with the record it named.
    expect(view.result.current.write.canRetry).toBe(false);
    // The caller still learns what happened to the request it holds.
    expect(outcome).toMatchObject({ ok: false, unknown: true });
  });

  it("still re-asks the reads that refusal left stale", async () => {
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const hang = deferred<DeliveryResponse<{ id: number }>>();
    const view = mountWrite(() => hang.promise);
    await signedIn(view);

    act(() => {
      void view.result.current.write.submit(null);
    });
    act(() => view.result.current.write.reset());
    invalidate.mockClear();
    await act(async () => {
      hang.fail(new ApiError("Changed", { status: 412, code: "VERSION_CONFLICT" }));
      await Promise.resolve();
    });

    // A 412 says the record moved on, which is true of the record however far
    // the screen has navigated: only the *display* is dropped.
    expect(invalidate).toHaveBeenCalled();
    expect(view.result.current.write.error).toBeNull();
  });

  it("drops a success that lands after reset, but keeps its version floor", async () => {
    const hang = deferred<DeliveryResponse<{ id: number }>>();
    const view = mountWrite(() => hang.promise);
    await signedIn(view);

    act(() => {
      void view.result.current.write.submit(null);
    });
    act(() => view.result.current.write.reset());
    await act(async () => {
      hang.settle(response(9));
      await Promise.resolve();
    });

    expect(view.result.current.write.status).toBe("idle");
    expect(view.result.current.write.data).toBeNull();
    // `onSuccess` closes a dialog, clears a form or navigates — all of it about
    // the record this request was pressed on, none of it about the one here.
    expect(view.onSuccess).not.toHaveBeenCalled();
    // The row really did move, and this is still the only place that knows it.
    expect(view.result.current.floor).toBe(9);
  });

  it("publishes an answer that arrives in its own generation", async () => {
    // A bound rather than a repro: the fix must not swallow an ordinary answer.
    const hang = deferred<DeliveryResponse<{ id: number }>>();
    const view = mountWrite(() => hang.promise);
    await signedIn(view);

    act(() => {
      void view.result.current.write.submit(null);
    });
    await act(async () => {
      hang.fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });

    expect(view.result.current.write.status).toBe("error");
    expect(view.result.current.write.error?.status).toBe(503);
    expect(view.result.current.write.canRetry).toBe(true);
  });
});

/* ========================================================================== */
/* 1b — the intent, and its key, belong to the object they were minted against */
/* ========================================================================== */

/**
 * "A key minted for 41 is never sent for 42", asked of the hook directly.
 *
 * The retained intent is the one thing here that outlives a target change, and
 * it carries the `Idempotency-Key` *and* the call that sends it — captured
 * together, closed over the record the press was drawn on. That is what makes
 * the binding structural: there is no path that pairs 41's key with 42's
 * request, because the two halves never exist apart. A retry re-sends 41's
 * archive keyed for 41 however far the screen has moved (W5's rule, and the
 * reason 41's floor still rises — `w5ui-floor-navigation`), and 42's own first
 * press is a new intent under a new key.
 *
 * Neither case here resets, so neither leans on the screen remembering to: this
 * is the property the library holds on its own. What it deliberately does *not*
 * claim is that the hook refuses a post-navigation retry — it does not, by
 * design; §2 is where the record screen's own `reset()` makes that press
 * unreachable, which is what keeps 41's request off 42 in the product.
 */
describe("a write intent is bound to the record it was minted against", () => {
  let client: QueryClient;

  beforeEach(() => {
    client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  });

  function wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <AuthProvider>{children}</AuthProvider>
      </QueryClientProvider>
    );
  }

  const busyError = () => new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" });

  /**
   * The hook as the record screen wires it, with the record as a **prop** —
   * which is what a navigation between two documents is for one mounted
   * component. `authority` stays live throughout: record 42 offers Archive too,
   * so the authority gate in `perform` is not what can stop 41's key going out.
   */
  function mountRecordWrite(documentId: number) {
    /**
     * Every request this hook let out, as `(the record it is about, the key it
     * carried)`. `run` is built inside the render so it closes over that
     * render's id exactly as a screen's does — which is what makes `on` the
     * record the request names rather than the one on screen when it answers.
     */
    const sentFor: { on: number; key: string }[] = [];
    const inFlight: ReturnType<typeof deferred<DeliveryResponse<{ id: number }>>>[] = [];
    const view = renderHook(
      ({ id }: { id: number }) => ({
        auth: useAuth(),
        write: useDeliveryWrite<null, { id: number }>({
          run: (_vars, ctx) => {
            sentFor.push({ on: id, key: ctx.idempotencyKey });
            const pending = deferred<DeliveryResponse<{ id: number }>>();
            inFlight.push(pending);
            return pending.promise;
          },
          // The record as a prop: this is the navigation, and the hook closes
          // its generation on it without the screen asking.
          identity: { key: guardKeys.document(PROJECT, id), label: `Document ${id}` },
          authority: () => allowed(null),
          guards: () => guardKeys.document(PROJECT, id),
          invalidate: () => projectReadKeys(PROJECT),
          projectId: PROJECT,
        }),
      }),
      { wrapper, initialProps: { id: documentId } },
    );
    return { ...view, sentFor, inFlight };
  }

  /** Pressed on 41, refused with a 503: a retryable refusal holding an intent. */
  async function refusedOn41() {
    const view = mountRecordWrite(DOCUMENT);
    await waitFor(() => expect(view.result.current.auth.user).not.toBeNull());
    act(() => {
      void view.result.current.write.submit(null);
    });
    await act(async () => {
      view.inFlight[0].fail(busyError());
      await Promise.resolve();
    });
    expect(view.result.current.write.canRetry).toBe(true);
    return view;
  }

  it("re-sends 41's request under 41's key, never 42's", async () => {
    const view = await refusedOn41();
    const keyFor41 = view.sentFor[0].key;
    // The navigation, as the hook sees it. Nothing is reset here on purpose:
    // this is the library's own guarantee, not the record screen's.
    act(() => view.rerender({ id: OTHER_DOCUMENT }));

    act(() => {
      void view.result.current.write.retry();
    });
    await waitFor(() => expect(view.sentFor).toHaveLength(2));
    await act(async () => {
      view.inFlight[1].fail(busyError());
      await Promise.resolve();
    });

    // Two requests, both of them document 41's, both under 41's one key. What
    // must never appear is a request *for 42* carrying it: the server would
    // answer that out of 41's stored receipt — one document's archive reported
    // as another's — and 42's own `If-Match` was never in this intent.
    expect(view.sentFor).toEqual([
      { on: DOCUMENT, key: keyFor41 },
      { on: DOCUMENT, key: keyFor41 },
    ]);
    expect(view.sentFor.some((call) => call.on === OTHER_DOCUMENT)).toBe(false);
  });

  it("mints a fresh key for the record that replaced it", async () => {
    const view = await refusedOn41();
    const keyFor41 = view.sentFor[0].key;
    act(() => view.rerender({ id: OTHER_DOCUMENT }));

    act(() => {
      void view.result.current.write.submit(null);
    });

    // 42's own Archive goes out as 42's, under a key of its own — a new press
    // is a new intent, and it inherits nothing from the record before it.
    expect(view.sentFor).toHaveLength(2);
    expect(view.sentFor[1].on).toBe(OTHER_DOCUMENT);
    expect(view.sentFor[1].key).not.toBe(keyFor41);
  });
});

/* ========================================================================== */
/* 2 — the repro, on the documents record screen (§5.6 archive)                */
/* ========================================================================== */

describe("an archive retry in flight belongs to the record it was pressed on", () => {
  function recordRoutes(documentId: number, document: DocumentRead, history: RevisionList) {
    route(
      api(`/projects/${PROJECT}/documents/${documentId}`),
      () => json(200, envelope(document, documentMeta()), { ETag: `"${document.version}"` }),
      "GET",
    );
    route(api(`/projects/${PROJECT}/documents/${documentId}/revisions`), () => json(200, envelope(history)), "GET");
  }

  function RecordByParam() {
    const params = useParams();
    return <DocumentRecord projectId={Number(params.projectId)} documentId={Number(params.documentId)} />;
  }

  function NavigateTo({ to, label }: { to: string; label: string }) {
    const navigate = useNavigate();
    return (
      <button type="button" onClick={() => navigate(to)}>
        {label}
      </button>
    );
  }

  function mountBothRecords() {
    recordRoutes(DOCUMENT, documentRead({ id: DOCUMENT, title: "Statement of work" }), revisionList());
    recordRoutes(
      OTHER_DOCUMENT,
      documentRead({
        id: OTHER_DOCUMENT,
        title: "Change order",
        version: 2,
        latest_revision: revisionRead({ id: 302, document_id: OTHER_DOCUMENT }),
      }),
      revisionList({ items: [revisionRead({ id: 302, document_id: OTHER_DOCUMENT })] }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents/${DOCUMENT}`]}>
            <NavigateTo to={`/projects/${PROJECT}/documents/${OTHER_DOCUMENT}`} label={`open-${OTHER_DOCUMENT}`} />
            <Routes>
              <Route path="/projects/:projectId/documents/:documentId" element={<RecordByParam />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
  }

  const archivePath = (documentId: number) => `/projects/${PROJECT}/documents/${documentId}/archive`;

  /**
   * The reported reproduction, step for step: Archive on 41 answers 503, its
   * Try again goes out against a POST that hangs, the visitor moves to 42, and
   * only then does 41's request answer.
   */
  it("keeps 41's late refusal off record 42", async () => {
    const hang = deferred<Response>();
    let answer: () => Response | Promise<Response> = busy;
    route(api(archivePath(DOCUMENT)), () => answer(), "POST");
    route(api(archivePath(OTHER_DOCUMENT)), busy, "POST");
    mountBothRecords();

    await screen.findByRole("heading", { name: /Statement of work/ });
    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();

    answer = () => hang.promise;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    const firstKey = sent(archivePath(DOCUMENT), "POST")[0]?.key ?? null;
    expect(firstKey).toBeTruthy();
    // The same intent once more: the same key (§10's idempotency rule).
    expect(sent(archivePath(DOCUMENT), "POST").map((c) => c.key)).toEqual([firstKey, firstKey]);

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_DOCUMENT}` }));
    await screen.findByRole("heading", { name: /Change order/ });
    const readsBefore = sent(`/projects/${PROJECT}/documents/${OTHER_DOCUMENT}`).length;

    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    // The refusal was *handled* — a 503's unknown outcome left the reads behind
    // the screen stale and they are re-asked — which is what makes the silence
    // below a dropped publication rather than a dropped answer.
    await waitFor(() =>
      expect(sent(`/projects/${PROJECT}/documents/${OTHER_DOCUMENT}`).length).toBeGreaterThan(readsBefore),
    );

    // Record 41's sentence, and a Try again that would re-send 41's request,
    // have no place on record 42.
    expect(screen.queryByText(/The document was busy/)).toBeNull();
    expect(screen.queryByText(/not known whether this change was saved/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // Nothing was sent for 42 by that retry, and nothing carried 41's key.
    expect(sent(archivePath(OTHER_DOCUMENT), "POST")).toHaveLength(0);
    expect(calls.filter((c) => c.path.includes(`/documents/${OTHER_DOCUMENT}`) && c.key === firstKey)).toHaveLength(0);
  });

  /**
   * The other half of the same rule: 42's own Archive is unaffected, and it
   * mints its own key. A retry carrying 41's key into 42's route would be a
   * request the server may answer from 41's stored receipt.
   */
  it("sends record 42's own archive under its own key", async () => {
    const hang = deferred<Response>();
    let answer: () => Response | Promise<Response> = busy;
    route(api(archivePath(DOCUMENT)), () => answer(), "POST");
    route(api(archivePath(OTHER_DOCUMENT)), busy, "POST");
    mountBothRecords();

    await screen.findByRole("heading", { name: /Statement of work/ });
    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByText(/The document was busy/)).toBeInTheDocument();
    answer = () => hang.promise;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    const firstKey = sent(archivePath(DOCUMENT), "POST")[0]?.key ?? null;

    await userEvent.click(screen.getByRole("button", { name: `open-${OTHER_DOCUMENT}` }));
    await screen.findByRole("heading", { name: /Change order/ });
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });

    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    await waitFor(() => expect(sent(archivePath(OTHER_DOCUMENT), "POST")).toHaveLength(1));
    const second = sent(archivePath(OTHER_DOCUMENT), "POST")[0];
    expect(second.key).toBeTruthy();
    expect(second.key).not.toBe(firstKey);
  });
});

/* ========================================================================== */
/* 3 — WriteNotice: a retry's completion belongs to the retry that started it   */
/* ========================================================================== */

describe("WriteNotice holds the retry its own press started", () => {
  /** 503: unknown outcome, retryable. The message record A's notice carries. */
  const unknownOutcome = new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" });
  /** 429: retryable too, and a different sentence — so B's notice is nameable. */
  const rateLimited = new ApiError("Slow down", { status: 429, code: "RATE_LIMITED" });

  it("does not let record A's settling retry clear record B's notice", async () => {
    const a = deferred<void>();
    const b = deferred<void>();
    const retryA = vi.fn(() => a.promise);
    const retryB = vi.fn(() => b.promise);

    const view = render(
      <WriteNotice identity="doc-41" error={unknownOutcome} onRetry={retryA} />,
    );

    // A's own retry, in flight: pressing Try again is what clears the error the
    // button was drawn from, so the notice holds the pair for its length.
    const againA = screen.getByRole("button", { name: "Try again" });
    await userEvent.click(againA);
    expect(retryA).toHaveBeenCalledTimes(1);
    view.rerender(<WriteNotice identity="doc-41" error={null} onRetry={undefined} />);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    // The visitor moves to record B, where the write that failed there raises
    // its own message. The screen's reset and this component's own identity
    // reset happen in the same render.
    view.rerender(<WriteNotice identity="doc-42" error={null} onRetry={undefined} />);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    view.rerender(<WriteNotice identity="doc-42" error={rateLimited} onRetry={retryB} />);

    const againB = await screen.findByRole("button", { name: "Try again" });
    await userEvent.click(againB);
    expect(retryB).toHaveBeenCalledTimes(1);
    view.rerender(<WriteNotice identity="doc-42" error={null} onRetry={undefined} />);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Try again" }));

    // Record A's request answers now. It has nowhere to report — and B's retry,
    // which is still out, is not the thing it finished.
    await act(async () => {
      a.settle();
      await Promise.resolve();
    });

    expect(screen.getByText(/Too many requests in a row/)).toBeInTheDocument();
    const stillThere = screen.getByRole("button", { name: "Try again" });
    expect(stillThere).toBeInTheDocument();
    expect(document.activeElement).toBe(stillThere);
  });

  it("clears the flag when the retry that raised it settles", async () => {
    // The bound: scoping the completion must not leave a notice stuck holding a
    // message no request is behind any more.
    const b = deferred<void>();
    const view = render(<WriteNotice identity="doc-42" error={rateLimited} onRetry={() => b.promise} />);

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    view.rerender(<WriteNotice identity="doc-42" error={null} onRetry={undefined} />);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    await act(async () => {
      b.settle();
      await Promise.resolve();
    });

    // The write landed: there is nothing left to say and nothing to re-send.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(screen.queryByText(/Too many requests in a row/)).toBeNull();
  });
});
