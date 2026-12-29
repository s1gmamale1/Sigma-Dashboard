/**
 * W5 UI — the QA gate's micro-round findings, each pinned by a test that fails
 * against the build it was found in.
 *
 * 1. **[Important] A refetched version authorized stale fields.** An edit
 *    dialog seeded its fields once, when it opened, but read `If-Match` off the
 *    live record as the request went out. A tab switch runs `revalidateFront`,
 *    which refetches — so the version advanced under fields nobody had re-read,
 *    and Save answered `200 OK` over a concurrent editor's change where 412 was
 *    the correct answer. The draft now pins the version it opened on, and only
 *    an explicit reload moves the two together.
 * 2. **[Minor] The compact board filter row overflowed 390px.** `work.css` had
 *    no `@media (max-width: 860px)` rule for its filter grid, so a `<select>`
 *    sized to its longest milestone title pushed the page 6px past 390, 36px
 *    past 360 and 77px past 320.
 * 3. **[Minor] The decision dialogs discarded the server's 422.** `fields` was
 *    parsed and then dropped, so a refusal that named the note said only "could
 *    not be saved"; and the note had no `maxLength`, so 2,001 characters could
 *    be typed into a request the route refuses.
 * 4. **[Minor] A drained page stated `51–50 of 50`.** Accepting the last review
 *    on page 2 left `offset` at 50 against a total of 50, so the queue rendered
 *    an empty answer as "nothing is waiting" under a range in the wrong order.
 *
 * A press is deliberately *not* a draft, and the board move below holds that
 * line: a status change carries no copy of a server field, so the version it
 * acts on is the one the card is showing right now.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { AuthProvider } from "../lib/auth";
import { ProjectMilestones, ProjectPortfolio } from "../components/delivery/project";
import { ProjectEditDialog } from "../components/delivery/project/ProjectEditDialog";
import { AcceptDialog, Pagination, ReopenDialog, lastPageOffset } from "../components/delivery/shared";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { ReviewsQueue } from "../components/delivery/reviews";
import workCss from "../components/delivery/work/work.css?raw";
import reviewsCss from "../components/delivery/reviews/reviews.css?raw";
import { serverAreas } from "./serverFixtures";
import {
  envelope,
  activityList,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
  taskDetail,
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

/** A read with nothing in flight and nothing wrong — what bounds a draft's
    wait, where this file mounts a dialog with no read behind it at all. */
const SETTLED = { pending: false, failed: false, retry: () => {} };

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
/** The task record, the task list and the milestone list, each replaceable. */
let taskResponse: () => Response;
let tasksResponse: () => Response;
let milestonesResponse: () => Response;
let reviewsResponse: (url: string) => Response;
let projectsResponse: (url: string) => Response;
let writeResponse: (url: string, method: string) => Response;
let projectEtag: string;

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
  if (method !== "GET") return writeResponse(url, method);
  // Matched on the whole pathname: `/projects/12/tasks` is a prefix of its own
  // children, and a `url.includes` router answers a record with a list.
  const path = new URL(url, "http://localhost").pathname;
  if (path.includes("/reviews")) return reviewsResponse(url);
  if (/\/projects\/12\/tasks\/\d+$/.test(path)) return taskResponse();
  if (path.endsWith("/projects/12/tasks")) return tasksResponse();
  if (path.endsWith("/projects/12/milestones")) return milestonesResponse();
  if (path.endsWith("/projects/12/members")) return json(200, envelope(memberList()));
  if (path.endsWith("/projects/12/progress")) return json(200, envelope(progressOut()));
  if (path.endsWith("/projects/12/activity")) return json(200, envelope(activityList()));
  if (path.endsWith("/projects/12")) return json(200, envelope(projectDetail()), { ETag: projectEtag });
  if (path.endsWith("/platform/projects")) return projectsResponse(url);
  return json(404, { detail: "Not found" });
});

/** jsdom has no `matchMedia`; the read-only hook asks for one. */
function installMatchMedia(mobile = false) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: mobile && query.includes("860"),
    media: query,
    onchange: null,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    dispatchEvent: () => false,
  }));
}

