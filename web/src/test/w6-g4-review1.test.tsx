/**
 * W6 UI — G4, review round 1: the two doors the un-waiver left open.
 *
 * Round one of G4 took the candidate out of `AddMemberForm`'s write identity and
 * drew its report from `outstanding`, so a pick no longer erased an add nobody
 * had an answer to (`w6-g4-add-member-orphan.test.tsx`). Two ways of losing the
 * same report survived it, and both are the same sentence as the original gap —
 * an unknown outcome ("this may have landed") disappearing with the only Try
 * again that could resolve it, under the original `Idempotency-Key`.
 *
 * **1. Another candidate's press took the first's entry.** An outcome is filed
 * against the object `If-Match` locks, and a create locks none, so every add
 * through one picker was a press on "the collection": candidate B's failure
 * replaced candidate A's, and B *landing* cleared it outright — `clearOutcome`
 * is given the same target id. The remedy is `WriteTarget.subject`: the chosen
 * candidate names the report, resolved as the request goes out and carried on
 * the intent like the label is. It is the identity of a report and not of a
 * request — the key, the body, the `If-Match` and the per-generation in-flight
 * guard are all untouched, which is what the review asked for.
 *
 * **2. A rotation past the compact breakpoint unmounted the form.** The members
 * panel rendered `readOnly ? null : <AddMemberForm/>`, and the retained outcome
 * is that form's own hook state: crossing 860px with an unresolved add threw it
 * away. Nothing was said anywhere, for the same reason the original gap said
 * nothing — the request had already settled, so there was no in-flight answer
 * left for the shell's `OutlivedWriteNotices` to carry. The form is now mounted
 * at every width and decides for itself whether to draw a picker, which is the
 * rule every other removal on these screens already follows: the sentence stays,
 * the control goes.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here — the breakpoint
 * below is a `matchMedia` stub, not a resized viewport.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import { AddMemberForm } from "../components/delivery/project/AddMemberForm";
import { MembersPanel } from "../components/delivery/project/Members";
import { serverAreas } from "./serverFixtures";
import { allowed, envelope, memberList } from "./deliveryFixtures";
import type { MemberCandidateList, MemberList } from "../lib/deliveryApi";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 41;
const PROJECT_NAME = "Academy Platform";
const SHIRIN = { user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true };
const BEK = { user_id: 9, username: "bek.n", display_name: "Bek Normurodov", can_manage: false };
const SHIRIN_LABEL = `${PROJECT_NAME} — Shirin Tosheva`;
const BEK_LABEL = `${PROJECT_NAME} — Bek Normurodov`;

/** The two unknown outcomes, under the two sentences that tell them apart. */
const UNCONFIRMED = /could not be confirmed/;
const TIMED_OUT = /did not answer in time/;

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

const notFound = () => json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
/** A 500: not a refusal, so nothing is buried and the outcome is unknown. */
const broke = () => json(500, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Server error" } });
/** A 408, the other unknown outcome, under its own sentence. */
const timedOut = () => json(408, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Timed out" } });

function deferred<T>() {
  let settle!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

interface Call {
  path: string;
  method: string;
  key: string | null;
  body: { user_id?: number; kind?: string } | null;
}

let calls: Call[] = [];
let answerWrite: (call: Call) => Response | Promise<Response>;
let members: MemberList;
let candidates: MemberCandidateList;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "http://localhost").pathname;
  const method = (init?.method ?? "GET").toUpperCase();
  const headers = new Headers(init?.headers ?? {});
  const call: Call = {
    path,
    method,
    key: headers.get("Idempotency-Key"),
    body: typeof init?.body === "string" ? JSON.parse(init.body) : null,
  };
  calls.push(call);
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (method !== "GET") return answerWrite(call);
  if (/\/projects\/\d+\/member-candidates$/.test(path)) return json(200, envelope(candidates));
  if (/\/projects\/\d+\/members$/.test(path)) return json(200, envelope(members));
  return notFound();
});

const writes = () => calls.filter((call) => call.method !== "GET");
const addsOf = (userId: number) => writes().filter((call) => call.body?.user_id === userId);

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

