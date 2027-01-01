/**
 * W5 UI — the fourth independent review's three Important findings, each one
 * pinned at the surface it was reported on and at the shared rule the holistic
 * sweep moved it to.
 *
 * 19 of the 24 cases here failed before the fix and pass after it, measured by
 * stashing `src/lib` and `src/components` and re-running this file. The five
 * that pass either way say so where they stand: each one *bounds* a fix rather
 * than asking for it — a retry the server still offers must keep working, a
 * withdrawn picker must take its own notice, a pending retry must stay where the
 * keyboard is — and they are kept because a fix that over-reaches breaks them.
 *
 * 1. **A retry is the write again, so it asks the live authority again.** Four
 *    panel notices — Members, Milestones, the board's move/submit notices and
 *    the task record's — called `write.retry()` with no authority check of any
 *    kind: a 503 followed by a refetch that withdrew the action left a live
 *    "Try again" that sent the write. The gate now lives in `useDeliveryWrite`
 *    itself (`authority`, re-read as each request goes out; `canRetry` for the
 *    control), so the button and the request can only ever read the same rule.
 * 2. **A retry must not delete the element the keyboard is on.** The icon
 *    panel picked which write to re-send by asking which one was *carrying* an
 *    error — the thing pressing Try again clears. With no icon yet the callback
 *    became `undefined` and the focused button vanished mid-upload; with an
 *    icon present the upload's Try again became the icon's delete.
 * 3. **Every read family is re-asked on return to the front.** The foreground
 *    revalidation invalidated `["w3"]` alone, so the whole delivery namespace
 *    was never re-asked: a manager whose project access was withdrawn while the
 *    tab sat in the background came back to a re-checked session and a cached
 *    project still carrying its old `allowed_actions`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider } from "../lib/auth";
import { READ_NAMESPACES } from "../lib/readNamespaces";
import {
  DELIVERY_NAMESPACE,
  useDeliveryWrite,
  wasNotSent,
  type ActionState,
  type DeliveryResponse,
} from "../lib/deliveryApi";
import { deliveryMessage } from "../components/delivery/shared";
import { AddMemberForm, IconPanel, MembersPanel, ProjectMilestones } from "../components/delivery/project";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  allowed,
  envelope,
  iconDetail,
  ineligible,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  taskActions,
  taskDetail,
  taskList,
  taskRefs,
  unauthorized,
} from "./deliveryFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

interface Call {
  url: string;
  method: string;
}

let calls: Call[] = [];

/** One supplier per read, so a test can change what the *next* answer says. */
let projectResponse: () => Response;
let projectsResponse: () => Response;
let tasksResponse: () => Response;
let taskResponse: () => Response;
let milestonesResponse: () => Response;
let membersResponse: () => Response;
/** What the next write answers. A promise, so a test can hold one in flight. */
let writeResponse: () => Response | Promise<Response>;

/* Matched on the whole pathname, never on `includes`: `/projects/12` is a
   prefix of `/projects/12/progress`. */
const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  const path = new URL(url, "http://localhost").pathname;
  calls.push({ url, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeResponse();
  if (path.endsWith("/projects/12/tasks/301")) return taskResponse();
  if (path.endsWith("/projects/12/tasks")) return tasksResponse();
  if (path.endsWith("/projects/12/milestones")) return milestonesResponse();
  if (path.endsWith("/projects/12/members")) return membersResponse();
  if (path.endsWith("/projects/12/member-candidates")) {
    return json(
      200,
      envelope({
        items: [{ user_id: 9, username: "bek.n", display_name: "Bek Normurodov", can_manage: false }],
        total: 1,
      }),
    );
  }
  if (path.endsWith("/projects/12/progress")) return json(200, envelope(progressOut()));
  if (path.endsWith("/projects/12/activity")) return json(200, envelope({ items: [], total: 0 }));
  if (path.endsWith("/projects/12")) return projectResponse();
  if (path.endsWith("/projects")) return projectsResponse();
  return json(404, { detail: "Not found" });
});

