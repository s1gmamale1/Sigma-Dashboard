/**
 * W5 UI stage 5 — visual verification follow-ups.
 *
 * These are the defects the rendered stage-5 pass surfaced, each pinned here so
 * the markup cannot drift back:
 *
 * 1. **Dead class names.** `.pill`, `.pill--good`, `.pill--quiet` and
 *    `.field-label` carried no rule in any sheet, so every node wearing them
 *    inherited its colour from `<body>` and drew as plain text instead of the
 *    design system's status capsule. That is also what the rendered contrast
 *    pass flagged: the only nodes axe caught at `#000000` were the ones with no
 *    `color` declaration of their own.
 * 2. **`1 tasks` / `1 members`.** A bare `${n} tasks` lies at one.
 * 3. **The icon's raw `<input type="file">`** sat under the workspace heading
 *    with a stacked "Remove icon" button beside it, and a 404 on the bytes left
 *    a broken `<img>`. The input stays (it is the accessible control) but it is
 *    driven by its own `<label>` button, and the image falls back to initials.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import tokensCss from "../design/tokens.css?raw";
import appCss from "../design/app.css?raw";
import projectCss from "../components/delivery/project/project.css?raw";
import { countLabel } from "../components/delivery/shared";
import { IconPanel } from "../components/delivery/project/IconPanel";
import { AuthProvider } from "../lib/auth";
import { serverAreas } from "./serverFixtures";
import { envelope } from "./deliveryFixtures";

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

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const pathname = new URL(String(input), "http://localhost").pathname;
      if (pathname.endsWith("/auth/session")) return json(200, envelope(ADMIN));
      return json(404, { detail: "Not found" });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter>{node}</MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

describe("countLabel", () => {
  it("says one task, not 1 tasks", () => {
    expect(countLabel(1, "task")).toBe("1 task");
    expect(countLabel(0, "task")).toBe("0 tasks");
    expect(countLabel(2, "task")).toBe("2 tasks");
    expect(countLabel(1, "member")).toBe("1 member");
    expect(countLabel(1, "milestone")).toBe("1 milestone");
  });

  it("takes an explicit plural where -s is wrong", () => {
    expect(countLabel(1, "entry", "entries")).toBe("1 entry");
    expect(countLabel(3, "entry", "entries")).toBe("3 entries");
  });
});

describe("every class the delivery markup wears has a rule", () => {
  const sheets = `${tokensCss}\n${appCss}\n${projectCss}`;

  it("styles .field-label", () => {
    expect(sheets).toMatch(/\.field-label\s*\{/);
  });

  it("gives .page-title its own colour rather than inheriting one", () => {
    expect(sheets).toMatch(/\.page-title\s*\{[^}]*color:\s*var\(--ink\)/);
  });

  it("gives .delivery-progress__counts its own colour", () => {
    expect(sheets).toMatch(/\.delivery-progress__counts\s*\{[^}]*color:\s*var\(--ink\)/);
  });
});

describe("the project icon", () => {
  const icon = {
    project_id: 12,
    media_type: "image/png",
    width: 64,
    height: 64,
    byte_size: 120,
    sha256: "abc",
    version: 2,
    allowed_actions: {},
  };

  it("shows initials, not a broken image, when the bytes do not load", async () => {
    mount(
      <IconPanel
        projectId={12}
        projectName="Academy Platform"
        icon={icon as never}
        projectVersion={3}
        uploadAction={{ authorized: true, eligible: true, reason: null } as never}
        readOnly={false}
      />,
    );
    // jsdom has no object URLs, so the monogram is what renders; it carries the
    // project's initials rather than a single letter.
    expect(await screen.findByText("AP")).toBeInTheDocument();
    expect(document.querySelector("img.delivery-icon__image")).toBeNull();
  });

  it("does not stack a raw file input and a Remove button under the heading", async () => {
    mount(
      <IconPanel
        projectId={12}
        projectName="Academy Platform"
        icon={icon as never}
        projectVersion={3}
        uploadAction={{ authorized: true, eligible: true, reason: null } as never}
        readOnly={false}
      />,
    );
    fireEvent.click(await screen.findByRole("button", { name: /Project icon/i }));
    const input = await screen.findByLabelText("Replace the project icon");
    expect(input).toHaveAttribute("type", "file");
    // Still reachable by its label (the accessible control is unchanged), but
    // it is not the thing the header draws.
    expect(input.className).toContain("delivery-icon__file");
    expect(input.className).not.toContain("field");
  });

  it("keeps the icon controls behind a disclosure", async () => {
    mount(
      <IconPanel
        projectId={12}
        projectName="Academy Platform"
        icon={icon as never}
        projectVersion={3}
        uploadAction={{ authorized: true, eligible: true, reason: null } as never}
        readOnly={false}
      />,
    );
    const trigger = await screen.findByRole("button", { name: /Project icon/i });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(trigger);
    await waitFor(() => expect(trigger).toHaveAttribute("aria-expanded", "true"));
    expect(screen.getByLabelText("Replace the project icon")).toBeInTheDocument();
  });
});

describe("the mock delivery fixtures", () => {
  /* The visual-check fixtures are plain `.mjs` with no declarations, so the
     shape the assertions need is stated here rather than inferred. */
  async function boardTasks() {
    const { deliveryPayloads } = await import("../../scripts/w5-delivery-fixtures.mjs");
    return deliveryPayloads["/projects/12/tasks"] as { items?: unknown[] } | undefined;
  }

  it("gives each task only the actions its own status allows", async () => {
    const tasks = await boardTasks();
    const items = (tasks?.items ?? []) as Array<{
      status: string;
      allowed_actions: Record<string, { eligible: boolean | null }>;
    }>;
    expect(items.length).toBeGreaterThan(0);
    for (const task of items) {
      const submit = task.allowed_actions["task.submit"];
      const accept = task.allowed_actions["task.accept"];
      if (task.status === "in_review" || task.status === "accepted") {
        expect(submit?.eligible).not.toBe(true);
      }
      if (task.status === "accepted") {
        expect(accept?.eligible).not.toBe(true);
      }
    }
  });

});

