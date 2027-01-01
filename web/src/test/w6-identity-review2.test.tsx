/**
 * W6 UI — write identity, review round 2.
 *
 * Round 1 made `identity` a required option on `useDeliveryWrite`, so a surface
 * that cannot name its write target does not compile. Round 2's reviewer then
 * found four things the option alone does not reach, and each §below is one of
 * them:
 *
 * 1. **Pending ownership crossed generations.** One boolean said "a request is
 *    out" for a hook that outlives the record it was pressed on, so a press on
 *    the record that *replaced* it was refused as a repeat — and refused in
 *    silence, because that branch published nothing. The other half: a retained
 *    retry re-sent after the move (the W5 contract, deliberately kept) set the
 *    **new** record to pending and, superseded, never cleared it. Save stayed
 *    disabled on a record nothing was saving, for good.
 * 2. **An old milestone save closed a replacement create dialog.** Both "the
 *    editor is closed" and `"new"` resolved to `null` in the patch's key, and
 *    `null` is read as *unchanged* — so 51's answer landed in 51's generation
 *    and its `onSuccess` closed the create dialog over the person's draft.
 * 3. **A shared panel notice lost a row's failure.** One notice about one write,
 *    and a write holds one `error`: on a panel serving many rows the press made
 *    second took the first's only voice.
 * 4. **Outlived notices named only the project** — see
 *    `w6-identity-review2-outlived.test.tsx`, which needs the shell's notice and
 *    therefore cannot run against a pre-`identity` baseline.
 *
 * §5 walks the audit's remaining gap groups through their own screens: G2 (the
 * icon panel), G3 (members), G4 (the add-member picker), G5 (the scope editor)
 * and G7 (milestone creation).
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here; `matchMedia` is
 * stubbed, so "the compact shell" below means the hook's answer and not a
 * measured viewport.
 *
 * Deliberately free of `OutlivedWriteNotices`: every case here is meant to be
 * runnable against the pre-`identity` baseline (`a5c63ef`), where the shell's
 * outlived notice and the hook members behind it do not exist yet. An import of
 * it would make the whole file fail to load, which is a red that proves nothing.
 *
 * Measured both ways, because the two baselines disagree and the disagreement is
 * the point: 11 of 12 red at `a5c63ef`, 9 of 12 red at `6cc5d42` (round 1's
 * head). The three that pass at round 1's head — G4, G5 and the cached sibling —
 * are the gaps the `identity` option itself closed, and they are kept here as
 * the guard that this round did not reopen them. The one that passes at
 * `a5c63ef` and fails at round 1's head is §2's second case, which is a
 * regression round 1 introduced; see the comment on it.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider, useAuth } from "../lib/auth";
import { guardKeys, useDeliveryWrite, useVersionFloor } from "../lib/deliveryApi";
import type { MemberCandidateList, MemberList, ProgressOut } from "../lib/deliveryApi";
import { ProjectMilestones } from "../components/delivery/project";
import { AddMemberForm } from "../components/delivery/project/AddMemberForm";
import { IconPanel } from "../components/delivery/project/IconPanel";
import { MembersPanel } from "../components/delivery/project/Members";
import { ScopeEditor } from "../components/delivery/project/ScopeEditor";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  allowed,
  envelope,
  iconDetail,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  taskActions,
  taskDetail,
  taskList,
  taskRefs,
} from "./deliveryFixtures";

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

/**
 * 503 `WRITE_CONFLICT_RETRY` — the one refusal whose outcome is unknown, so an
 * intent is held and a Try again is offered. That offer is the thing most cases
 * below turn on.
 */
const busy = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });

