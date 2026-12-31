/**
 * W6 UI — review round 2, finding 4: an outlived notice names the whole target.
 *
 * `WriteTarget.label` is how a notice names a record once the screen has moved
 * on, and the shell's `OutlivedWriteNotices` is where that name is read. Round 1
 * made the option required; what it did not make required is that the name be
 * the **whole** target. Where a surface serves rows through one hook, the key
 * cannot hold the row — a member's role change, an add-member press, a card's
 * move, a milestone's Close and a task's scope change are each submitted
 * straight from the row, with nothing on the screen selecting it — so every one
 * of them reported under the project's name alone, which is true of every press
 * those screens can make and therefore says nothing about the one that failed.
 *
 * The label may now be a **function of the variables**, read as the request goes
 * out, and the answer travels with the intent: by the time a failure is reported
 * the picker may point elsewhere and the row may have left the read entirely.
 *
 * Separate from `w6-identity-review2.test.tsx` because every case here needs the
 * shell's notice, which — like the hook members behind it — postdates the
 * `a5c63ef` baseline that file is measured against. These are measured against
 * `6cc5d42`, the round-1 head, where the labels are the project's.
 *
 * What none of this is: a rendered window. jsdom lays nothing out.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import type { MemberCandidateList, MemberList, ProgressOut } from "../lib/deliveryApi";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { AddMemberForm } from "../components/delivery/project/AddMemberForm";
import { IconPanel } from "../components/delivery/project/IconPanel";
import { MembersPanel } from "../components/delivery/project/Members";
import { ProjectMilestones } from "../components/delivery/project";
import { ScopeEditor } from "../components/delivery/project/ScopeEditor";
import { WorkBoard } from "../components/delivery/work";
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

const PROJECT = 41;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

const busy = () => json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });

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

const writesSent = () => calls.filter((call) => call.method !== "GET");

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

/** `project_id` 41 is "Academy Platform" and 42 is "Parent Portal". */
function projectReads(path: string): Response {
  const milestones = /\/projects\/(\d+)\/milestones$/.exec(path);
  if (milestones) {
    return json(
      200,
      envelope(
        milestoneList({
          items: milestoneList().items.map((row) => ({
            ...row,
            project_id: Number(milestones[1]),
            allowed_actions: { "milestone.update": allowed(), "milestone.delete": allowed() },
          })),
        }),
      ),
    );
  }
  if (/\/projects\/\d+\/members$/.test(path)) {
    return json(
      200,
      envelope(
        memberList({
          items: memberList().items.map((row) => ({
            ...row,
            allowed_actions: { "member.update": allowed(), "member.delete": allowed() },
          })),
        }) as MemberList,
      ),
    );
  }
  if (/\/projects\/\d+\/member-candidates$/.test(path)) return json(200, envelope(candidates()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+\/activity$/.test(path)) return json(200, envelope(activityList({ items: [] })));
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(boardTasks()), { ETag: '"6"' });
  const project = /\/projects\/(\d+)$/.exec(path);
  if (project) {
    const id = Number(project[1]);
    return json(
      200,
      envelope(projectDetail({ id, name: id === 41 ? "Academy Platform" : "Parent Portal" })),
      { ETag: '"3"' },
    );
  }
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
}

