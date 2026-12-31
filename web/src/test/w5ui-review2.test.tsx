/**
 * W5 UI — the second independent review's Important findings, each one pinned.
 *
 * Every test here failed before the fix it names and passes after it.
 *
 * 1. The long scope summaries on the project overview inherit `.chip`'s
 *    `white-space: nowrap`, which is what put 420px of content in a 390px
 *    viewport. They are sentences, not status words, so they wrap.
 * 2. A refused write over one project's task leaves the **cross-project queue**
 *    showing that same task — title, description and a live Accept — because
 *    the project-scoped burial deliberately skips `reviews`. The queue row
 *    embeds the refused record, so it is buried with it.
 *
 *    Overturned for the **404**, which is the only status a write refused for
 *    want of authority is given (`docs/authz-matrix.md`, confirmed by
 *    Leonardo): burying on it emptied the whole cross-project queue — every
 *    other project's rows with it — and said nothing at all about the press,
 *    which is what Raphael's live check measured. A write's 404 now keeps the
 *    screen, names the failure in the shell's notice with nothing to press, and
 *    re-reads the record; it is the *re-read* that takes the decision off the
 *    row. A 401 and the password-change 403 still bury.
 * 3. An open decision dialog is gated on the row *existing*, never on the row
 *    still offering the decision: a refetch that withdrew `task.accept` left the
 *    dialog open and still submitting.
 * 4. The mobile read-only gate covers the retry control of a failed write as
 *    well as the control that started it: "Try again" is a write.
 * 5. A card the keyboard is on must not strand it — a submit moves the card out
 *    of its column exactly as a move does — and a retry in flight keeps its own
 *    button mounted rather than deleting the element that is focused.
 * 6. A retry that succeeds is the same outcome as a first attempt that
 *    succeeded, so the scope dialog closes and empties on it.
 */
/* The sheets, injected in the order the app injects them: `main.tsx` imports
   `app.css` before any screen's own sheet, and jsdom resolves a tie by
   injection order alone — it does not sort the cascade by specificity, so a
   screen sheet imported first here would lose to `.chip` even though it wins in
   every browser. Imported above the components for that reason only. */
import "../design/app.css";
import "../components/delivery/project/project.css";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { ReviewsQueue } from "../components/delivery/reviews";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { useProject } from "../lib/deliveryApi";
import { serverAreas } from "./serverFixtures";
import {
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
  taskActions,
  taskDetail,
  taskList,
  taskRefs,
  ineligible,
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
let tasksResponse: () => Response;
let taskResponse: () => Response;
let reviewsResponse: () => Response;
/** What the next write answers. A promise, so a test can hold one in flight. */
let writeResponse: () => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  const path = new URL(url, "http://localhost").pathname;
  calls.push({
    url,
    method,
    headers: new Headers(init?.headers as HeadersInit),
    body: typeof init?.body === "string" ? init.body : null,
  });
  if (path.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return writeResponse();
  if (path.endsWith("/reviews")) return reviewsResponse();
  if (path.includes("/projects/12/tasks/")) return taskResponse();
  if (path.endsWith("/projects/12/tasks")) return tasksResponse();
  if (path.endsWith("/projects/12/milestones")) return json(200, envelope(milestoneList()));
  if (path.endsWith("/projects/12/members")) return json(200, envelope(memberList()));
  if (path.endsWith("/projects/12/progress")) return json(200, envelope(progressOut()));
  if (path.endsWith("/projects/12")) return json(200, envelope(projectDetail()));
  if (path.endsWith("/projects/18")) return json(200, envelope(projectDetail({ id: 18, name: "Parent Portal" })));
  if (path.endsWith("/projects")) return json(200, envelope(projectList()));
  return json(404, { detail: "Not found" });
});

/**
 * A `matchMedia` whose answer can change, with the listeners the shell hook
 * registers — the fixed stub elsewhere cannot express "the shell became mobile
 * while this was open", which is the whole of finding 4.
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
  tasksResponse = () => json(200, envelope(taskList()));
  taskResponse = () => json(200, envelope(taskDetail()), { ETag: '"6"' });
  reviewsResponse = () => json(200, envelope(reviewList()));
  writeResponse = () => json(200, envelope(taskRefs()), { ETag: '"7"' });
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia();
});
afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12/work"]}>{node}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

/** Every cache key the burial has written its sentinel over. */
function concealedKeys(client: QueryClient): readonly unknown[][] {
  return client
    .getQueryCache()
    .getAll()
    .filter((entry) => (entry.state.data as { w3Concealed?: unknown } | undefined)?.w3Concealed === true)
    .map((entry) => [...entry.queryKey]);
}

