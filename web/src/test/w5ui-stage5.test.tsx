/**
 * W5 UI stage 5 — the two paging/choice gaps stage 3B left behind.
 *
 * 1. **The board pages past the route's 100-item ceiling.** `GET /tasks` caps
 *    `limit` at 100, so a project with more tasks than that can only be reached
 *    through `offset`. Stopping at 100 and telling the visitor to narrow the
 *    filters hid tasks that exist.
 * 2. **The Reviews project filter is the project list.** It used to offer only
 *    the projects the loaded queue pages happened to name, so a project whose
 *    reviews sit on page 2 could not be filtered to at all. `GET /projects` is
 *    the authority on which projects the visitor can see.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { ReviewsQueue } from "../components/delivery/reviews";
import { WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  projectSummary,
  reviewList,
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

let urls: string[] = [];
let tasksResponse: (url: string) => Response;
let projectsResponse: () => Response;
let reviewsResponse: (url: string) => Response;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  urls.push(url);
  const pathname = new URL(url, "http://localhost").pathname;
  if (pathname.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return json(200, envelope(taskRefs()), { ETag: '"7"' });
  if (pathname.endsWith("/projects/12/tasks")) return tasksResponse(url);
  if (pathname.endsWith("/projects/12/milestones")) return json(200, envelope(milestoneList()));
  if (pathname.endsWith("/projects/12/members")) return json(200, envelope(memberList()));
  if (pathname.endsWith("/projects/12/progress")) return json(200, envelope(progressOut()));
  if (pathname.endsWith("/projects/12")) return json(200, envelope(projectDetail()));
  if (pathname.endsWith("/projects")) return projectsResponse();
  if (pathname.endsWith("/reviews")) return reviewsResponse(url);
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

/** `page(n)` is the nth 50-task window the board would ask for. */
function tasksPage(url: string) {
  const offset = Number(new URL(url, "http://localhost").searchParams.get("offset") ?? "0");
  const items = Array.from({ length: 50 }, (_, index) =>
    taskRefs({ id: offset + index + 1, title: `Task ${offset + index + 1}`, status: "todo", allowed_status_targets: [] }),
  );
  return json(200, envelope({ items, total: 150 }));
}

beforeEach(() => {
  urls = [];
  tasksResponse = tasksPage;
  projectsResponse = () => json(200, envelope(projectList()));
  reviewsResponse = () => json(200, envelope(reviewList()));
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setViewport(false);
});
afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode, entry: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>{node}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const taskUrls = () => urls.filter((url) => new URL(url, "http://localhost").pathname.endsWith("/projects/12/tasks"));
const offsetsAsked = () =>
  taskUrls().map((url) => new URL(url, "http://localhost").searchParams.get("offset"));

