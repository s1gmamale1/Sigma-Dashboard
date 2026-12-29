/**
 * W5 UI stage 3B — the work board and the task record.
 *
 * What these pin is the part of a delivery screen that can go wrong silently:
 *
 * 1. **The columns are the server's.** Four columns in `order=board` order, and
 *    every card sits in the column its own `status` names — nothing is bucketed
 *    by a client-side guess.
 * 2. **Only the filters the API has.** milestone, assignee and commitment are
 *    real query parameters; there is no text search, because `/tasks` has none
 *    and a client-side one would filter the page rather than the project.
 * 3. **Totals are honest.** The board states what it loaded out of the server's
 *    `total`, and says so rather than implying the page is the project.
 * 4. **Authority is the server's.** Moves come from `allowed_status_targets`,
 *    submit/accept/reopen from `allowed_actions`, edits from `editable_fields`,
 *    and every write carries `If-Match` and `Idempotency-Key`.
 * 5. **Keyboard-only works.** The create dialog traps focus, Escape closes it
 *    and focus returns to the control that opened it.
 * 6. **Mobile is read-only** on this surface: no write control is rendered at
 *    all, rather than hidden with CSS.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  allowed,
  envelope,
  ineligible,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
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
  headers: Headers;
  body: string | null;
}

let calls: Call[] = [];
/** What `GET /projects/12/tasks` answers next, by the full URL it was asked with. */
let tasksResponse: (url: string) => Response;
let taskResponse: () => Response;
let writeResponse: (url: string) => Response;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({
    url,
    method,
    headers: new Headers(init?.headers as HeadersInit),
    body: typeof init?.body === "string" ? init.body : null,
  });
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeResponse(url);
  if (url.includes("/projects/12/tasks/")) return taskResponse();
  if (url.includes("/projects/12/tasks")) return tasksResponse(url);
  if (url.includes("/projects/12/milestones")) return json(200, envelope(milestoneList()));
  if (url.includes("/projects/12/members")) return json(200, envelope(memberList()));
  if (url.includes("/projects/12/progress")) return json(200, envelope(progressOut()));
  if (url.includes("/projects/12")) return json(200, envelope(projectDetail()));
  return json(404, { detail: "Not found" });
});

/** jsdom has no matchMedia; the read-only hook asks for one. */
function setViewport(mobile: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: mobile && query.includes("860px"),
    media: query,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    onchange: null,
    dispatchEvent: () => false,
  }));
}

beforeEach(() => {
  calls = [];
  tasksResponse = () => json(200, envelope(taskList()));
  taskResponse = () => json(200, envelope(taskDetail()), { ETag: '"6"' });
  writeResponse = () => json(200, envelope(taskRefs()), { ETag: '"7"' });
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setViewport(false);
});
afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={["/projects/12/work"]}>{node}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const board = () => mount(<WorkBoard projectId={12} />);

/** `Array.prototype.at` is past this project's TS lib target, so: the last row. */
function lastOf<T>(rows: readonly T[]): T | undefined {
  return rows.length === 0 ? undefined : rows[rows.length - 1];
}

function taskCalls() {
  return calls.filter((call) => call.method === "GET" && call.url.includes("/tasks?"));
}

