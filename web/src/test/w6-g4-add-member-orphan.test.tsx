/**
 * W6 UI — G4, un-waived: an add-member whose outcome is **unknown** survives the
 * next pick.
 *
 * The gap, in one sentence: `AddMemberForm` kept the chosen candidate in its
 * write identity, so picking another candidate opened a new generation — and a
 * generation is the display *and* the offer. `setOutcomes([])` dropped the
 * sentence and `canRetry` withdrew the re-send, so an add that ended with a 500,
 * a hang or a dropped connection ("this may have landed") disappeared the moment
 * the person looked at somebody else. Nothing was said anywhere: the request had
 * already settled, so there was no in-flight answer left for the shell's
 * `OutlivedWriteNotices` to carry either.
 *
 * What the pick was really protecting against is attribution — "that person is
 * already a member" must not be read as a sentence about the next candidate —
 * and the answer to that is to **name** the candidate, which is what every other
 * panel in this area does for its rows. So the candidate leaves the identity key
 * (the project, the collection this create writes into, stays) and the form's
 * notice becomes a `WriteNoticeList` drawn from `outstanding`, outside the
 * `if (!authorized)` early return:
 *
 *  - one entry per target, each labelled with the candidate the request was sent
 *    for — resolved as it went out, from the list the person chose from;
 *  - its own Try again, which re-sends **that** intent: the original candidate,
 *    the original body, the original `Idempotency-Key`, so a server that did
 *    commit the first attempt replays its receipt instead of adding twice;
 *  - its own `canRetry`, re-read from the project's live `member.add`, so a
 *    refetch that withdraws the action takes the button and leaves the sentence;
 *  - outside the early return, so the withdrawal that takes the picker away
 *    cannot take the report with it — that half is pressed in
 *    `w6-orphaned-failure-class.test.tsx`, this file's sibling, together with
 *    the two removals the shell answers (a walk to another project, leaving the
 *    overview).
 *
 * A new press is a new intent, and an intent's key and its call are minted
 * together and never travel apart — so candidate Y's request cannot carry
 * candidate X's key. That is structural rather than a thing this round added,
 * and the case below is a guard on it.
 *
 * What none of this is: a rendered window. jsdom lays nothing out, so no
 * spacing, contrast, overflow or touch target is checked here.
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
import { allowed, envelope, ineligible, memberList } from "./deliveryFixtures";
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
/** The candidate the add is pressed for, and the one the picker moves to. */
const SHIRIN = { user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true };
const BEK = { user_id: 9, username: "bek.n", display_name: "Bek Normurodov", can_manage: false };
const SHIRIN_LABEL = `${PROJECT_NAME} — Shirin Tosheva`;
const BEK_LABEL = `${PROJECT_NAME} — Bek Normurodov`;

/** The sentence `deliveryMessage` gives an outcome nobody can confirm. */
const UNCONFIRMED = /could not be confirmed/;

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
  let fail!: (cause: unknown) => void;
  const promise = new Promise<T>((resolve, reject) => {
    settle = resolve;
    fail = reject;
  });
  return { promise, settle, fail };
}

/** One request, as the server saw it: who it was for and under which key. */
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
    /* `apiFetch` normalises header names through `new Headers`, so this is read
       case-insensitively rather than off a literal key. */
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

