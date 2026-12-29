/**
 * W5 UI stage 3A — the member picker, rewired to the project-scoped candidate
 * read `GET /projects/{id}/member-candidates` (wave5-ui, c9a748f).
 *
 * Before that route existed the only account list this app could read was
 * `GET /administration/users`, which is admin-only, so the picker was offered
 * *only* to an administration-reading session and a Project Manager — who may
 * add members — was told to go find an administrator. What these tests pin is
 * that the picker now follows `member.add` instead of the administration area:
 *
 * 1. **The read follows the write's authority.** Anyone the project authorizes
 *    for `member.add` gets the picker, and the old admin-only account list is
 *    never asked for.
 * 2. **`q` and the page are the server's.** Searching and paging are query
 *    parameters on that read, and `total` is the server's count after `q` and
 *    the membership exclusion — never a length this screen measured.
 * 3. **`can_manage` decides the manager option.** It is the write's own
 *    eligibility predicate, so a candidate it reports as unmanageable is never
 *    offered as a manager — the form cannot compose a 422.
 * 4. **A membership change re-reads the candidates.** The server excludes
 *    accounts already on the project, so a stale list offers an account whose
 *    add would answer 409 `ALREADY_MEMBER`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { AddMemberForm, MembersPanel } from "../components/delivery/project";
import type { MemberCandidateList } from "../lib/deliveryApi";
import { serverAreas } from "./serverFixtures";
import { allowed, envelope, memberList, unauthorized } from "./deliveryFixtures";

/** A Project Manager: authorized for `member.add`, no administration area. */
const MANAGER = {
  username: "anna.k",
  display_name: "Anna Karimova",
  role: "manager",
  must_change_password: false,
  areas: serverAreas("manager"),
};

/**
 * Exactly the four published fields — never `account_role`, `active` or
 * `must_change_password`. A fifth field here would be a field this screen could
 * render that the route does not publish.
 */
function candidates(over: Partial<MemberCandidateList> = {}): MemberCandidateList {
  return {
    items: [
      { user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true },
      { user_id: 9, username: "bek.n", display_name: "Bek Normurodov", can_manage: false },
    ],
    total: 2,
    ...over,
  };
}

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

let routes: { match: (url: string, method: string) => boolean; answer: () => Response }[] = [];
let calls: Call[] = [];

function route(fragment: string, answer: () => Response, method?: string) {
  routes.unshift({
    match: (url, verb) => url.includes(fragment) && (method === undefined || verb === method),
    answer,
  });
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  calls.push({ url, method, headers: new Headers(init?.headers as HeadersInit), body: init?.body });
  if (url.includes("/auth/session")) return json(200, envelope(MANAGER));
  const hit = routes.find((entry) => entry.match(url, method));
  if (hit) return hit.answer();
  return json(404, { detail: "Not found" });
});

function lastCandidateRead(): string {
  const reads = candidateReads();
  return reads.length === 0 ? "" : reads[reads.length - 1].url;
}

function candidateReads(): Call[] {
  return calls.filter((call) => call.method === "GET" && call.url.includes("/member-candidates"));
}

beforeEach(() => {
  calls = [];
  routes = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  // Desktop: the picker is a write control, and mobile renders none.
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
  route("/member-candidates", () => json(200, envelope(candidates())));
  route("/projects/12/members", () => json(200, envelope(memberList())));
});

afterEach(() => vi.unstubAllGlobals());

function mount(ui: React.ReactNode) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}
    >
      <AuthProvider>
        <MemoryRouter initialEntries={["/projects/12"]}>{ui}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const form = (action = allowed()) => <AddMemberForm projectId={12} action={action} />;

