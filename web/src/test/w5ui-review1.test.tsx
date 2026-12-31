/**
 * W5 UI — the independent review's Important findings, each one pinned.
 *
 * Every test here failed before the fix it names and passes after it. They are
 * grouped by what can go wrong rather than by file, because most of these
 * defects span a hook and the screen that uses it:
 *
 * 1. A refused **write** has to conceal and reconcile exactly like a refused
 *    read: a 401 buries the delivery cache and asks `GET /session`, and a
 *    pending password change routes away.
 *
 *    The **404** half of that finding has since been overturned by the contract
 *    it was reasoning from. A write refused for want of authority is answered
 *    with the generic 404 and never a 403 (`docs/authz-matrix.md`, confirmed by
 *    Leonardo), so on a write that status means "not by you" rather than "there
 *    is nothing here" — and burying the project's reads on it replaced the
 *    screen the person was standing on with the generic not-found while saying
 *    nothing at all about their press. Raphael's live check measured that on
 *    four surfaces. The case below pins the rule that replaced it: a write's
 *    404 keeps the screen, names the failure in the shell's notice with nothing
 *    to press, and re-reads the record. See `isWriteRefusal`.
 * 3. A refusal on **one project** may not bury the others. The delivery reads
 *    are all in the `projects` area, so an area-wide burial on a 404 for
 *    project 999 took projects 12 and 18 with it.
 * 5. A retry of an **unknown-outcome** write re-sends the same request — the
 *    same `If-Match`, the same target, the same body — under the same
 *    `Idempotency-Key`. Reading a newer version at retry time can overwrite an
 *    intervening update the first attempt never saw.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { OutlivedWriteNotices } from "../app/OutlivedWrites";
import {
  deliveryApi,
  useDeliveryWrite,
  useProject,
  useProjects,
  type ProjectOut,
} from "../lib/deliveryApi";
import { PASSWORD_CHANGE_REQUIRED_STATE } from "../lib/api";
import { serverAreas } from "./serverFixtures";
import { envelope, projectDetail, projectList } from "./deliveryFixtures";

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
}

let calls: Call[] = [];
let routes: { match: (url: string, method: string) => boolean; answer: () => Response }[] = [];

/** Matched on the whole pathname: `/projects/12` is a prefix of its own children. */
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
  calls.push({ url, method, headers: new Headers(init?.headers as HeadersInit) });
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  const hit = routes.find((entry) => entry.match(url, method));
  if (hit) return hit.answer();
  return json(404, { detail: "Not found" });
});

function sessionCalls() {
  return calls.filter((call) => call.url.includes("/auth/session")).length;
}