function writeCalls() {
  return calls.filter((call) => call.method !== "GET");
}

/* -------------------------------------------------------------------------- */
/* 1. The overview summaries wrap                                              */
/* -------------------------------------------------------------------------- */

describe("the overview's scope summaries (Important 1)", () => {
  it("wrap inside the card instead of running past a 390px viewport", () => {
    render(
      <ul className="delivery-overview__chips">
        <li className="chip chip--open">7 scope changes · 70 added · 30 removed · 2 re-weighted</li>
      </ul>,
    );
    const chip = screen.getByText(/7 scope changes/);
    // `.chip` is `white-space: nowrap` — right for a one-word status, and what
    // put 420px of content in a 390px viewport here.
    expect(getComputedStyle(chip).whiteSpace).toBe("normal");
  });

  it("leaves an ordinary status chip unwrapped", () => {
    render(<p className="chip chip--ok">Complete</p>);
    expect(getComputedStyle(screen.getByText("Complete")).whiteSpace).toBe("nowrap");
  });
});

/* -------------------------------------------------------------------------- */
/* 2 and 3. The reviews queue                                                  */
/* -------------------------------------------------------------------------- */

/** Project 18's own record beside the queue: what may *not* be buried with it. */
function OtherProject() {
  const project = useProject(18);
  return <p>{project.denied ? "18 refused" : project.data ? `18: ${project.data.name}` : "18 loading"}</p>;
}

async function openAcceptFromQueue(user: ReturnType<typeof userEvent.setup>) {
  // By role: the title is on the queue row *and* on the detail panel beside it,
  // so a text query is ambiguous as soon as a row is selected.
  await user.click(await screen.findByRole("button", { name: /Weekly summary export/ }));
  const panel = screen.getByRole("region", { name: "Selected review" });
  await user.click(within(panel).getByRole("button", { name: "Accept" }));
  return screen.getByRole("dialog");
}

describe("a refused write against a queue row (Important 2)", () => {
  /**
   * The rule that replaced the burial, end to end on the queue.
   *
   * The press is refused with the generic 404 and the re-read it sets off
   * answers with the same row carrying no `task.accept` — which is exactly what
   * the server does, since the refusal and the withdrawal are the same fact. So
   * the queue is not emptied (nothing of any project is), the row is still
   * readable, the decision is gone from it, and the failure is named once, in
   * the shell, with nothing to press.
   */
  it("keeps every project's rows and lets the re-read take the decision away", async () => {
    const user = userEvent.setup();
    const { client } = mount(
      <>
        <OutlivedWriteNotices />
        <ReviewsQueue />
        <OtherProject />
      </>,
    );
    await screen.findByText("18: Parent Portal");
    const dialog = await openAcceptFromQueue(user);

    writeResponse = () => json(404, { detail: "You may not do that." });
    // The server refuses the write and, on the next read, no longer offers it.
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
                  allowed_actions: taskActions({ "task.accept": unauthorized() }),
                }),
                waiting_since: "2026-12-22T09:30:00Z",
              },
            ],
          }),
        ),
      );
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    // Named once, where it survives the control the re-read is about to remove.
    const named = await screen.findByText("Weekly summary export", { selector: ".outlived__record" });
    const item = named.closest(".outlived__item") as HTMLElement;
    expect(item).toHaveTextContent("You may not do that.");
    expect(within(item).queryByRole("button", { name: "Try again" })).toBeNull();

    // The re-read answers, and *that* is what takes the decision away.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Accept" })).toBeNull(),
    );
    // Nothing was buried — not this project's reads, not the cross-project
    // queue, and not another project's record beside it.
    expect(concealedKeys(client)).toEqual([]);
    expect(screen.getByText("18: Parent Portal")).toBeInTheDocument();
    // The row the refusal was about is still on screen, read-only now.
    expect(screen.getAllByText("Weekly summary export").length).toBeGreaterThan(0);
  });
});

