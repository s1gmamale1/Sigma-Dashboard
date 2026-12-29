import { useContext, useEffect, useRef } from "react";

import { ThemeContext } from "./theme";
import type { BubbleSpec } from "../design/bubbles";
/* Side-effect import: the frozen Glass Console field attaches `TuffBubbles` to
   `globalThis`. The shader is approved art and is never edited or re-tuned. */
import "../design/bubbles.js";
import "./bubbles.css";

/**
 * Ambient glass bubbles — the approved Glass Console background field.
 *
 * Placement rule (skill core rule 3 / references/bubbles.md §3): bubbles live
 * in the gutters beside the content column and in empty bands only. Nothing a
 * reader sees may sit over text, data, cards or tables, so every bubble this
 * layout emits is confined to the horizontal gutters outside the content
 * column — or, on a phone, to the bands behind the glass chrome (the top pill
 * and the floating tab bar), which is the approved phone treatment. None is
 * ever placed in the middle of the column, which is what makes "0 visible px
 * over a card body" a property of the layout rather than of a screenshot.
 *
 * Everything else comes free from the module: the canvas is decorative
 * (`aria-hidden`, `pointer-events: none`, behind the shell), reduced motion
 * renders exactly one still frame at t = 6.4 s and starts no loop, a hidden
 * tab burns no frames, and when WebGL is unavailable — jsdom, a blocklisted
 * GPU, a shader that will not link — nothing is rendered at all and every
 * method is a no-op. There is no CSS fallback disc: no bubble beats a fake one.
 */

/** Half of a gutter bubble sits outside the viewport (bubbles.md §3.1). */
const OFF_CANVAS = 0.48;

/** `--workarea-max`: the content column never grows past this. */
export const CONTENT_MAX = 1320;
/** `--sp-5`: the column's own horizontal padding, inside that maximum. */
export const COLUMN_PAD = 24;

function clamp(value: number, low: number, high: number): number {
  return Math.min(Math.max(value, low), high);
}

/**
 * The distance from a viewport edge to the first card edge: the centred
 * column's share of the leftover width, plus its padding. This is the whole
 * gutter a bubble has to live in, and it is what `bubbles.css` masks the field
 * down to. At 1440 it is 84px; at 1280, where the column has already stopped
 * growing, it is the 24px of padding and nothing more.
 */
export function columnEdge(w: number): number {
  return Math.max(0, (w - CONTENT_MAX) / 2) + COLUMN_PAD;
}

/**
 * The approved six at 1440x900, scaled from there, with every bubble pinned to
 * the left or right gutter so none can cross into the content column. Below
 * 760px it drops to three: behind the top glass pill, behind the floating tab
 * bar, and one at the edge.
 *
 * Stage 2 shot this wrong: the gutter was measured against the viewport rather
 * than against the column, so at 1280 — where the column fills the width — the
 * two large bubbles sat behind the breadcrumb and the page title and lapped the
 * edges of the metric cards. Every sphere's centre now sits outside
 * `columnEdge(w)`, it reaches at most three quarters of the way into the
 * gutter, and the CSS mask cuts the soft halo at the column edge, so the
 * placement is a property of the layout rather than of a screenshot.
 */
export function consoleLayout(w: number, h: number): BubbleSpec[] {
  const k = clamp(Math.min(w / 1440, h / 900), 0.55, 1.3);

  if (w < 760) {
    const top = 232 * k;
    const bar = 268 * k;
    const side = 128 * k;
    return [
      // Behind the 56px top pill, so the glass has something to refract.
      { d: top, x: w - top * 0.62, y: -top * 0.22, float: 27, delay: 0, ph: 0.21 },
      // Behind the floating tab bar's band, 16px off the bottom edge.
      { d: bar, x: -bar * 0.34, y: h - bar * 0.52, float: 33, delay: 1.8, ph: 0.68 },
      { d: side, x: w - side * OFF_CANVAS, y: h * 0.46, full: true, float: 21, delay: 3.1, ph: 0.44 },
    ];
  }

  const big = 300 * k;
  const bigR = 258 * k;
  const small = 124 * k;
  // How far a sphere may reach into the gutter. The last tenth is left to the
  // mask, which fades the halo out before the column starts.
  const reach = columnEdge(w) * 0.9;
  const nearReach = reach * 0.55;
  return [
    // Two large in the gutters: the body is off-canvas, the lit rim is what
    // the gutter shows.
    { d: big, x: reach - big, y: h * 0.26, float: 29, delay: 0, ph: 0.12 },
    { d: bigR, x: w - reach, y: h * 0.52, float: 34, delay: 2.4, ph: 0.61 },
    // Four small hanging off the left and right edges at different heights, in
    // the empty bands beside the column. Their tops, not their centres, are
    // what these offsets place.
    { d: small, x: nearReach - small, y: h * 0.07, full: true, float: 19, delay: 1.1, ph: 0.33 },
    { d: small * 0.82, x: nearReach - small * 0.82, y: h * 0.78, full: true, float: 23, delay: 3.2, ph: 0.77 },
    { d: small * 0.9, x: w - nearReach, y: h * 0.12, full: true, float: 22, delay: 0.6, ph: 0.19 },
    { d: small * 0.74, x: w - nearReach, y: h * 0.86, full: true, float: 26, delay: 2, ph: 0.88 },
  ];
}

export function BubbleField() {
  const host = useRef<HTMLDivElement>(null);
  /* Follow the app's explicit switch where there is one. Outside the shell
     (login, change-password, not-found) there is no provider, and "auto"
     resolves exactly the way tokens.css does: html[data-theme] wins, then
     prefers-color-scheme. A decoration never demands a provider. */
  const theme = useContext(ThemeContext)?.resolvedTheme ?? "auto";

  useEffect(() => {
    const node = host.current;
    const api = window.TuffBubbles;
    // No WebGL build on the page at all (a test environment, a blocked
    // bundle): render nothing rather than a fake disc.
    if (!node || !api) return;

    let field;
    try {
      field = api.mountBubbles(node, { theme, bubbles: consoleLayout });
    } catch {
      // A context the module could not take (jsdom has no WebGL) must not take
      // the shell down with it.
      return;
    }
    // Always clean up: the canvas, the resize observer, both listeners, the
    // frame and the GL objects. Leaking a second field doubles every frame,
    // and StrictMode mounts this effect twice in development.
    return () => field.destroy();
  }, [theme]);

  return <div className="bubbles" ref={host} aria-hidden="true" />;
}

export default BubbleField;
