/* The select caret is painted with two `currentColor` gradients (app.css,
   `select.field`), which is what gives the label its clearance at 1440/1280 —
   but forced colors (Windows High Contrast) replaces background images with
   none, so in that mode the gradients alone leave no dropdown indicator at all.
   These assertions pin both halves: the drawn caret and its padding stay, and a
   `forced-colors: active` block hands the mark back to the platform.
   Read off the sheet's text rather than through jsdom's CSSOM, which drops
   declarations it does not implement (`appearance` among them). */
import { describe, expect, it } from "vitest";
import appCss from "../design/app.css?raw";

/** The body of every `@media (forced-colors: active)` block in a sheet. */
function forcedColorsBlocks(css: string): string[] {
  const blocks: string[] = [];
  const opener = /@media\s*\(\s*forced-colors:\s*active\s*\)\s*\{/g;
  for (let match = opener.exec(css); match; match = opener.exec(css)) {
    let depth = 1;
    let i = match.index + match[0].length;
    const start = i;
    while (i < css.length && depth > 0) {
      if (css[i] === "{") depth += 1;
      else if (css[i] === "}") depth -= 1;
      i += 1;
    }
    blocks.push(css.slice(start, i - 1));
  }
  return blocks;
}

const SELECT_SELECTORS = [
  "select.field",
  "select.field.is-invalid",
  'select.field[aria-invalid="true"]',
];

describe("the select caret in forced colors", () => {
  it("keeps drawing the caret and its clearance padding by default", () => {
    const rule = /select\.field,[\s\S]*?\{([\s\S]*?)\}/.exec(appCss);
    expect(rule).not.toBeNull();
    const body = rule![1];
    expect(body).toMatch(/appearance:\s*none/);
    expect(body).toMatch(/padding-inline-end:\s*var\(--sp-6\)/);
    expect(body).toMatch(/linear-gradient\(45deg, transparent 50%, currentColor 50%\)/);
    expect(body).toMatch(/linear-gradient\(135deg, currentColor 50%, transparent 50%\)/);
  });

  it("restores the native arrow where background images are suppressed", () => {
    const body = forcedColorsBlocks(appCss).find((block) => block.includes("select.field"));
    expect(body, "app.css has no forced-colors rule for select.field").toBeDefined();
    for (const selector of SELECT_SELECTORS) {
      expect(body).toContain(selector);
    }
    expect(body).toMatch(/appearance:\s*auto/);
    // Our gradients go with it, so a UA that does keep them draws no second caret.
    expect(body).toMatch(/background-image:\s*none/);
    // The padding is not reverted: the clearance holds in forced colors too.
    expect(body).not.toMatch(/padding-inline-end/);
  });
});
