/**
 * W6 UI — write identity, review round 5.
 *
 * One finding, on the two surfaces the previous round did not reach: **a work
 * decision's failure disappeared the moment its dialog closed by itself.**
 *
 * The board (G8) and the task record (G9) each own an Accept and a Reopen, and
 * the only place either outcome was ever said was the dialog it was pressed in.
 * That dialog closes on things which are not the person reading its sentence:
 * `useCloseWhenReadOnly` closes it when the window narrows past the compact
 * breakpoint, and the live-authority gate (`decidable` on the board,
 * `live.accept`/`live.reopen` on the record) closes it the moment a refetch
 * withdraws the action — which is exactly what a refusal of that action tends to
 * cause. Closing leaves the hook's identity member `null`, which is read as
 * *unchanged* on purpose, so the failure was not routed to the shell's outlived
 * notice either: it was filed, and drawn nowhere.
 *
 * Both surfaces now carry the shared `WriteNoticeList` — the same component
 * `ScopeEditor` (G5) and the reviews queue (G10) were given in round 4 — which
 * names the row each outcome is about, offers a re-send only while that row's
 * own action is still live and the shell still draws write controls, and is
 * excluded while the dialog that owns it is open so nothing is said twice.
 *
 * Every test here was run against `2373e09` with the fixed source restored from
 * that commit; which ones were red there, and which are forward guards, is in
 * the round's receipt.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here, and `matchMedia`
 * below is the hook's answer rather than a measured viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { TaskRecord, WorkBoard } from "../components/delivery/work";
import { serverAreas } from "./serverFixtures";
import {
  envelope,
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

const PROJECT = 12;
/** The card both board cases decide on: `in_review`, with both decisions live. */
const CARD = 303;
const CARD_TITLE = "Weekly summary export";
/** What the board's notice calls that card — the project *and* the row. */
const CARD_LABEL = "Academy Platform — Weekly summary export";
/** The task the record cases are of. */
const TASK = 301;
const TASK_TITLE = "Daily attendance marks";

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** A write this test settles by hand, which is what "in flight" means here. */
function deferred<T>() {
  let settle!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

/** A 5xx: not a refusal, so the burial leaves the screen alone and the outcome stands. */
function busy() {
  return json(503, { data: null, meta: {}, error: { code: "WRITE_CONFLICT_RETRY", message: "Busy" } });
}

/** The sentence `deliveryMessage` gives a 5xx — the change may or may not have landed. */
const UNCONFIRMED = /could not be confirmed/;

interface Call {
  path: string;
  method: string;
}

let calls: Call[] = [];
/** The board page as the next read will answer it. */
let boardTasks = taskList();
/** The one task record as the next read will answer it. */
let recordTask = taskDetail();
let answerWrite: (path: string) => Response | Promise<Response>;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const path = new URL(url, "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ path, method });
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(path);
  if (/\/projects\/\d+\/tasks\/\d+$/.test(path)) return json(200, envelope(recordTask), { ETag: '"6"' });
  if (/\/projects\/\d+\/tasks$/.test(path)) return json(200, envelope(boardTasks), { ETag: '"6"' });
  if (/\/projects\/\d+\/milestones$/.test(path)) return json(200, envelope(milestoneList()));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(memberList()));
  if (/\/projects\/\d+\/progress$/.test(path)) return json(200, envelope(progressOut()));
  if (/\/projects\/\d+$/.test(path)) return json(200, envelope(projectDetail()), { ETag: '"9"' });
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
});

const writesSent = () => calls.filter((call) => call.method !== "GET");

/** A `matchMedia` whose listeners fire, so the compact breakpoint can move. */
function installMedia(width: number) {
  let current = width;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (text: string) => ({
    get matches() {
      return text.includes("860") && current <= 860;
    },
    media: text,
    onchange: null,
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    addListener: (listener: () => void) => listeners.add(listener),
    removeListener: (listener: () => void) => listeners.delete(listener),
    dispatchEvent: () => false,
  }));
  return {
    resize(next: number) {
      current = next;
      act(() => {
        for (const listener of [...listeners]) listener();
      });
    },
  };
}

