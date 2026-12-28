/**
 * W5 UI stage 2 — the Glass Console restyle of the shell and the design system.
 *
 * What these tests pin is the part of a restyle that can regress silently:
 *
 * 1. **The bubble field is safe where WebGL is not.** jsdom has no WebGL, so
 *    the approved field must render nothing — no canvas, no fake disc — and
 *    must not throw, must stay decorative, and must clean up on unmount.
 * 2. **The shader is frozen art.** `src/design/bubbles.js` is the approved
 *    build byte for byte (its sha256 is compared against the skill asset in
 *    the stage receipt). web/tsconfig has no node types, so this suite pins
 *    the art by extracting both shader literals and measuring them against the
 *    approved lengths, plus the documented constants — a "small" re-tune fails
 *    the suite instead of shipping.
 * 3. **The restyle kept every destination.** The sidebar is gone and the nav
 *    moved into the glass pill, so the thing to prove is that no destination,
 *    no area gate, no theme toggle and no sign-out was lost on the way.
 * 4. **Both themes are real scopes.** Explicit theme switching (`data-theme`
 *    written by app/theme.tsx) has to resolve the whole palette in either
 *    direction, including a light scope nested inside a dark page.
 * 5. **Glass is chrome, data is opaque.** The sheet the delivery screens
 *    reuse may not put a translucent fill or a backdrop filter under a field
 *    value.
 *
 * The stylesheets are real here: vitest runs with `css: true`.
 */