beforeEach(() => {
  calls = [];
  routes = [];
  routePath("/projects", () => json(200, envelope(projectList())), "GET");
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

function mount(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter>{ui}</MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

/** The portfolio list beside one write against project 12. */
function ListAndWrite({ version = 9 }: { version?: number }) {
  const projects = useProjects();
  const write = useDeliveryWrite<{ name: string }, ProjectOut>({
    run: (body, ctx) =>
      deliveryApi.patchProject(12, body, { ifMatch: version, idempotencyKey: ctx.idempotencyKey }),
    projectId: 12,
    // These cases are about concealment, not authority: the action stays
    // offered so the write reaches the transport and its refusal is handled.
    authority: () => ({ authorized: true, eligible: null, reason: null }),
    guards: () => ["project", 12],
    identity: { key: ["project", 12], label: "Academy Platform" },
  });
  return (
    <>
      <ul>
        {(projects.data?.items ?? []).map((project) => (
          <li key={project.id}>{project.name}</li>
        ))}
      </ul>
      <button type="button" onClick={() => void write.submit({ name: "Renamed" })}>
        Save
      </button>
      <button type="button" onClick={() => void write.retry()}>
        Retry
      </button>
      <p>{write.error ? `error ${write.error.status}` : "no error"}</p>
    </>
  );
}

/** The same, reading project 12's own record beside the write aimed at it. */
function ListWriteAndRecord({ version = 9 }: { version?: number }) {
  const project = useProject(12);
  return (
    <>
      <ListAndWrite version={version} />
      <p>{project.denied ? "record refused" : project.data ? `record: ${project.data.name}` : "loading record"}</p>
    </>
  );
}

/** Every cache key the burial has written its sentinel over. */
function concealedKeys(client: QueryClient): readonly unknown[][] {
  return client
    .getQueryCache()
    .getAll()
    .filter((entry) => (entry.state.data as { w3Concealed?: unknown } | undefined)?.w3Concealed === true)
    .map((entry) => [...entry.queryKey]);
}

describe("a refused write conceals and reconciles (Important 1)", () => {
  it("buries the delivery cache and asks for a session recheck on a 401", async () => {
    const { client } = mount(<ListAndWrite />);
    await screen.findByText("Academy Platform");
    const before = sessionCalls();
    // What the burial writes over the records. Watched as it happens: the
    // reconciliation that follows confirms this synthetic session is still
    // good, so the list legitimately re-reads afterwards — the fact under test
    // is that the refused write concealed first and asked second.
    const buried: unknown[] = [];
    client.getQueryCache().subscribe((event) => {
      if (event.type !== "updated") return;
      const data = event.query.state.data as { w3Concealed?: unknown } | undefined;
      if (data?.w3Concealed === true) buried.push(event.query.queryKey);
    });

    routePath("/projects/12", () => json(401, { detail: "Not authenticated" }), "PATCH");
    fireEvent.click(screen.getByText("Save"));

    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(before));
    await waitFor(() => expect(buried.length).toBeGreaterThan(0));
  });

  it("routes away on the password-change 403 instead of showing the records", async () => {
    mount(<ListAndWrite />);
    await screen.findByText("Academy Platform");

    routePath(
      "/projects/12",
      () =>
        json(403, { detail: "Password change required" }, {
          "X-Sigma-Auth-State": PASSWORD_CHANGE_REQUIRED_STATE,
        }),
      "PATCH",
    );
    fireEvent.click(screen.getByText("Save"));

    await waitFor(() => expect(screen.queryByText("Academy Platform")).toBeNull());
    // The whole namespace is buried, not one area: the obligation is about the
    // account and outlives any one project.
    await waitFor(() => expect(screen.queryByText("Parent Portal")).toBeNull());
  });

  /**
   * The replacement for the burial this finding originally asked for.
   *
   * The write is refused with the generic 404 the authz matrix specifies for
   * "not by you", and the three things that have to follow are each asserted:
   * nothing is buried, the record is still on screen, and the failure is named
   * in the shell's notice with no Try again. The fourth — the record is
   * re-read — is this harness's `invalidate`-less write, so it is pinned by the
   * screen-level cases in `w6-write-404.test.tsx` instead.
   */
  it("keeps the record on screen when a 404 refuses the write, and names it in the shell", async () => {
    routePath("/projects/12", () => json(200, envelope(projectDetail())), "GET");
    const { client } = mount(
      <>
        <OutlivedWriteNotices />
        <ListWriteAndRecord />
      </>,
    );
    await screen.findByText("record: Academy Platform");

    routePath("/projects/12", () => json(404, { detail: "You may not do that." }), "PATCH");
    fireEvent.click(screen.getByText("Save"));

    // The one place the refusal is said, naming the record the press was for.
    const notice = await screen.findByText("Academy Platform", { selector: ".outlived__record" });
    const item = notice.closest(".outlived__item") as HTMLElement;
    expect(item).toHaveTextContent("You may not do that.");
    expect(item).toHaveTextContent(/nothing to try again here/);
    expect(within(item).queryByRole("button", { name: "Try again" })).toBeNull();

    // And said *once*: the surface's own error slot is cleared, because the
    // sentence above outlives the control the re-read is about to remove.
    expect(screen.getByText("no error")).toBeInTheDocument();
    // Nothing navigates: the record the write was refused for is still readable,
    // and nothing in the delivery cache was concealed.
    expect(screen.getByText("record: Academy Platform")).toBeInTheDocument();
    expect(concealedKeys(client)).toEqual([]);
    expect(screen.getByText("Parent Portal")).toBeInTheDocument();
  });
});

describe("one project's refusal does not conceal the others (Important 3)", () => {
  function ListAndOneProject({ projectId }: { projectId: number }) {
    const projects = useProjects();
    const project = useProject(projectId);
    return (
      <>
        <ul>
          {(projects.data?.items ?? []).map((item) => (
            <li key={item.id}>{item.name}</li>
          ))}
        </ul>
        <p>{project.denied ? "project not found" : project.data ? `record: ${project.data.name}` : "loading one"}</p>
      </>
    );
  }

  it("keeps the portfolio when a single project answers 404", async () => {
    routePath("/projects/999", () => json(404, { detail: "Not found" }), "GET");
    mount(<ListAndOneProject projectId={999} />);

    expect(await screen.findByText("project not found")).toBeInTheDocument();
    // Before the fix the area-wide burial replaced the cached list with the
    // concealment sentinel and both projects vanished.
    expect(await screen.findByText("Academy Platform")).toBeInTheDocument();
    expect(screen.getByText("Parent Portal")).toBeInTheDocument();
  });

  it("keeps another project's own reads when one project answers 404", async () => {
    routePath("/projects/12", () => json(200, envelope(projectDetail())), "GET");
    const { rerender, client } = mount(<ListAndOneProject projectId={12} />);
    await screen.findByText("record: Academy Platform");

    routePath("/projects/999", () => json(404, { detail: "Not found" }), "GET");
    rerender(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter>
            <ListAndOneProject projectId={999} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByText("project not found");

    // Asserted on the cache rather than on the screen: a concealed entry is
    // stale, so remounting project 12 would simply re-ask and succeed, which
    // hides the burial the fix is about.
    expect(concealedKeys(client).filter((key) => key.includes(12))).toEqual([]);

    rerender(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter>
            <ListAndOneProject projectId={12} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    // Project 12 was never refused, so its record is still readable.
    expect(await screen.findByText("record: Academy Platform")).toBeInTheDocument();
  });
});

describe("an unknown-outcome retry re-sends the first request (Important 5)", () => {
  it("keeps the original If-Match and key when the version has moved on", async () => {
    const { rerender, client } = mount(<ListAndWrite version={9} />);
    await screen.findByText("Academy Platform");

    routePath("/projects/12", () => json(503, { detail: "Service unavailable" }), "PATCH");
    fireEvent.click(screen.getByText("Save"));
    await screen.findByText("error 503");

    // The refetch the unknown outcome triggered brings back a newer version,
    // and the dialog above re-renders with it.
    rerender(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter>
            <ListAndWrite version={10} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByText("Retry"));

    await waitFor(() => {
      const writes = calls.filter((call) => call.method === "PATCH");
      expect(writes).toHaveLength(2);
    });
    const writes = calls.filter((call) => call.method === "PATCH");
    expect(writes[0].headers.get("If-Match")).toBe('"9"');
    // The retry is the same request, not a new intent built from a newer read.
    expect(writes[1].headers.get("If-Match")).toBe('"9"');
    expect(writes[1].headers.get("Idempotency-Key")).toBe(writes[0].headers.get("Idempotency-Key"));
  });
});
