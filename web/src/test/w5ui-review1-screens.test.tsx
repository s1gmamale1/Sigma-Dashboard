/**
 * W5 UI — the independent review's Important findings that live on a screen.
 *
 * 2. An open decision dialog renders from a snapshot of the row, so a queue
 *    that was concealed mid-decision still disclosed the task and still offered
 *    to confirm it.
 * 4. The same snapshot carries the version the dialog opened with, so a 412 and
 *    its refetch left the next submission naming the version the server had
 *    already moved past.
 *
 *    Half of this one was later found to be wrong, by the QA gate's Important #1:
 *    it holds for a *decision* dialog, which carries no copy of a server field
 *    and only needs the live version to get a second press through after a 412 —
 *    and it is a silent lost update for an *edit draft*, whose fields were read
 *    at the older version. The milestone case below therefore asserts the
 *    opposite of what it used to; the full regression suite for the pin lives in
 *    `w5ui-qa-draft-pin.test.tsx`.
 * 6. A successful retry of a create ran no completion handler: the dialog
 *    stayed open with its button live, and the next press was a *new* intent
 *    that would create the record twice.
 * 7. The mobile breakpoint hid the launch buttons but not the dialogs already
 *    open, so a desktop-opened dialog stayed writable after a rotation.
 * 8. A board move removes the focused control along with the card's old
 *    position; keyboard focus fell to `<body>`.
 * 9. The icon bytes were read with a bare `fetch`: no deadline, and a refusal
 *    that neither concealed nor reconciled.
 * 10. On mobile the selected review's actions were rendered after the whole
 *    page of rows, so selecting an early row revealed nothing.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { IconPanel, ProjectMilestones, ProjectPortfolio, ProjectWorkspace } from "../components/delivery/project";
import { ReviewsQueue } from "../components/delivery/reviews";
import { WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  envelope,
  iconDetail,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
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

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

interface Call {
  url: string;
  method: string;
  headers: Headers;
  body: unknown;
}

let calls: Call[] = [];
let routes: { match: (url: string, method: string) => boolean; answer: () => Response }[] = [];

function route(fragment: string, answer: () => Response, method?: string) {
  routes.unshift({
    match: (url, verb) => url.includes(fragment) && (method === undefined || verb === method),
    answer,
  });
}

/** Matched on the whole pathname: `/projects/12` is a prefix of its children. */
function routePath(path: string, answer: () => Response, method?: string) {
  routes.unshift({
    match: (url, verb) =>
      new URL(url, "http://localhost").pathname.endsWith(path) && (method === undefined || verb === method),
    answer,
  });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ url, method, headers: new Headers(init?.headers as HeadersInit), body: init?.body });
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.match(url, method));
  if (hit) return hit.answer();
  return json(404, { detail: "Not found" });
});

/**
 * A title *in the queue*, not in the detail panel.
 *
 * Stage 6 selects the first review on a wide shell, so the selected task's
 * title is on screen twice — once as its row, once in the panel beside it — and
 * a bare `findByText` for it is ambiguous.
 */
async function queueRow(title: string): Promise<HTMLElement> {
  const matches = await screen.findAllByText(title);
  const row = matches.find((node) => node.closest(".delivery-reviews__row") !== null);
  return (row ?? matches[0]) as HTMLElement;
}

function writesTo(fragment: string, method: string): Call[] {
  return calls.filter((call) => call.method === method && call.url.includes(fragment));
}

function sessionCalls() {
  return calls.filter((call) => call.url.includes("/auth/session")).length;
}

/* -------------------------------------------------------------------------- */
/* A viewport that can actually change                                         */
/* -------------------------------------------------------------------------- */

let compact = false;
const mediaListeners = new Set<() => void>();

function installMatchMedia() {
  compact = false;
  mediaListeners.clear();
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return compact && query.includes("860");
    },
    media: query,
    onchange: null,
    addEventListener: (_type: string, listener: () => void) => mediaListeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => mediaListeners.delete(listener),
    addListener: (listener: () => void) => mediaListeners.add(listener),
    removeListener: (listener: () => void) => mediaListeners.delete(listener),
    dispatchEvent: () => false,
  }));
}

/** Flip the breakpoint the way a rotation or a resize does. */
function setCompact(value: boolean) {
  compact = value;
  act(() => {
    for (const listener of [...mediaListeners]) listener();
  });
}

beforeEach(() => {
  calls = [];
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia();
  route("/platform/projects?", () => json(200, envelope(projectList())));
  route("/platform/projects", () => json(200, envelope(projectList())));
  routePath("/projects/12", () => json(200, envelope(projectDetail()), { ETag: '"9"' }), "GET");
  route("/projects/12/progress", () => json(200, envelope(progressOut())));
  route("/projects/12/milestones", () => json(200, envelope(milestoneList())));
  route("/projects/12/members", () => json(200, envelope(memberList())));
  route("/projects/12/activity", () => json(200, envelope(activityList())));
  route("/projects/12/tasks", () => json(200, envelope(taskList())));
  route("/reviews", () => json(200, envelope(reviewList())));
});