beforeEach(() => {
  calls = [];
  projectResponse = () => json(200, envelope(projectDetail()), { ETag: '"9"' });
  projectsResponse = () => json(200, envelope(projectList()));
  tasksResponse = () => json(200, envelope(taskList()));
  taskResponse = () => json(200, envelope(taskDetail()), { ETag: '"6"' });
  milestonesResponse = () => json(200, envelope(milestoneList()));
  membersResponse = () => json(200, envelope(memberList()));
  writeResponse = () => json(200, envelope(taskRefs()), { ETag: '"7"' });
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
});
afterEach(() => vi.unstubAllGlobals());

/** The app's own query defaults: nothing re-asks a read inside 30 seconds. */
function mount(node: React.ReactNode, at = "/projects/12/work", staleTime = 0) {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime, retry: false, refetchOnWindowFocus: false } },
  });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[at]}>{node}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

function writeCalls() {
  return calls.filter((call) => call.method !== "GET");
}

/** Re-ask every read, so the screens see the answers a test just installed. */
async function refetch(client: QueryClient) {
  await act(async () => {
    await client.refetchQueries();
  });
}

/** The board's task list with one task's `allowed_actions` replaced. */
function tasksWith(taskId: number, actions: Partial<ReturnType<typeof taskActions>>) {
  return () =>
    json(
      200,
      envelope(
        taskList({
          items: taskList().items.map((task) =>
            task.id === taskId
              ? taskRefs({ ...task, allowed_actions: taskActions({ ...task.allowed_actions, ...actions }) })
              : task,
          ),
        }),
      ),
    );
}

/** The members list with one row's `allowed_actions` replaced. */
function membersWith(memberId: number, actions: Record<string, ActionState>) {
  return () =>
    json(
      200,
      envelope(
        memberList({
          items: memberList().items.map((row) =>
            row.id === memberId ? { ...row, allowed_actions: { ...row.allowed_actions, ...actions } } : row,
          ),
        }),
      ),
    );
}

/** The milestone list with one row's `allowed_actions` replaced. */
function milestonesWith(milestoneId: number, actions: Record<string, ActionState>) {
  return () =>
    json(
      200,
      envelope(
        milestoneList({
          items: milestoneList().items.map((row) =>
            row.id === milestoneId ? { ...row, allowed_actions: { ...row.allowed_actions, ...actions } } : row,
          ),
        }),
      ),
    );
}

/** The notice's own message, so "only the control went" is provable. */
function noticeText() {
  return document.querySelector(".delivery-notice__message, .delivery-work__notice-text")?.textContent ?? "";
}

/* ========================================================================== */
/* 0. The gate itself, in the hook every write goes through (Important 1)      */
/* ========================================================================== */

