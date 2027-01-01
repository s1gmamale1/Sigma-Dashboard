/**
 * W5 UI stage 3A — the projects area: portfolio, the workspace shell, Overview,
 * the scope editor, Milestones, Activity, Members and the icon.
 *
 * What these tests pin is what a restyle or a refactor can quietly break:
 *
 * 1. **Nothing is invented.** Every number on screen traces to a field the API
 *    returned — the progress ratio, the status breakdown, the trend, both
 *    baselines, `scope_changes`, `reopens`. An empty trend renders a sentence,
 *    never a flat line.
 * 2. **Completion is `complete`, never a rounded percentage.**
 * 3. **Authority is the server's.** `authorized: false` hides a control;
 *    `eligible: false` with an actionable reason shows it disabled with that
 *    reason; the tabs are the four that exist.
 * 4. **Writes carry their guards.** `If-Match` names the version of the object
 *    the *route* guards (the project row for the icon, the milestone row for a
 *    milestone patch, the member row for a member patch) and creates carry an
 *    `Idempotency-Key`.
 * 5. **Mobile is read-only.** Below 860px no write control is rendered at all.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import {
  ProjectActivity,
  ProjectMilestones,
  ProjectOverview,
  ProjectPortfolio,
  ProjectWorkspace,
} from "../components/delivery/project";
import { serverAreas } from "./serverFixtures";
import {
  activityList,
  allowed,
  deliveryError,
  envelope,
  ineligible,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  taskList,
  unauthorized,
} from "./deliveryFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

/** The same session with the administration area withheld. */
const MANAGER = { ...ADMIN, role: "manager", areas: serverAreas("manager") };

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

let session: unknown = ADMIN;
/** Per-path answers, newest registration wins. Keys are URL substrings. */
let routes: { match: (url: string, method: string) => boolean; answer: () => Response }[] = [];
let calls: Call[] = [];

function route(fragment: string, answer: () => Response, method?: string) {
  routes.unshift({
    match: (url, verb) => url.includes(fragment) && (method === undefined || verb === method),
    answer,
  });
}

/**
 * A route matched on the *whole* path, not a substring of it.
 *
 * `/projects/12` is a prefix of `/projects/12/progress`, `/milestones`,
 * `/members` and `/activity`, so registering the project detail with `route()`
 * answers every sub-read with a `ProjectDetail` body and the tab under test
 * renders "unavailable" instead of its records.
 */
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
  if (url.includes("/auth/session")) return json(200, envelope(session));
  const hit = routes.find((entry) => entry.match(url, method));
  if (hit) return hit.answer();
  return json(404, { detail: "Not found" });
});

function writesTo(fragment: string, method: string): Call[] {
  return calls.filter((call) => call.method === method && call.url.includes(fragment));
}

/** The media query the read-only rule reads. jsdom has no matchMedia at all. */
function setViewport(mobile: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: mobile && query.includes("860"),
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
  session = ADMIN;
  calls = [];
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setViewport(false);
  // The whole project read set, so a screen that asks for more than it shows
  // still renders; each test overrides the one payload it is about.
  route("/platform/projects?", () => json(200, envelope(projectList())));
  route("/platform/projects", () => json(200, envelope(projectList())));
  routePath("/projects/12", () => json(200, envelope(projectDetail()), { ETag: '"9"' }), "GET");
  route("/projects/12/progress", () => json(200, envelope(progressOut())));
  route("/projects/12/milestones", () => json(200, envelope(milestoneList())));
  route("/projects/12/members", () => json(200, envelope(memberList())));
  route("/projects/12/activity", () => json(200, envelope(activityList())));
  route("/projects/12/tasks", () => json(200, envelope(taskList())));
  route("/administration/users", () =>
    json(200, envelope({
      items: [
        { id: 4, username: "anna.k", display_name: "Anna Karimova", role: "manager", active: true, must_change_password: false, created_at: "2026-09-01T08:00:00Z", last_login_at: null },
        { id: 9, username: "shirin.t", display_name: "Shirin Tosheva", role: "viewer", active: true, must_change_password: false, created_at: "2026-09-01T08:00:00Z", last_login_at: null },
      ],
      total: 2,
    })));
});

afterEach(() => vi.unstubAllGlobals());

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
}