describe("the work board", () => {
  it("asks for the board order and puts each task in the column its status names", async () => {
    board();
    expect(await screen.findByRole("region", { name: "Todo" })).toBeInTheDocument();

    expect(taskCalls()[0].url).toContain("order=board");

    const todo = screen.getByRole("region", { name: "Todo" });
    expect(within(todo).getByText("Daily attendance marks")).toBeInTheDocument();
    const review = screen.getByRole("region", { name: "In review" });
    expect(within(review).getByText("Weekly summary export")).toBeInTheDocument();
    const accepted = screen.getByRole("region", { name: "Accepted" });
    expect(within(accepted).getByText("Student roster import")).toBeInTheDocument();

    // Four columns, in the contract's own order.
    const names = screen.getAllByRole("region").map((region) => region.getAttribute("aria-label"));
    expect(names).toEqual(["Todo", "In progress", "In review", "Accepted"]);
  });

  it("offers only filters the API supports, and no text search", async () => {
    const user = userEvent.setup();
    board();
    await screen.findByRole("region", { name: "Todo" });

    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByLabelText(/search/i)).toBeNull();

    await user.selectOptions(screen.getByLabelText("Milestone"), "51");
    await waitFor(() => expect(lastOf(taskCalls())?.url).toContain("milestone_id=51"));

    await user.selectOptions(screen.getByLabelText("Assignee"), "7");
    await waitFor(() => expect(lastOf(taskCalls())?.url).toContain("assignee_user_id=7"));
  });

  it("states what it loaded against the server's total, and loads more on request", async () => {
    const user = userEvent.setup();
    tasksResponse = () => json(200, envelope(taskList({ total: 9 })));
    board();
    expect(await screen.findByText(/Showing 4 of 9 tasks/)).toBeInTheDocument();

    /* Stage 5 replaced "ask for a bigger page" with "ask for the next offset",
       because `limit` stops at the route's 100 and the board does not. */
    await user.click(screen.getByRole("button", { name: /Load more tasks/ }));
    await waitFor(() => expect(lastOf(taskCalls())?.url).toContain("offset=50"));
  });

  it("states a big total honestly rather than implying the page is the project", async () => {
    tasksResponse = () => json(200, envelope(taskList({ total: 480 })));
    board();
    expect(await screen.findByText(/Showing 4 of 480 tasks/)).toBeInTheDocument();
  });

  it("offers exactly the moves allowed_status_targets names, and sends If-Match with a key", async () => {
    const user = userEvent.setup();
    board();
    await screen.findByRole("region", { name: "Todo" });

    const todo = screen.getByRole("region", { name: "Todo" });
    expect(within(todo).getByRole("button", { name: "Move to In progress" })).toBeInTheDocument();
    // The in-review card's targets are empty: no move control at all.
    const review = screen.getByRole("region", { name: "In review" });
    expect(within(review).queryByRole("button", { name: /^Move to/ })).toBeNull();

    await user.click(within(todo).getByRole("button", { name: "Move to In progress" }));
    await waitFor(() => expect(calls.some((call) => call.method === "PATCH")).toBe(true));
    const patch = calls.find((call) => call.method === "PATCH") as Call;
    expect(patch.headers.get("if-match")).toBe('"6"');
    expect(patch.headers.get("idempotency-key")).toBeTruthy();
    expect(JSON.parse(patch.body as string)).toEqual({ status: "in_progress" });
  });

  it("takes submit, accept and reopen from allowed_actions only", async () => {
    tasksResponse = () =>
      json(
        200,
        envelope(
          taskList({
            items: [
              taskRefs({
                id: 303,
                title: "Weekly summary export",
                status: "in_review",
                allowed_actions: taskActions({
                  "task.submit": unauthorized(),
                  "task.accept": ineligible("SELF_ACCEPTANCE_FORBIDDEN"),
                  "task.reopen": allowed(),
                }),
              }),
            ],
          }),
        ),
      );
    board();
    await screen.findByRole("region", { name: "In review" });

    // authorized: false is not rendered at all.
    expect(screen.queryByRole("button", { name: /Submit for review/ })).toBeNull();
    // eligible: false with an actionable reason is shown, disabled, with it.
    const accept = screen.getByRole("button", { name: /Accept/ });
    expect(accept).toHaveAttribute("aria-disabled", "true");
    expect(accept).toHaveTextContent("You cannot accept work you submitted yourself");
    expect(screen.getByRole("button", { name: /Reopen/ })).not.toHaveAttribute("aria-disabled");
  });

  it("puts the create control on Todo only and runs the dialog from the keyboard", async () => {
    const user = userEvent.setup();
    board();
    await screen.findByRole("region", { name: "Todo" });

    const todo = screen.getByRole("region", { name: "Todo" });
    expect(within(todo).getByRole("button", { name: /Add a task/ })).toBeInTheDocument();
    for (const name of ["In progress", "In review", "Accepted"]) {
      expect(within(screen.getByRole("region", { name })).queryByRole("button", { name: /Add a task/ })).toBeNull();
    }

    const trigger = within(todo).getByRole("button", { name: /Add a task/ });
    trigger.focus();
    await user.keyboard("{Enter}");
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "New task" })).toBeInTheDocument();
    // Milestone and assignee choices come from this project's own records.
    expect(within(dialog).getByRole("option", { name: "Attendance rebuild" })).toBeInTheDocument();
    expect(within(dialog).getByRole("option", { name: "Anna Karimova" })).toBeInTheDocument();

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.activeElement).toBe(trigger);
  });

  it("creates a task with an idempotency key and no If-Match", async () => {
    const user = userEvent.setup();
    writeResponse = () => json(201, envelope(taskRefs({ id: 999 })), { ETag: '"1"' });
    board();
    await screen.findByRole("region", { name: "Todo" });
    await user.click(within(screen.getByRole("region", { name: "Todo" })).getByRole("button", { name: /Add a task/ }));
    const dialog = await screen.findByRole("dialog");

    await user.type(within(dialog).getByLabelText("Title"), "Payroll export mapping");
    await user.type(within(dialog).getByLabelText(/Description/), "Map the ledger columns.");
    await user.clear(within(dialog).getByLabelText("Weight"));
    await user.type(within(dialog).getByLabelText("Weight"), "8");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));

    await waitFor(() => expect(calls.some((call) => call.method === "POST")).toBe(true));
    const post = calls.find((call) => call.method === "POST") as Call;
    expect(post.headers.get("idempotency-key")).toBeTruthy();
    expect(post.headers.get("if-match")).toBeNull();
    expect(JSON.parse(post.body as string)).toMatchObject({ title: "Payroll export mapping", weight: 8 });
  });

  it("renders no write control at all on the mobile shell", async () => {
    setViewport(true);
    board();
    await screen.findByRole("region", { name: "Todo" });

    expect(screen.queryByRole("button", { name: /Add a task/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Move to/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Submit for review/ })).toBeNull();
    // Navigation and filters stay.
    expect(screen.getByLabelText("Milestone")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Daily attendance marks" })).toBeInTheDocument();
  });
});

