/**
 * W6 follow-up 2 — the Reviews queue's unavailable state had no way out.
 *
 * Every projects screen renders its read through `ScreenState`, which carries a
 * Retry: a read that fails otherwise takes every recovery control on the screen
 * with it, and the only way back is a browser reload. The Reviews queue does not
 * use `ScreenState` — it renders its own three paragraphs — and so said "The
 * queue is unavailable right now." and offered nothing. On the one delivery
 * screen that is fully usable from a phone, that is a dead end.
 *
 * What these pin:
 *
 * 1. A failed queue read offers a Retry, it is reachable and operable from the
 *    keyboard, and pressing it really re-asks the queue.
 * 2. While that ask is out the control stays mounted — it is the element the
 *    keyboard is on — and refuses a second press rather than sending two.
 * 3. When the rows finally arrive, the focus the control was holding parks on
 *    the live region rather than falling to `<body>`.
 * 4. A *concealed* queue offers nothing: a 403/404 is the server's answer, not
 *    an outage, and re-asking it would be a refused read on a loop.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { ReviewsQueue } from "../components/delivery/reviews";
import { serverAreas } from "./serverFixtures";
import { envelope, projectList, reviewList } from "./deliveryFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const UNAVAILABLE = { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Service unavailable." } };
const REFUSED = { data: null, meta: {}, error: { code: "NOT_FOUND", message: "Not found." } };

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Call { path: string; method: string }

let calls: Call[] = [];
let reviewsResponse: () => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  const path = new URL(url, "http://localhost").pathname;
  calls.push({ path, method });
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (path.endsWith("/reviews")) return reviewsResponse();
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return json(404, { detail: "Not found" });
});

beforeEach(() => {
  calls = [];
  reviewsResponse = () => json(503, UNAVAILABLE);
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => vi.unstubAllGlobals());

/** A read nobody has answered yet — the retry, still in flight. */
function heldRead() {
  let release!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => { release = resolve; });
  reviewsResponse = () => promise;
  return { release };
}

function queueGets() {
  return calls.filter((call) => call.method === "GET" && call.path.endsWith("/reviews"));
}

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

describe("the Reviews queue when its read fails", () => {
  it("offers a Retry that the keyboard can reach and that re-asks the queue", async () => {
    const user = userEvent.setup();
    mount();

    expect(await screen.findByText("The queue is unavailable right now.")).toBeInTheDocument();
    const control = await screen.findByRole("button", { name: "Retry" });
    await waitFor(() => expect(queueGets()).toHaveLength(1));

    // Reachable and operable from the keyboard: a real button, focusable, and
    // activated by Enter the way the browser activates one.
    control.focus();
    expect(document.activeElement).toBe(control);
    const held = heldRead();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(queueGets()).toHaveLength(2));

    // The ask is out, and the control is still under the keyboard — refusing a
    // second press rather than being taken away mid-press or sending twice.
    const retrying = screen.getByRole("button", { name: "Retry" });
    expect(retrying).toHaveAttribute("aria-disabled", "true");
    expect(document.activeElement).toBe(retrying);
    await user.keyboard("{Enter}");
    expect(queueGets()).toHaveLength(2);

    // And this time the queue answers.
    held.release(json(200, envelope(reviewList())));
    expect(await screen.findByText("Weekly summary export")).toBeInTheDocument();
    expect(screen.queryByText("The queue is unavailable right now.")).toBeNull();
    // The control went with the error it belonged to; the focus it was holding
    // did not fall out of the page.
    expect(document.activeElement).not.toBe(document.body);
  });

  it("offers nothing to press when the queue is concealed rather than unavailable", async () => {
    reviewsResponse = () => json(404, REFUSED);
    mount();

    expect(await screen.findByText("The queue is unavailable right now.")).toBeInTheDocument();
    await waitFor(() => expect(queueGets()).toHaveLength(1));
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});
