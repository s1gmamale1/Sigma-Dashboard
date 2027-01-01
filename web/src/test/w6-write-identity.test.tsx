/**
 * W6 — every write surface names the record it is writing to, and the hook
 * closes a generation when that record changes.
 *
 * The read-only caller audit at `a5c63ef` found **11 gap groups over 30 caller
 * combinations**, all of them the same shape: these screens are one mounted
 * component per route pattern and the write hooks live *above* the rows they
 * write to, so moving from project 41 to 42 — or from one selected row to the
 * next — is a prop change, not a remount. The hook kept its `status`, its
 * `error` and its retained intent, and every one of those is a statement about
 * the record that has just left. Each screen was expected to answer that for
 * itself by calling `reset()`; the screens that forgot were found one at a time,
 * audit after audit.
 *
 * So `identity` is a **required** option. The type checker now refuses a write
 * surface that does not name its record (§1), the hook opens a new generation
 * the moment that record changes (§2), and nothing a caller forgets can put it
 * back.
 *
 * Two things deliberately survive that generation change, because they are
 * facts about the object the request *named* rather than about the screen:
 *
 * - **A retry already in flight.** `w5ui-floor-navigation.test.tsx` pins the W5
 *   contract: a pending retry the person started re-sends the old object's
 *   request, with the old object's `If-Match` under the old object's
 *   `Idempotency-Key`, and raises *that* object's version floor. What does not
 *   travel with it is the offer — `canRetry` is false from the change on, so no
 *   new screen draws a Try again for a record nobody is looking at.
 * - **The report.** A refusal that may not be published here is not dropped: it
 *   is published as an `OutlivedWrite` and rendered by the shell, once, on
 *   whichever screen the person is on now, naming the record it was for and
 *   offering nothing to press (§3).
 *
 * §4 walks the audit's gap groups through their own screens: G1 (the archive
 * surface, project X→Y), G6 (milestone X→Y), G8 (board accept X→Y), G9 (task
 * record X→Y by route), G10 (reviews X→Y) and G11 (document revision X→Y).
 *
 * Each of those cases goes through a closure that does **not** call `reset()` —
 * an unkeyed prop change, a route change, or one of the automatic closures the
 * audit found bypassing the explicit-close handlers — because a case that went
 * through Cancel would pass on the handler the screen already had and prove
 * nothing about `identity`. All of §2–§4 was checked against a build with the
 * generation bump disabled; every one of them fails there.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider, useAuth } from "../lib/auth";
import {
  guardKeys,
  projectReadKeys,
  useDeliveryWrite,
  type DeliveryResponse,
  type UseDeliveryWriteOptions,
} from "../lib/deliveryApi";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { DocumentRecord } from "../components/delivery/documents";
import { ProjectMilestones } from "../components/delivery/project";
import { ProjectEditDialog } from "../components/delivery/project/ProjectEditDialog";
import { ReviewsQueue } from "../components/delivery/reviews";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  allowed,
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
  taskDetail,
  taskList,
  taskRefs,
} from "./deliveryFixtures";
import {
  documentMeta,
  documentRead,
  ineligibleDoc,
  revisionActions,
  revisionList,
  revisionRead,
} from "./documentFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** 503 `WRITE_CONFLICT_RETRY` — §11's one retryable row, so an intent is held. */
const busy = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });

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
  url: string;
  path: string;
  method: string;
  headers: Headers;
}

let calls: Call[] = [];
let answerGet: (path: string, url: string) => Response | Promise<Response>;
let answerWrite: (path: string, url: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const path = new URL(url, "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ url, path, method, headers: new Headers(init?.headers as HeadersInit) });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(path, url);
  return answerGet(path, url);
});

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
  answerGet = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
  answerWrite = busy;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setViewport(1440);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(node: React.ReactNode, entry = `/projects/${PROJECT}`) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>
          {/* Where the shell renders it, above whichever screen is current. */}
          <OutlivedWriteNotices />
          {node}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/* ========================================================================== */
/* 1 — the type checker refuses a surface that does not name its record        */
/* ========================================================================== */

