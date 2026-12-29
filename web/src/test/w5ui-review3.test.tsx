/**
 * W5 UI — the third independent review's Important findings, each one pinned,
 * plus the sibling consumers the same gap reached.
 *
 * Every test here failed before the fix it names and passes after it.
 *
 * 1. **An open write dialog is gated on the live action, not on a press.**
 *    Reviews already read the row's own `ActionState` out of the latest answer
 *    and closed its dialog when the server withdrew the decision; the board and
 *    the task record did not, and neither did project edit, create-project,
 *    create-task, milestones or the scope editor. A refetch that withdraws
 *    authorization or eligibility now closes every one of them, and the confirm
 *    handler behind each one refuses as well.
 * 2. **A retry is a write, so the mobile read-only gate takes it.** The board's
 *    notice already did; the Milestones and Members panels rendered theirs
 *    outside their own `readOnly` gates, so a desktop write that answered 503
 *    left "Try again" live on a surface marked `data-read-only="true"`.
 * 3. **A retry must not delete the element the keyboard is on.** Pressing Try
 *    again clears the write's error, which emptied the shared projects notice —
 *    and inside a dialog that drops focus outside the trap entirely.
 */
/* The sheets, injected in the order the app injects them: `main.tsx` imports
   `app.css` before any screen's own sheet, and jsdom resolves a tie by injection
   order alone — it does not sort the cascade by specificity. */
import "../design/app.css";
import "../components/delivery/project/project.css";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { isActionLive } from "../components/delivery/shared";
import {
  MembersPanel,
  ProjectMilestones,
  ProjectPortfolio,
  ProjectWorkspace,
  ScopeEditor,
} from "../components/delivery/project";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  allowed,
  envelope,
  ineligible,
  memberList,
  milestoneList,
  progressOut,
  projectActions,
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

/**
 * One supplier per read, so a test can change what the *next* answer says and
 * then refetch — which is the whole shape of finding 1.
 */
let projectResponse: () => Response;
let projectsResponse: () => Response;
let tasksResponse: () => Response;
let taskResponse: () => Response;
let milestonesResponse: () => Response;
let membersResponse: () => Response;
/** What the next write answers. A promise, so a test can hold one in flight. */
let writeResponse: () => Response | Promise<Response>;

/* Matched on the whole pathname, never on `includes`: `/projects/12` is a
   prefix of `/projects/12/progress`, so a substring route silently answers its
   own children and the screen under test renders "unavailable". */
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
    return json(200, envelope({ items: [], total: 0 }));
  }
  if (path.endsWith("/projects/12/progress")) return json(200, envelope(progressOut()));
  if (path.endsWith("/projects/12/activity")) return json(200, envelope(activityList()));
  if (path.endsWith("/projects/12")) return projectResponse();
  if (path.endsWith("/projects")) return projectsResponse();
  return json(404, { detail: "Not found" });
});

/**
 * A `matchMedia` whose answer can change, with the listeners the shell hook
 * registers: "the shell became mobile while this was on screen" is the whole of
 * finding 2 and a fixed stub cannot express it.
 */
let narrow = false;
const mediaListeners = new Set<() => void>();
function installMatchMedia() {
  narrow = false;
  mediaListeners.clear();
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return narrow && query.includes("860px");
    },
    media: query,
    addEventListener: (_type: string, listener: () => void) => mediaListeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => mediaListeners.delete(listener),
    addListener: (listener: () => void) => mediaListeners.add(listener),
    removeListener: (listener: () => void) => mediaListeners.delete(listener),
    onchange: null,
    dispatchEvent: () => false,
  }));
}

function setNarrow(next: boolean) {
  narrow = next;
  act(() => {
    for (const listener of [...mediaListeners]) listener();
  });
}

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
  installMatchMedia();
});
afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode, at = "/projects/12/work") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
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

/** The workspace shell, on its own route so `useParams` has an id to read. */
function mountWorkspace() {
  return mount(
    <Routes>
      <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
        <Route index element={<p>Overview tab</p>} />
      </Route>
    </Routes>,
    "/projects/12",
  );
}

function writeCalls() {
  return calls.filter((call) => call.method !== "GET");
}