/** Flip the breakpoint the way a rotation or a window resize does. */
function setCompact(value: boolean) {
  compact = value;
  act(() => {
    for (const listener of [...mediaListeners]) listener();
  });
}

beforeEach(() => {
  calls = [];
  members = memberList();
  candidates = { items: [SHIRIN, BEK], total: 2 };
  answerWrite = broke;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  installMatchMedia();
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
        <MemoryRouter initialEntries={[`/projects/${PROJECT}`]}>
          <OutlivedWriteNotices />
          {node}
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

const form = () => <AddMemberForm projectId={PROJECT} action={allowed()} projectName={PROJECT_NAME} />;
const panel = () => <MembersPanel projectId={PROJECT} addAction={allowed()} projectName={PROJECT_NAME} />;

/**
 * The add form's own notice host.
 *
 * `.delivery-notice` is mounted in every state — a `role="status"` that arrives
 * with its text is not a live region — and the members panel renders one of its
 * own for the member rows above. The add form is the panel's last child, so its
 * notice is the last host in the document; picking it by position rather than by
 * what it holds is deliberate, because several cases below assert that it holds
 * *nothing*.
 */
function addNotice(): HTMLElement {
  const hosts = document.querySelectorAll<HTMLElement>(".delivery-notice");
  const host = hosts[hosts.length - 1];
  if (!host) throw new Error("no notice host is mounted");
  return host;
}

/**
 * One reported outcome: who it is about, what it says, and whether it is
 * offering a re-send.
 *
 * The entries are flat children of the host — a wrapper per entry would take
 * every Try again out of the host grid's `> .action` rule — so they are grouped
 * here by walking in document order from each subject line.
 */
interface Entry {
  label: string;
  message: string;
  retry: HTMLButtonElement | null;
}

function entriesOf(host: HTMLElement): Entry[] {
  const found: Entry[] = [];
  for (const child of [...host.children]) {
    if (child.classList.contains("delivery-notice__subject")) {
      found.push({ label: child.textContent ?? "", message: "", retry: null });
      continue;
    }
    const current = found[found.length - 1];
    if (!current) continue;
    if (child.classList.contains("delivery-notice__message")) current.message = child.textContent ?? "";
    else if (child.tagName === "BUTTON") current.retry = child as HTMLButtonElement;
  }
  return found;
}

const reported = () => entriesOf(addNotice());

/** Choose a candidate and press Add. */
async function add(user: ReturnType<typeof userEvent.setup>, userId: number) {
  await user.selectOptions(await screen.findByLabelText("Account"), String(userId));
  await user.click(screen.getByRole("button", { name: "Add member" }));
}

/* ========================================================================== */
/* 1 — One entry per candidate                                                 */
/* ========================================================================== */

describe("each candidate's add keeps its own outcome", () => {
  /**
   * The review's repro: A fails, B is picked, B fails too.
   *
   * Before `subject` both presses filed under `<operation>|collection`, so B's
   * 408 *replaced* A's 500 — one sentence, about the wrong person, under a Try
   * again that re-sent B's request. A's add was left in exactly the state G4 is
   * about: it may have created a membership row, and nothing on screen said so.
   */
  it("reports both candidates when two adds fail in turn", async () => {
    const user = userEvent.setup();
    mount(form());

    answerWrite = broke;
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);

    answerWrite = timedOut;
    await add(user, BEK.user_id);
    await screen.findByText(TIMED_OUT);

    const entries = reported();
    expect(entries).toHaveLength(2);
    // Oldest first: an entry already on screen keeps its place when another
    // arrives beside it.
    expect(entries[0].label).toBe(SHIRIN_LABEL);
    expect(entries[0].message).toMatch(UNCONFIRMED);
    expect(entries[1].label).toBe(BEK_LABEL);
    expect(entries[1].message).toMatch(TIMED_OUT);
    // Each with its own re-send: `member.add` is the project's and it is live.
    expect(entries[0].retry).not.toBeNull();
    expect(entries[1].retry).not.toBeNull();
    // Said here, on the screen both adds belong to, and said once each.
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
  });

  /**
   * Each entry's Try again re-sends **its own** request.
   *
   * The whole value of keeping A's entry: the same body under the same
   * `Idempotency-Key`, so a server that did commit the first attempt replays its
   * receipt instead of adding twice. Held open and settled as a *different*
   * failure, because a notice keeps its previous words for as long as its own
   * retry is in flight — a re-send that never answers reads exactly like a
   * second failure.
   */
  it("re-sends candidate 4's own request from candidate 4's entry", async () => {
    const user = userEvent.setup();
    mount(form());

    answerWrite = broke;
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);
    const firstKey = writes()[0].key;

    answerWrite = timedOut;
    await add(user, BEK.user_id);
    await screen.findByText(TIMED_OUT);

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    const shirin = reported()[0];
    expect(shirin.label).toBe(SHIRIN_LABEL);
    await user.click(shirin.retry as HTMLButtonElement);
    await waitFor(() => expect(writes()).toHaveLength(3));

    const resent = writes()[2];
    expect(resent.body).toEqual({ user_id: SHIRIN.user_id, kind: "member" });
    expect(resent.key).toBe(firstKey);
    // While it is out, every button on the surface refuses a press: the
    // in-flight guard is per *generation*, and both entries are in this one, so
    // a press on Bek's would be answered "this change is already being saved".
    // That gate (`WriteNoticeList`'s `pending`) predates this round and is left
    // as it is — the entries are separate reports, not separate queues.
    await waitFor(() => expect(reported()[0].retry).toHaveAttribute("aria-disabled", "true"));
    expect(reported()[1].retry).toHaveAttribute("aria-disabled", "true");

    await act(async () => {
      held.settle(timedOut());
      await Promise.resolve();
    });

    // The re-send's own answer, in its own words, in the place the first one
    // held — and Bek's entry is untouched throughout.
    await waitFor(() => expect(reported()[0].message).toMatch(TIMED_OUT));
    const after = reported();
    expect(after).toHaveLength(2);
    expect(after[0].label).toBe(SHIRIN_LABEL);
    expect(after[1].label).toBe(BEK_LABEL);
    expect(after[1].message).toMatch(TIMED_OUT);
    expect(addsOf(SHIRIN.user_id)).toHaveLength(2);
    expect(addsOf(BEK.user_id)).toHaveLength(1);
  });

  /**
   * And the other half of the review's finding: B *succeeding* cleared A.
   *
   * `clearOutcome(target)` is given the id the answer belongs to, which was the
   * collection's — so the add that landed for Bek resolved the add nobody can
   * confirm for Shirin. A success answers one target.
   */
  it("keeps a failed candidate's outcome when the next candidate is added", async () => {
    const user = userEvent.setup();
    mount(form());

    answerWrite = broke;
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);

    answerWrite = () => json(200, envelope({ id: 33 }));
    await add(user, BEK.user_id);
    await waitFor(() => expect(screen.getByLabelText("Account")).toHaveValue(""));

    const entries = reported();
    expect(entries).toHaveLength(1);
    expect(entries[0].label).toBe(SHIRIN_LABEL);
    expect(entries[0].message).toMatch(UNCONFIRMED);
    expect(entries[0].retry).not.toBeNull();
  });

  /**
   * The subject is the **candidate**, not the press.
   *
   * A second press for the same person is that add once more, so it replaces
   * that candidate's entry rather than stacking beside it — otherwise a picker
   * someone pressed three times would report three sentences about one
   * membership row. This is what keeps the remedy narrower than "one entry per
   * intent", which the review offered as the alternative.
   */
  it("replaces a candidate's own entry on a second press for that candidate", async () => {
    const user = userEvent.setup();
    mount(form());

    answerWrite = broke;
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);

    answerWrite = timedOut;
    await add(user, SHIRIN.user_id);
    await screen.findByText(TIMED_OUT);

    const entries = reported();
    expect(entries).toHaveLength(1);
    expect(entries[0].label).toBe(SHIRIN_LABEL);
    expect(entries[0].message).toMatch(TIMED_OUT);
    expect(screen.queryByText(UNCONFIRMED)).toBeNull();
    // Two presses, two keys: a fresh press is a fresh intent either way.
    const [first, second] = addsOf(SHIRIN.user_id);
    expect(second.key).not.toBe(first.key);
  });

  /**
   * A walk to another project still ends every one of them.
   *
   * The project is what stayed in `identity.key`, and the sentences are about
   * rows of the project that has left under a Try again that would re-send its
   * requests. Per-candidate entries must not have made that per-candidate too.
   */
  it("drops every candidate's outcome when the project changes", async () => {
    const user = userEvent.setup();
    const view = mount(form());

    answerWrite = broke;
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);
    answerWrite = timedOut;
    await add(user, BEK.user_id);
    await screen.findByText(TIMED_OUT);
    expect(reported()).toHaveLength(2);

    view.rerender(
      <QueryClientProvider client={view.client}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/projects/52"]}>
            <OutlivedWriteNotices />
            <AddMemberForm projectId={52} action={allowed()} projectName="Night Shift" />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(reported()).toHaveLength(0));
  });
});