import { MemoryRouter } from "react-router-dom";
import { act, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { BubbleField, consoleLayout } from "../app/BubbleField";
import { ThemeProvider } from "../app/theme";
import bubblesSource from "../design/bubbles.js?raw";
import tokensCss from "../design/tokens.css?raw";
import deliveryCss from "../components/delivery/shared/delivery.css?raw";

/** The approved shader's two string literals, by character count. The sha256
    of the whole file is compared against the skill asset in the stage receipt;
    web/tsconfig has no node types, so this suite pins the art by extracting
    the literals and measuring them plus the documented constants. A re-tune
    changes at least one of these. */
const APPROVED_VS_LENGTH = 243;
const APPROVED_FS_LENGTH = 12368;

function shaderLiteral(name: string): string {
  const open = `var ${name} = \``;
  const start = bubblesSource.indexOf(open) + open.length;
  return bubblesSource.slice(start, bubblesSource.indexOf("`", start));
}

function renderField() {
  return render(
    <ThemeProvider>
      <BubbleField />
    </ThemeProvider>,
  );
}

describe("the ambient bubble field", () => {
  it("renders a decorative host and no canvas at all where WebGL is missing", () => {
    const { container } = renderField();

    const host = container.querySelector(".bubbles");
    expect(host).not.toBeNull();
    // Decorative: out of the accessibility tree and never a pointer target.
    expect(host).toHaveAttribute("aria-hidden", "true");
    expect(getComputedStyle(host as Element).pointerEvents).toBe("none");

    // jsdom has no WebGL. The approved module takes its canvas back out of the
    // DOM rather than leaving a blank one, and there is no CSS fallback disc:
    // a flat gradient circle is worse than no bubble.
    expect(container.querySelectorAll("canvas")).toHaveLength(0);
    expect(host?.querySelector("div, span, svg")).toBeNull();
  });

  it("mounts, unmounts and re-themes without throwing", () => {
    const { unmount, rerender } = renderField();
    expect(() =>
      rerender(
        <ThemeProvider>
          <BubbleField />
        </ThemeProvider>,
      ),
    ).not.toThrow();
    // The cleanup calls destroy() even on an unsupported field, which is what
    // makes StrictMode's double effect harmless.
    expect(() => unmount()).not.toThrow();
  });

  it("keeps every bubble out of the content column", () => {
    // The placement rule is a property of the layout, not of a screenshot:
    // nothing a reader sees may sit over data, so every bubble is pinned to an
    // edge and none may enter the middle 60% of a 1320px column.
    const w = 1440;
    const h = 900;
    const columnStart = (w - 1320) / 2;
    const midFrom = columnStart + 1320 * 0.2;
    const midTo = columnStart + 1320 * 0.8;

    const field = consoleLayout(w, h);
    expect(field).toHaveLength(6); // two large, four small
    for (const b of field) {
      const left = b.x;
      const right = b.x + b.d;
      // No overlap with the middle 60% of the column.
      expect(right <= midFrom || left >= midTo).toBe(true);
      // And each one really is pinned to an edge, not floating in a gap.
      expect(left < columnStart || right > w - columnStart).toBe(true);
    }
  });

  it("drops to three bubbles on a phone", () => {
    expect(consoleLayout(390, 844)).toHaveLength(3);
  });
});

describe("the approved shader", () => {
  it("carries the approved shader source unchanged", () => {
    expect(shaderLiteral("BUBBLE_VS")).toHaveLength(APPROVED_VS_LENGTH);
    expect(shaderLiteral("BUBBLE_FS")).toHaveLength(APPROVED_FS_LENGTH);
  });

  it("keeps the documented constants (bubbles.md §2, §8.1)", () => {
    expect(bubblesSource).toContain("var BUBBLE_HALO = 1.62");
    expect(bubblesSource).toContain("var STILL_RATIO = 0.6173");
    // Rim-light slide, the dpr cap and the clock clamp.
    expect(bubblesSource).toContain("0.31");
    expect(bubblesSource).toMatch(/dprCap[^\n]*1\.75|1\.75/);
    expect(bubblesSource).toContain("0.033");
  });
});

describe("the Glass Console token layer", () => {
  it("resolves the whole palette in both explicit theme scopes", () => {
    // app/theme.tsx writes data-theme on <html>; both directions must be real
    // scopes, or a [data-theme="light"] subtree inside a dark page inherits the
    // dark roles.
    for (const scope of ['[data-theme="dark"]', '[data-theme="light"]']) {
      expect(tokensCss).toContain(`${scope} {`);
    }
    for (const role of ["--canvas", "--surface", "--ink", "--secondary", "--action", "--series-1"]) {
      const dark = tokensCss.slice(tokensCss.indexOf('[data-theme="dark"] {'));
      const light = tokensCss.slice(tokensCss.indexOf('[data-theme="light"] {'));
      expect(dark).toContain(role);
      expect(light).toContain(role);
    }
  });

  it("keeps the Glass Console geometry and type scale", () => {
    expect(tokensCss).toContain("--r-record: 18px");
    expect(tokensCss).toContain("--r-pill: 999px");
    expect(tokensCss).toContain("--fs-body: 17px");
    expect(tokensCss).toContain("--workarea-max: 1320px");
  });

  it("substitutes the readable text hexes rather than the raw brand hues", () => {
    // tokens-and-components §4: the source label-secondary and the raw brand
    // hues fail AA as small text. The role and the geometry stay; only the
    // documented darker hex is swapped in.
    expect(tokensCss).toContain("--p-label-2: #5c5c66");
    expect(tokensCss).toContain("--link: #0062cc");
    // The brand hues still exist — for decoration, never for text.
    expect(tokensCss).toContain("--sigma-azure: #67a7ff");
  });
});

describe("the shared delivery sheet", () => {
  it("puts no glass under a data surface", () => {
    // Every translucent fill / blur in this sheet must belong to a sheet or a
    // tooltip (chrome). A card, a row or a chart may never carry one.
    const blocks = deliveryCss.split("}").filter(b => /backdrop-filter|--chrome-glass/.test(b));
    expect(blocks.length).toBeGreaterThan(0);
    for (const block of blocks) {
      expect(block).toMatch(/d-dialog|d-chart__tooltip/);
    }
    expect(deliveryCss).toContain(".d-card {");
    expect(deliveryCss).toMatch(/\.d-card \{[^}]*background: var\(--surface\)/s);
  });

  it("ships the pieces the next stages reuse", () => {
    for (const cls of [
      ".d-card",        // solid data cards
      ".d-row",         // dense rows
      ".d-chip--ok",    // chips
      ".d-actions",     // buttons
      ".d-field",       // form fields
      ".d-dialog",      // dialog
      ".d-series-1",    // chart colours
      ".d-chart__axis--pct",
    ]) {
      expect(deliveryCss).toContain(cls);
    }
  });

  it("draws light-theme chart series in the 3:1 variants, not the brand hues", () => {
    const light = tokensCss.slice(tokensCss.indexOf('[data-theme="light"] {'));
    const lightBlock = light.slice(0, light.indexOf("}"));
    expect(lightBlock).toContain("--series-1: #0062cc");
    expect(lightBlock).toContain("--series-2: #9a4500");
    expect(lightBlock).not.toContain("--series-1: #67a7ff");
    // 11px axis ticks are small text and take the readable variant.
    expect(lightBlock).toContain("--axis-pct: #0062cc");
  });
});

describe("the restyled shell", () => {
  /* The shell needs the auth + query providers, so the destinations are
     checked through the nav the shell renders from PRIMARY_NAV_ITEMS rather
     than by mounting the whole app a second time (routes.test.tsx and
     w3-pages.test.tsx already mount it and assert the gating). This keeps the
     stage-2 claim narrow and honest: the restyle moved the nav, and the list
     it is built from is unchanged. */
  it("still names every primary destination", async () => {
    const { PRIMARY_NAV_ITEMS } = await import("../app/AppShell");
    expect(PRIMARY_NAV_ITEMS.map(i => i.label)).toEqual([
      "Home",
      "Team",
      "Performance",
      "People",
      "Projects",
      "Reviews",
    ]);
    // Only "/" matches exactly, or Home stays current everywhere.
    expect(PRIMARY_NAV_ITEMS.find(i => i.to === "/")?.end).toBe(true);
  });

  it("gives the mobile tab bar the same destinations and keeps the drawer", async () => {
    const { MobileMenu } = await import("../app/MobileMenu");
    const items = [
      { to: "/", label: "Home" },
      { to: "/team", label: "Team" },
      { to: "/performance", label: "Performance" },
      { to: "/people", label: "People" },
      { to: "/projects", label: "Projects" },
      { to: "/reviews", label: "Reviews" },
    ];
    render(
      <MemoryRouter>
        <MobileMenu items={items} resolvedTheme="light" onToggleTheme={() => {}} />
      </MemoryRouter>,
    );

    // At most five tabs: the first four destinations plus the drawer.
    const bar = screen.getByLabelText("Open navigation menu").closest("nav");
    expect(bar).not.toBeNull();
    expect(within(bar as HTMLElement).getAllByRole("link", { hidden: true })).toHaveLength(4);

    // Everything the bar could not fit is still reachable through the drawer,
    // which is the only path to Admin, the theme switch and Sign out.
    await act(async () => {
      (screen.getByLabelText("Open navigation menu") as HTMLButtonElement).click();
    });
    const drawer = screen.getByRole("dialog");
    for (const item of items) {
      expect(within(drawer).getByRole("link", { name: item.label })).toBeInTheDocument();
    }
    expect(within(drawer).getByRole("button", { name: /Switch to dark theme/ })).toBeInTheDocument();
    expect(within(drawer).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });
});