describe("an open decision dialog (Important 3)", () => {
  it("closes when a refetch withdraws the action's authorization", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ReviewsQueue />);
    await openAcceptFromQueue(user);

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
                  allowed_actions: taskActions({ "task.accept": unauthorized() }),
                }),
                waiting_since: "2026-12-22T09:30:00Z",
              },
            ],
          }),
        ),
      );
    await act(async () => {
      await client.refetchQueries();
    });

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });

  it("closes when a refetch makes the action ineligible", async () => {
    const user = userEvent.setup();
    const { client } = mount(<ReviewsQueue />);
    await openAcceptFromQueue(user);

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
                    "task.accept": ineligible("SELF_ACCEPTANCE_FORBIDDEN"),
                  }),
                }),
                waiting_since: "2026-12-22T09:30:00Z",
              },
            ],
          }),
        ),
      );
    await act(async () => {
      await client.refetchQueries();
    });

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writeCalls()).toHaveLength(0);
  });
});

/* -------------------------------------------------------------------------- */
/* 4, 5 and 6. The board and the task record                                   */
/* -------------------------------------------------------------------------- */

/** The board, with task 301's move failed and its retry control on screen. */
async function failedMove(user: ReturnType<typeof userEvent.setup>) {
  const mounted = mount(<WorkBoard projectId={12} />);
  await screen.findByText("Daily attendance marks");
  writeResponse = () => json(503, { detail: "Service unavailable" });
  const card = document.querySelector<HTMLElement>('[data-task-card="301"]');
  await user.click(within(card as HTMLElement).getByRole("button", { name: "Move to In progress" }));
  await screen.findByRole("button", { name: "Try again" });
  return mounted;
}

describe("the mobile read-only gate (Important 4)", () => {
  it("takes the retry control of a failed write with it", async () => {
    const user = userEvent.setup();
    await failedMove(user);
    const before = writeCalls().length;

    setNarrow(true);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeNull());
    // Not merely hidden: there is no control, so there is no second write.
    expect(writeCalls()).toHaveLength(before);
  });
});

describe("keyboard focus across a card transition (Important 5)", () => {
  it("follows a submitted card into its new column", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={12} />);
    await screen.findByText("Daily attendance marks");

    // The submit moves 301 out of Todo, which unmounts the button pressed.
    tasksResponse = () =>
      json(
        200,
        envelope(
          taskList({
            items: taskList().items.map((task) =>
              task.id === 301 ? taskRefs({ ...task, status: "in_review" }) : task,
            ),
          }),
        ),
      );
    const card = document.querySelector<HTMLElement>('[data-task-card="301"]');
    await user.click(within(card as HTMLElement).getByRole("button", { name: "Submit for review" }));

    await waitFor(() => {
      const moved = document.querySelector('[data-task-card="301"]');
      expect(moved?.contains(document.activeElement)).toBe(true);
    });
  });

  it("keeps the retry control mounted and focused while its retry runs", async () => {
    const user = userEvent.setup();
    await failedMove(user);

    // The retry is held in flight: what the fix is about is the moment between
    // pressing Try again and the server answering, where clearing the error
    // deleted the focused button.
    let release: (value: Response) => void = () => {};
    writeResponse = () => new Promise<Response>((resolve) => { release = resolve; });
    const retry = screen.getByRole("button", { name: "Try again" });
    await user.click(retry);

    expect(retry.isConnected).toBe(true);
    expect(document.activeElement).toBe(retry);
    expect(retry).toHaveAttribute("aria-disabled", "true");
    // The handler refuses the repeat rather than the attribute doing it.
    await user.click(retry);
    expect(writeCalls()).toHaveLength(2);

    await act(async () => {
      release(json(200, envelope(taskRefs()), { ETag: '"7"' }));
    });
  });
});

describe("a scope retry that succeeds (Important 6)", () => {
  it("closes and empties the dialog exactly as the first attempt would have", async () => {
    const user = userEvent.setup();
    mount(<TaskRecord projectId={12} taskId={301} />);
    await screen.findByRole("heading", { name: "Daily attendance marks" });

    await user.click(screen.getByRole("button", { name: /Take out of scope/ }));
    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByLabelText("Reason"), "Replanned for January.");

    writeResponse = () => json(503, { detail: "Service unavailable" });
    await user.click(within(dialog).getByRole("button", { name: /^Take out of scope/ }));
    const retry = await within(dialog).findByRole("button", { name: "Try again" });

    writeResponse = () => json(200, envelope(taskRefs()), { ETag: '"7"' });
    await user.click(retry);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // Reopened, the reason is not still sitting there from the intent that
    // already landed.
    await user.click(screen.getByRole("button", { name: /Take out of scope/ }));
    expect(within(screen.getByRole("dialog")).getByLabelText("Reason")).toHaveValue("");
  });
});