describe("the reviews KPI strip", () => {
  it("lays the summary tiles out as one full-width grid", async () => {
    const reviewsCss = (await import("../components/delivery/reviews/reviews.css?raw")).default;
    expect(reviewsCss).toMatch(/\.delivery-reviews__summary\s*\{[^}]*grid-template-columns:\s*repeat\(5, minmax\(0, 1fr\)\)/);
  });

  it("colours the four age buckets apart", async () => {
    const reviewsCss = (await import("../components/delivery/reviews/reviews.css?raw")).default;
    for (const bucket of ["under_1d", "1d_to_3d", "3d_to_7d", "over_7d"]) {
      expect(reviewsCss).toContain(`.delivery-reviews__bar--${bucket} .d-track > span`);
    }
  });
});

describe("the theme is resolved before the first paint", () => {
  it("bootstraps data-theme in index.html, on the same contract as theme.tsx", async () => {
    const html = (await import("../../index.html?raw")).default;
    expect(html).toContain('localStorage.getItem("sigma-ui-theme")');
    expect(html).toContain('setAttribute("data-theme", resolved)');
    // The bootstrap must run before the module graph, or it is just a second
    // post-mount write.
    expect(html.indexOf('sigma-ui-theme')).toBeLessThan(html.indexOf('src="/src/main.tsx"'));
    // The three values it accepts are the provider's own.
    for (const pref of ['"light"', '"dark"', '"system"']) expect(html).toContain(pref);
  });

  it("keeps the provider from rewriting an attribute that already matches", async () => {
    const themeSource = (await import("../../src/app/theme.tsx?raw")).default;
    expect(themeSource).toMatch(
      /getAttribute\("data-theme"\) !== resolvedTheme[\s\S]{0,120}setAttribute\("data-theme", resolvedTheme\)/,
    );
  });
});