afterEach(() => vi.unstubAllGlobals());

function mount(ui: React.ReactElement, path = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

function workspace() {
  return mount(
    <Routes>
      <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
        <Route index element={<p>Overview tab</p>} />
      </Route>
    </Routes>,
    "/projects/12",
  );
}

/* -------------------------------------------------------------------------- */

describe("a concealed record closes the dialog deciding on it (Important 2)", () => {
  it("drops the open accept dialog when the queue is refused", async () => {
    const { client } = mount(<ReviewsQueue />);
    fireEvent.click(await queueRow("Weekly summary export"));
    fireEvent.click(await screen.findByRole("button", { name: "Accept" }));
    expect(await screen.findByRole("dialog", { name: "Accept this work" })).toBeInTheDocument();

    route("/reviews", () => json(404, { detail: "Not found" }));
    await act(async () => {
      await client.refetchQueries();
    });

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // Nothing of the refused row is left on screen to confirm.
    expect(screen.queryByText(/Weekly summary export/)).toBeNull();
  });
});

describe("an open dialog submits the version the record now has (Important 4)", () => {
  it("sends the refreshed task version from the reviews queue", async () => {
    const { client } = mount(<ReviewsQueue />);
    fireEvent.click(await queueRow("Weekly summary export"));
    fireEvent.click(await screen.findByRole("button", { name: "Accept" }));
    await screen.findByRole("dialog", { name: "Accept this work" });

    // Somebody else touched the row: the refetch under the open dialog brings
    // version 9 back where the dialog opened on 6.
    route("/reviews", () =>
      json(200, envelope(reviewList({
        items: [
          {
            project: { id: 12, slug: "academy-platform", name: "Academy Platform" },
            task: taskRefs({ id: 303, title: "Weekly summary export", version: 9 }),
            waiting_since: "2026-12-22T09:30:00Z",
          },
        ],
        total: 1,
      }))),
    );
    await act(async () => {
      await client.refetchQueries();
    });

    // React Query notifies its observers through a queued scheduler, so the
    // refreshed row reaches the dialog a tick after the refetch resolves.
    await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
    routePath("/tasks/303/accept", () => json(200, envelope(taskRefs()), { ETag: '"10"' }), "POST");
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Accept" }));

    await waitFor(() => expect(writesTo("/accept", "POST")).toHaveLength(1));
    expect(writesTo("/accept", "POST")[0].headers.get("If-Match")).toBe('"9"');
  });

  /**
   * Inverted by the QA gate's Important #1, and kept here under its original
   * heading so the change of mind is on the record.
   *
   * An edit dialog is not a decision dialog: its fields were seeded from the row
   * at the version it opened on, so adopting a refreshed version authorizes
   * those fields against a record they were never read from — a `200 OK` over a
   * concurrent editor's change where 412 is the correct answer.
   */
  it("does NOT send a refreshed milestone version from the milestone edit dialog", async () => {
    const { client } = mount(<ProjectMilestones projectId={12} />);
    const card = await screen.findByRole("article", { name: "Attendance rebuild" });
    fireEvent.click(within(card).getByRole("button", { name: "Edit" }));
    await screen.findByRole("dialog", { name: "Edit milestone" });

    const bumped = milestoneList();
    bumped.items[0] = { ...bumped.items[0], version: 5 };
    route("/projects/12/milestones", () => json(200, envelope(bumped)));
    await act(async () => {
      await client.refetchQueries();
    });

    await waitFor(() => expect(screen.getByRole("dialog", { name: "Edit milestone" })).toBeInTheDocument());
    routePath("/milestones/51", () => json(200, envelope(bumped.items[0]), { ETag: '"6"' }), "PATCH");
    fireEvent.click(screen.getByRole("button", { name: "Save milestone" }));

    await waitFor(() => expect(writesTo("/milestones/51", "PATCH")).toHaveLength(1));
    expect(writesTo("/milestones/51", "PATCH")[0].headers.get("If-Match")).toBe('"4"');
  });
});

describe("a successful retry finishes the intent (Important 6)", () => {
  it("closes the create-task dialog and leaves nothing to press again", async () => {
    mount(<WorkBoard projectId={12} />);
    fireEvent.click(await screen.findByRole("button", { name: "Add a task" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Export the roster" } });

    routePath("/projects/12/tasks", () => json(503, { detail: "Service unavailable" }), "POST");
    fireEvent.click(screen.getByRole("button", { name: "Create task" }));
    const retry = await screen.findByRole("button", { name: "Try again" });

    routePath("/projects/12/tasks", () => json(200, envelope(taskRefs({ id: 999 })), { ETag: '"1"' }), "POST");
    fireEvent.click(retry);

    await waitFor(() => expect(screen.queryByRole("dialog", { name: "New task" })).toBeNull());
    expect(screen.queryByRole("button", { name: "Create task" })).toBeNull();
    // The same intent went out twice, under one key — never a second create.
    const posts = writesTo("/projects/12/tasks", "POST");
    expect(posts).toHaveLength(2);
    expect(posts[1].headers.get("Idempotency-Key")).toBe(posts[0].headers.get("Idempotency-Key"));
  });
});

describe("the mobile breakpoint closes the dialogs it hides (Important 7)", () => {
  it("drops an open create-project dialog", async () => {
    mount(<ProjectPortfolio />);
    fireEvent.click(await screen.findByRole("button", { name: "New project" }));
    expect(await screen.findByRole("dialog", { name: "New project" })).toBeInTheDocument();

    setCompact(true);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByRole("button", { name: "Create project" })).toBeNull();
  });

  it("drops an open project-edit dialog", async () => {
    workspace();
    fireEvent.click(await screen.findByRole("button", { name: "Edit project" }));
    expect(await screen.findByRole("dialog", { name: "Edit project" })).toBeInTheDocument();

    setCompact(true);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
  });

  it("drops an open board decision dialog", async () => {
    mount(<WorkBoard projectId={12} />);
    const column = await screen.findByRole("region", { name: "In review" });
    fireEvent.click(within(column).getAllByRole("button", { name: "Accept" })[0]);
    expect(await screen.findByRole("dialog", { name: "Accept this work" })).toBeInTheDocument();

    setCompact(true);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

describe("a board move keeps the keyboard somewhere (Important 8)", () => {
  it("restores focus to the card it moved", async () => {
    mount(<WorkBoard projectId={12} />);
    const inProgress = await screen.findByRole("region", { name: "In progress" });
    const move = within(inProgress).getByRole("button", { name: "Move to Todo" });
    move.focus();

    // The move lands and the next read puts the card in the other column, which
    // takes the focused control with it.
    const moved = taskList();
    moved.items[1] = { ...moved.items[1], status: "todo", allowed_status_targets: ["in_progress"] };
    routePath("/projects/12/tasks/302", () => json(200, envelope(moved.items[1]), { ETag: '"7"' }), "PATCH");
    fireEvent.click(move);
    route("/projects/12/tasks", () => json(200, envelope(moved)));

    await waitFor(() => {
      const todo = screen.getByRole("region", { name: "Todo" });
      expect(within(todo).getByText("Chase state transitions")).toBeInTheDocument();
    });
    await waitFor(() => {
      const card = document.querySelector('[data-task-card="302"]');
      expect(card?.contains(document.activeElement)).toBe(true);
    });
  });
});

describe("the icon bytes are read like every other delivery read (Important 9)", () => {
  const panel = (
    <IconPanel
      projectId={12}
      projectName="Academy Platform"
      icon={iconDetail()}
      projectVersion={9}
      uploadAction={{ authorized: true, eligible: true, reason: null }}
      readOnly={false}
    />
  );

  // jsdom has no object URLs, and without them the panel never asks for the
  // bytes at all. Added to the real `URL` rather than stubbed over it: the
  // route matcher above parses every request with `new URL(...)`.
  type ObjectUrls = { createObjectURL?: unknown; revokeObjectURL?: unknown };
  beforeEach(() => {
    (URL as unknown as ObjectUrls).createObjectURL = () => "blob:icon";
    (URL as unknown as ObjectUrls).revokeObjectURL = () => {};
  });
  afterEach(() => {
    delete (URL as unknown as ObjectUrls).createObjectURL;
    delete (URL as unknown as ObjectUrls).revokeObjectURL;
  });

  it("gives up on a stalled response instead of waiting forever", async () => {
    vi.useFakeTimers();
    let signal: AbortSignal | null = null;
    fetchMock.mockImplementationOnce(async (_input: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal ?? null;
      return new Promise<Response>(() => {});
    });
    try {
      mount(panel);
      await vi.advanceTimersByTimeAsync(16_000);
      expect(signal).not.toBeNull();
      expect((signal as unknown as AbortSignal).aborted).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("asks for a session recheck when the bytes answer 401", async () => {
    routePath("/projects/12/icon", () => json(401, { detail: "Not authenticated" }), "GET");
    mount(panel);
    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(1));
    // Still the monogram: a refused icon is no icon, never a broken image.
    expect(await screen.findByText("AP")).toBeInTheDocument();
  });
});

describe("the mobile queue shows a decision where the row is (Important 10)", () => {
  it("puts the selected panel inside its own row and moves focus to it", async () => {
    compact = true;
    mount(<ReviewsQueue />);
    const row = await screen.findByText("Weekly summary export");
    fireEvent.click(row);

    const panel = await screen.findByRole("region", { name: "Selected review" });
    const item = row.closest("li");
    expect(item).not.toBeNull();
    // Beside its own row, not after the whole page of rows.
    expect(item?.contains(panel)).toBe(true);
    await waitFor(() => expect(panel.contains(document.activeElement)).toBe(true));
  });

  it("keeps the panel beside the queue on a wide screen", async () => {
    mount(<ReviewsQueue />);
    const row = await queueRow("Weekly summary export");
    fireEvent.click(row);

    const panel = await screen.findByRole("region", { name: "Selected review" });
    expect(row.closest("li")?.contains(panel)).toBe(false);
  });
});