beforeEach(() => {
  calls = [];
  taskResponse = () => json(200, envelope(taskDetail()), { ETag: '"6"' });
  tasksResponse = () => json(200, envelope(taskList()));
  milestonesResponse = () => json(200, envelope(milestoneList()));
  reviewsResponse = () => json(200, envelope(reviewList()));
  projectsResponse = () => json(200, envelope(projectList()));
  writeResponse = () => json(200, envelope(taskRefs()), { ETag: '"7"' });
  projectEtag = '"9"';
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia(false);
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

function writesTo(fragment: string, method: string): Call[] {
  return calls.filter((call) => call.method === method && call.url.includes(fragment));
}

function ifMatchOf(fragment: string, method: string, nth = 0): string | null {
  const call = writesTo(fragment, method)[nth];
  return call ? call.headers.get("If-Match") : null;
}

/** A refetch of everything the screen reads — what a tab return performs. */
async function backgroundRefetch(client: QueryClient) {
  await act(async () => {
    await client.refetchQueries();
  });
}

/** A 422 the way FastAPI sends one: `error.details.errors`, trimmed rows. */
function validationError(fields: Record<string, string>): ApiError {
  return new ApiError("The change could not be saved.", {
    status: 422,
    code: "validation_error",
    details: {
      errors: Object.entries(fields).map(([field, msg]) => ({
        type: "value_error",
        loc: ["body", field],
        msg,
      })),
    },
  });
}

/* -------------------------------------------------------------------------- */
/* 1. The draft writes under the version it opened on                          */
/* -------------------------------------------------------------------------- */

describe("an edit draft writes under the version it opened on (QA Important 1)", () => {
  async function openTaskEdit() {
    const mounted = mount(<TaskRecord projectId={12} taskId={301} />);
    await screen.findByRole("heading", { name: "Daily attendance marks" });
    fireEvent.click(screen.getByRole("button", { name: "Edit task" }));
    await screen.findByRole("form", { name: "Edit task" });
    return mounted;
  }

  it("sends the opening version from the task edit dialog after a background refetch", async () => {
    const { client } = await openTaskEdit();
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Daily attendance marks v2" } });

    // Somebody else saved a description change: the record is at 9 now, and
    // these fields were read at 6.
    taskResponse = () =>
      json(200, envelope(taskDetail({ version: 9, description: "Rewritten by somebody else." })), { ETag: '"9"' });
    await backgroundRefetch(client);
    await waitFor(() => expect(screen.getByRole("form", { name: "Edit task" })).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/tasks/301", "PATCH")).toHaveLength(1));

    // The version these fields were read at — so the server refuses with 412
    // rather than accepting a silent overwrite.
    expect(ifMatchOf("/tasks/301", "PATCH")).toBe('"6"');
    expect(JSON.parse(writesTo("/tasks/301", "PATCH")[0].body as string)).toMatchObject({
      title: "Daily attendance marks v2",
    });
  });

  it("keeps the typed fields and the pin together while the record moves", async () => {
    const { client } = await openTaskEdit();
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Mine" } });

    taskResponse = () => json(200, envelope(taskDetail({ version: 9, title: "Theirs" })), { ETag: '"9"' });
    await backgroundRefetch(client);

    // Neither half follows the refetch on its own: the typed value stays, and
    // the conflict is stated rather than resolved behind the person's back.
    await screen.findByText(/Someone else changed this record while this form was open/);
    expect(screen.getByLabelText("Title")).toHaveValue("Mine");
  });

  it("re-seeds the fields and re-pins the version together on reload", async () => {
    const { client } = await openTaskEdit();
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Mine" } });

    taskResponse = () => json(200, envelope(taskDetail({ version: 9, title: "Theirs" })), { ETag: '"9"' });
    await backgroundRefetch(client);
    fireEvent.click(await screen.findByRole("button", { name: "Load the latest version" }));

    // The record's own values, at the record's own version.
    await waitFor(() => expect(screen.getByLabelText("Title")).toHaveValue("Theirs"));
    expect(screen.queryByText(/Someone else changed this record/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/tasks/301", "PATCH")).toHaveLength(1));
    expect(ifMatchOf("/tasks/301", "PATCH")).toBe('"9"');
  });

  it("recovers from a 412 by reloading, then saves under the version the server named", async () => {
    const { client } = await openTaskEdit();
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Mine" } });

    // The refusal, and the newer record its refetch brings in.
    writeResponse = () =>
      json(412, { error: { code: "VERSION_CONFLICT", message: "Someone else changed this record first." } });
    taskResponse = () => json(200, envelope(taskDetail({ version: 9, title: "Theirs" })), { ETag: '"9"' });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/tasks/301", "PATCH")).toHaveLength(1));
    expect(ifMatchOf("/tasks/301", "PATCH")).toBe('"6"');

    await backgroundRefetch(client);
    fireEvent.click(await screen.findByRole("button", { name: "Load the latest version" }));
    await waitFor(() => expect(screen.getByLabelText("Title")).toHaveValue("Theirs"));

    writeResponse = () => json(200, envelope(taskRefs({ version: 10 })), { ETag: '"10"' });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Theirs, then mine" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(writesTo("/tasks/301", "PATCH")).toHaveLength(2));
    expect(ifMatchOf("/tasks/301", "PATCH", 1)).toBe('"9"');
  });

  it("sends the opening version from the milestone edit dialog after a background refetch", async () => {
    const { client } = mount(<ProjectMilestones projectId={12} />);
    const card = await screen.findByRole("article", { name: "Attendance rebuild" });
    fireEvent.click(within(card).getByRole("button", { name: "Edit" }));
    await screen.findByRole("dialog", { name: "Edit milestone" });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Attendance rebuild v2" } });

    const bumped = milestoneList();
    bumped.items[0] = { ...bumped.items[0], version: 5, description: "Rewritten by somebody else." };
    milestonesResponse = () => json(200, envelope(bumped));
    await backgroundRefetch(client);
    await screen.findByText(/Someone else changed this record while this form was open/);
    // The refetch moved neither half of the draft on its own.
    expect(screen.getByLabelText("Title")).toHaveValue("Attendance rebuild v2");

    fireEvent.click(screen.getByRole("button", { name: "Save milestone" }));
    await waitFor(() => expect(writesTo("/milestones/51", "PATCH")).toHaveLength(1));
    expect(ifMatchOf("/milestones/51", "PATCH")).toBe('"4"');
  });

  it("re-pins the milestone draft on reload", async () => {
    const { client } = mount(<ProjectMilestones projectId={12} />);
    const card = await screen.findByRole("article", { name: "Attendance rebuild" });
    fireEvent.click(within(card).getByRole("button", { name: "Edit" }));
    await screen.findByRole("dialog", { name: "Edit milestone" });

    const bumped = milestoneList();
    bumped.items[0] = { ...bumped.items[0], version: 5, title: "Attendance rebuild, renamed" };
    milestonesResponse = () => json(200, envelope(bumped));
    await backgroundRefetch(client);
    fireEvent.click(await screen.findByRole("button", { name: "Load the latest version" }));
    await waitFor(() => expect(screen.getByLabelText("Title")).toHaveValue("Attendance rebuild, renamed"));

    writeResponse = () => json(200, envelope(bumped.items[0]), { ETag: '"6"' });
    fireEvent.click(screen.getByRole("button", { name: "Save milestone" }));
    await waitFor(() => expect(writesTo("/milestones/51", "PATCH")).toHaveLength(1));
    expect(ifMatchOf("/milestones/51", "PATCH")).toBe('"5"');
  });

  it("sends the opening version from the project edit dialog after the record moves", async () => {
    const detail = projectDetail();
    const { rerender } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>
            {/* No read is mounted here, so there is nothing in flight to wait on. */}
            <ProjectEditDialog open project={detail} version={9} refresh={SETTLED} onClose={() => {}} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole("dialog", { name: "Edit project" });
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Academy Platform v2" } });

    // The shell re-read the record: a newer version, and somebody else's
    // description under this very form.
    const moved = projectDetail({ description: "Rewritten by somebody else." });
    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/12"]}>
            <ProjectEditDialog open project={moved} version={11} refresh={SETTLED} onClose={() => {}} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByText(/Someone else changed this record while this form was open/);
    expect(screen.getByLabelText("Project name")).toHaveValue("Academy Platform v2");

    writeResponse = () => json(200, envelope({ ...moved, version: 12 }), { ETag: '"12"' });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(writesTo("/projects/12", "PATCH")).toHaveLength(1));
    expect(ifMatchOf("/projects/12", "PATCH")).toBe('"9"');
  });

  it("still moves a board card under the version the card is showing", async () => {
    // A press carries no copy of a server field, so there is nothing a newer
    // record could overwrite — and pinning one would refuse every second move.
    const { client } = mount(<WorkBoard projectId={12} />);
    await screen.findByRole("region", { name: "Todo" });

    const moved = taskList();
    moved.items[0] = taskRefs({
      id: 301,
      status: "todo",
      committed: false,
      submitted_at: null,
      submitted_by: null,
      submitted_by_user_id: null,
      allowed_status_targets: ["in_progress"],
      version: 11,
    });
    tasksResponse = () => json(200, envelope(moved));
    await backgroundRefetch(client);

    const todo = await screen.findByRole("region", { name: "Todo" });
    fireEvent.click(within(todo).getAllByRole("button", { name: "Move to In progress" })[0]);
    await waitFor(() => expect(writesTo("/tasks/301", "PATCH")).toHaveLength(1));
    expect(ifMatchOf("/tasks/301", "PATCH")).toBe('"11"');
  });
});

/* -------------------------------------------------------------------------- */
/* 2. The compact board filter row                                             */
/* -------------------------------------------------------------------------- */

/** Every `@media (max-width: 860px)` block in one sheet, concatenated. */
function compactBlocks(css: string): string {
  let out = "";
  const marker = "@media (max-width: 860px)";
  for (let at = css.indexOf(marker); at !== -1; at = css.indexOf(marker, at + 1)) {
    let depth = 0;
    let start = -1;
    for (let i = css.indexOf("{", at); i < css.length; i += 1) {
      if (css[i] === "{") {
        if (depth === 0) start = i + 1;
        depth += 1;
      } else if (css[i] === "}") {
        depth -= 1;
        if (depth === 0) {
          out += `${css.slice(start, i)}\n`;
          break;
        }
      }
    }
  }
  return out;
}

/** The declarations one selector carries inside those blocks. */
function declarations(css: string, selector: string): string | null {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = new RegExp(`(?:^|[,{}\\n])\\s*${escaped}\\s*\\{([^}]*)\\}`).exec(compactBlocks(css));
  return match ? match[1] : null;
}

describe("the board filter row fits the compact shell (QA Minor 1)", () => {
  it("gives the board filters the single-column grid the reviews filters have", () => {
    const board = declarations(workCss, ".delivery-board__filters");
    expect(board).not.toBeNull();
    // One column, not a wrapped flex row whose `<select>` sizes to its longest
    // option — a long milestone title is what pushed the page past 390.
    expect(board).toContain("display: grid");
    expect(board).toContain("grid-template-columns: minmax(0, 1fr)");
    // The same shape reviews.css already carries, so the two cannot drift.
    const reviews = declarations(reviewsCss, ".delivery-reviews__filters");
    expect(reviews).toContain("display: grid");
    expect(reviews).toContain("grid-template-columns: minmax(0, 1fr)");
  });

  it("floors the column and the control at zero so the select can shrink", () => {
    // A `1fr` track and a flex item both keep a min-content floor, and a
    // `<select>`'s min-content is its longest option: that floor *is* the
    // overflow, so it has to be taken off the label and the field, not tuned.
    for (const [css, label, field] of [
      [workCss, ".delivery-board__filters label", ".delivery-board__filters .field"],
      [reviewsCss, ".delivery-reviews__filters label", ".delivery-reviews__filters .field"],
    ] as const) {
      expect(declarations(css, label)).toContain("min-inline-size: 0");
      const control = declarations(css, field);
      expect(control).toContain("min-inline-size: 0");
      expect(control).toContain("max-inline-size: 100%");
    }
  });
});

/* -------------------------------------------------------------------------- */
/* 3. The decision dialogs state the server's 422                              */
/* -------------------------------------------------------------------------- */

describe("the decision dialogs state the server's 422 (QA Minor 2)", () => {
  const noop = async () => false;

  it("shows the note's own message against the note, and marks the field", async () => {
    render(
      <AcceptDialog
        open
        taskTitle="Weekly summary export"
        onClose={() => {}}
        onConfirm={noop}
        pending={false}
        error={validationError({ note: "Ensure this value has at most 2000 characters." })}
      />,
    );

    const note = screen.getByLabelText("Note (optional)");
    expect(note).toHaveAttribute("aria-invalid", "true");
    const message = screen.getByText("Ensure this value has at most 2000 characters.");
    expect(message).toBeInTheDocument();
    // Named by the field, so a screen reader reaches it from the control.
    expect(note.getAttribute("aria-describedby")?.split(" ")).toContain(message.id);
  });

  it("prints every other field the server named rather than dropping it", () => {
    render(
      <AcceptDialog
        open
        taskTitle="Weekly summary export"
        onClose={() => {}}
        onConfirm={noop}
        pending={false}
        error={validationError({ note: "Too long.", task_id: "Unknown task." })}
      />,
    );

    // The one field with a control is shown once, beside it; the rest are
    // listed, because a parsed message that is then discarded is a refusal the
    // person cannot act on.
    expect(screen.getByText(/task_id: Unknown task\./)).toBeInTheDocument();
    expect(screen.getAllByText(/Too long\./)).toHaveLength(1);
  });

  it("caps the acceptance note at the server's own 2,000 characters", () => {
    render(
      <AcceptDialog
        open
        taskTitle="Weekly summary export"
        onClose={() => {}}
        onConfirm={noop}
        pending={false}
        error={null}
      />,
    );

    const note = screen.getByLabelText("Note (optional)");
    expect(note).toHaveAttribute("maxlength", "2000");
    // Stated rather than enforced silently.
    expect(screen.getByText("0 of 2000 characters.")).toBeInTheDocument();
  });

  it("shows the reason's own message against the reason in the reopen dialog", () => {
    render(
      <ReopenDialog
        open
        taskTitle="Weekly summary export"
        onClose={() => {}}
        onConfirm={noop}
        pending={false}
        error={validationError({ reason: "This field is required." })}
      />,
    );

    const reason = screen.getByLabelText("Reason");
    expect(reason).toHaveAttribute("aria-invalid", "true");
    const message = screen.getByText("This field is required.");
    expect(reason.getAttribute("aria-describedby")?.split(" ")).toContain(message.id);
  });
});

/* -------------------------------------------------------------------------- */
/* 4. A drained page states no range in the wrong order                        */
/* -------------------------------------------------------------------------- */

describe("a drained page names no rows it does not have (QA Minor 3)", () => {
  it("never renders a range whose start is past its end", () => {
    render(
      <Pagination label="Reviews" offset={50} limit={50} total={50} onOffsetChange={() => {}} />,
    );

    expect(screen.queryByText("51–50 of 50")).toBeNull();
    expect(screen.getByText("0 of 50")).toBeInTheDocument();
  });

  it("names the last page that has rows", () => {
    expect(lastPageOffset(0, 50)).toBe(0);
    expect(lastPageOffset(1, 50)).toBe(0);
    expect(lastPageOffset(50, 50)).toBe(0);
    expect(lastPageOffset(51, 50)).toBe(50);
    expect(lastPageOffset(100, 50)).toBe(50);
    expect(lastPageOffset(101, 50)).toBe(100);
  });

  it("steps the reviews queue back to page 1 without claiming the queue is empty", async () => {
    // A total of 51, so the queue offers a second page at all.
    reviewsResponse = () => json(200, envelope(reviewList({ total: 51 })));
    mount(<ReviewsQueue />);
    await screen.findByText("1–50 of 51");

    /** Anything the queue ever says about being empty, as it is added. */
    const claims: string[] = [];
    const watcher = new MutationObserver((records) => {
      for (const record of records) {
        for (const node of Array.from(record.addedNodes)) {
          const text = node.textContent ?? "";
          if (text.includes("Nothing is waiting for a decision")) claims.push("empty");
          if (/\b51–50\b/.test(text)) claims.push("range");
        }
      }
    });
    watcher.observe(document.body, { childList: true, subtree: true });

    try {
      // The last review on page 2 was accepted somewhere else: the page the
      // queue is on drained, and every remaining row is on page 1.
      reviewsResponse = (url) =>
        url.includes("offset=50")
          ? json(200, envelope(reviewList({ items: [], total: 50 })))
          : json(200, envelope(reviewList({ total: 50 })));
      fireEvent.click(screen.getByRole("button", { name: "Next" }));

      // Back on the last page that has rows. Fifty of fifty is one page, so the
      // control retires rather than naming a second one.
      await waitFor(() => expect(screen.queryByRole("navigation", { name: "Reviews pages" })).toBeNull());
      expect(screen.getAllByRole("listitem").length).toBeGreaterThan(0);
      expect(screen.queryByText(/Nothing is waiting for a decision/)).toBeNull();
    } finally {
      watcher.disconnect();
    }

    expect(claims).toEqual([]);
  });

  it("steps the portfolio back rather than calling a drained page an empty portfolio", async () => {
    // The same drain: a project archived out of the filter while somebody is on
    // the last page. Twenty-one projects, page size twenty.
    projectsResponse = () => json(200, envelope(projectList({ total: 21 })));
    mount(<ProjectPortfolio />);
    await screen.findByText("1–20 of 21");

    projectsResponse = (url) =>
      url.includes("offset=20")
        ? json(200, envelope(projectList({ items: [], total: 20 })))
        : json(200, envelope(projectList({ total: 20 })));
    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    // The drained page, then the step back to the last page that has rows.
    const asked = () =>
      calls.filter((call) => call.method === "GET" && call.url.includes("/platform/projects?")).map((call) => call.url);
    await waitFor(() => expect(asked().some((url) => url.includes("offset=20"))).toBe(true));
    await waitFor(() => {
      expect(screen.queryByText("Loading records…")).toBeNull();
      expect(screen.getAllByRole("listitem").length).toBeGreaterThan(0);
    });
    // A drained page is never called an empty portfolio, and never named by a
    // range in the wrong order.
    expect(screen.queryByText("No projects to show.")).toBeNull();
    expect(screen.queryByText("21–20 of 20")).toBeNull();
  });
});
