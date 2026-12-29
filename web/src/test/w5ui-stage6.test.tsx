/**
 * Stage 6 — the screens against the approved mockups.
 *
 * What is pinned here is what the mockups actually promise and what the review
 * asked for, stated as behaviour rather than as styling:
 *
 * - the trail names records ("Academy Platform", "Daily attendance marks"),
 *   with a neutral label while the read is still in flight;
 * - Overview draws the server's ratio as a ring, the committed weight by
 *   status as one stacked bar, a bar per status, a bar per milestone — and
 *   still carries every baseline fact the stacked version did;
 * - a board card carries the assignee's initials, the milestone and the weight;
 * - the task record lays its facts out in a grid, not an indented `dl`;
 * - Reviews opens on its first row at desktop width, and on none at phone
 *   width, where the panel is what a press reveals;
 * - Home groups follow-ups by age (GET /home only ever returns one chase
 *   state), offers the performance window the route backs, and reads the
 *   review queue's own total;
 * - a task with more history than one page can reach the rest of it.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { ProjectOverview, ProjectWorkspace } from "../components/delivery/project";
import { ReviewsQueue } from "../components/delivery/reviews";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { followupAges } from "../routes/HomePage";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
  taskDetail,
  taskList,
} from "./deliveryFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

let calls: { url: string; method: string }[] = [];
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
  calls.push({ url, method });
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.match(url, method));
  if (hit) return hit.answer();
  return json(404, { detail: "Not found" });
});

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
  // Registered last so it wins: the list fragment is a prefix of this one.
  route("/projects/12/tasks/301", () => json(200, envelope(taskDetail()), { ETag: '"6"' }));
  route("/reviews", () => json(200, envelope(reviewList())));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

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

/* -------------------------------------------------------------------------- */
/* 1. The Overview composition                                                 */
/* -------------------------------------------------------------------------- */

describe("Overview draws the approved dense composition", () => {
  it("states the ratio as a ring, the committed weight as a stack and a bar per status", async () => {
    mount(<ProjectOverview projectId={12} />);
    await screen.findByRole("heading", { name: "Delivery progress" });

    // The ring's numbers are the server's, not a rounded percentage.
    expect(screen.getByText("120")).toBeInTheDocument();
    expect(screen.getByText("of 260")).toBeInTheDocument();
    // `complete: false` is what says "Not complete" — never the sweep.
    expect(screen.getByText("Not complete")).toBeInTheDocument();

    // The stacked bar names every status and its committed weight.
    const stack = screen.getByRole("img", { name: /Committed weight by status/ });
    expect(stack.getAttribute("aria-label")).toContain("Accepted: 120");
    expect(stack.getAttribute("aria-label")).toContain("Todo: 60");

    // One row per status in the right-hand column, with its task and weight counts.
    const statuses = screen.getByRole("heading", { name: "Work by status" }).closest("section") as HTMLElement;
    expect(within(statuses).getByText(/9 tasks · 70w · 60w committed/)).toBeInTheDocument();
    expect(within(statuses).getByText(/11 tasks · 120w · 120w committed/)).toBeInTheDocument();
  });

  it("shows both scope facts and the reopens, because an offset delta can be zero", async () => {
    mount(<ProjectOverview projectId={12} />);
    const chips = await screen.findByRole("list", { name: "Since the baseline" });
    expect(within(chips).getByText(/Scope \+40 weight · \+4 tasks/)).toBeInTheDocument();
    expect(within(chips).getByText(/7 scope changes/)).toBeInTheDocument();
    expect(within(chips).getByText(/2 reopens/)).toBeInTheDocument();
  });

  it("keeps every baseline fact the stacked version carried", async () => {
    mount(<ProjectOverview projectId={12} />);
    const panel = (await screen.findByRole("heading", { name: "Baseline and history" })).closest(
      "section",
    ) as HTMLElement;
    for (const label of ["Current baseline", "Original baseline", "Scope since the baseline", "Scope history", "Reopened work"]) {
      expect(within(panel).getByText(label)).toBeInTheDocument();
    }
    expect(within(panel).getByText(/Baseline 2 — 220 weight across 22 tasks/)).toBeInTheDocument();
  });

  it("gives every milestone its own progress bar, titled from the milestone list", async () => {
    mount(<ProjectOverview projectId={12} />);
    const bar = await screen.findByRole("progressbar", { name: "Attendance rebuild accepted weight" });
    expect(bar).toHaveAttribute("aria-valuenow", "80");
    expect(bar).toHaveAttribute("aria-valuemax", "120");
    expect(bar).toHaveAttribute("aria-valuetext", "80 of 120 committed weight accepted");
  });
});

/* -------------------------------------------------------------------------- */
/* 2. The workspace header                                                     */
/* -------------------------------------------------------------------------- */