describe("the board past the route's 100-item ceiling", () => {
  it("pages with offset instead of stopping at 100", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={12} />, "/projects/12/work");
    expect(await screen.findByText(/Showing 50 of 150 tasks/)).toBeInTheDocument();
    expect(offsetsAsked()).toEqual(["0"]);

    await user.click(screen.getByRole("button", { name: /Load more tasks/ }));
    expect(await screen.findByText(/Showing 100 of 150 tasks/)).toBeInTheDocument();
    expect(offsetsAsked()).toContain("50");

    // The old build stopped here with "The board shows the first 100".
    await user.click(screen.getByRole("button", { name: /Load more tasks/ }));
    expect(await screen.findByText(/Showing 150 of 150 tasks/)).toBeInTheDocument();
    expect(offsetsAsked()).toContain("100");
    expect(screen.queryByText(/shows the first/)).toBeNull();

    // Everything loaded: nothing left to ask for.
    await waitFor(() => expect(screen.queryByRole("button", { name: /Load more tasks/ })).toBeNull());
    const todo = screen.getByRole("region", { name: "Todo" });
    expect(within(todo).getByText("Task 150")).toBeInTheDocument();
    // The column head states a count rather than "shown" once the board holds
    // everything the server counted.
    expect(within(todo).getByText(/150 tasks ·/)).toBeInTheDocument();
    // Three pages is the smallest board that reaches past the route's 100-item
    // ceiling, so this case renders 150 cards and re-renders them twice. That is
    // ~2.5s of jsdom on its own and has crossed the 5s default under a loaded
    // box; the margin is the only thing being bought here.
  }, 20000);

  it("never asks for more than the route's own ceiling in one request", async () => {
    mount(<WorkBoard projectId={12} />, "/projects/12/work");
    await screen.findByText(/Showing 50 of 150 tasks/);
    for (const url of taskUrls()) {
      const limit = Number(new URL(url, "http://localhost").searchParams.get("limit") ?? "0");
      expect(limit).toBeLessThanOrEqual(100);
    }
  });

  it("starts again at the first page when a filter changes", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={12} />, "/projects/12/work");
    await screen.findByText(/Showing 50 of 150 tasks/);
    await user.click(screen.getByRole("button", { name: /Load more tasks/ }));
    await screen.findByText(/Showing 100 of 150 tasks/);

    await user.selectOptions(screen.getByLabelText("Milestone"), "51");
    await waitFor(() => expect(screen.getByText(/Showing 50 of 150 tasks/)).toBeInTheDocument());
    const last = taskUrls()[taskUrls().length - 1];
    expect(new URL(last, "http://localhost").searchParams.get("milestone_id")).toBe("51");
  });
});

describe("the reviews project filter", () => {
  it("lists the projects GET /projects returns, not only the ones on this page", async () => {
    mount(<ReviewsQueue />, "/reviews");
    await screen.findByRole("list", { name: /Review queue/ });

    const select = screen.getByLabelText("Project");
    await waitFor(() =>
      expect(within(select).getByRole("option", { name: "Parent Portal" })).toBeInTheDocument(),
    );
    // `Parent Portal` is on the queue's second row too; `Finance Rollup` is a
    // project with nothing waiting, which the old seen-on-this-page picker could
    // never offer.
    expect(urls.some((url) => new URL(url, "http://localhost").pathname.endsWith("/projects"))).toBe(true);
  });

  it("offers a project with no row in the loaded queue", async () => {
    projectsResponse = () =>
      json(
        200,
        envelope(
          projectList({
            items: [
              projectSummary({ id: 12, name: "Academy Platform" }),
              projectSummary({ id: 99, slug: "finance-rollup", name: "Finance Rollup" }),
            ],
          }),
        ),
      );
    reviewsResponse = () => json(200, envelope(reviewList({ items: [], total: 0, submitters: [], submitters_total: 0 })));
    mount(<ReviewsQueue />, "/reviews");
    await screen.findByText("Nothing is waiting for a decision.");

    const select = screen.getByLabelText("Project");
    await waitFor(() =>
      expect(within(select).getByRole("option", { name: "Finance Rollup" })).toBeInTheDocument(),
    );
  });

  it("still filters by the chosen project", async () => {
    const user = userEvent.setup();
    mount(<ReviewsQueue />, "/reviews");
    await screen.findByRole("list", { name: /Review queue/ });
    const select = screen.getByLabelText("Project");
    await waitFor(() => expect(within(select).getByRole("option", { name: "Parent Portal" })).toBeInTheDocument());

    await user.selectOptions(select, "18");
    await waitFor(() => {
      const last = urls.filter((url) => new URL(url, "http://localhost").pathname.endsWith("/reviews"));
      expect(new URL(last[last.length - 1], "http://localhost").searchParams.get("project_id")).toBe("18");
    });
  });

  it("keeps the queue usable when the project list is unavailable", async () => {
    projectsResponse = () => json(500, { detail: "nope" });
    mount(<ReviewsQueue />, "/reviews");
    expect(await screen.findByRole("list", { name: /Review queue/ })).toBeInTheDocument();
    const select = screen.getByLabelText("Project");
    expect(within(select).getByRole("option", { name: "All projects" })).toBeInTheDocument();
  });
});