/* ========================================================================== */
/* 2 — The compact breakpoint is a removal, not an erasure                     */
/* ========================================================================== */

describe("an unresolved add survives a rotation past the compact breakpoint", () => {
  /**
   * The review's second finding: crossing 860px unmounted `AddMemberForm`, and
   * the retained outcome is that form's own state.
   *
   * Driven through the panel, because the panel is where the gate was — a case
   * mounting the form directly cannot express this removal at all.
   */
  it("keeps the sentence, named for its candidate, and takes the Try again", async () => {
    const user = userEvent.setup();
    mount(panel());
    await screen.findByRole("row", { name: /Anna Karimova/ });

    answerWrite = broke;
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);

    setCompact(true);

    // The picker is gone: the compact shell renders no write control.
    expect(screen.queryByLabelText("Account")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add member" })).toBeNull();
    // The report is not a control. It stays, and it still says who it is about.
    const entries = reported();
    expect(entries).toHaveLength(1);
    expect(entries[0].label).toBe(SHIRIN_LABEL);
    expect(entries[0].message).toMatch(UNCONFIRMED);
    // A retry is a write, so its button goes with every other one.
    expect(entries[0].retry).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // Nothing was handed to the shell: the form is still mounted and is still
    // the screen this add belongs to.
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
  });

  /**
   * And the re-send comes back with the width, still carrying the original
   * request — the key the replay needs is on the intent, which never left.
   */
  it("offers the original request again once the window is wide", async () => {
    const user = userEvent.setup();
    mount(panel());
    await screen.findByRole("row", { name: /Anna Karimova/ });

    answerWrite = broke;
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);
    const firstKey = writes()[0].key;

    setCompact(true);
    expect(reported()[0].retry).toBeNull();
    setCompact(false);

    const again = reported()[0].retry;
    expect(again).not.toBeNull();
    await user.click(again as HTMLButtonElement);
    await waitFor(() => expect(addsOf(SHIRIN.user_id)).toHaveLength(2));
    expect(addsOf(SHIRIN.user_id)[1].key).toBe(firstKey);
  });

  /**
   * Mounting the form at every width must not put anything on the compact screen
   * that was not there before: with nothing outstanding its notice host is
   * empty, and `data-empty` is what keeps it out of the panel's grid.
   */
  it("adds no report and no candidate read when there is nothing to say", async () => {
    mount(panel());
    await screen.findByRole("row", { name: /Anna Karimova/ });
    setCompact(true);

    const host = addNotice();
    expect(host).toHaveAttribute("data-empty", "true");
    expect(entriesOf(host)).toHaveLength(0);
    expect(within(host).queryByRole("button")).toBeNull();
    expect(screen.queryByText("Add a member")).toBeNull();
    // The candidate list is a read for a picker that does not exist down here.
    const candidateReads = calls.filter((call) => call.path.endsWith("/member-candidates"));
    expect(candidateReads.every((call) => call.method === "GET")).toBe(true);
    const before = candidateReads.length;
    setCompact(true);
    expect(calls.filter((call) => call.path.endsWith("/member-candidates"))).toHaveLength(before);
  });
});