describe("the member picker", () => {
  it("reads the project's candidates, not the admin-only account list", async () => {
    mount(form());

    // The manager session has no administration area, and still gets a picker.
    const picker = await screen.findByLabelText("Account");
    expect(within(picker).getByRole("option", { name: /Shirin Tosheva/ })).toBeInTheDocument();
    expect(calls.some((call) => call.url.includes("/administration/users"))).toBe(false);
    await waitFor(() => expect(candidateReads().length).toBeGreaterThan(0));
    expect(candidateReads()[0].url).toContain("/projects/12/member-candidates");
  });

  it("names each candidate by display name and username", async () => {
    mount(form());

    const option = await screen.findByRole("option", { name: "Shirin Tosheva (shirin.t)" });
    expect(option).toBeInTheDocument();
  });

  it("renders nothing at all where the project does not authorize member.add", async () => {
    mount(form(unauthorized()));

    await waitFor(() => expect(screen.queryByLabelText("Account")).toBeNull());
    // An unauthorized picker asks the server for nothing.
    expect(candidateReads()).toHaveLength(0);
  });

  it("sends the search term to the server rather than filtering the page", async () => {
    mount(form());
    await screen.findByRole("option", { name: /Shirin Tosheva/ });

    route("/member-candidates", () =>
      json(200, envelope(candidates({
        items: [{ user_id: 4, username: "shirin.t", display_name: "Shirin Tosheva", can_manage: true }],
        total: 1,
      }))));
    fireEvent.change(screen.getByLabelText("Search accounts"), { target: { value: "shirin" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    await waitFor(() =>
      expect(candidateReads().some((call) => call.url.includes("q=shirin"))).toBe(true));
    // The page the server answered is the page on screen.
    await waitFor(() => expect(screen.queryByRole("option", { name: /Bek Normurodov/ })).toBeNull());
  });

  it("pages with the server's own total, which counts past the page", async () => {
    route("/member-candidates", () => json(200, envelope(candidates({ total: 140 }))));
    mount(form());

    expect(await screen.findByText(/2 of 140/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    await waitFor(() =>
      expect(candidateReads().some((call) => call.url.includes("offset=20"))).toBe(true));
  });

  it("offers the manager kind only for a candidate the write would accept as one", async () => {
    mount(form());
    const picker = (await screen.findByLabelText("Account")) as HTMLSelectElement;

    // can_manage: true — both kinds.
    fireEvent.change(picker, { target: { value: "4" } });
    const kind = screen.getByLabelText("Project role") as HTMLSelectElement;
    expect(within(kind).getByRole("option", { name: "Manager" })).toBeInTheDocument();

    fireEvent.change(kind, { target: { value: "manager" } });
    expect(kind.value).toBe("manager");

    // can_manage: false — the option is gone and the selection falls back, so
    // the form cannot compose a MEMBER_ROLE_NOT_ELIGIBLE 422.
    fireEvent.change(picker, { target: { value: "9" } });
    expect(within(kind).queryByRole("option", { name: "Manager" })).toBeNull();
    expect(kind.value).toBe("member");
  });

  it("adds the chosen account with an Idempotency-Key and no If-Match", async () => {
    mount(form());
    fireEvent.change(await screen.findByLabelText("Account"), { target: { value: "9" } });

    route("/projects/12/members", () => json(201, envelope({ id: 77 })), "POST");
    fireEvent.click(screen.getByRole("button", { name: "Add member" }));

    await waitFor(() =>
      expect(calls.filter((call) => call.method === "POST" && call.url.includes("/members"))).toHaveLength(1));
    const [post] = calls.filter((call) => call.method === "POST" && call.url.includes("/members"));
    expect(post.headers.get("idempotency-key")).toBeTruthy();
    expect(post.headers.get("if-match")).toBeNull();
    expect(JSON.parse(String(post.body))).toEqual({ user_id: 9, kind: "member" });
  });

  /* Review Minor 1: Clear emptied the input and then searched with the draft
     this render had already captured, so the filtered query and the Clear
     button both stayed. */
  it("drops the applied query when the search is cleared", async () => {
    mount(form());
    fireEvent.change(await screen.findByLabelText("Search accounts"), { target: { value: "shirin" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(lastCandidateRead()).toContain("q=shirin"));

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));

    await waitFor(() => expect(lastCandidateRead()).not.toContain("q="));
    expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
  });

  it("re-reads the candidates after a membership change", async () => {
    mount(<MembersPanel projectId={12} addAction={allowed()} />);
    const row = await screen.findByRole("row", { name: /Davron Saidov/ });
    const before = candidateReads().length;

    route("/members/32", () => json(200, envelope({ id: 32 })), "PATCH");
    fireEvent.click(within(row).getByRole("button", { name: "Make manager" }));

    // The server excludes accounts already on the project, so the picker is a
    // read the membership write invalidates.
    await waitFor(() => expect(candidateReads().length).toBeGreaterThan(before));
  });
});