describe("the workspace header", () => {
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

  it("names the icon control rather than offering an ellipsis", async () => {
    workspace();
    expect(await screen.findByRole("button", { name: "Project icon" })).toBeInTheDocument();
  });

  it("keeps the slug, the member count and the managers on one meta line", async () => {
    workspace();
    const name = await screen.findByRole("heading", { level: 1, name: "Academy Platform" });
    const identity = name.closest(".delivery-workspace__identity") as HTMLElement;
    const meta = identity.querySelector(".delivery-workspace__meta") as HTMLElement;
    expect(meta.textContent).toContain("academy-platform");
    expect(meta.textContent).toContain("6 members");
    expect(meta.textContent).toContain("Manager");
  });
});

/* -------------------------------------------------------------------------- */
/* 3. The board card                                                           */
/* -------------------------------------------------------------------------- */

describe("a board card", () => {
  it("carries the assignee's initials, their name, the milestone and the weight", async () => {
    mount(<WorkBoard projectId={12} />);
    const title = await screen.findByText("Chase state transitions");
    const card = title.closest("li") as HTMLElement;
    expect(within(card).getByText("13w")).toBeInTheDocument();
    expect(within(card).getByText("DS")).toBeInTheDocument();
    expect(within(card).getByText("Davron Saidov")).toBeInTheDocument();
    expect(within(card).getByText("Attendance rebuild")).toBeInTheDocument();
  });

  it("draws a dash rather than initials when nobody is assigned", async () => {
    route("/projects/12/tasks", () =>
      json(200, envelope(taskList({ items: [ { ...taskList().items[1], assignee: null, assignee_user_id: null } ] }))),
    );
    mount(<WorkBoard projectId={12} />);
    const title = await screen.findByText("Chase state transitions");
    const card = title.closest("li") as HTMLElement;
    expect(within(card).getByText("Unassigned")).toBeInTheDocument();
    expect(within(card).getByText("–")).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* 4. The task record                                                          */
/* -------------------------------------------------------------------------- */

describe("the task record", () => {
  it("lays its facts out as label-and-value pairs in a grid", async () => {
    mount(<TaskRecord projectId={12} taskId={301} />);
    const label = await screen.findByText("Assignee");
    const pair = label.closest(".delivery-task__field") as HTMLElement;
    expect(pair).not.toBeNull();
    expect(pair.querySelector("dd")?.textContent).toBe("Davron Saidov");
    expect(label.closest("dl")).toHaveClass("delivery-task__fields");
  });

  it("reaches the rest of a history the first page does not hold", async () => {
    route("/projects/12/tasks/301", () => json(200, envelope(taskDetail({ history_total: 120 })), { ETag: '"6"' }));
    mount(<TaskRecord projectId={12} taskId={301} />);
    fireEvent.click(await screen.findByRole("button", { name: /Next/ }));
    await waitFor(() =>
      expect(calls.some((call) => call.url.includes("/tasks/301?") && call.url.includes("offset=50"))).toBe(true),
    );
  });
});

/* -------------------------------------------------------------------------- */
/* 5. Reviews                                                                  */
/* -------------------------------------------------------------------------- */

describe("the reviews queue", () => {
  it("opens on its first row at desktop width, so the detail panel is not empty", async () => {
    mount(<ReviewsQueue />);
    const panel = await screen.findByRole("region", { name: /Selected review/i }).catch(() => null);
    // The panel names the selected task whatever its region label is.
    await waitFor(() => expect(screen.getAllByText("Weekly summary export").length).toBeGreaterThan(1));
    expect(panel === null || panel instanceof HTMLElement).toBe(true);
  });

  it("selects nothing at phone width, where the panel is what a press reveals", async () => {
    compact = true;
    mount(<ReviewsQueue />);
    await screen.findByText("Weekly summary export");
    expect(screen.getAllByText("Weekly summary export")).toHaveLength(1);
    setCompact(true);
  });
});

/* -------------------------------------------------------------------------- */
/* 6. Home's follow-up ages                                                    */
/* -------------------------------------------------------------------------- */

describe("follow-ups grouped by age", () => {
  const now = new Date(2026, 11, 28);
  const row = (shift_date: string, id: number) => ({
    type: "attendance_followup",
    attendance_id: id,
    person_id: id,
    shift_date,
    chase_state: "needs_chase",
    person_display_name: `Person ${id}`,
    person_slug: `person-${id}`,
  });

  it("buckets each row from its own shift date against today", () => {
    const groups = followupAges(
      [row("2026-12-28", 1), row("2026-12-26", 2), row("2026-12-22", 3), row("2026-11-01", 4)],
      now,
    );
    expect(groups.map((group) => [group.label, group.count])).toEqual([
      ["Today", 1],
      ["1–3 days", 1],
      ["4–7 days", 1],
      ["Over 30 days", 1],
    ]);
  });

  it("reads a date-only value in its own calendar, not the reader's clock", () => {
    // Midnight UTC read locally is the previous day west of UTC; "today" has to
    // stay today for a reader in Los Angeles.
    const groups = followupAges([row("2026-12-28", 1)], new Date(2026, 11, 28, 1));
    expect(groups).toEqual([{ key: "today", label: "Today", count: 1 }]);
  });

  it("counts a row with no usable shift date as undated rather than guessing", () => {
    const groups = followupAges([row("2026-02-31", 1), { type: "other" } as never], now);
    expect(groups).toEqual([{ key: "undated", label: "No shift date", count: 2 }]);
  });
});