function mount(ui: React.ReactNode, path = "/projects") {
  return render(
    <QueryClientProvider client={client()}>
      <AuthProvider>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

/** The workspace shell, mounted on its real route so `:projectId` is parsed. */
function mountWorkspace(tab: React.ReactNode = null, path = "/projects/12") {
  return mount(
    <Routes>
      <Route path="/projects/:projectId" element={<ProjectWorkspace />}>
        <Route index element={tab} />
      </Route>
    </Routes>,
    path,
  );
}

/* -------------------------------------------------------------------------- */
/* Portfolio                                                                   */
/* -------------------------------------------------------------------------- */

describe("the portfolio", () => {
  it("lists every project with the progress, managers and status the API sent", async () => {
    mount(<ProjectPortfolio />);

    const card = await screen.findByRole("article", { name: "Academy Platform" });
    // The ratio is the server's two numbers, not a percentage of our own.
    expect(within(card).getByText(/120 of 260/)).toBeInTheDocument();
    expect(within(card).getByText(/Anna Karimova/)).toBeInTheDocument();
    expect(within(card).getByText("Active")).toBeInTheDocument();

    // Completion is keyed on `complete`, so the finished project says so and
    // the unfinished one does not — even though both ratios are exact.
    const done = await screen.findByRole("article", { name: "Parent Portal" });
    expect(within(done).getByText("Complete")).toBeInTheDocument();
    expect(within(card).queryByText("Complete")).toBeNull();
  });

  it("asks the server for the chosen status and shows the empty state it answers", async () => {
    mount(<ProjectPortfolio />);
    await screen.findByRole("article", { name: "Academy Platform" });

    route("/platform/projects", () => json(200, envelope(projectList({ items: [], total: 0 }))));
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "archived" } });

    expect(await screen.findByText("No projects to show.")).toBeInTheDocument();
    await waitFor(() =>
      expect(calls.some((call) => call.url.includes("status=archived"))).toBe(true));
  });

  it("creates a project with an Idempotency-Key and no If-Match, then refetches the list", async () => {
    mount(<ProjectPortfolio />);
    fireEvent.click(await screen.findByRole("button", { name: "New project" }));

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Night Shift Tools" } });
    fireEvent.change(screen.getByLabelText("Short name"), { target: { value: "night-shift" } });
    route("/platform/projects", () => json(201, envelope({ id: 21 }), { ETag: '"1"' }), "POST");
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    await waitFor(() => expect(writesTo("/platform/projects", "POST")).toHaveLength(1));
    const [write] = writesTo("/platform/projects", "POST");
    expect(write.headers.get("idempotency-key")).toBeTruthy();
    expect(write.headers.get("if-match")).toBeNull();
    expect(JSON.parse(String(write.body))).toMatchObject({ name: "Night Shift Tools", slug: "night-shift" });
    // The write response carries no allowed_actions, so the list is re-read.
    await waitFor(() =>
      expect(calls.filter((call) => call.method === "GET" && call.url.includes("/platform/projects?")).length)
        .toBeGreaterThan(1));
  });

  it("renders no create control when the server does not authorize one", async () => {
    route("/platform/projects", () =>
      json(200, envelope(projectList({ allowed_actions: { "project.create": unauthorized() } }))));
    mount(<ProjectPortfolio />);

    await screen.findByRole("article", { name: "Academy Platform" });
    expect(screen.queryByRole("button", { name: "New project" })).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* Workspace shell                                                             */
/* -------------------------------------------------------------------------- */

describe("the workspace shell", () => {
  it("shows the project identity and exactly the five sections that exist", async () => {
    mountWorkspace();

    expect(await screen.findByRole("heading", { name: "Academy Platform", level: 1 })).toBeInTheDocument();
    expect(screen.getByText("academy-platform")).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Project sections" });
    /* W6 adds Documents (plan §5.3). This list used to end at "Activity" and
       pin the *absence* of a Documents tab, which was right only while the
       documents API was Spec-only; the tab now exists, lazy-loaded from
       `router.tsx`. */
    expect(within(nav).getAllByRole("link").map((link) => link.textContent)).toEqual([
      "Overview", "Work", "Milestones", "Documents", "Activity",
    ]);
  });

  it("uploads an icon as raw bytes guarded by the project version", async () => {
    mountWorkspace();
    /* The icon controls moved behind a disclosure: a raw file input and a
       "Remove icon" button stacked under the project name was chrome standing
       in the header's identity column. The input itself is unchanged. */
    fireEvent.click(await screen.findByRole("button", { name: /Project icon/i }));
    const input = (await screen.findByLabelText("Replace the project icon")) as HTMLInputElement;

    route("/projects/12/icon", () => json(200, envelope({ icon: {}, project: { version: 10 } })), "PUT");
    const file = new File([new Uint8Array([1, 2, 3])], "icon.png", { type: "image/png" });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() => expect(writesTo("/icon", "PUT")).toHaveLength(1));
    const [put] = writesTo("/icon", "PUT");
    expect(put.headers.get("content-type")).toBe("image/png");
    // The icon route guards the *project* row, whose version came off its ETag.
    expect(put.headers.get("if-match")).toBe('"9"');
    expect(put.headers.get("idempotency-key")).toBeTruthy();
    expect(put.body).toBe(file);
  });

  it("maps an icon refusal to its own copy", async () => {
    mountWorkspace();
    /* The icon controls moved behind a disclosure: a raw file input and a
       "Remove icon" button stacked under the project name was chrome standing
       in the header's identity column. The input itself is unchanged. */
    fireEvent.click(await screen.findByRole("button", { name: /Project icon/i }));
    const input = (await screen.findByLabelText("Replace the project icon")) as HTMLInputElement;

    route("/projects/12/icon", () =>
      json(422, deliveryError("ICON_UNSUPPORTED_FORMAT", "Unsupported")), "PUT");
    fireEvent.change(input, {
      target: { files: [new File(["x"], "icon.gif", { type: "image/gif" })] },
    });

    expect(await screen.findByText("Use a PNG, JPEG or WebP image.")).toBeInTheDocument();
  });

  it("renders no write control at all below the shell breakpoint", async () => {
    setViewport(true);
    mountWorkspace();

    await screen.findByRole("heading", { name: "Academy Platform", level: 1 });
    expect(screen.queryByLabelText("Replace the project icon")).toBeNull();
    expect(screen.queryByRole("button", { name: "Edit project" })).toBeNull();
    // Navigation stays.
    expect(screen.getByRole("navigation", { name: "Project sections" })).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* Overview                                                                    */
/* -------------------------------------------------------------------------- */

describe("the overview", () => {
  it("reports progress, both baselines, scope change and reopens from the API", async () => {
    mountWorkspace(<ProjectOverview projectId={12} />);

    expect(await screen.findByText(/120 of 260/)).toBeInTheDocument();
    /* by_status, every row. Stage 6 replaced the four-column table with one
       coloured bar per status, carrying the same task count and both weights. */
    const breakdown = screen.getByRole("heading", { name: "Work by status" }).closest("section") as HTMLElement;
    expect(within(breakdown).getByText("In review")).toBeInTheDocument();
    expect(within(breakdown).getByText(/4 tasks · 35w · 30w committed/)).toBeInTheDocument();
    // Both baselines, by sequence. Scoped to the panel: the scope history below
    // quotes a baseline reason the activity feed returned, which legitimately
    // names "Baseline 2" as well.
    const baselines = screen.getByRole("region", { name: "Baseline and history" });
    expect(within(baselines).getByText(/Baseline 2/)).toBeInTheDocument();
    expect(within(baselines).getByText(/Baseline 1/)).toBeInTheDocument();
    // scope_delta can be zero after offsetting changes, so scope_changes shows too.
    expect(within(baselines).getByText(/7 scope changes/)).toBeInTheDocument();
    expect(within(baselines).getByText(/2 reopens/)).toBeInTheDocument();
    // The trend, as a chart with its values in the accessibility tree.
    expect(screen.getByRole("img", { name: /Accepted weight by week/ })).toBeInTheDocument();
  });

  it("states a zero scope delta instead of hiding the scope history behind it", async () => {
    route("/projects/12/progress", () =>
      json(200, envelope(progressOut({ scope_delta: { task_count: 0, weight: 0 } }))));
    mountWorkspace(<ProjectOverview projectId={12} />);

    /* Scoped to the baseline panel: stage 6 states the same two facts as chips
       beside the ring as well, so unscoped they now match twice. */
    const baselines = (await screen.findByRole("region", { name: "Baseline and history" })) as HTMLElement;
    expect(within(baselines).getByText(/7 scope changes/)).toBeInTheDocument();
    expect(within(baselines).getByText(/70 added/)).toBeInTheDocument();
    expect(within(baselines).getByText(/30 removed/)).toBeInTheDocument();
  });

  it("says there is no trend rather than drawing an empty chart", async () => {
    route("/projects/12/progress", () => json(200, envelope(progressOut({ accepted_trend: [] }))));
    mountWorkspace(<ProjectOverview projectId={12} />);

    expect(await screen.findByText("No accepted work has been recorded yet.")).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /Accepted weight by week/ })).toBeNull();
  });

  it("sets a baseline with both guards and refetches progress", async () => {
    mountWorkspace(<ProjectOverview projectId={12} />);
    fireEvent.click(await screen.findByRole("button", { name: "Set baseline" }));
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "December re-plan" } });

    route("/scope/baseline", () => json(201, envelope({ baseline: {}, project: {} })), "POST");
    fireEvent.click(screen.getByRole("button", { name: "Save baseline" }));

    await waitFor(() => expect(writesTo("/scope/baseline", "POST")).toHaveLength(1));
    const [post] = writesTo("/scope/baseline", "POST");
    expect(post.headers.get("if-match")).toBe('"9"');
    expect(post.headers.get("idempotency-key")).toBeTruthy();
    expect(JSON.parse(String(post.body))).toEqual({ reason: "December re-plan" });
  });

  // Replaces the earlier assertion that the picker appeared *only* for an
  // administration-reading session: that pinned the pre-wave5-ui placeholder,
  // when the admin-only account list was the only readable one. The candidate
  // read is authorized like `member.add`, so a manager gets the picker too.
  // The candidate read itself is covered in w5ui-project-candidates.test.tsx.
  it("offers an add-member form wherever the project authorizes member.add", async () => {
    route("/member-candidates", () =>
      json(200, envelope({
        items: [{ user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true }],
        total: 1,
      })));
    session = MANAGER;
    mountWorkspace(<ProjectOverview projectId={12} />);

    expect(await screen.findByLabelText("Account")).toBeInTheDocument();
    expect(calls.some((call) => call.url.includes("/administration/users"))).toBe(false);
  });

  it("changes a member's kind under the member row's own version", async () => {
    mountWorkspace(<ProjectOverview projectId={12} />);
    const row = await screen.findByRole("row", { name: /Davron Saidov/ });

    route("/members/32", () => json(200, envelope({ id: 32 })), "PATCH");
    fireEvent.click(within(row).getByRole("button", { name: "Make manager" }));

    await waitFor(() => expect(writesTo("/members/32", "PATCH")).toHaveLength(1));
    const [patch] = writesTo("/members/32", "PATCH");
    expect(patch.headers.get("if-match")).toBe('"1"');
    expect(JSON.parse(String(patch.body))).toEqual({ kind: "manager" });
  });

  it("shows the server's reason on a member it refuses to remove", async () => {
    mountWorkspace(<ProjectOverview projectId={12} />);
    const row = await screen.findByRole("row", { name: /Anna Karimova/ });

    const remove = within(row).getByRole("button", { name: /Remove/ });
    expect(remove).toHaveAttribute("aria-disabled", "true");
    expect(remove).toHaveTextContent("A project keeps at least one manager.");
  });
});