/** The `:focus` rule a selector carries, read off the injected sheets. */
function focusRuleFor(selector: string): string {
  for (const sheet of [...document.styleSheets]) {
    let rules: CSSRuleList;
    try {
      rules = sheet.cssRules;
    } catch {
      continue;
    }
    for (const rule of [...rules]) {
      if (rule instanceof CSSStyleRule && rule.selectorText === `${selector}:focus`) return rule.cssText;
    }
  }
  return "";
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
            task.id === taskId ? taskRefs({ ...task, allowed_actions: taskActions({ ...task.allowed_actions, ...actions }) }) : task,
          ),
        }),
      ),
    );
}

/* ========================================================================== */
/* 0. The shared rule itself                                                   */
/* ========================================================================== */

describe("isActionLive — one answer for every write surface", () => {
  it("is true only while the server is still offering the action", () => {
    expect(isActionLive(allowed())).toBe(true);
    // `eligible: null` is "not decidable at read time": the control is shown and
    // the write's own error is the answer.
    expect(isActionLive(allowed(null))).toBe(true);
  });

  it("fails closed on a withdrawn, refused or absent action", () => {
    expect(isActionLive(unauthorized())).toBe(false);
    // Refused for a reason worth explaining: the control shows *disabled*, so
    // submitting it would be a request whose answer is already known.
    expect(isActionLive(ineligible("SELF_ACCEPTANCE_FORBIDDEN"))).toBe(false);
    expect(isActionLive(ineligible("TASK_NOT_IN_REVIEW"))).toBe(false);
    // A 200 whose body omits `allowed_actions` must not open a write surface.
    expect(isActionLive(undefined)).toBe(false);
    expect(isActionLive(null)).toBe(false);
  });
});

/* ========================================================================== */
/* 1. Every open write dialog is gated on the live action                      */
/* ========================================================================== */

