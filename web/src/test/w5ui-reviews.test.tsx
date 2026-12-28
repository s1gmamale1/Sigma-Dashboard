/**
 * W5 UI stage 3B — the Reviews queue.
 *
 * The queue is the one cross-project delivery screen and the one that is fully
 * usable on a phone, so what these pin is:
 *
 * 1. **Every figure traces to a field.** The summary stats and the age-bucket
 *    chart are `summary.*` and `summary.age_buckets` — no derived trend, no
 *    per-project median (the API publishes one median for the whole queue).
 * 2. **Only the two filters the screen has.** Project and submitter, fixed
 *    oldest-first order, and a filter change starts again at offset 0.
 * 3. **The wait is compared with the queue's own median**, and says so.
 * 4. **Accept and reopen come from `allowed_actions`**, with the server's
 *    reason where it is something a person can act on.
 * 5. **390px is a supported width**, so the sheet carries the narrow layout
 *    and 44px touch targets rather than relying on the desktop one shrinking.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { ReviewsQueue } from "../components/delivery/reviews";
import reviewsCss from "../components/delivery/reviews/reviews.css?raw";
import { serverAreas } from "./serverFixtures";
import { envelope, projectList, reviewList, taskActions, taskRefs } from "./deliveryFixtures";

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

interface Call { url: string; method: string; headers: Headers; body: string | null }

let calls: Call[] = [];
let reviewsResponse: (url: string) => Response;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ url, method, headers: new Headers(init?.headers as HeadersInit), body: typeof init?.body === "string" ? init.body : null });
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (url.includes("/reviews")) return reviewsResponse(url);
  /* Stage 5: the project filter is `GET /projects`, not the projects the loaded
     queue pages happened to name. Left unregistered it answered 404, and a
     denial on one delivery read conceals the whole area — this queue with it. */
  if (new URL(url, "http://localhost").pathname.endsWith("/projects")) return json(200, envelope(projectList()));
  if (method !== "GET") return json(200, envelope(taskRefs()), { ETag: '"7"' });
  return json(404, { detail: "Not found" });
});