describe("useDeliveryWrite refuses a write the server no longer offers", () => {
  function wrapper({ children }: { children: React.ReactNode }) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return (
      <QueryClientProvider client={client}>
        <AuthProvider>{children}</AuthProvider>
      </QueryClientProvider>
    );
  }

  const ok = <T,>(data: T): DeliveryResponse<T> => ({ data, meta: {}, version: 7, replayed: false });
  const unavailable = () => new ApiError("Service unavailable", { status: 503, code: "api_error" });

  /** The hook under one mutable `ActionState`, which is what a refetch changes. */
  function mountWrite(run: (vars: null, ctx: { idempotencyKey: string }) => Promise<DeliveryResponse<unknown>>) {
    return renderHook(
      ({ action, blocked }: { action: ActionState | undefined; blocked: boolean }) =>
        useDeliveryWrite<null, unknown>({
          run,
          authority: () => action,
          guards: () => null,
          blocked,
          identity: { key: ["task", 12, 301], label: "Draft the brief" },
        }),
      { wrapper, initialProps: { action: allowed(null) as ActionState | undefined, blocked: false } },
    );
  }

  it("sends nothing when the action is already withdrawn", async () => {
    const run = vi.fn(async () => ok(null));
    const { result, rerender } = mountWrite(run);
    rerender({ action: unauthorized(), blocked: false });

    let outcome: Awaited<ReturnType<typeof result.current.submit>> | undefined;
    await act(async () => { outcome = await result.current.submit(null); });

    expect(run).not.toHaveBeenCalled();
    expect(outcome).toMatchObject({ ok: false, unknown: false });
    expect(result.current.error?.code).toBe("action_withdrawn");
  });

  it("refuses the retry when a refetch withdraws the action under a held intent", async () => {
    const run = vi.fn(async () => { throw unavailable(); });
    const { result, rerender } = mountWrite(run);

    await act(async () => { await result.current.submit(null); });
    expect(run).toHaveBeenCalledTimes(1);
    // There is an intent, and the server is still offering the action: the
    // control is drawn.
    expect(result.current.canRetry).toBe(true);

    // The refetch every write performs answers with a narrower authority.
    rerender({ action: unauthorized(), blocked: false });
    expect(result.current.canRetry).toBe(false);

    await act(async () => { await result.current.retry(); });
    // Not a second request: the handler re-reads the authority as it runs, so a
    // press that raced the render — or a control held by the keyboard — sends
    // nothing.
    expect(run).toHaveBeenCalledTimes(1);
    expect(result.current.error?.code).toBe("action_withdrawn");
  });

  it("refuses an action the server has already decided against", async () => {
    const run = vi.fn(async () => ok(null));
    const { result, rerender } = mountWrite(run);
    rerender({ action: ineligible("SELF_ACCEPTANCE_FORBIDDEN"), blocked: false });

    await act(async () => { await result.current.submit(null); });
    expect(run).not.toHaveBeenCalled();
    expect(result.current.canRetry).toBe(false);
  });

  it("fails closed on a 200 whose body carries no action at all", async () => {
    const run = vi.fn(async () => ok(null));
    const { result, rerender } = mountWrite(run);
    rerender({ action: undefined, blocked: false });

    await act(async () => { await result.current.submit(null); });
    expect(run).not.toHaveBeenCalled();
  });

  it("refuses every write from a read-only surface, the retry included", async () => {
    const run = vi.fn(async () => { throw unavailable(); });
    const { result, rerender } = mountWrite(run);

    await act(async () => { await result.current.submit(null); });
    expect(run).toHaveBeenCalledTimes(1);

    // The shell became compact while the notice was on screen.
    rerender({ action: allowed(null), blocked: true });
    expect(result.current.canRetry).toBe(false);
    await act(async () => { await result.current.retry(); });

    expect(run).toHaveBeenCalledTimes(1);
    expect(result.current.error?.code).toBe("read_only_surface");
  });

  it("tells a refusal it raised itself from an outcome nobody answered", async () => {
    const run = vi.fn(async () => ok(null));
    const { result, rerender } = mountWrite(run);
    rerender({ action: unauthorized(), blocked: false });
    await act(async () => { await result.current.submit(null); });

    const error = result.current.error;
    // Status 0 like a dropped connection, and that was the whole problem: the
    // notice offered a Try again and said the change *might* have landed.
    expect(error?.status).toBe(0);
    expect(wasNotSent(error)).toBe(true);
    expect(result.current.unknown).toBe(false);
    const message = deliveryMessage(error);
    expect(message).toMatchObject({ kind: "not_sent", retryable: false, refetch: false });
    expect(message?.message).toMatch(/nothing was sent/i);
  });
});

/* ========================================================================== */
/* 1. The four panel notices the review named                                  */
/* ========================================================================== */