describe("the board's decision dialogs (Important 1)", () => {
  /** Task 303 is the In review card, so it is the one carrying Accept. */
  async function openOn303(user: ReturnType<typeof userEvent.setup>, name: "Accept" | "Reopen") {
    const mounted = mount(<WorkBoard projectId={12} />);
    await screen.findByText("Weekly summary export");
    const card = document.querySelector<HTMLElement>('[data-task-card="303"]');
    await user.click(within(card as HTMLElement).getByRole("button", { name }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    return mounted;
  }

  it("closes Accept when a refetch withdraws the action's authorization", async () => {
    const user = userEvent.setup();
    const { client } = await openOn303(user, "Accept");

    tasksResponse = tasksWith(303, { "task.accept": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes Accept when a refetch makes the action ineligible", async () => {
    const user = userEvent.setup();
    const { client } = await openOn303(user, "Accept");

    tasksResponse = tasksWith(303, { "task.accept": ineligible("SELF_ACCEPTANCE_FORBIDDEN") });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes Reopen when a refetch withdraws the action", async () => {
    const user = userEvent.setup();
    const { client } = await openOn303(user, "Reopen");

    tasksResponse = tasksWith(303, { "task.reopen": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes the new-task dialog when a refetch withdraws task.create", async () => {
    const user = userEvent.setup();
    const { client } = mount(<WorkBoard projectId={12} />);
    await screen.findByText("Weekly summary export");
    await user.click(screen.getByRole("button", { name: "Add a task" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    projectResponse = () =>
      json(200, envelope(projectDetail({ allowed_actions: projectActions({ "task.create": unauthorized() }) })), {
        ETag: '"10"',
      });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });
});

describe("the task record's dialogs (Important 1)", () => {
  async function openRecord(user: ReturnType<typeof userEvent.setup>, name: string | RegExp) {
    const mounted = mount(<TaskRecord projectId={12} taskId={301} />);
    await screen.findByRole("heading", { name: "Daily attendance marks" });
    await user.click(screen.getByRole("button", { name }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    return mounted;
  }

  /** The record with one of its `allowed_actions` replaced. */
  function recordWith(actions: Partial<ReturnType<typeof taskActions>>) {
    return () =>
      json(200, envelope(taskDetail({ allowed_actions: taskActions(actions) })), { ETag: '"7"' });
  }

  it("closes Accept when a refetch withdraws the action's authorization", async () => {
    const user = userEvent.setup();
    const { client } = await openRecord(user, "Accept");

    taskResponse = recordWith({ "task.accept": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes Accept when a refetch makes the action ineligible", async () => {
    const user = userEvent.setup();
    const { client } = await openRecord(user, "Accept");

    taskResponse = recordWith({ "task.accept": ineligible("SELF_ACCEPTANCE_FORBIDDEN") });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes Reopen when a refetch withdraws the action", async () => {
    const user = userEvent.setup();
    const { client } = await openRecord(user, "Reopen");

    taskResponse = recordWith({ "task.reopen": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes Edit task when a refetch withdraws task.update", async () => {
    const user = userEvent.setup();
    const { client } = await openRecord(user, "Edit task");

    taskResponse = recordWith({ "task.update": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes the scope dialog when a refetch withdraws task.uncommit", async () => {
    const user = userEvent.setup();
    const { client } = await openRecord(user, /Take out of scope/);

    taskResponse = recordWith({ "task.uncommit": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });
});

describe("the project-area dialogs (Important 1, sibling audit)", () => {
  it("closes the project edit dialog when a refetch withdraws project.update", async () => {
    const user = userEvent.setup();
    const { client } = mountWorkspace();
    await screen.findByRole("heading", { name: "Academy Platform" });
    await user.click(screen.getByRole("button", { name: "Edit project" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    projectResponse = () =>
      json(200, envelope(projectDetail({ allowed_actions: projectActions({ "project.update": unauthorized() }) })), {
        ETag: '"10"',
      });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes the new-project dialog when a refetch withdraws project.create", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectPortfolio />, "/projects");
    await screen.findByRole("heading", { name: "Academy Platform" });
    await user.click(screen.getByRole("button", { name: "New project" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    projectsResponse = () =>
      json(200, envelope(projectList({ allowed_actions: { "project.create": unauthorized() } })));
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes the milestone edit dialog when a refetch withdraws milestone.update", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={12} />, "/projects/12/milestones");
    await screen.findByText("Attendance rebuild");
    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    milestonesResponse = () =>
      json(
        200,
        envelope(
          milestoneList({
            items: milestoneList().items.map((row) =>
              row.id === 51 ? { ...row, allowed_actions: { ...row.allowed_actions, "milestone.update": unauthorized() } } : row,
            ),
          }),
        ),
      );
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes the new-milestone dialog when a refetch withdraws milestone.create", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ProjectMilestones projectId={12} />, "/projects/12/milestones");
    await screen.findByText("Attendance rebuild");
    await user.click(screen.getByRole("button", { name: "New milestone" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    projectResponse = () =>
      json(200, envelope(projectDetail({ allowed_actions: projectActions({ "milestone.create": unauthorized() }) })), {
        ETag: '"10"',
      });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes the baseline dialog when a refetch withdraws scope.baseline_set", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ScopeEditor projectId={12} progress={progressOut()} />, "/projects/12");
    await screen.findByRole("button", { name: "Set baseline" });
    await user.click(screen.getByRole("button", { name: "Set baseline" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    projectResponse = () =>
      json(200, envelope(projectDetail({ allowed_actions: projectActions({ "scope.baseline_set": unauthorized() }) })), {
        ETag: '"10"',
      });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes the scope-change dialog when a refetch withdraws the task's action", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ScopeEditor projectId={12} progress={progressOut()} />, "/projects/12");
    await screen.findByRole("button", { name: "Commit to scope" });
    await user.click(screen.getByRole("button", { name: "Commit to scope" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    tasksResponse = tasksWith(301, { "task.commit": unauthorized() });
    await refetch(client);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });
});

/* ========================================================================== */
/* 2. A retry is a write, so the mobile gate takes it                          */
/* ========================================================================== */

describe("the mobile read-only gate over the projects notices (Important 2)", () => {
  it("takes the Milestones retry control with it", async () => {
    const user = userEvent.setup();
    mount(<ProjectMilestones projectId={12} />, "/projects/12/milestones");
    await screen.findByText("Attendance rebuild");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Close" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    setNarrow(true);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    // Not merely hidden: there is no control, so there is no second write.
    expect(writeCalls()).toHaveLength(before);
  });

  it("takes the Members retry control with it", async () => {
    const user = userEvent.setup();
    mount(<MembersPanel projectId={12} addAction={allowed()} />, "/projects/12");
    await screen.findByText("Anna Karimova");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(screen.getByRole("button", { name: "Make member" }));
    await screen.findByRole("button", { name: "Try again" });
    const before = writeCalls().length;

    setNarrow(true);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(writeCalls()).toHaveLength(before);
  });

  it("keeps the message a desktop write produced, only the control goes", async () => {
    const user = userEvent.setup();
    mount(<MembersPanel projectId={12} addAction={allowed()} />, "/projects/12");
    await screen.findByText("Anna Karimova");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(screen.getByRole("button", { name: "Make member" }));
    const notice = (await screen.findByRole("button", { name: "Try again" })).closest(".delivery-notice");
    const text = notice?.querySelector(".delivery-notice__message")?.textContent ?? "";
    expect(text.length).toBeGreaterThan(0);

    setNarrow(true);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    // What happened is still readable; only the control that would re-send it
    // is gone.
    expect(document.querySelector(".delivery-notice__message")?.textContent).toBe(text);
  });
});

/* ========================================================================== */
/* 3. A retry must not delete the element the keyboard is on                    */
/* ========================================================================== */

describe("the projects notice's retry (Important 3)", () => {
  it("keeps its button mounted and focused inside the dialog while the retry runs", async () => {
    const user = userEvent.setup();
    mountWorkspace();
    await screen.findByRole("heading", { name: "Academy Platform" });
    await user.click(screen.getByRole("button", { name: "Edit project" }));
    const dialog = screen.getByRole("dialog");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));
    const retry = await within(dialog).findByRole("button", { name: "Try again" });

    // The retry is held in flight: the moment between pressing Try again and
    // the server answering is where clearing the error deleted the focused
    // button and dropped the keyboard onto `<body>`, outside the trap.
    let release: (value: Response) => void = () => {};
    writeResponse = () => new Promise<Response>((resolve) => { release = resolve; });
    await user.click(retry);

    expect(retry.isConnected).toBe(true);
    expect(document.activeElement).toBe(retry);
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(retry).toHaveAttribute("aria-disabled", "true");
    // The handler refuses the repeat rather than the attribute doing it.
    const during = writeCalls().length;
    await user.click(retry);
    expect(writeCalls()).toHaveLength(during);

    await act(async () => {
      release(json(200, envelope(projectDetail()), { ETag: '"10"' }));
    });
  });

  it("parks focus on the notice host when the message finally goes", async () => {
    const user = userEvent.setup();
    mount(<ProjectMilestones projectId={12} />, "/projects/12/milestones");
    await screen.findByText("Attendance rebuild");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Close" }));
    const retry = await screen.findByRole("button", { name: "Try again" });

    writeResponse = () => json(200, envelope(milestoneList().items[0]), { ETag: '"5"' });
    await user.click(retry);

    // The button really does go now — the write landed — and on this panel
    // nothing takes its place, so without the host focus falls to `<body>`.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(document.activeElement).not.toBe(document.body);
    expect((document.activeElement as HTMLElement).classList.contains("delivery-notice")).toBe(true);
  });

  it("draws no focus ring around its 1px empty box, and no panel-wide button", () => {
    render(
      <div className="delivery-notice" role="status" tabIndex={-1}>
        <p className="delivery-notice__message">Saving failed.</p>
        <button type="button" className="action action--quiet">Try again</button>
      </div>,
    );
    // Focusable without a ring: empty it is a clipped 1px box, and a ring drawn
    // around that is a dot in the middle of the panel. jsdom's
    // `getComputedStyle` does not evaluate `:focus`, so the rule is asserted on
    // the sheet — the same arrangement is already Chrome-verified on the work
    // module's notice and the w3 live-region host it was copied from.
    expect(focusRuleFor(".delivery-notice")).toMatch(/outline:\s*none/);
    // The message fills the column so a long one wraps; the control does not —
    // a grid item stretches by default, which drew Try again a whole panel wide.
    expect(getComputedStyle(screen.getByRole("button", { name: "Try again" })).justifySelf).toBe("start");
  });

  /* The one case in this file that is *not* red-then-green, and says so: it
     bounds the focus park rather than asking for it, so it also passes against a
     build that parks no focus at all. Its value is the pair — the case above
     needs the park, this one keeps it from over-reaching. */
  it("leaves a visitor who moved on where they are", async () => {
    const user = userEvent.setup();
    mount(<ProjectMilestones projectId={12} />, "/projects/12/milestones");
    await screen.findByText("Attendance rebuild");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    const card = screen.getByRole("article", { name: "Attendance rebuild" });
    await user.click(within(card).getByRole("button", { name: "Close" }));
    const retry = await screen.findByRole("button", { name: "Try again" });

    writeResponse = () => json(200, envelope(milestoneList().items[0]), { ETag: '"5"' });
    await user.click(retry);
    // Moved on while the retry was in flight.
    const elsewhere = screen.getByRole("button", { name: "New milestone" });
    elsewhere.focus();

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    expect(document.activeElement).toBe(elsewhere);
  });
});
