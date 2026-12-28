/**
 * W5 layout follow-up, two findings about the parts of the retry fix that are
 * visible when nothing has gone wrong:
 *
 * 1. The QueryState host is mounted in every state — that is what makes its
 *    `aria-live` region a live region, and what gives focus somewhere to stand
 *    when the Retry button goes away. But its parents (`.workarea`,
 *    `.w3-section`) are grids with a gap, so an empty host was still a grid
 *    item and every loaded page paid one extra gap for it. It has to leave the
 *    layout *without* `display: none` or `visibility: hidden`, either of which
 *    would stop the announcement and refuse the focus.
 * 2. Retry stays mounted and `aria-disabled` while the read it started runs
 *    (disabling the focused element blurs it), but only `[disabled]` was
 *    styled, so a pressed Retry still looked and hovered like a live control.
 *
 * The stylesheets are real here: vitest runs with `css: true`, so `w3.css`
 * arrives with the component and `app.css` is imported below exactly as
 * `main.tsx` imports it.
 */
import { act, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ApiError } from "../lib/api";
import { QueryState } from "../components/w3/primitives";
import "../design/app.css";

/** Every state the host renders nothing for. */
const QUIET = { preview: false, isLoading: false, isFetching: false, error: null };

/** The properties that decide whether a box is in the layout at all. */
function boxOf(el: Element) {
  const style = getComputedStyle(el);
  return { position: style.position, display: style.display, visibility: style.visibility };
}

describe("the always-mounted QueryState host", () => {
  it("leaves the layout while it has nothing to say, and stays a live region", () => {
    render(<QueryState query={QUIET} />);
    const host = screen.getByRole("status");
    expect(host.textContent).toBe("");

    const box = boxOf(host);
    // Out of flow: an absolutely positioned child of a grid is not a grid item,
    // so it takes no track and no gap. At its static position with a 1px box it
    // moves nothing and shows nothing.
    expect(box.position).toBe("absolute");
    // ...and still rendered, which is the whole point. `display: none` and
    // `visibility: hidden` both take the node out of the accessibility tree:
    // the success would never be announced and the focus below would be refused.
    expect(box.display).not.toBe("none");
    expect(box.visibility).not.toBe("hidden");
    expect(host.hasAttribute("hidden")).toBe(false);
    // No padding box to see: `.empty`'s own padding is what the gap was doubling.
    expect(host.className.split(/\s+/)).not.toContain("empty");

    host.focus();
    expect(document.activeElement).toBe(host);
    // Focus parked here is a bookmark, not a destination. A ring drawn on a
    // 1px box at the top of the content is the stray outline this forbids.
    // (read off the shorthand: jsdom does not expand `outline` into its parts)
    expect(getComputedStyle(host).outline).toBe("none");
  });

  it("rejoins the layout with something to say", () => {
    render(<QueryState query={{ ...QUIET, isLoading: true }} />);
    const host = screen.getByRole("status");
    expect(host.textContent).toContain("Loading records");

    const box = boxOf(host);
    // jsdom reports an unset `position` as the empty string, not as `static`.
    expect(["", "static"]).toContain(box.position);
    expect(box.display).toBe("grid");
    expect(host.className.split(/\s+/)).toContain("empty");
  });
});

/**
 * The look of `aria-disabled`. It is compared against a natively `[disabled]`
 * action rather than against literal colours, because "the same look" is the
 * requirement — if the disabled palette changes, both move together.
 */
describe("an aria-disabled action", () => {
  /** Everything a disabled action restyles, plus what hover would change. */
  const LOOK = ["background", "background-color", "color", "border-color", "box-shadow", "cursor", "opacity"] as const;

  function looks(el: Element) {
    const style = getComputedStyle(el);
    return Object.fromEntries(LOOK.map(prop => [prop, style.getPropertyValue(prop)]));
  }

  it("matches a natively disabled action, variant for variant", () => {
    for (const variant of ["action", "action action--quiet"]) {
      const { unmount } = render(<>
        <button type="button" className={variant} aria-disabled="true" data-kind="aria">Retry</button>
        <button type="button" className={variant} disabled data-kind="native">Retry</button>
      </>);
      const aria = document.querySelector('[data-kind="aria"]')!;
      const native = document.querySelector('[data-kind="native"]')!;
      expect(looks(native).cursor).toBe("not-allowed");
      expect(looks(aria)).toEqual(looks(native));
      unmount();
    }
  });

  it("is what a pressed Retry wears", () => {
    // The read the press started is still out. A `refetch` that settles at once
    // clears `retrying` from a microtask after `act` has returned — a React
    // state update outside `act`, warned about and beside the point: what this
    // asserts is how the control looks *while* the read it started runs.
    render(<QueryState query={{ ...QUIET, error: new ApiError("timed out", { status: 408, code: "timeout" }), refetch: () => new Promise<void>(() => undefined) }} />);
    const retry = screen.getByRole("button", { name: /retry/i });
    act(() => { retry.click(); });
    expect(retry.getAttribute("aria-disabled")).toBe("true");
    expect(getComputedStyle(retry).cursor).toBe("not-allowed");
  });
});