describe("the Members panel's retry (Important 1)", () => {
  it("goes when a refetch withdraws member.update, and the message stays", async () => {
    const user = userEvent.setup();
    const { client } = mount(<MembersPanel projectId={12} addAction={allowed()} />, "/projects/12");
    await screen.findByText("Anna Karimova");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(screen.getByRole("button", { name: "Make member" }));
    await screen.findByRole("button", { name: "Try again" });
    const text = noticeText();
    const before = writeCalls().length;

    membersResponse = membersWith(31, { "member.update": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    // Not merely hidden: there is no control, so there is no second write.
    expect(writeCalls()).toHaveLength(before);
    // What happened is still readable.
    expect(noticeText()).toBe(text);
  });

  it("goes on the remove branch too, not only the first one", async () => {
    const user = userEvent.setup();
    // The fixture refuses both deletes (LAST_MANAGER, MEMBER_HAS_TASKS), so the
    // row that can be removed is installed here.
    membersResponse = membersWith(32, { "member.delete": allowed() });
    const { client } = mount(<MembersPanel projectId={12} addAction={allowed()} />, "/projects/12");
    await screen.findByText("Davron Saidov");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(screen.getByRole("button", { name: "Remove" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    membersResponse = membersWith(32, { "member.delete": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(writeCalls()).toHaveLength(before);
  });
});

describe("the Milestones panel's retry (Important 1)", () => {
  it("goes when a refetch withdraws milestone.update", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={12} />, "/projects/12/milestones");
    await screen.findByText("Attendance rebuild");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Close" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    milestonesResponse = milestonesWith(51, { "milestone.update": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(writeCalls()).toHaveLength(before);
  });

  it("goes on the delete branch when that row's action is withdrawn", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={12} />, "/projects/12/milestones");
    await screen.findByText("Parent notifications");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = screen.getByRole("article", { name: "Parent notifications" });
    await user.click(within(card).getByRole("button", { name: "Delete" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    milestonesResponse = milestonesWith(52, { "milestone.delete": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(writeCalls()).toHaveLength(before);
  });
});

describe("the board's move and submit notices (Important 1)", () => {
  it("withdraws the move retry when the refetch takes task.update away", async () => {
    const user = userEvent.setup();
    const { client } = mount(<WorkBoard projectId={12} />);
    await screen.findByText("Weekly summary export");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = document.querySelector<HTMLElement>('[data-task-card="301"]');
    await user.click(within(card as HTMLElement).getByRole("button", { name: "Move to In progress" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    tasksResponse = tasksWith(301, { "task.update": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(writeCalls()).toHaveLength(before);
  });

  it("withdraws the submit retry when the refetch takes task.submit away", async () => {
    const user = userEvent.setup();
    const { client } = mount(<WorkBoard projectId={12} />);
    await screen.findByText("Chase state transitions");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = document.querySelector<HTMLElement>('[data-task-card="302"]');
    await user.click(within(card as HTMLElement).getByRole("button", { name: "Submit for review" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    tasksResponse = tasksWith(302, { "task.submit": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(writeCalls()).toHaveLength(before);
  });

  /* Green before the fix as well, and kept for it: the gate must take the
     control the server has withdrawn and nothing else. */
  it("keeps the retry while the server is still offering the action", async () => {
    const user = userEvent.setup();
    const { client } = mount(<WorkBoard projectId={12} />);
    await screen.findByText("Weekly summary export");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = document.querySelector<HTMLElement>('[data-task-card="301"]');
    await user.click(within(card as HTMLElement).getByRole("button", { name: "Move to In progress" }));
    await screen.findByRole("button", { name: "Try again" });

    // A refetch that changes nothing about the authority: the control is a
    // retry, not a casualty of every refetch.
    await refetch(client);
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();

    const before = writeCalls().length;
    writeResponse = () => json(200, envelope(taskRefs()), { ETag: '"7"' });
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writeCalls().length).toBe(before + 1));
  });
});

describe("the task record's notices (Important 1)", () => {
  it("withdraws the submit retry when the refetch takes task.submit away", async () => {
    const user = userEvent.setup();
    const { client } = mount(<TaskRecord projectId={12} taskId={301} />, "/projects/12/work/301");
    await screen.findByRole("heading", { name: "Daily attendance marks" });

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(screen.getByRole("button", { name: "Submit for review" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    taskResponse = () =>
      json(200, envelope(taskDetail({ allowed_actions: taskActions({ "task.submit": unauthorized() }) })), {
        ETag: '"7"',
      });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(writeCalls()).toHaveLength(before);
  });

  it("withdraws the scope retry when the refetch takes task.uncommit away", async () => {
    const user = userEvent.setup();
    const { client } = mount(<TaskRecord projectId={12} taskId={301} />, "/projects/12/work/301");
    await screen.findByRole("heading", { name: "Daily attendance marks" });

    // The fixture task is committed, so its scope action is `task.uncommit`.
    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(screen.getByRole("button", { name: "Take out of scope" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByRole("textbox"), "Deferred to the next phase.");
    await user.click(within(dialog).getByRole("button", { name: "Take out of scope" }));
    // The record's own scope notice and the open dialog's are the same write,
    // so both carry a control and both have to go.
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Try again" }).length).toBeGreaterThan(0));
    const before = writeCalls().length;

    taskResponse = () =>
      json(200, envelope(taskDetail({ allowed_actions: taskActions({ "task.uncommit": unauthorized() }) })), {
        ETag: '"7"',
      });
    await refetch(client);

    await waitFor(() => expect(screen.queryAllByRole("button", { name: "Try again" })).toHaveLength(0));
    expect(writeCalls()).toHaveLength(before);
  });
});

describe("the gate belongs to the write, not to the parent (Important 1)", () => {
  /**
   * The three Projects dialogs whose parent unmounts them at the compact
   * breakpoint — create-project, project-edit and the add-member form — now
   * declare the read-only gate themselves. Rendered directly, with no parent to
   * take them away, the write still refuses: a surface whose refusal depends on
   * somebody else remembering is a surface the next caller gets wrong.
   */
  function narrowShell() {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("860px"),
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      onchange: null,
      dispatchEvent: () => false,
    }));
  }

  /**
   * The add-member form answers the compact rule **itself**, which is this
   * finding one step further on.
   *
   * It used to be pressed here: the panel still unmounted the form at 860px, so
   * a parent-free render was the only way to reach the picker down there, and
   * what it proved was the write refusing on its own `blocked`. Then G4 review 1
   * found the other half of that parent gate — `readOnly ? null :` threw away an
   * add nobody had an answer to, because the retained outcome is this form's own
   * state (`w6-g4-review1.test.tsx`) — so the form is mounted at every width and
   * decides for itself: no picker, no Add, no candidate read. There is no
   * control left to press, which is the stronger form of the same rule rather
   * than a weaker one, and `blocked` stands behind it for the retry path
   * (`WriteNoticeList`'s `readOnly`) and for the next caller.
   *
   * The hook-level refusal itself is pinned by `mountWrite` above, which drives
   * `blocked` with no surface at all.
   */
  it("renders no add-member write control on a compact shell with no parent gate", async () => {
    narrowShell();
    mount(<AddMemberForm projectId={12} action={allowed()} />, "/projects/12");

    // Mounted — its notice host is on screen in every state — and offering
    // nothing: this is the read-only surface, not an unmounted one.
    await waitFor(() => expect(document.querySelector(".delivery-notice")).not.toBeNull());
    expect(screen.queryByLabelText("Account")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add member" })).toBeNull();
    expect(screen.queryByText("Add a member")).toBeNull();
    expect(writeCalls()).toHaveLength(0);
    expect(calls.filter((call) => call.url.includes("member-candidates"))).toHaveLength(0);
  });
});

/* ========================================================================== */
/* 2. A retry must not disconnect the focused button (Important 2)             */
/* ========================================================================== */

describe("the icon panel's retry (Important 2)", () => {
  const PNG = () => new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" });

  function mountPanel(icon: ReturnType<typeof iconDetail> | null) {
    return mount(
      <IconPanel
        projectId={12}
        projectName="Academy Platform"
        icon={icon}
        projectVersion={9}
        uploadAction={allowed()}
        readOnly={false}
      />,
      "/projects/12",
    );
  }

  /** Open the disclosure and fail one upload, leaving the notice on screen. */
  async function failedUpload(user: ReturnType<typeof userEvent.setup>, icon: ReturnType<typeof iconDetail> | null) {
    const mounted = mountPanel(icon);
    await user.click(await screen.findByRole("button", { name: /Project icon/i }));
    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.upload(screen.getByLabelText(icon ? "Replace the project icon" : "Add a project icon"), PNG());
    return { ...mounted, retry: await screen.findByRole("button", { name: "Try again" }) };
  }

  it("keeps the first icon's retry button mounted and focused while it runs", async () => {
    const user = userEvent.setup();
    // No icon yet: this is where the callback became `undefined` the moment the
    // error cleared, deleting the element the keyboard was on.
    const { retry } = await failedUpload(user, null);

    let release: (value: Response) => void = () => {};
    writeResponse = () => new Promise<Response>((resolve) => { release = resolve; });
    await user.click(retry);

    expect(retry.isConnected).toBe(true);
    expect(document.activeElement).toBe(retry);
    expect(retry).toHaveAttribute("aria-disabled", "true");
    // The handler refuses the repeat rather than the attribute doing it.
    const during = writeCalls().length;
    await user.click(retry);
    expect(writeCalls()).toHaveLength(during);

    await act(async () => {
      release(json(200, envelope({ project_id: 12, version: 10, replaced: false }), { ETag: '"10"' }));
    });
  });

  /* Green before the fix too: the old expression picked the callback at the
     moment of the press, where the upload's error was still the one being
     carried, so the swap it describes needed a second press the `retrying`
     guard refuses. The case stands as the bound on the subject the panel now
     records — re-sending an upload must not be able to delete an icon. */
  it("re-sends the upload, never the icon's delete, when an icon is present", async () => {
    const user = userEvent.setup();
    const { retry } = await failedUpload(user, iconDetail());

    writeResponse = () => json(200, envelope({ project_id: 12, version: 10, replaced: true }), { ETag: '"10"' });
    await user.click(retry);

    await waitFor(() => expect(writeCalls().length).toBeGreaterThan(1));
    // Both icon writes live on the same path, so the method is what tells them
    // apart: a DELETE here is the bug this case was written for.
    expect(writeCalls().every((call) => call.method === "PUT")).toBe(true);
  });

  /* Green before the fix (the disclosure already closed with the action) and
     kept as its bound: holding the retry callback through a request must not
     outlive the surface that offered it. */
  it("takes the retry when the panel's upload action is withdrawn", async () => {
    const user = userEvent.setup();
    const { rerender } = await failedUpload(user, null);
    const text = noticeText();

    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>
            <IconPanel
              projectId={12}
              projectName="Academy Platform"
              icon={null}
              projectVersion={9}
              uploadAction={unauthorized()}
              readOnly={false}
            />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );

    // The whole picker goes with the action, and so does its retry; what
    // happened is no longer claimable on a surface that offers nothing.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(text.length).toBeGreaterThan(0);
  });
});

describe("a notice's retry keeps the keyboard where it is (Important 2)", () => {
  /* Green before the fix — this notice never derived its control from the
     callback — and kept because the new `canRetry` gate is exactly what could
     take it away mid-flight. */
  it("holds the board's Try again mounted and focused through its own request", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={12} />);
    await screen.findByText("Weekly summary export");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = document.querySelector<HTMLElement>('[data-task-card="301"]');
    await user.click(within(card as HTMLElement).getByRole("button", { name: "Move to In progress" }));
    const retry = await screen.findByRole("button", { name: "Try again" });

    let release: (value: Response) => void = () => {};
    writeResponse = () => new Promise<Response>((resolve) => { release = resolve; });
    await user.click(retry);

    expect(retry.isConnected).toBe(true);
    expect(document.activeElement).toBe(retry);
    expect(document.activeElement).not.toBe(document.body);

    await act(async () => {
      release(json(200, envelope(taskRefs()), { ETag: '"7"' }));
    });
  });

  it("holds the Members retry mounted even as the action is withdrawn mid-flight", async () => {
    const user = userEvent.setup();
    const { client } = mount(<MembersPanel projectId={12} addAction={allowed()} />, "/projects/12");
    await screen.findByText("Anna Karimova");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(screen.getByRole("button", { name: "Make member" }));
    const retry = await screen.findByRole("button", { name: "Try again" });

    let release: (value: Response) => void = () => {};
    writeResponse = () => new Promise<Response>((resolve) => { release = resolve; });
    await user.click(retry);

    // The withdrawal arrives while this very retry is in flight: the element
    // the keyboard is on must not be deleted by it.
    membersResponse = membersWith(31, { "member.update": unauthorized() });
    await refetch(client);
    expect(retry.isConnected).toBe(true);
    expect(document.activeElement).toBe(retry);

    await act(async () => {
      release(json(503, { detail: "Service unavailable" }));
    });
    // And once the request has settled there is no control to press again.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
  });
});

/* ========================================================================== */
/* 3. Every read family is re-asked on return to the front (Important 3)       */
/* ========================================================================== */

/** The tab goes to the background: Chrome blurs the window, then hides it. */
async function leaveTab() {
  await act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    window.dispatchEvent(new Event("blur"));
    document.dispatchEvent(new Event("visibilitychange"));
  });
}
/** ...and comes back. */
async function returnToTab() {
  await act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
}

describe("foreground revalidation of the delivery reads (Important 3)", () => {
  /* The registry is itself part of the fix, so this states it rather than
     failing against the old build: `useScopedQuery` takes `ReadNamespace`, so a
     read family opened under an unregistered name does not compile. */
  it("registers the delivery namespace beside the W3 one", () => {
    expect(READ_NAMESPACES).toContain(DELIVERY_NAMESPACE);
    expect(READ_NAMESPACES).toContain("w3");
  });

  it("invalidates every registered namespace, not only the first", async () => {
    const { client } = mount(<WorkBoard projectId={12} />, "/projects/12/work", 30_000);
    await screen.findByText("Weekly summary export");
    const invalidate = vi.spyOn(client, "invalidateQueries");

    await leaveTab();
    await returnToTab();

    const asked = invalidate.mock.calls.map(([options]) => JSON.stringify(options?.queryKey ?? null));
    for (const namespace of READ_NAMESPACES) {
      expect(asked).toContain(JSON.stringify([namespace]));
    }
  });

  it("re-asks a mounted delivery read inside the client's staleTime window", async () => {
    // The app's own default: nothing re-asks a read for 30 seconds, which is
    // why the records a revoked authority was read under stayed on screen.
    mount(<WorkBoard projectId={12} />, "/projects/12/work", 30_000);
    await screen.findByText("Weekly summary export");
    const boardReads = () => calls.filter((call) => call.url.includes("/projects/12/tasks")).length;
    const before = boardReads();

    await leaveTab();
    await returnToTab();

    await waitFor(() => expect(boardReads()).toBeGreaterThan(before));
  });

  it("drops a write control the server withdrew while the tab was away", async () => {
    mount(<WorkBoard projectId={12} />, "/projects/12/work", 30_000);
    await screen.findByText("Weekly summary export");
    const card = document.querySelector<HTMLElement>('[data-task-card="303"]');
    expect(within(card as HTMLElement).getByRole("button", { name: "Accept" })).toBeInTheDocument();

    // Access narrowed while the tab sat in the background. No manual refetch:
    // returning to the front is the only thing that asks.
    tasksResponse = tasksWith(303, { "task.accept": unauthorized() });
    await leaveTab();
    await returnToTab();

    await waitFor(() => {
      const live = document.querySelector<HTMLElement>('[data-task-card="303"]');
      expect(within(live as HTMLElement).queryByRole("button", { name: "Accept" })).toBeNull();
    });
  });
});