function boardTasks() {
  return taskList({
    items: [
      taskRefs({
        id: 311,
        title: "Attendance marks",
        committed: false,
        status: "todo",
        allowed_actions: taskActions(),
        /* A move is a `PATCH` of `status`, and the board offers only the targets
           the contract allows — without this the card draws no move control. */
        allowed_status_targets: ["in_progress"],
      }),
      taskRefs({ id: 312, title: "Chase transitions", committed: false, status: "todo", allowed_actions: taskActions() }),
    ],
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

/** The shell's notice, rendered above whichever screen the case mounts. */
function mount(node: React.ReactNode, entry = `/projects/${PROJECT}`) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>
          <OutlivedWriteNotices />
          {node}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

/** What the shell's notice says each reported failure was about. */
function outlived() {
  return [...document.querySelectorAll(".outlived__record")].map((node) => node.textContent ?? "");
}

/* ========================================================================== */
/* The member whose change did not land                                        */
/* ========================================================================== */

describe("finding 4 — a members write names the member, not only the project", () => {
  /**
   * Fail member 31's role change, start its retry, then walk the panel to the
   * cached sibling project — the retry is still out, and when it answers the
   * screen it belongs to is gone. The shell's notice is the one place that
   * failure is ever reported, and it named "Academy Platform": true of every
   * press this table can make.
   */
  it("reports a retry that outlived the panel under the member's own name", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}`]}>
            <OutlivedWriteNotices />
            <MembersPanel
              projectId={projectId}
              addAction={undefined}
              projectName={projectId === 41 ? "Academy Platform" : "Parent Portal"}
            />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(41));
    await screen.findByText("Anna Karimova");

    await user.click(screen.getAllByRole("button", { name: "Make member" })[0]);
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    const retry = await screen.findByRole("button", { name: "Try again" });

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(retry);
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    rerender(wrap(42));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    expect(outlived()).toEqual(["Academy Platform — Anna Karimova"]);
  });
});

/* ========================================================================== */
/* The candidate who was not added                                             */
/* ========================================================================== */

describe("finding 4 — an add-member write names the candidate", () => {
  /**
   * The reviewer's repro: retry adding candidate 4, select candidate 9, then let
   * the retry fail. It named only "Academy Platform", omitting the one thing the
   * person needs, which is **who** was not added.
   *
   * Where that name is *read* moved with Leo's G4 ruling. Picking another
   * candidate used to close generation 4's, which sent the answer to the shell;
   * the candidate is no longer part of this write's identity, so the picker
   * moving on is not a removal at all and the form keeps the outcome — named,
   * which is the finding, and re-sendable, which is the ruling. The shell's turn
   * comes when the *project* walks, below.
   */
  it("names candidate 4 when its retry fails after candidate 9 is picked", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    mount(<AddMemberForm projectId={PROJECT} action={allowed()} projectName="Academy Platform" />);
    await screen.findByRole("combobox", { name: "Account" });

    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "4");
    await user.click(screen.getByRole("button", { name: "Add member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    const retry = await screen.findByRole("button", { name: "Try again" });

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(retry);
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "9");
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    // Said on the form, under the candidate it was sent for, while the picker
    // stands on somebody else.
    const notice = document.querySelector<HTMLElement>(".delivery-notice:not([data-empty])");
    if (notice === null) throw new Error("the form says nothing about the add");
    expect(within(notice).getByText("Academy Platform — Shirin Tosheva")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Account" })).toHaveValue("9");
    // Nothing has outlived anything: this screen is still the add's own.
    expect(outlived()).toEqual([]);
  });

  /**
   * And the removal this hook does have: the project.
   *
   * A create has no row, so the collection it creates into is what navigation
   * changes — one mounted form serves every `/projects/:projectId/members`, so a
   * walk to a cached sibling is a prop change. The answer belongs to the project
   * the request named and the candidate it was for, which is the whole of the
   * label this finding asked for.
   */
  it("names candidate 4 on the shell when the form walks to another project", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}`]}>
            <OutlivedWriteNotices />
            <AddMemberForm
              projectId={projectId}
              action={allowed()}
              projectName={projectId === PROJECT ? "Academy Platform" : "Parent Portal"}
            />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(PROJECT));
    await screen.findByRole("combobox", { name: "Account" });

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.selectOptions(screen.getByRole("combobox", { name: "Account" }), "4");
    await user.click(screen.getByRole("button", { name: "Add member" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(42));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    expect(outlived()).toEqual(["Academy Platform — Shirin Tosheva"]);
  });
});

/* ========================================================================== */
/* The card that did not move                                                  */
/* ========================================================================== */

describe("finding 4 — a board write names the card", () => {
  /**
   * A move is pressed straight on a card, so nothing on the board selects it for
   * the key — the *name* is what has to hold it. Move card 311, hold the answer,
   * walk the board to the cached sibling, then let it fail.
   */
  it("names the task whose move outlived the board", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}/work`]}>
            <OutlivedWriteNotices />
            <WorkBoard projectId={projectId} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(41));
    await screen.findByText("Attendance marks");

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    const card = document.querySelector('[data-task-card="311"]');
    if (card === null) throw new Error("no card for task 311");
    await user.click(within(card as HTMLElement).getByRole("button", { name: "Move to In progress" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));
    expect(writesSent()[0].path).toMatch(/\/tasks\/311$/);

    rerender(wrap(42));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    expect(outlived()).toEqual(["Academy Platform — Attendance marks"]);
  });
});

/* ========================================================================== */
/* The milestone that did not close                                            */
/* ========================================================================== */

describe("finding 4 — a milestone card's press names the milestone", () => {
  it("names the milestone whose Close outlived the screen", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}/milestones`]}>
            <OutlivedWriteNotices />
            <ProjectMilestones projectId={projectId} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(41));
    await screen.findByText("Attendance rebuild");

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(42));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    expect(outlived()).toEqual(["Academy Platform — Attendance rebuild"]);
  });
});

/* ========================================================================== */
/* The icon, and the task whose scope did not change                           */
/* ========================================================================== */

describe("finding 4 — the icon and the scope editor name what they wrote to", () => {
  it("names the project's icon rather than the project", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}`]}>
            <OutlivedWriteNotices />
            <IconPanel
              projectId={projectId}
              projectName={projectId === 41 ? "Academy Platform" : "Parent Portal"}
              icon={iconDetail()}
              projectVersion={3}
              uploadAction={allowed()}
              readOnly={false}
            />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(41));
    await user.click(await screen.findByRole("button", { name: "Project icon" }));

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(screen.getByRole("button", { name: "Remove icon" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(42));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    expect(outlived()).toEqual(["Academy Platform — project icon"]);
  });

  it("names the task a scope change was pressed on", async () => {
    const user = userEvent.setup();
    answerGet = projectReads;
    const progress: ProgressOut = progressOut();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrap = (projectId: number) => (
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${projectId}`]}>
            <OutlivedWriteNotices />
            <ScopeEditor projectId={projectId} progress={progress} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );
    const { rerender } = render(wrap(41));
    await screen.findByText("Attendance marks");

    const row = screen.getByText("Attendance marks").closest("li");
    if (row === null) throw new Error("no scope row");
    await user.click(within(row as HTMLElement).getByRole("button", { name: "Commit to scope" }));
    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save change" }));
    await waitFor(() => expect(writesSent()).toHaveLength(1));

    rerender(wrap(42));
    await act(async () => {
      held.settle(busy());
      await Promise.resolve();
    });

    expect(outlived()).toEqual(["Academy Platform — Attendance marks"]);
  });
});