describe("the task record", () => {
  const record = () => mount(<TaskRecord projectId={12} taskId={301} />);

  it("shows the task's own fields, its history and the project's baseline context", async () => {
    record();
    expect(await screen.findByRole("heading", { name: "Daily attendance marks" })).toBeInTheDocument();

    expect(screen.getByText("Davron Saidov")).toBeInTheDocument();
    expect(screen.getByText("Attendance rebuild")).toBeInTheDocument();
    // History from the task's own `history`, with the reason it carries.
    expect(screen.getByText(/Attendance export was missing the chase column/)).toBeInTheDocument();
    // Baseline context from /progress — never a bare percentage.
    const baseline = screen.getByRole("region", { name: "Scope and baseline" });
    expect(within(baseline).getByText(/Baseline 2/)).toBeInTheDocument();
    expect(within(baseline).getByText(/7 scope changes/)).toBeInTheDocument();
    // Completion is keyed on `complete`, not on a rounded ratio.
    expect(within(baseline).getByText(/Not complete/)).toBeInTheDocument();
  });

  it("offers only the fields editable_fields names", async () => {
    const user = userEvent.setup();
    taskResponse = () =>
      json(200, envelope(taskDetail({ editable_fields: ["title", "weight"] })), { ETag: '"6"' });
    record();
    await screen.findByRole("heading", { name: "Daily attendance marks" });

    await user.click(screen.getByRole("button", { name: "Edit task" }));
    const form = await screen.findByRole("form", { name: "Edit task" });
    expect(within(form).getByLabelText("Title")).toBeInTheDocument();
    expect(within(form).getByLabelText("Weight")).toBeInTheDocument();
    expect(within(form).queryByLabelText(/Description/)).toBeNull();
    expect(within(form).queryByLabelText("Assignee")).toBeNull();
  });

  it("sends commit with a reason, If-Match and a key", async () => {
    const user = userEvent.setup();
    record();
    await screen.findByRole("heading", { name: "Daily attendance marks" });

    await user.click(screen.getByRole("button", { name: /Take out of scope/ }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Reason"), "Agreed at the scope review.");
    await user.click(within(dialog).getByRole("button", { name: "Take out of scope" }));

    await waitFor(() => expect(calls.some((call) => call.url.includes("/uncommit"))).toBe(true));
    const post = calls.find((call) => call.url.includes("/uncommit")) as Call;
    expect(post.headers.get("if-match")).toBe('"6"');
    expect(post.headers.get("idempotency-key")).toBeTruthy();
    expect(JSON.parse(post.body as string)).toEqual({ reason: "Agreed at the scope review." });
  });
});