describe("a write surface has to name the record it writes to", () => {
  it("does not compile without an identity", () => {
    // @ts-expect-error — `identity` is required. This is the whole mechanism:
    // a surface that cannot say which record it is writing to cannot be built,
    // so the audit's 30 caller combinations could not be missed one at a time.
    const withoutIdentity: UseDeliveryWriteOptions<null, { id: number }> = {
      run: async () => ({ data: { id: 1 }, meta: {}, version: 1, replayed: false }),
      authority: () => allowed(null),
      guards: () => null,
    };
    /* The control: the *same* options with one named record do compile, so the
       assertion above is about the missing option and not about some other
       error in this literal. If `identity` ever stops being required, the
       `@ts-expect-error` goes unused and `npm run typecheck` fails — which is
       the test. */
    const named: UseDeliveryWriteOptions<null, { id: number }> = {
      ...withoutIdentity,
      identity: { key: guardKeys.project(PROJECT), label: "Academy Platform" },
    };
    expect(named.identity.label).toBe("Academy Platform");
  });
});

/* ========================================================================== */
/* 2 — the hook closes a generation on an identity change, with no reset()     */
/* ========================================================================== */

describe("useDeliveryWrite opens a new generation when its record changes", () => {
  /**
   * The hook as a record screen wires it, with the record as a **prop** — which
   * is what a navigation between two records is for one mounted component.
   *
   * Nothing here calls `reset()`. That is the point: before this change the
   * screen had to, and the screens that forgot are the audit's gap list.
   */
  function mountRecordWrite(documentId: number) {
    const onSuccess = vi.fn();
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
          identity: { key: guardKeys.document(PROJECT, id), label: `Document ${id}` },
          authority: () => allowed(null),
          guards: () => guardKeys.document(PROJECT, id),
          invalidate: () => projectReadKeys(PROJECT),
          projectId: PROJECT,
          onSuccess,
        }),
      }),
      {
        wrapper: ({ children }: { children: React.ReactNode }) => (
          <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
            <AuthProvider>
              <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents/${documentId}`]}>
                {children}
              </MemoryRouter>
            </AuthProvider>
          </QueryClientProvider>
        ),
        initialProps: { id: documentId },
      },
    );
    return { ...view, sentFor, inFlight, onSuccess };
  }

  async function pressedOn41() {
    const view = mountRecordWrite(41);
    await waitFor(() => expect(view.result.current.auth.user).not.toBeNull());
    act(() => {
      void view.result.current.write.submit(null);
    });
    expect(view.result.current.write.pending).toBe(true);
    return view;
  }

  it("drops 41's refusal rather than publishing it onto 42", async () => {
    const view = await pressedOn41();
    // The navigation, as one mounted component sees it. No reset() anywhere.
    act(() => view.rerender({ id: 42 }));
    expect(view.result.current.write.pending).toBe(false);

    await act(async () => {
      view.inFlight[0].fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });

    expect({
      error: view.result.current.write.error,
      status: view.result.current.write.status,
      // A Try again here would re-send 41's request under 41's key: not a press
      // 42's reader may be invited to make.
      canRetry: view.result.current.write.canRetry,
    }).toEqual({ error: null, status: "idle", canRetry: false });
  });

  it("drops 41's success, and its onSuccess, rather than acting on 42", async () => {
    const view = await pressedOn41();
    act(() => view.rerender({ id: 42 }));

    await act(async () => {
      view.inFlight[0].settle({ data: { id: 41 }, meta: {}, version: 8, replayed: false });
      await Promise.resolve();
    });

    // `onSuccess` is what closes a dialog. Run here it would close 42's.
    expect(view.onSuccess).not.toHaveBeenCalled();
    expect({ status: view.result.current.write.status, data: view.result.current.write.data }).toEqual({
      status: "idle",
      data: null,
    });
  });

  it("keeps a retry already in flight pointed at the record it was minted for", async () => {
    const view = mountRecordWrite(41);
    await waitFor(() => expect(view.result.current.auth.user).not.toBeNull());
    act(() => {
      void view.result.current.write.submit(null);
    });
    await act(async () => {
      view.inFlight[0].fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });
    expect(view.result.current.write.canRetry).toBe(true);
    const keyFor41 = view.sentFor[0].key;

    // Started on 41 — then the person walks to 42 while it is out. The W5
    // contract (`w5ui-floor-navigation.test.tsx`) is that this request is still
    // 41's: 41's key, 41's `If-Match`, 41's floor.
    act(() => {
      void view.result.current.write.retry();
    });
    act(() => view.rerender({ id: 42 }));
    await act(async () => {
      view.inFlight[1].fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });

    expect(view.sentFor).toEqual([
      { on: 41, key: keyFor41 },
      { on: 41, key: keyFor41 },
    ]);
    // Reported, but not here: see §3.
    expect(view.result.current.write.error).toBeNull();
  });

  it("reads an absent selection as unchanged, not as another record", async () => {
    /* A dialog closing is not a navigation, and a refusal can withdraw the very
       action it refused — which closes the dialog carrying the sentence. If
       `null` opened a generation, that refusal would erase its own
       explanation. */
    const view = renderHook(
      ({ revisionId }: { revisionId: number | null }) => ({
        auth: useAuth(),
        write: useDeliveryWrite<null, { id: number }>({
          run: async () => {
            throw new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" });
          },
          identity: { key: [...guardKeys.document(PROJECT, 41), "revision", revisionId], label: "Statement of work" },
          authority: () => allowed(null),
          guards: () => guardKeys.document(PROJECT, 41),
        }),
      }),
      {
        wrapper: ({ children }: { children: React.ReactNode }) => (
          <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
            <AuthProvider>
              <MemoryRouter initialEntries={["/projects/12/documents/41"]}>{children}</MemoryRouter>
            </AuthProvider>
          </QueryClientProvider>
        ),
        initialProps: { revisionId: 301 as number | null },
      },
    );
    await waitFor(() => expect(view.result.current.auth.user).not.toBeNull());
    await act(async () => {
      await view.result.current.write.submit(null);
    });
    expect(view.result.current.write.error).not.toBeNull();

    // The dialog closes — nothing is selected. The sentence stays.
    act(() => view.rerender({ revisionId: null }));
    expect(view.result.current.write.error).not.toBeNull();

    // Another revision is opened. *That* is a different record.
    act(() => view.rerender({ revisionId: 302 }));
    expect({ error: view.result.current.write.error, canRetry: view.result.current.write.canRetry }).toEqual({
      error: null,
      canRetry: false,
    });
  });
});

/* ========================================================================== */
/* 3 — the failure that outlived its screen is still reported                  */
/* ========================================================================== */

describe("a write that outlived its screen is reported on the screen that replaced it", () => {
  /** One hook, one notice region, and a record that changes under both. */
  function mountWithNotices(label: string) {
    const inFlight: ReturnType<typeof deferred<DeliveryResponse<{ id: number }>>>[] = [];
    function Surface({ id, name }: { id: number; name: string }) {
      const write = useDeliveryWrite<null, { id: number }>({
        run: () => {
          const pending = deferred<DeliveryResponse<{ id: number }>>();
          inFlight.push(pending);
          return pending.promise;
        },
        identity: { key: guardKeys.project(id), label: name },
        authority: () => allowed(null),
        guards: () => guardKeys.project(id),
        projectId: id,
      });
      return (
        <button type="button" onClick={() => void write.submit(null)}>
          Save {id}
        </button>
      );
    }
    function Harness() {
      const { user } = useAuth();
      const [id, setId] = useState(41);
      if (user === null) return <p>signing in</p>;
      return (
        <>
          <OutlivedWriteNotices />
          <Surface id={id} name={id === 41 ? label : "Parent Portal"} />
          <button type="button" onClick={() => setId(42)}>
            go to 42
          </button>
        </>
      );
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/41"]}>
            <Harness />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    return { ...view, inFlight, client };
  }

  it("names the record it was for, with nothing to press", async () => {
    const user = userEvent.setup();
    const view = mountWithNotices("Academy Platform");
    await screen.findByRole("button", { name: "Save 41" });

    await user.click(screen.getByRole("button", { name: "Save 41" }));
    await user.click(screen.getByRole("button", { name: "go to 42" }));
    await act(async () => {
      view.inFlight[0].fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });

    const notice = await screen.findByRole("status", { name: "Changes that could not be saved" });
    // The record, named as its own screen named it — and the area's own words
    // for the refusal (§11's unknown-outcome row), not a generic apology.
    expect(notice).toHaveTextContent("Academy Platform");
    expect(notice).toHaveTextContent("The change could not be confirmed, so it is not known whether it was saved.");
    // Nothing to press: the press it could offer re-sends 41's request.
    expect(within(notice).queryByRole("button", { name: "Try again" })).toBeNull();
    expect(within(notice).getByRole("button", { name: "Dismiss" })).toBeInTheDocument();

    // And it is not silent: the screen for 42 is still the screen for 42.
    expect(screen.getByRole("button", { name: "Save 42" })).toBeInTheDocument();
  });

  it("renders a record's own title as characters, never as markup", async () => {
    const user = userEvent.setup();
    const view = mountWithNotices('<img src=x onerror="alert(1)">');
    await screen.findByRole("button", { name: "Save 41" });

    await user.click(screen.getByRole("button", { name: "Save 41" }));
    await user.click(screen.getByRole("button", { name: "go to 42" }));
    await act(async () => {
      view.inFlight[0].fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });

    const notice = await screen.findByRole("status", { name: "Changes that could not be saved" });
    expect(notice).toHaveTextContent('<img src=x onerror="alert(1)">');
    expect(notice.querySelector("img")).toBeNull();
  });

  it("is dismissible, and leaves no empty notice behind", async () => {
    const user = userEvent.setup();
    const view = mountWithNotices("Academy Platform");
    await screen.findByRole("button", { name: "Save 41" });
    await user.click(screen.getByRole("button", { name: "Save 41" }));
    await user.click(screen.getByRole("button", { name: "go to 42" }));
    await act(async () => {
      view.inFlight[0].fail(new ApiError("Busy", { status: 503, code: "WRITE_CONFLICT_RETRY" }));
      await Promise.resolve();
    });
    await screen.findByText("Academy Platform");

    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText("Academy Platform")).toBeNull();
    /* The region stays mounted in every state: a `role="status"` that arrives
       together with its text is not a live region. */
    expect(screen.getByRole("status", { name: "Changes that could not be saved" })).toHaveAttribute("data-empty", "true");
  });

  it("reports an outlived refusal too, because no screen here answers it", async () => {
    const user = userEvent.setup();
    const view = mountWithNotices("Academy Platform");
    const client = view.client;
    await screen.findByRole("button", { name: "Save 41" });
    await user.click(screen.getByRole("button", { name: "Save 41" }));
    await user.click(screen.getByRole("button", { name: "go to 42" }));

    /* A 404 is "you may not see project 41": the records are buried and the
       screen that owns them renders its own not-found state. Which told this
       person nothing at all — they are reading project 42, where nothing
       changed, and their press on 41 simply disappeared. This case used to
       assert that silence; review1's finding 4 is that it is not silence a
       screen is answering, it is a screen that is gone. */
    await act(async () => {
      view.inFlight[0].fail(new ApiError("Gone", { status: 404, code: "NOT_FOUND" }));
      await Promise.resolve();
    });

    const notice = await screen.findByRole("status", { name: "Changes that could not be saved" });
    expect(notice).toHaveTextContent("Academy Platform");
    // Nothing to press: the press it could offer re-sends 41's request.
    expect(within(notice).queryByRole("button", { name: "Try again" })).toBeNull();
    // And the burial the refusal is *for* still happened: 41's reads are gone.
    expect(
      client
        .getQueryCache()
        .getAll()
        .filter((query) => JSON.stringify(query.queryKey).includes('"project",41'))
        .every((query) => query.state.data === undefined || isConcealed(query.state.data)),
    ).toBe(true);
  });
});

/**
 * The sentinel a refused read is replaced with — read structurally rather than
 * imported, so this file does not depend on the burial's internals.
 */
function isConcealed(data: unknown): boolean {
  return typeof data === "object" && data !== null && "concealed" in data;
}

/* ========================================================================== */
/* 4 — the audit's gap groups, each through its own screen                     */
/* ========================================================================== */

/** Two milestones, both of them editable — the audit's G6 needs an X and a Y. */
function projectReads(path: string, url: string): Response {
  if (path.endsWith(`/projects/${PROJECT}/milestones`)) return json(200, envelope(milestoneList()));
  if (path.endsWith(`/projects/${PROJECT}/members`)) return json(200, envelope(memberList()));
  if (path.endsWith(`/projects/${PROJECT}/progress`)) return json(200, envelope(progressOut()));
  if (path.endsWith(`/projects/${PROJECT}/tasks`)) return json(200, envelope(boardTasks()), { ETag: '"6"' });
  if (path.includes(`/projects/${PROJECT}/tasks/`)) {
    const id = Number(path.split("/tasks/")[1].split("/")[0]);
    return json(200, envelope(taskDetail({ id, title: id === 301 ? "Daily attendance marks" : "Chase state transitions" })), { ETag: '"6"' });
  }
  if (path.endsWith(`/projects/${PROJECT}`)) return json(200, envelope(projectDetail()), { ETag: '"3"' });
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  if (path.endsWith("/reviews")) return json(200, envelope(twoReviews()));
  void url;
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
}

/** Two tasks in review, so a board decision has an X and a Y. */
function boardTasks() {
  return taskList({
    items: [
      taskRefs({ id: 303, title: "Weekly summary export", status: "in_review" }),
      taskRefs({ id: 305, title: "Roster reconciliation", status: "in_review" }),
    ],
  });
}

function twoReviews() {
  return reviewList({
    items: [
      {
        project: { id: PROJECT, slug: "academy-platform", name: "Academy Platform" },
        task: taskRefs({ id: 303, title: "Weekly summary export" }),
        waiting_since: "2026-12-22T09:30:00Z",
      },
      {
        project: { id: PROJECT, slug: "academy-platform", name: "Academy Platform" },
        task: taskRefs({ id: 305, title: "Roster reconciliation" }),
        waiting_since: "2026-12-23T09:30:00Z",
      },
    ],
  });
}

describe("G1 — the archive surface shows nothing of the project before it", () => {
  /**
   * `ProjectEditDialog` is where a project is archived — "Archive project" is
   * the same guarded `PATCH /projects/{id}` as Save, so this is the W5 archive
   * surface — and the workspace renders it **without a key**. A walk to an
   * already-cached sibling therefore re-renders it with the sibling's record
   * rather than unmounting it, which is the audit's G1: project 41's refusal,
   * and a Try again that would re-send 41's `PATCH` under 41's
   * `Idempotency-Key` and 41's `If-Match`, on top of project 42.
   *
   * The dialog is rendered here as the workspace renders it, with the record as
   * a prop. Nothing in this test calls `reset()`: the identity change is what
   * closes the generation.
   */
  const SETTLED = { pending: false, failed: false, retry: () => {} };

  function dialogFor(project: ReturnType<typeof projectDetail>) {
    return (
      <MemoryRouter initialEntries={[`/projects/${project.id}`]}>
        {/* The shell's region, above whichever screen is current. */}
        <OutlivedWriteNotices />
        <ProjectEditDialog open project={project} version={3} refresh={SETTLED} onClose={() => {}} />
      </MemoryRouter>
    );
  }

  it("drops project 41's archive refusal when the workspace re-renders on 42", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (project: ReturnType<typeof projectDetail>) => (
      <QueryClientProvider client={client}>
        <AuthProvider>{dialogFor(project)}</AuthProvider>
      </QueryClientProvider>
    );
    const forty_one = projectDetail({ id: 41, name: "Academy Platform" });
    const { rerender } = render(wrap(forty_one));
    await screen.findByRole("dialog", { name: "Edit project" });

    // X: archive 41, refused with the one retryable row — so an intent is held
    // and a Try again is offered, which is exactly what must not travel.
    await user.click(screen.getByRole("button", { name: "Archive project" }));
    await waitFor(() => expect(screen.getAllByText(/could not be confirmed/).length).toBeGreaterThan(0));
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(calls.filter((call) => call.method === "PATCH" && call.path.endsWith("/projects/41"))).toHaveLength(1);

    // Y: the cached sibling arrives as a prop. No remount, no reset() — and
    // nothing of 41 may be left in this dialog.
    rerender(wrap(projectDetail({ id: 42, name: "Parent Portal" })));
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });

    expect(within(dialog).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
    // And no second `PATCH` ever reached 41 or 42 off the back of that state.
    expect(calls.filter((call) => call.method === "PATCH")).toHaveLength(1);
  });
});

describe("G6 — a milestone editor shows nothing of the milestone before it", () => {
  it("drops milestone 51's refusal when milestone 52's editor opens", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText("Attendance rebuild");

    // X: edit milestone 51 and have the save refused with a retryable 503.
    const first = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(first).getByRole("button", { name: "Edit" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: /Save/ }));
    // Both this screen's notices carry it: the dialog's own and the panel's.
    await waitFor(() => expect(screen.getAllByText(/could not be confirmed/).length).toBeGreaterThan(0));

    // Cancel, then open Y. The screen never reset this write: the hook did,
    // because the record it is writing to changed.
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    const second = screen.getByRole("article", { name: "Parent notifications" });
    await user.click(within(second).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog");

    expect(within(editor).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(editor).queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.queryByText(/could not be confirmed/)).toBeNull();
  });
});

describe("G8 — a board decision shows nothing of the card before it", () => {
  it("drops task 303's refusal when 305's accept dialog opens", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<WorkBoard projectId={PROJECT} />, `/projects/${PROJECT}/work`);
    await screen.findByText("Weekly summary export");

    /* A board card is an `<li data-task-card>`, named for the board's own sake
       rather than for a reader — the column heading above it is the landmark. */
    const card = (taskId: number) => {
      const node = document.querySelector(`[data-task-card="${taskId}"]`);
      if (node === null) throw new Error(`no card for task ${taskId}`);
      return node as HTMLElement;
    };
    await user.click(within(card(303)).getByRole("button", { name: /Accept/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(screen.getAllByText(/could not be confirmed/).length).toBeGreaterThan(0));

    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await user.click(within(card(305)).getByRole("button", { name: /Accept/ }));
    const dialog = await screen.findByRole("dialog");

    expect(dialog).toHaveAccessibleDescription(/Roster reconciliation/);
    expect(within(dialog).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

describe("G9 — the task record screen is one task's", () => {
  it("drops task 301's pending write when the route moves to 302", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const hang = deferred<Response>();
    answerWrite = () => hang.promise;
    /* `/projects/:p/work/:t` is served by one component, so a move between two
       tasks is a prop change — exactly what `rerender` does here. */
    const view = mount(<TaskRecord projectId={PROJECT} taskId={301} />, `/projects/${PROJECT}/work/301`);
    await screen.findByRole("heading", { name: /Daily attendance marks/ });

    await user.click(screen.getByRole("button", { name: /Reopen/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("textbox"), );
    await user.keyboard("Missing the chase column.");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Reopen" }));
    await waitFor(() => expect(calls.some((call) => call.method === "POST")).toBe(true));

    view.rerender(
      <QueryClientProvider client={view.client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}/work/302`]}>
            <OutlivedWriteNotices />
            <TaskRecord projectId={PROJECT} taskId={302} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole("heading", { name: /Chase state transitions/ });

    // 301's request answers now. It may raise 301's floor and bury 301's reads;
    // what it may not do is report onto 302.
    await act(async () => {
      hang.settle(busy());
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByRole("heading", { name: /Chase state transitions/ })).toBeInTheDocument());
    const notice = screen.getByRole("status", { name: "Changes that could not be saved" });
    expect(notice).toHaveTextContent("Daily attendance marks");
    // 302's own surfaces carry no sentence about 301 and no Try again for it.
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