beforeEach(() => {
  calls = [];
  boardTasks = taskList();
  recordTask = taskDetail();
  answerWrite = () => busy();
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMedia(1440);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/projects/${PROJECT}/work`]}>{node}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/** The card with this title, so one card's Accept is not another's. */
function cardFor(title: string): HTMLElement {
  const row = screen.getByText(title).closest("li");
  if (row === null) throw new Error(`no card for ${title}`);
  return row as HTMLElement;
}

/** The panel notice the sentence ended up on, with its own entries. */
function noticeHolding(text: HTMLElement): HTMLElement {
  const host = text.closest(".delivery-work__notice");
  if (host === null) throw new Error("the sentence is not on a work notice");
  return host as HTMLElement;
}

/* ========================================================================== */
/* G8 — the board                                                              */
/* ========================================================================== */

describe("G8 — a board decision's outcome survives its dialog closing", () => {
  it("keeps a failed Accept on screen, naming its card, once the compact shell closes the dialog", async () => {
    const user = userEvent.setup();
    const media = installMedia(1440);
    mount(<WorkBoard projectId={PROJECT} />);
    await screen.findByText(CARD_TITLE);

    await user.click(within(cardFor(CARD_TITLE)).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    /* The retry is started, and while it is in flight the window narrows past
       the compact breakpoint: `useCloseWhenReadOnly` takes the dialog, nothing
       resets the write, and the identity member closing leaves behind is `null`
       — read as *unchanged*, so this is not the shell's outlived notice's case
       either. */
    const retry = deferred<Response>();
    answerWrite = () => retry.promise;
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    await act(async () => {
      retry.settle(busy());
      await Promise.resolve();
    });
    // The refetch a 5xx sets off, so nothing below is read mid-flight.
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(writesSent().length));

    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    // Named: the project *and* the card, because a bare project name is true of
    // every press this board makes and the card itself is one of forty.
    expect(within(host).getByText(CARD_LABEL)).toBeInTheDocument();
    // A retry is a write, and this shell draws no write control.
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("keeps a failed Reopen on screen, with no re-send, once a refetch withdraws the decision", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={PROJECT} />);
    await screen.findByText(CARD_TITLE);

    await user.click(within(cardFor(CARD_TITLE)).getByRole("button", { name: "Reopen" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Reason"), "The export lost its chase column.");

    /* The board as the write's own refetch will answer it: the same card, with
       `task.reopen` withdrawn — an acceptance handed to someone else, a reopen
       the server will no longer take. That is what closes this dialog. */
    boardTasks = taskList({
      items: taskList().items.map((task) =>
        task.id === CARD
          ? taskRefs({ ...task, allowed_actions: taskActions({ "task.reopen": unauthorized() }) })
          : task,
      ),
    });
    await user.click(within(dialog).getByRole("button", { name: "Reopen" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    expect(within(host).getByText(CARD_LABEL)).toBeInTheDocument();
    // The server is no longer offering `task.reopen` on this card, which is the
    // same fact that closed the dialog — the sentence stays, the button goes.
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says it in the dialog, and only there, while the dialog is open", async () => {
    const user = userEvent.setup();
    mount(<WorkBoard projectId={PROJECT} />);
    await screen.findByText(CARD_TITLE);

    await user.click(within(cardFor(CARD_TITLE)).getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    // One voice: the decision surface is still on screen, so the panel notice
    // says nothing a second time.
    await within(dialog).findByText(UNCONFIRMED);
    expect(screen.getAllByText(UNCONFIRMED)).toHaveLength(1);
  });
});

/* ========================================================================== */
/* G9 — the task record                                                        */
/* ========================================================================== */

describe("G9 — a task record decision's outcome survives its dialog closing", () => {
  const record = () => mount(<TaskRecord projectId={PROJECT} taskId={TASK} />);

  it("keeps a failed Accept on screen, naming the task, once the compact shell closes the dialog", async () => {
    const user = userEvent.setup();
    const media = installMedia(1440);
    record();
    await screen.findByRole("button", { name: "Accept" });

    await user.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));
    await within(dialog).findByText(UNCONFIRMED);

    const retry = deferred<Response>();
    answerWrite = () => retry.promise;
    await user.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writesSent()).toHaveLength(2));

    media.resize(390);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    await act(async () => {
      retry.settle(busy());
      await Promise.resolve();
    });
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(writesSent().length));

    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    // This screen is one task's, so the row and the record are the same name.
    expect(within(host).getByText(TASK_TITLE)).toBeInTheDocument();
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("keeps a failed Reopen on screen, with no re-send, once a refetch withdraws the decision", async () => {
    const user = userEvent.setup();
    record();
    await screen.findByRole("button", { name: "Reopen" });

    await user.click(screen.getByRole("button", { name: "Reopen" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Reason"), "The chase column is still missing.");

    recordTask = taskDetail({ allowed_actions: taskActions({ "task.reopen": unauthorized() }) });
    await user.click(within(dialog).getByRole("button", { name: "Reopen" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const host = noticeHolding(await screen.findByText(UNCONFIRMED));
    expect(within(host).getByText(TASK_TITLE)).toBeInTheDocument();
    expect(within(host).queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says it in the dialog, and only there, while the dialog is open", async () => {
    const user = userEvent.setup();
    record();
    await screen.findByRole("button", { name: "Accept" });

    await user.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Accept" }));

    await within(dialog).findByText(UNCONFIRMED);
    expect(screen.getAllByText(UNCONFIRMED)).toHaveLength(1);
  });
});
