/**
 * W6 — what an **archived row** is allowed to do to the text on it.
 *
 * A review round measured the dark theme's rejected chip at **3.54:1** on an
 * archived row, under AA. The chip's own fill is translucent by design
 * (`--error-bg` is `rgba(255, 69, 58, 0.10)`), so a `--surface-wash` behind the
 * row composited *under* its text and lifted the base the 4.65:1 chip was
 * measured against. No tint survives that arithmetic — the next-lightest opaque
 * token still lands at 4.03:1 — so the cue moved off the background entirely.
 *
 * The invariant this file pins is the one that makes the ratio true: an archived
 * row contributes **no background layer**, so every mark on it composites
 * exactly as it does on a plain row, and the two rows are measured once.
 * `receipts/w6-docs-fix2/contrast-*.json` carries the browser-measured ratios;
 * this is the guard that stops a tint coming back and quietly undoing them.
 *
 * The stylesheets are real here: vitest runs with `css: true`, so `documents.css`
 * arrives with the component and `app.css` is imported first, exactly as
 * `main.tsx` imports it — jsdom resolves the cascade by injection order alone.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/auth";
import { ProjectDocuments } from "../components/delivery/documents";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";
import { documentList, documentMeta, documentRead, revisionRead } from "./documentFixtures";
import "../design/app.css";

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};

const PROJECT = 12;

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** One plain row and one archived row carrying a rejected decision. */
const LIST = documentList({
  items: [
    documentRead({ id: 41, title: "Statement of work" }),
    documentRead({
      id: 45,
      title: "Discovery notes",
      archived_at: "2026-12-10T12:00:00+00:00",
      latest_decision: "rejected",
      latest_revision: revisionRead({
        id: 345,
        document_id: 45,
        approval: {
          id: 590,
          revision_id: 345,
          decision: "rejected",
          actor: { user_id: 9, username: "synth_admin", display_name: "Synthetic Admin" },
          note: "Superseded by the signed scope.",
          created_at: "2026-12-10T12:00:00+00:00",
        },
      }),
    }),
  ],
  total: 2,
});

const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
  const path = new URL(String(input), "http://localhost").pathname;
  if (path.endsWith("/auth/session")) return json(200, envelope(ADMIN));
  if (path === `/api/v1/platform/projects/${PROJECT}/documents`) {
    return json(200, { data: LIST, meta: documentMeta(), error: null });
  }
  return json(404, { data: null, meta: {}, error: { code: "HTTP_ERROR", message: "Not found" } });
});

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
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
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** One parsed rule out of the real sheets, by its exact selector. */
function ruleFor(selector: string): CSSStyleRule | null {
  for (const sheet of Array.from(document.styleSheets)) {
    for (const rule of Array.from(sheet.cssRules ?? [])) {
      if (rule instanceof CSSStyleRule && rule.selectorText === selector) return rule;
    }
  }
  return null;
}

describe("an archived documents row", () => {
  it("is marked on its leading edge and paints no background behind its text", async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents`]}>
            <ProjectDocuments projectId={PROJECT} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole("row", { name: /Discovery notes/ });

    // The marker is declared, so the state is still visible without a tint.
    const marked = ruleFor(".docs__row--archived");
    expect(marked).not.toBeNull();
    expect(marked!.style.getPropertyValue("border-inline-start")).toBe("3px solid var(--secondary)");

    // And nothing in that rule set paints a background. This is the whole
    // finding: a translucent chip fill over a tinted row is a different colour
    // from the same fill over the card, and the difference was 1.1:1 of
    // contrast. `td` carried the wash before; it must not come back on either.
    expect(marked!.style.getPropertyValue("background")).toBe("");
    expect(marked!.style.getPropertyValue("background-color")).toBe("");
    expect(ruleFor(".docs__row--archived td")).toBeNull();
  });

  it("puts the rejected chip of an archived document inside that row", async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthProvider>
          <MemoryRouter initialEntries={[`/projects/${PROJECT}/documents`]}>
            <ProjectDocuments projectId={PROJECT} />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );
    const row = await screen.findByRole("row", { name: /Discovery notes/ });

    // The combination the measurement is about — the archived class and the
    // error chip on one row — so a future layout that splits them apart does not
    // leave this file passing about a pair that no longer exists.
    expect(row.className).toContain("docs__row--archived");
    const chip = row.querySelector(".chip--err");
    expect(chip).not.toBeNull();
    expect(chip!.textContent).toMatch(/Rejected/);

    // The plain row is the control: the chip composites over the same card on
    // both, which is what makes one measurement answer for both rows.
    const plain = screen.getByRole("row", { name: /Statement of work/ });
    expect(plain.className).not.toContain("docs__row--archived");
  });
});