describe("G10 — a reviews decision shows nothing of the row before it", () => {
  it("drops task 303's refusal when 305's accept dialog opens", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<ReviewsQueue />, "/reviews");
    /* The row, by the control this case is about to press — not by its text. The
       queue selects its first review for a wide shell (`offerFirst`), so once
       that effect has committed the title is on screen *twice*: the row and the
       selected-review panel's own heading. `findByText` resolved only while the
       first poll happened to land between the list's render and that commit,
       which under a loaded two-worker gate it does not. */
    await user.click(await screen.findByRole("button", { name: /Weekly summary export/ }));
    const panel = screen.getByRole("region", { name: "Selected review" });
    await user.click(within(panel).getByRole("button", { name: /Accept/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(screen.getAllByText(/could not be confirmed/).length).toBeGreaterThan(0));

    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: /Roster reconciliation/ }));
    await user.click(
      within(screen.getByRole("region", { name: "Selected review" })).getByRole("button", { name: /Accept/ }),
    );
    const dialog = await screen.findByRole("dialog");

    expect(dialog).toHaveAccessibleDescription(/Roster reconciliation/);
    expect(within(dialog).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

describe("G11 — a revision decision shows nothing of the revision before it", () => {
  const DOCUMENT = 41;

  /**
   * Two revisions, and a switch for withdrawing r2's `revision.approve`.
   *
   * The withdrawal is the point. Cancel on this dialog already calls
   * `decide.reset()` by hand, so Cancel proves nothing about `identity` — but
   * the audit's G11 is the two closures that **bypass** that handler: the
   * compact-breakpoint one and this one, where a refusal's own refetch answers
   * that the action it refused is no longer offered, `offered` goes false, and
   * the effect closes the dialog with `setDialog(null)` alone. The sentence
   * survives on the panel notice (deliberately — the refusal that closed the
   * dialog is the thing being explained), and before `identity` so did its
   * claim on the *next* revision's dialog.
   */
  let r2Approvable = true;

  function documentReads(path: string): Response {
    if (path.endsWith(`/documents/${DOCUMENT}`)) {
      return json(200, envelope(documentRead({ id: DOCUMENT, title: "Statement of work" }), documentMeta()), {
        ETag: '"1"',
      });
    }
    if (path.endsWith(`/documents/${DOCUMENT}/revisions`)) {
      return json(
        200,
        envelope(
          revisionList({
            items: [
              revisionRead({
                id: 302,
                document_id: DOCUMENT,
                revision_no: 2,
                allowed_actions: revisionActions(
                  r2Approvable ? {} : { "revision.approve": ineligibleDoc("REVISION_ALREADY_DECIDED") },
                ),
              }),
              revisionRead({ id: 301, document_id: DOCUMENT, revision_no: 1 }),
            ],
          }),
        ),
      );
    }
    return projectReads(path, "");
  }

  it("drops revision 2's refusal when revision 1's dialog opens", async () => {
    const user = userEvent.setup();
    r2Approvable = true;
    answerGet = documentReads;
    mount(
      <DocumentRecord projectId={PROJECT} documentId={DOCUMENT} />,
      `/projects/${PROJECT}/documents/${DOCUMENT}`,
    );
    await screen.findByRole("heading", { name: /Statement of work/ });

    /* A revision row is an `<li class="docs-revision">` headed by `r{n}`. */
    const rowFor = (no: number) => {
      const head = screen.getByText(`r${no}`);
      const row = head.closest("li");
      if (row === null) throw new Error(`no row for revision ${no}`);
      return row;
    };

    // X: approve r2, refused — and the refetch that refusal sets off answers
    // that r2 may no longer be approved, which closes the dialog *without*
    // reaching its Cancel handler's `decide.reset()`.
    r2Approvable = false;
    await user.click(within(rowFor(2)).getByRole("button", { name: /Approve/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Record approval" }));
    /* The §11 words for a 503 on a document surface, not the W5 ones: this
       screen passes `documentMessage`, and so does the write hook behind it. */
    await waitFor(() => expect(screen.getAllByText(/The document was busy/).length).toBeGreaterThan(0));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // Still explained, on the panel notice: nothing reset this write.
    expect(screen.getAllByText(/The document was busy/).length).toBeGreaterThan(0);

    // Y: open the same decision on r1. That *is* a different record.
    await user.click(within(rowFor(1)).getByRole("button", { name: /Approve/ }));
    const dialog = await screen.findByRole("dialog");

    expect(within(dialog).queryByText(/The document was busy/)).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
    // And off the panel with it — it was r2's, and r2's dialog has gone.
    expect(screen.queryByText(/The document was busy/)).toBeNull();
  });
});