/** A request this test settles by hand, which is what "in flight" means here. */
function deferred<T>() {
  let settle!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

interface Call {
  url: string;
  path: string;
  method: string;
}

let calls: Call[] = [];
let answerGet: (path: string, url: string) => Response | Promise<Response>;
let answerWrite: (path: string, url: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const path = new URL(url, "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ url, path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(path, url);
  return answerGet(path, url);
});

/** Every write this test made, in order — a retry names its own target. */
const writesSent = () => calls.filter((call) => call.method !== "GET");

/** A `matchMedia` whose listeners fire, so the compact breakpoint can move. */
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

beforeEach(() => {
  calls = [];
  answerGet = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
  answerWrite = busy;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia(1440);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** The project reads every screen below shares, for whichever project asks. */
function projectReads(path: string): Response {
  const milestones = /\/projects\/(\d+)\/milestones$/.exec(path);
  if (milestones) {
    return json(
      200,
      envelope(
        milestoneList({
          items: milestoneList().items.map((row) => ({ ...row, project_id: Number(milestones[1]) })),
        }),
      ),
    );
  }
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(scopeTasks()), { ETag: '"6"' });
  if (/\/projects\/\d+\/tasks\/\d+$/.test(path)) {
    const id = Number(path.split("/tasks/")[1]);
    return json(200, envelope(taskDetail({ id, title: `Task ${id}` })), { ETag: '"6"' });
  }
  const project = /\/projects\/(\d+)$/.exec(path);
  if (project) {
    return json(200, envelope(projectDetail({ id: Number(project[1]), name: `Project ${project[1]}` })), {
      ETag: '"3"',
    });
  }
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
}

/** Two uncommitted tasks, so the scope editor has an X and a Y. */
function scopeTasks() {
  return taskList({
    items: [
      taskRefs({ id: 311, title: "Attendance marks", committed: false, status: "todo", allowed_actions: taskActions() }),
      taskRefs({ id: 312, title: "Chase transitions", committed: false, status: "todo", allowed_actions: taskActions() }),
    ],
  });
}

function mount(node: React.ReactNode, entry = `/projects/${PROJECT}`) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>{node}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/** Both member rows fully actionable: these cases need a patch *and* a removal. */
function bothActionable(): MemberList {
  return memberList({
    items: memberList().items.map((row) => ({
      ...row,
      allowed_actions: { "member.update": allowed(), "member.delete": allowed() },
    })),
  });
}

function candidates(): MemberCandidateList {
  return {
    items: [
      { user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true },
      { user_id: 9, username: "bek.n", display_name: "Bek Normurodov", can_manage: false },
    ],
    total: 2,
  };
}

/* ========================================================================== */
/* 1 — finding 1: pending belongs to a record, not to a surface                 */
/* ========================================================================== */

/**
 * Driven through the hook directly, like `w5ui-floor-navigation.test.tsx`, and
 * for the same reason: the fact under test is which *generation* holds the
 * in-flight guard, and `renderHook` is the only way to move the record without
 * also moving a screen's own dialog, notice and focus state at the same time.
 */
describe("finding 1 — an in-flight write guards its own record only", () => {
  function harness() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>{children}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    return wrapper;
  }

  it("lets the record that replaced it make its own first press", async () => {
    /* A's request is held open across the move, which is the whole situation:
       nothing aborts a write, so for as long as it is out the hook has one
       request in flight and a screen on another record. */
    const held = deferred<{ data: { id: number }; meta: Record<string, never>; version: null; replayed: false }>();
    const sent: number[] = [];
    const { renderHook } = await import("@testing-library/react");
    const { result, rerender } = renderHook(
      ({ id }: { id: number }) => ({
        status: useAuth().status,
        write: useDeliveryWrite<number, { id: number }>({
          run: async (version) => {
            sent.push(version);
            if (version === 1) return held.promise;
            return { data: { id }, meta: {}, version, replayed: false };
          },
          identity: { key: guardKeys.project(id), label: `Project ${id}` },
          authority: () => ({ authorized: true, eligible: null, reason: null }),
          guards: () => guardKeys.project(id),
        }),
      }),
      { wrapper: harness(), initialProps: { id: 12 } },
    );
    await waitFor(() => expect(result.current.status).toBe("authenticated"));

    let first: Promise<unknown> = Promise.resolve();
    await act(async () => {
      first = result.current.write.submit(1);
      await Promise.resolve();
    });
    expect(sent).toEqual([1]);

    // The screen is project 13's now. 12's request is still out.
    rerender({ id: 13 });
    let second!: Awaited<ReturnType<typeof result.current.write.submit>>;
    await act(async () => {
      second = await result.current.write.submit(2);
    });

    /* Before this, the shared boolean refused 13's press as a repeat — of a
       request about another record entirely — and published nothing at all, so
       the press did nothing and said nothing. */
    expect(sent).toEqual([1, 2]);
    expect(second.ok).toBe(true);

    await act(async () => {
      held.settle({ data: { id: 12 }, meta: {}, version: null, replayed: false });
      await first;
    });
  });

  it("tells the person when a second press really is a repeat of this one", async () => {
    const held = deferred<{ data: { id: number }; meta: Record<string, never>; version: null; replayed: false }>();
    const { renderHook } = await import("@testing-library/react");
    const { result } = renderHook(
      () => ({
        status: useAuth().status,
        write: useDeliveryWrite<number, { id: number }>({
          run: async () => held.promise,
          identity: { key: guardKeys.project(12), label: "Project 12" },
          authority: () => ({ authorized: true, eligible: null, reason: null }),
          guards: () => guardKeys.project(12),
        }),
      }),
      { wrapper: harness() },
    );
    await waitFor(() => expect(result.current.status).toBe("authenticated"));

    let first: Promise<unknown> = Promise.resolve();
    await act(async () => {
      first = result.current.write.submit(1);
      await Promise.resolve();
    });
    await act(async () => {
      await result.current.write.submit(1);
    });

    /* Published, not merely returned to a caller that drops it: a press that
       disappeared without a word is what this branch used to be. */
    expect(result.current.write.error?.code).toBe("write_in_flight");
    expect(result.current.write.outstanding.map((entry) => entry.error.code)).toEqual(["write_in_flight"]);

    await act(async () => {
      held.settle({ data: { id: 12 }, meta: {}, version: null, replayed: false });
      await first;
    });
  });

  it("leaves the replacing record idle when a retained retry lands, and still raises the old record's floor", async () => {
    /* One client for the whole case: floors are held per `QueryClient`, and
       `rerender` re-renders the wrapper too. */
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>{children}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    let attempts = 0;
    const { renderHook } = await import("@testing-library/react");
    const { result, rerender } = renderHook(
      ({ id }: { id: number }) => ({
        status: useAuth().status,
        a: useVersionFloor(guardKeys.project(12)),
        b: useVersionFloor(guardKeys.project(13)),
        write: useDeliveryWrite<number, { id: number }>({
          run: async (version) => {
            attempts += 1;
            if (attempts === 1) throw new ApiError("Gateway", { status: 503, code: "HTTP_ERROR" });
            return { data: { id }, meta: {}, version, replayed: false };
          },
          identity: { key: guardKeys.project(id), label: `Project ${id}` },
          authority: () => ({ authorized: true, eligible: null, reason: null }),
          guards: () => guardKeys.project(id),
        }),
      }),
      { wrapper, initialProps: { id: 12 } },
    );
    await waitFor(() => expect(result.current.status).toBe("authenticated"));

    await act(async () => {
      await result.current.write.submit(11);
    });
    expect(result.current.write.unknown).toBe(true);

    // The screen is 13's; the held intent is still 12's. The W5 contract says
    // the retry completes against the object it named.
    rerender({ id: 13 });
    expect(result.current.write.status).toBe("idle");
    await act(async () => {
      await result.current.write.retry();
    });

    /* The contract it must not break: 12's floor moved, 13's did not. */
    expect({ a: result.current.a, b: result.current.b }).toEqual({ a: 11, b: null });
    /* And the finding: pending is a statement about *this* surface. A retry
       whose answer may not be published here must not leave the record on screen
       saving something nobody asked it to save. */
    expect(result.current.write.pending).toBe(false);
    expect(result.current.write.status).toBe("idle");
    expect(result.current.write.outstanding).toEqual([]);
  });
});

/* ========================================================================== */
/* 2 — finding 2 (G7): a superseded save does not close a replacement dialog    */
/* ========================================================================== */

describe("finding 2 — a milestone save that outlived its editor closes nothing", () => {
  /**
   * The reviewer's sequence, exactly: save milestone 51 with the response held
   * open, let the compact breakpoint close the editor, widen again, open **New
   * milestone**, type a draft — and then release 51's `200 OK`.
   *
   * Both "the editor is closed" and `"new"` used to resolve to `null` in the
   * patch's key, and a `null` member is read as *unchanged* — on purpose, so
   * that closing a dialog does not erase the sentence a refusal left on the
   * panel. `"new"` is not that absence, though: it is a different write
   * altogether, into the collection rather than into a row. Read as unchanged it
   * kept 51's generation open, so 51's `onSuccess` — `setEditingId(null)` —
   * closed the create dialog over the person's own draft, as if they had
   * cancelled it.
   */
  it("keeps the create dialog, and its draft, when an older patch answers", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const media = installMedia(1440);
    mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText("Attendance rebuild");

    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog", { name: "Edit milestone" });

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(within(editor).getByRole("button", { name: "Save milestone" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0].path).toMatch(/\/milestones\/51$/);

    // The shell goes compact: the editor closes with the save still out.
    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);

    await user.click(await screen.findByRole("button", { name: "New milestone" }));
    const creating = await screen.findByRole("dialog", { name: "New milestone" });
    await user.type(within(creating).getByLabelText("Title"), "Exam window");

    await act(async () => {
      held.settle(json(200, envelope(milestoneList().items[0]), { ETag: '"5"' }));
      await Promise.resolve();
    });

    /* Nothing about 51's answer is a decision about the draft on screen. */
    const open = await screen.findByRole("dialog", { name: "New milestone" });
    expect(within(open).getByLabelText("Title")).toHaveValue("Exam window");
    // And nothing was posted off the back of it.
    expect(writesSent()).toHaveLength(1);
  });

  /**
   * The other side of the same key, so the fix cannot be "treat every closed
   * dialog as a new record": closing the editor is *not* navigating, and a
   * refusal the person has not read yet has to survive it.
   *
   * This one is green at `a5c63ef` and **red at round 1's head**, which is the
   * tell: `a5c63ef`'s panel notice read `patch.error ?? remove.error`, and round
   * 1 moved the panel's voice to the two direct actions alone. So the sentence
   * the `editedIdentity` comment says survives on the panel stopped being drawn
   * anywhere once the breakpoint closed the editor — and the compact shell is
   * the one closure a person did not ask for.
   */
  it("keeps a refused patch's sentence on the panel when the editor merely closes", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const media = installMedia(1440);
    mount(<ProjectMilestones projectId={PROJECT} />, `/projects/${PROJECT}/milestones`);
    await screen.findByText("Attendance rebuild");

    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("dialog", { name: "Edit milestone" });
    await user.click(within(editor).getByRole("button", { name: "Save milestone" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(within(screen.getByRole("dialog")).getByText(/could not be confirmed/)).toBeInTheDocument();

    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);

    expect(screen.getByText(/could not be confirmed/)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/* 3 — finding 3 (G3): every row's outcome keeps its own voice                  */
/* ========================================================================== */

describe("finding 3 — a shared panel notice loses no row's failure", () => {
  function rowFor(name: string) {
    const head = screen.getByRole("rowheader", { name });
    const row = head.closest("tr");
    if (row === null) throw new Error(`no row for ${name}`);
    return row as HTMLElement;
  }

  /** The subject line each Try again is described by — which row it is for. */
  function offers() {
    return screen
      .queryAllByRole("button", { name: "Try again" })
      .map((button) => document.getElementById(button.getAttribute("aria-describedby") ?? "")?.textContent ?? "");
  }

  /**
   * The reviewer's repro: fail member 31's role change, start its retry, remove
   * member 32 *successfully*, then let 31's retry fail. The newest press was
   * 32's, 32 had nothing to report, and 31's failure had nowhere to go — the
   * panel went quiet over a change that did not land.
   */
  it("reports a retry that fails after another row has already succeeded", async () => {
    const user = userEvent.setup();
    answerGet = (path) => (/\/members$/.test(path) ? json(200, envelope(bothActionable())) : projectReads(path));
    mount(<MembersPanel projectId={PROJECT} addAction={undefined} projectName="Academy Platform" />);
    await screen.findByText("Anna Karimova");

    await user.click(within(rowFor("Anna Karimova")).getByRole("button", { name: "Make member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    const retry = await screen.findByRole("button", { name: "Try again" });

    // 31's retry is held open while 32's removal lands.
    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(retry);
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    answerWrite = () => json(200, envelope({ id: 32, deleted: true }));
    await user.click(within(rowFor("Davron Saidov")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(writesSent()).toHaveLength(3));
    expect(writesSent()[2].path).toMatch(/\/members\/32$/);

    // Now 31's retry answers, and it answers badly.
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    expect(await screen.findByText(/could not be confirmed/)).toBeInTheDocument();
    /* Named by its own row, and offered its own re-send: the person is told
       which member's change did not land. */
    await waitFor(() => expect(offers()).toEqual(["Academy Platform — Anna Karimova"]));
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(4));
    expect(writesSent()[3]).toMatchObject({ method: "PATCH" });
    expect(writesSent()[3].path).toMatch(/\/members\/31$/);
  });

  /**
   * And the simpler shape of the same loss: a press on another row replaced the
   * sentence, and when that press succeeded the panel said nothing at all.
   */
  it("keeps one row's failure when the next row's press succeeds", async () => {
    const user = userEvent.setup();
    answerGet = (path) => (/\/members$/.test(path) ? json(200, envelope(bothActionable())) : projectReads(path));
    mount(<MembersPanel projectId={PROJECT} addAction={undefined} projectName="Academy Platform" />);
    await screen.findByText("Anna Karimova");

    await user.click(within(rowFor("Anna Karimova")).getByRole("button", { name: "Make member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    await screen.findByRole("button", { name: "Try again" });

    answerWrite = () => json(200, envelope({ id: 32, deleted: true }));
    await user.click(within(rowFor("Davron Saidov")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    /* 32's removal landed; 31's role change still did not, and nobody has told
       the person otherwise. */
    expect(screen.getByText(/could not be confirmed/)).toBeInTheDocument();
    await waitFor(() => expect(offers()).toEqual(["Academy Platform — Anna Karimova"]));
  });

  /** A landed write clears its own row's entry and nobody else's. */
  it("clears only the row that answered", async () => {
    const user = userEvent.setup();
    answerGet = (path) => (/\/members$/.test(path) ? json(200, envelope(bothActionable())) : projectReads(path));
    mount(<MembersPanel projectId={PROJECT} addAction={undefined} projectName="Academy Platform" />);
    await screen.findByText("Anna Karimova");

    await user.click(within(rowFor("Anna Karimova")).getByRole("button", { name: "Make member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    await user.click(within(rowFor("Davron Saidov")).getByRole("button", { name: "Make manager" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    await waitFor(() =>
      expect(offers()).toEqual(["Academy Platform — Anna Karimova", "Academy Platform — Davron Saidov"]),
    );

    // 32's own Try again succeeds. 31's entry is not 32's to clear.
    answerWrite = () => json(200, envelope(bothActionable().items[1]), { ETag: '"5"' });
    await user.click(screen.getAllByRole("button", { name: "Try again" })[1]);
    await waitFor(() => expect(offers()).toEqual(["Academy Platform — Anna Karimova"]));
  });
});

/* ========================================================================== */
/* 4 — the gap groups, through their own screens                               */
/* ========================================================================== */

describe("G2 — the icon panel's two operations each keep their own answer", () => {
  const ICON = iconDetail();
  const png = () => new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" });

  /**
   * Upload and delete are guarded on the **project's** version, so they name the
   * same object: the entry key has to carry the operation as well, or a delete
   * that succeeded would answer for an upload that failed.
   */
  it("still explains a failed upload after the delete beside it lands", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    answerWrite = (_path, url) =>
      url.endsWith("/icon") && writesSent()[writesSent().length - 1]?.method === "PUT" ? busy() : busy();
    mount(
      <IconPanel
        projectId={PROJECT}
        projectName="Academy Platform"
        icon={ICON}
        projectVersion={3}
        uploadAction={allowed()}
        readOnly={false}
      />,
    );
    await user.click(await screen.findByRole("button", { name: "Project icon" }));

    await user.upload(screen.getByLabelText("Replace the project icon"), png());
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(await screen.findByText(/could not be confirmed/)).toBeInTheDocument();

    answerWrite = () => json(200, envelope({ id: PROJECT, deleted: true }));
    await user.click(screen.getByRole("button", { name: "Remove icon" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));
    expect(writesSent()[1].method).toBe("DELETE");

    /* The delete landed. The upload still did not, and its Try again is still
       the upload's. */
    expect(screen.getByText(/could not be confirmed/)).toBeInTheDocument();
    answerWrite = busy;
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(3));
    expect(writesSent()[2].method).toBe("PUT");
  });
});

describe("G4 — the add-member form's refusal belongs to the candidate it named", () => {
  /**
   * A create has no row of its own, so inside one project this form is
   * re-pointed by its own picker — and "that person is already a member" is not
   * a sentence about the next candidate.
   *
   * Since Leo's G4 ruling the form says so by **naming** candidate 4 rather than
   * by forgetting the add: dropping it was what left an unknown outcome with no
   * sentence and no re-send. See `w6-identity-review1` and
   * `w6-g4-add-member-orphan`, which drives the whole of that ruling.
   */
  it("keeps candidate 4's refusal, named for candidate 4, when candidate 9 is picked", async () => {
    const user = userEvent.setup();
    answerGet = (path) =>
      /\/member-candidates$/.test(path) ? json(200, envelope(candidates())) : projectReads(path);
    mount(<AddMemberForm projectId={PROJECT} action={allowed()} projectName="Academy Platform" />);
    await screen.findByRole("combobox", { name: "Account" });

    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "4");
    await user.click(screen.getByRole("button", { name: "Add member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    await screen.findByRole("button", { name: "Try again" });

    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "9");

    const notice = screen.getByText(/could not be confirmed/).closest(".delivery-notice");
    if (notice === null) throw new Error("the sentence is not in a notice");
    expect(within(notice as HTMLElement).getByText("Academy Platform — Shirin Tosheva")).toBeInTheDocument();
    expect(within(notice as HTMLElement).getByRole("button", { name: "Try again" })).toBeInTheDocument();
    // The pick itself sends nothing.
    expect(writesSent()).toHaveLength(1);
  });
});

describe("G5 — a scope dialog shows nothing of the task before it", () => {
  const PROGRESS: ProgressOut = progressOut();

  /**
   * The one closure that bypasses this screen's own resets: Cancel calls
   * `reset()` by hand, but the compact breakpoint closes the dialog through
   * `useCloseWhenReadOnly`, which clears the intent alone.
   */
  it("drops task 311's refusal when 312's dialog opens after a rotation", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const media = installMedia(1440);
    mount(<ScopeEditor projectId={PROJECT} progress={PROGRESS} />);
    await screen.findByText("Attendance marks");

    const rowFor = (title: string) => {
      const row = screen.getByText(title).closest("li");
      if (row === null) throw new Error(`no row for ${title}`);
      return row as HTMLElement;
    };

    await user.click(within(rowFor("Attendance marks")).getByRole("button", { name: "Commit to scope" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save change" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0].path).toMatch(/\/tasks\/311\/commit$/);

    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    media.resize(1440);
    await screen.findByText("Chase transitions");

    await user.click(within(rowFor("Chase transitions")).getByRole("button", { name: "Commit to scope" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByText(/could not be confirmed/)).toBeNull();
    expect(within(dialog).queryByRole("button", { name: "Try again" })).toBeNull();
    expect(writesSent()).toHaveLength(1);
  });
});

describe("G3/G7 — a cached sibling project closes every generation on the screen", () => {
  /**
   * The panel is not remounted on a walk to an already-cached project, so the
   * per-target outcomes are display state that has to go with the record — every
   * one of them is a sentence about a row of the project that has just left.
   */
  it("drops project 41's member outcomes when the panel re-renders on 42", async () => {
    const user = userEvent.setup();
    answerGet = (path) => (/\/members$/.test(path) ? json(200, envelope(bothActionable())) : projectReads(path));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}`]}>
            <MembersPanel projectId={projectId} addAction={undefined} projectName={`Project ${projectId}`} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(41));
    await screen.findByText("Anna Karimova");

    await user.click(screen.getAllByRole("button", { name: "Make member" })[0]);
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    await screen.findByRole("button", { name: "Try again" });

    rerender(wrap(42));

    expect(screen.queryByText(/could not be confirmed/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(writesSent().every((call) => call.path.includes("/projects/41/"))).toBe(true);
  });
});