/* -------------------------------------------------------------------------- */
/* Milestones                                                                  */
/* -------------------------------------------------------------------------- */

describe("milestones", () => {
  it("lists them with their rollup and only the actions the server allows", async () => {
    mountWorkspace(<ProjectMilestones projectId={12} />);

    const row = await screen.findByRole("article", { name: "Attendance rebuild" });
    expect(within(row).getByText(/8 of 12/)).toBeInTheDocument();
    // MILESTONE_NOT_EMPTY is actionable, so the control stays with its reason.
    const remove = within(row).getByRole("button", { name: /Delete/ });
    expect(remove).toHaveAttribute("aria-disabled", "true");
    expect(remove).toHaveTextContent("This milestone still has tasks in it.");
  });

  it("creates one with an Idempotency-Key and closes one under its own version", async () => {
    mountWorkspace(<ProjectMilestones projectId={12} />);
    fireEvent.click(await screen.findByRole("button", { name: "New milestone" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Reporting" } });
    route("/projects/12/milestones", () => json(201, envelope({ id: 53 })), "POST");
    fireEvent.click(screen.getByRole("button", { name: "Create milestone" }));

    await waitFor(() => expect(writesTo("/milestones", "POST")).toHaveLength(1));
    expect(writesTo("/milestones", "POST")[0].headers.get("idempotency-key")).toBeTruthy();

    const row = screen.getByRole("article", { name: "Attendance rebuild" });
    route("/milestones/51", () => json(200, envelope({ id: 51 })), "PATCH");
    fireEvent.click(within(row).getByRole("button", { name: "Close" }));

    await waitFor(() => expect(writesTo("/milestones/51", "PATCH")).toHaveLength(1));
    const [patch] = writesTo("/milestones/51", "PATCH");
    expect(patch.headers.get("if-match")).toBe('"4"');
    expect(JSON.parse(String(patch.body))).toEqual({ status: "closed" });
  });

  it("hides the create control when the project does not authorize it", async () => {
    routePath("/projects/12", () =>
      json(200, envelope(projectDetail({
        allowed_actions: { ...projectDetail().allowed_actions, "milestone.create": unauthorized() },
      })), { ETag: '"9"' }), "GET");
    mountWorkspace(<ProjectMilestones projectId={12} />);

    await screen.findByRole("article", { name: "Attendance rebuild" });
    expect(screen.queryByRole("button", { name: "New milestone" })).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* Activity                                                                    */
/* -------------------------------------------------------------------------- */

describe("activity", () => {
  it("renders the feed and filters it by kind through the server", async () => {
    mountWorkspace(<ProjectActivity projectId={12} />);

    expect(await screen.findByText(/Agreed at the December scope review\./)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "baseline_set" } });

    await waitFor(() =>
      expect(calls.some((call) => call.url.includes("kind=baseline_set"))).toBe(true));
  });

  it("pages through the feed with the server's own total", async () => {
    route("/projects/12/activity", () =>
      json(200, envelope(activityList({ total: 140 }))));
    mountWorkspace(<ProjectActivity projectId={12} />);

    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() => expect(calls.some((call) => call.url.includes("offset=50"))).toBe(true));
  });
});

/* -------------------------------------------------------------------------- */
/* Stale records                                                               */
/* -------------------------------------------------------------------------- */

describe("a record that moved on", () => {
  it("reports a 412 as a change someone else made and never overwrites it", async () => {
    mountWorkspace(<ProjectMilestones projectId={12} />);
    const row = await screen.findByRole("article", { name: "Attendance rebuild" });

    route("/milestones/51", () =>
      json(412, deliveryError("VERSION_CONFLICT", "Stale", { current_version: 6 })), "PATCH");
    fireEvent.click(within(row).getByRole("button", { name: "Close" }));

    expect(await screen.findByText(/changed while you were working on it/)).toBeInTheDocument();
    expect(screen.getByText(/now at version 6/)).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* Authority, not roles                                                        */
/* -------------------------------------------------------------------------- */

describe("server authority", () => {
  it("hides project editing where the server does not authorize it", async () => {
    routePath("/projects/12", () =>
      json(200, envelope(projectDetail({
        allowed_actions: { ...projectDetail().allowed_actions, "project.update": unauthorized(), "icon.upload": unauthorized() },
      })), { ETag: '"9"' }), "GET");
    mountWorkspace();

    await screen.findByRole("heading", { name: "Academy Platform", level: 1 });
    expect(screen.queryByRole("button", { name: "Edit project" })).toBeNull();
    expect(screen.queryByLabelText("Replace the project icon")).toBeNull();
  });

  it("shows a scope baseline control the server cannot decide yet", async () => {
    // eligible: null — not decidable at read time, so the control is shown and
    // the write's own error is the answer.
    routePath("/projects/12", () =>
      json(200, envelope(projectDetail({
        allowed_actions: { ...projectDetail().allowed_actions, "scope.baseline_set": allowed(null) },
      })), { ETag: '"9"' }), "GET");
    mountWorkspace(<ProjectOverview projectId={12} />);

    expect(await screen.findByRole("button", { name: "Set baseline" })).toBeInTheDocument();
  });

  it("omits an action whose ineligibility the screen already shows", async () => {
    route("/projects/12/milestones", () =>
      json(200, envelope(milestoneList({
        items: [{
          ...milestoneList().items[0],
          allowed_actions: { "milestone.update": ineligible("INVALID_TRANSITION"), "milestone.delete": unauthorized() },
        }],
      }))));
    mountWorkspace(<ProjectMilestones projectId={12} />);

    const row = await screen.findByRole("article", { name: "Attendance rebuild" });
    expect(within(row).queryByRole("button", { name: /Delete/ })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Close" })).toBeNull();
  });
});