beforeEach(() => {
  calls = [];
  members = memberList();
  candidates = { items: [SHIRIN, BEK], total: 2 };
  answerWrite = broke;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("matchMedia", (text: string) => ({
    matches: false,
    media: text,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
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

/**
 * The notice that is actually saying something.
 *
 * `.delivery-notice` is mounted in every state — a `role="status"` that arrives
 * with its text is not a live region — and the members panel renders a second
 * one for its own rows, so the host is picked by what it holds rather than by
 * being the only one on screen.
 */
function saying(sentence: RegExp): HTMLElement {
  const node = screen.getByText(sentence);
  const host = node.closest(".delivery-notice");
  if (host === null) throw new Error("the sentence is not inside a notice");
  return host as HTMLElement;
}

/** Choose a candidate and press Add. */
async function add(user: ReturnType<typeof userEvent.setup>, userId: number) {
  await user.selectOptions(await screen.findByLabelText("Account"), String(userId));
  await user.click(screen.getByRole("button", { name: "Add member" }));
}

/* ========================================================================== */
/* 1 — A failure the picker moves away from                                    */
/* ========================================================================== */

describe("an add that failed is still there when another candidate is picked", () => {
  /**
   * The repro Leo un-waived, in its simplest form: a 500, then a pick.
   *
   * Before the fix the pick dropped the entry and withdrew the retry, and
   * because the request had already settled there was nothing left in flight for
   * the shell to report either — the add Shirin may or may not have had simply
   * stopped existing.
   */
  it("keeps a 500's sentence, named for the candidate it was sent for", async () => {
    const user = userEvent.setup();
    mount(form());
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);

    await user.selectOptions(screen.getByLabelText("Account"), String(BEK.user_id));
    expect(screen.getByLabelText("Account")).toHaveValue(String(BEK.user_id));

    const notice = saying(UNCONFIRMED);
    // Said about Shirin, while the form stands on Bek.
    expect(within(notice).getByText(SHIRIN_LABEL)).toBeInTheDocument();
    expect(within(notice).queryByText(BEK_LABEL)).toBeNull();
    // And still re-sendable: `member.add` is the project's and it is still live.
    expect(within(notice).getByRole("button", { name: "Try again" })).toBeInTheDocument();
    // Nothing was said twice, and nothing was pushed onto the shell: the person
    // is standing on the screen the add belongs to.
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
    expect(screen.getAllByText(UNCONFIRMED)).toHaveLength(1);
  });

  /**
   * The same thing while the request is still out: the person picks somebody
   * else, and *then* the server gives up.
   *
   * Before the fix the pick closed the generation this request was minted in, so
   * the answer was superseded: reported on the shell, deliberately with nothing
   * to press, for a record the person had never left. The add is this screen's,
   * so this screen is where it is said — with a re-send.
   */
  it("keeps a hung add's sentence when it settles under another candidate", async () => {
    const user = userEvent.setup();
    mount(form());

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await add(user, SHIRIN.user_id);
    await waitFor(() => expect(writes()).toHaveLength(1));

    await user.selectOptions(screen.getByLabelText("Account"), String(BEK.user_id));
    await act(async () => {
      held.settle(timedOut());
      await Promise.resolve();
    });

    const notice = await screen.findByText(/did not answer in time/).then((node) => {
      const host = node.closest(".delivery-notice");
      if (host === null) throw new Error("the sentence is not inside a notice");
      return host as HTMLElement;
    });
    expect(within(notice).getByText(SHIRIN_LABEL)).toBeInTheDocument();
    expect(within(notice).getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(document.querySelectorAll(".outlived__item")).toHaveLength(0);
  });

  /**
   * And the third unknown outcome: the connection drops, so there is no status
   * at all. `apiFetch` raises it as status 0, which `outcomeUnknown` answers
   * exactly as it answers a 5xx — the request may have reached the server.
   */
  it("keeps a dropped connection's sentence when it settles under another candidate", async () => {
    const user = userEvent.setup();
    mount(form());

    const held = deferred<Response>();
    answerWrite = () => held.promise;
    await add(user, SHIRIN.user_id);
    await waitFor(() => expect(writes()).toHaveLength(1));

    await user.selectOptions(screen.getByLabelText("Account"), String(BEK.user_id));
    await act(async () => {
      held.fail(new TypeError("Failed to fetch"));
      await Promise.resolve();
    });

    const notice = saying(UNCONFIRMED);
    expect(within(notice).getByText(SHIRIN_LABEL)).toBeInTheDocument();
    expect(within(notice).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

/* ========================================================================== */
/* 2 — What the Try again re-sends, and what the next press does not           */
/* ========================================================================== */

describe("a retry pressed after the pick re-sends the original request", () => {
  /**
   * The whole point of keeping the entry: the re-send is the *same request*.
   *
   * Same candidate, same body, same `Idempotency-Key` — which is what makes a
   * replay safe on a server that did commit the first attempt. A retry that
   * followed the picker instead would add the wrong person, under a key minted
   * for somebody else.
   */
  it("re-sends candidate 4's body under candidate 4's key while the picker shows 9", async () => {
    const user = userEvent.setup();
    mount(form());
    await user.selectOptions(await screen.findByLabelText("Account"), String(SHIRIN.user_id));
    /* The role chosen for Shirin is part of her request too, and Bek is not
       eligible for it — so a body that followed the picker could not even carry
       this field. */
    await user.selectOptions(screen.getByLabelText("Project role"), "manager");
    await user.click(screen.getByRole("button", { name: "Add member" }));
    await screen.findByText(UNCONFIRMED);
    const first = writes()[0];

    await user.selectOptions(screen.getByLabelText("Account"), String(BEK.user_id));
    await user.click(within(saying(UNCONFIRMED)).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writes()).toHaveLength(2));

    const resent = writes()[1];
    expect(resent.path).toBe(`/api/v1/platform/projects/${PROJECT}/members`);
    expect(resent.body).toEqual({ user_id: SHIRIN.user_id, kind: "manager" });
    expect(resent.key).toBe(first.key);
    expect(resent.key).toBeTruthy();
    // Nothing was sent for the candidate the picker is pointing at.
    expect(addsOf(BEK.user_id)).toHaveLength(0);
  });

  /**
   * And the other direction, which is the structural guarantee rather than
   * something this round added: an intent's key and the call it was minted for
   * live in one `WriteIntent`, so the next press cannot inherit the last one's.
   * A guard, not a repro — it holds on the build this file was written against.
   */
  it("mints a fresh key for the next candidate's own press", async () => {
    const user = userEvent.setup();
    mount(form());
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);

    await add(user, BEK.user_id);
    await waitFor(() => expect(writes()).toHaveLength(2));

    const [first, second] = writes();
    expect(second.body).toEqual({ user_id: BEK.user_id, kind: "member" });
    expect(second.key).toBeTruthy();
    expect(second.key).not.toBe(first.key);
  });
});

/* ========================================================================== */
/* 3 — The replay, when the first attempt did land                             */
/* ========================================================================== */

describe("a retry of an add that did land adds nobody twice", () => {
  /**
   * The case the unknown outcome exists for: the server committed the row and
   * then failed to say so.
   *
   * The stand-in server below behaves as the contract requires — it stores the
   * receipt against the `Idempotency-Key` and replays it rather than inserting
   * again — so what this case proves is the client half: the retry carries the
   * key that makes the replay possible, the panel's read is re-asked, the member
   * appears exactly once, and the sentence about them goes.
   */
  it("replays the receipt, shows the member once, and resolves the notice", async () => {
    const user = userEvent.setup();
    const receipts = new Map<string, unknown>();
    const NEW_ROW = {
      id: 33,
      user_id: SHIRIN.user_id,
      username: SHIRIN.username,
      display_name: SHIRIN.display_name,
      kind: "manager" as const,
      account_role: "manager" as const,
      version: 1,
      created_at: "2026-12-31T09:00:00Z",
      allowed_actions: { "member.update": allowed(), "member.delete": ineligible("LAST_MANAGER") },
    };
    answerWrite = (call) => {
      const key = call.key ?? "";
      if (receipts.has(key)) return json(200, envelope(receipts.get(key)));
      // It lands, and then the answer is lost on the way back.
      receipts.set(key, NEW_ROW);
      members = memberList({ items: [...memberList().items, NEW_ROW] }) as MemberList;
      candidates = { items: [BEK], total: 1 };
      return broke();
    };

    mount(<MembersPanel projectId={PROJECT} addAction={allowed()} projectName={PROJECT_NAME} />);
    await screen.findByRole("row", { name: /Anna Karimova/ });
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);
    expect(within(saying(UNCONFIRMED)).getByText(SHIRIN_LABEL)).toBeInTheDocument();

    // The refetch an unknown outcome performs has already told them Shirin is on
    // the project; the notice still says the add could not be confirmed, which
    // is what the Try again is for.
    await screen.findByRole("row", { name: /Shirin Tosheva/ });

    await user.click(within(saying(UNCONFIRMED)).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(writes()).toHaveLength(2));
    expect(writes()[1].key).toBe(writes()[0].key);

    // The entry answers, so it stops being outstanding.
    await waitFor(() => expect(screen.queryByText(UNCONFIRMED)).toBeNull());
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // One row, not two: the replay wrote nothing.
    expect(screen.getAllByRole("row", { name: /Shirin Tosheva/ })).toHaveLength(1);
    expect(addsOf(SHIRIN.user_id)).toHaveLength(2);
    expect(receipts.size).toBe(1);
  });

  /**
   * And the selection is the person's own: a replay that lands for Shirin while
   * the picker stands on Bek must not empty the field they are composing in.
   *
   * Reachable only since the candidate left the identity key — before it, a pick
   * suppressed the write's `onSuccess` along with everything else.
   */
  it("leaves the picker alone when the landed add is not the one it is pointing at", async () => {
    const user = userEvent.setup();
    const receipts = new Set<string>();
    answerWrite = (call) => {
      const key = call.key ?? "";
      if (receipts.has(key)) return json(200, envelope({ id: 33 }));
      receipts.add(key);
      return broke();
    };
    mount(form());
    await add(user, SHIRIN.user_id);
    await screen.findByText(UNCONFIRMED);

    await user.selectOptions(screen.getByLabelText("Account"), String(BEK.user_id));
    await user.click(within(saying(UNCONFIRMED)).getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(screen.queryByText(UNCONFIRMED)).toBeNull());
    expect(screen.getByLabelText("Account")).toHaveValue(String(BEK.user_id));
  });
});