beforeEach(() => {
  calls = [];
  reviewsResponse = () => json(200, envelope(reviewList()));
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={["/reviews"]}>
          <ReviewsQueue />
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

/** `Array.prototype.at` is past this project's TS lib target, so: the last row. */
function lastOf<T>(rows: readonly T[]): T | undefined {
  return rows.length === 0 ? undefined : rows[rows.length - 1];
}

function queueCalls() {
  return calls.filter((call) => call.method === "GET" && call.url.includes("/reviews"));
}

describe("the reviews queue", () => {
  it("shows the server's summary and its age buckets, and nothing it did not send", async () => {
    mount();
    expect(await screen.findByText("Weekly summary export")).toBeInTheDocument();

    /* Each KPI tile is now a figure node over its label node rather than one
       string, so the assertion reads the tile the label belongs to. The tile's
       own text is still the whole sentence. */
    const summary = screen.getByRole("region", { name: "Queue summary" });
    const tile = (label: string) => within(summary).getByText(label).closest("p");
    expect(tile("in review")).toHaveTextContent("2 in review");
    expect(tile("projects")).toHaveTextContent("2 projects");
    expect(tile("weight")).toHaveTextContent("26 weight");

    // The chart is the four buckets the server sent, each readable as text too.
    const chart = screen.getByRole("img", { name: /Queue age/ });
    expect(chart).toHaveAttribute("aria-label", expect.stringContaining("1 to 3 days: 1"));
    expect(screen.getByText("Over 7 days")).toBeInTheDocument();

    // No per-project median: the API publishes one figure for the whole queue.
    expect(screen.queryByText(/median for Academy Platform/i)).toBeNull();
  });

  it("filters by project and by submitter, and starts again at the first page", async () => {
    const user = userEvent.setup();
    reviewsResponse = () => json(200, envelope(reviewList({ total: 120 })));
    mount();
    await screen.findByText("Weekly summary export");

    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(lastOf(queueCalls())?.url).toContain("offset=50"));

    await user.selectOptions(screen.getByLabelText("Project"), "18");
    await waitFor(() => expect(lastOf(queueCalls())?.url).toContain("project_id=18"));
    expect(lastOf(queueCalls())?.url).not.toContain("offset=50");

    await user.selectOptions(screen.getByLabelText("Submitter"), "7");
    await waitFor(() => expect(lastOf(queueCalls())?.url).toContain("submitted_by_user_id=7"));

    // The two filters the screen has, and no third.
    expect(screen.queryByLabelText("Assignee")).toBeNull();
    expect(screen.queryByLabelText(/Sort/)).toBeNull();
  });

  it("opens a queue row in the detail panel and compares its wait with the queue median", async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText("Weekly summary export");

    await user.click(screen.getByRole("button", { name: /Weekly summary export/ }));
    const panel = screen.getByRole("region", { name: "Selected review" });
    expect(within(panel).getByRole("heading", { name: "Weekly summary export" })).toBeInTheDocument();
    expect(within(panel).getByText("Academy Platform")).toBeInTheDocument();
    expect(within(panel).getByText(/Davron Saidov/)).toBeInTheDocument();
    // The wait itself is measured from `waiting_since`; what is pinned here is
    // that it is stated *against the queue's own median*, never alone.
    expect(within(panel).getByText(/queue median/)).toBeInTheDocument();
  });

  it("takes accept and reopen from the row's own allowed_actions", async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText("Guardian login");

    await user.click(screen.getByRole("button", { name: /Guardian login/ }));
    const panel = screen.getByRole("region", { name: "Selected review" });
    const accept = within(panel).getByRole("button", { name: /Accept/ });
    expect(accept).toHaveAttribute("aria-disabled", "true");
    expect(accept).toHaveTextContent("You cannot accept work you submitted yourself");
  });

  it("accepts from the panel with If-Match and a request key, then refetches", async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText("Weekly summary export");

    await user.click(screen.getByRole("button", { name: /Weekly summary export/ }));
    const panel = screen.getByRole("region", { name: "Selected review" });
    await user.click(within(panel).getByRole("button", { name: /Accept/ }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    await waitFor(() => expect(calls.some((call) => call.url.includes("/accept"))).toBe(true));
    const post = calls.find((call) => call.url.includes("/accept")) as Call;
    expect(post.url).toContain("/projects/12/tasks/303/accept");
    expect(post.headers.get("if-match")).toBe('"6"');
    expect(post.headers.get("idempotency-key")).toBeTruthy();
    // A write response carries no allowed_actions, so the queue is re-read.
    await waitFor(() => expect(queueCalls().length).toBeGreaterThan(1));
  });

  it("hides the whole decision block when the row carries no authorized action", async () => {
    const user = userEvent.setup();
    reviewsResponse = () =>
      json(
        200,
        envelope(
          reviewList({
            items: [
              {
                project: { id: 12, slug: "academy-platform", name: "Academy Platform" },
                task: taskRefs({
                  id: 303,
                  title: "Weekly summary export",
                  allowed_actions: taskActions({
                    "task.accept": { authorized: false, eligible: false, reason: null },
                    "task.reopen": { authorized: false, eligible: false, reason: null },
                  }),
                }),
                waiting_since: "2026-12-22T09:30:00Z",
              },
            ],
          }),
        ),
      );
    mount();
    await screen.findByText("Weekly summary export");
    await user.click(screen.getByRole("button", { name: /Weekly summary export/ }));

    const panel = screen.getByRole("region", { name: "Selected review" });
    expect(within(panel).queryByRole("button", { name: /Accept/ })).toBeNull();
    expect(within(panel).queryByRole("button", { name: /Reopen/ })).toBeNull();
  });

  it("says the queue is empty rather than showing an empty chart", async () => {
    reviewsResponse = () =>
      json(
        200,
        envelope(
          reviewList({
            items: [],
            total: 0,
            submitters: [],
            submitters_total: 0,
            summary: {
              project_count: 0,
              total_weight: 0,
              reopened_count: 0,
              self_submitted_count: 0,
              oldest_submitted_at: null,
              median_wait_seconds: null,
              age_buckets: [
                { key: "under_1d", count: 0, min_seconds: 0, max_seconds: 86_400 },
                { key: "1d_to_3d", count: 0, min_seconds: 86_400, max_seconds: 259_200 },
                { key: "3d_to_7d", count: 0, min_seconds: 259_200, max_seconds: 604_800 },
                { key: "over_7d", count: 0, min_seconds: 604_800, max_seconds: null },
              ],
            },
          }),
        ),
      );
    mount();
    expect(await screen.findByText("Nothing is waiting for a decision.")).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /Queue age/ })).toBeNull();
  });

  it("carries the 390px layout and 44px targets in its own sheet", () => {
    // jsdom cannot evaluate a media query against a viewport, so the narrow
    // layout is pinned where it lives: one column below the shell breakpoint,
    // and controls big enough to hit.
    expect(reviewsCss).toContain("max-width: 860px");
    expect(reviewsCss).toContain("min-height: 44px");
    expect(reviewsCss).toContain("grid-template-columns: 1fr");
    // Nothing may widen the page: every queue cell wraps its own long strings.
    expect(reviewsCss).toContain("overflow-wrap: anywhere");
  });
});
