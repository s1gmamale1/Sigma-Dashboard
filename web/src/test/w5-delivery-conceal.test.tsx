/**
 * Concealment and session clearing for the delivery reads.
 *
 * The delivery screens must behave exactly like the W3 reads here: a 403 or 404
 * is the generic concealment answer and withholds the records *before* the page
 * renders a row, a 401 ends the session, and neither ever leaves refused records
 * next to an error banner.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { useProjects } from "../lib/deliveryApi";
import { serverAreas } from "./serverFixtures";
import { envelope, projectList } from "./deliveryFixtures";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** What `GET /projects` answers next. */
let projectsResponse: () => Response;

const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
  const url = String(input);
  if (url.includes("/auth/session")) return json(200, envelope(ADMIN));
  if (url.includes("/platform/projects")) return projectsResponse();
  return json(404, { detail: "Not found" });
});

beforeEach(() => {
  projectsResponse = () => json(200, envelope(projectList()));
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

/** Renders whatever the hook hands back, and nothing it does not. */
function Portfolio() {
  const projects = useProjects();
  if (projects.isLoading) return <p>Loading records…</p>;
  if (projects.denied) return <p>Page not found</p>;
  if (projects.error) return <p>Unavailable</p>;
  return (
    <ul>
      {(projects.data?.items ?? []).map((item) => (
        <li key={item.id}>{item.name}</li>
      ))}
    </ul>
  );
}

function mount(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <MemoryRouter>
            <Portfolio />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

describe("delivery read concealment", () => {
  it("shows the records the server returned", async () => {
    mount();
    expect(await screen.findByText("Academy Platform")).toBeInTheDocument();
  });

  it("withholds the records on a 404 and shows the generic not-found", async () => {
    projectsResponse = () => json(404, { detail: "Not found" });
    mount();
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
    expect(screen.queryByText("Academy Platform")).toBeNull();
  });

  it("withholds the records on a 403 the same way", async () => {
    projectsResponse = () => json(403, { detail: "Forbidden" });
    mount();
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
  });

  it("never puts refused records back when a later failure follows the denial", async () => {
    // The records load, then a denial buries them, then an outage takes the
    // denial's place as the server's last word. React Query keeps the last
    // successful `data` through every later failure, so without the burial the
    // refused projects would come straight back next to the error.
    const { client } = mount();
    await screen.findByText("Academy Platform");

    projectsResponse = () => json(404, { detail: "Not found" });
    await client.refetchQueries();
    await waitFor(() => expect(screen.getByText("Page not found")).toBeInTheDocument());

    projectsResponse = () => json(503, { detail: "Service unavailable" });
    await client.refetchQueries();
    await waitFor(() => expect(screen.getByText("Unavailable")).toBeInTheDocument());
    expect(screen.queryByText("Academy Platform")).toBeNull();
  });

  it("asks for one session recheck on a 401 and keeps the records buried", async () => {
    const { client } = mount();
    await screen.findByText("Academy Platform");
    const sessionCalls = () =>
      fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/session")).length;
    const before = sessionCalls();

    projectsResponse = () => json(401, { detail: "Not authenticated" });
    await client.refetchQueries();

    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(before));
    expect(screen.queryByText("Academy Platform")).toBeNull();
  });
});
