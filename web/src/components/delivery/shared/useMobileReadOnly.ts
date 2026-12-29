/**
 * The one place the delivery screens ask "is this the mobile shell?".
 *
 * 860px is the existing Direction B breakpoint (`src/design/app.css`,
 * `src/app/mobile-menu.css`), not a new one. At or below it the projects
 * surfaces — portfolio, workspace, board, task detail, milestones, activity,
 * members, scope and icon — are readable and **read-only**: no write control is
 * rendered at all, while filters and navigation stay. A single hook rather than
 * a CSS rule per screen, because hiding a button with CSS leaves it in the
 * accessibility tree and in the tab order, which is not read-only.
 *
 * Home, Team Tonight and Reviews are fully usable on mobile and do not call it.
 */
import { useEffect, useRef, useState } from "react";

export const MOBILE_QUERY = "(max-width: 860px)";

function matches(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return window.matchMedia(MOBILE_QUERY).matches;
}

/**
 * Is this the compact shell? The same measurement `useMobileReadOnly` makes,
 * under the name a screen that is *not* read-only on mobile asks it by: Reviews
 * lays the selected panel out differently down here, and calling a hook named
 * "read only" for a layout decision would read as a rule it is not.
 */
export function useCompactShell(): boolean {
  const [mobile, setMobile] = useState(matches);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(MOBILE_QUERY);
    const onChange = () => setMobile(query.matches);
    // Re-read on mount as well: a rotation or a resize between the initial
    // state and this effect would otherwise be missed.
    onChange();
    // `addEventListener` on MediaQueryList, with the legacy `addListener` as the
    // fallback some embedded webviews still only have.
    if (typeof query.addEventListener === "function") {
      query.addEventListener("change", onChange);
      return () => query.removeEventListener("change", onChange);
    }
    query.addListener(onChange);
    return () => query.removeListener(onChange);
  }, []);

  return mobile;
}

export function useMobileReadOnly(): boolean {
  return useCompactShell();
}

/**
 * Close whatever is open when the shell becomes read-only.
 *
 * Hiding the launch button is not enough: a dialog opened on a desktop width
 * stays mounted through a rotation or a window resize, and it keeps its own
 * submit control — so the surface that is supposed to render no write control
 * at all still had one, on top of the records. Every screen whose dialogs are
 * gated on `readOnly` also dismisses them here, so there is one place the rule
 * is written rather than five `useEffect`s that can each be forgotten.
 *
 * `close` is read through a ref so an inline arrow at the call site does not
 * re-run this on every render.
 */
export function useCloseWhenReadOnly(readOnly: boolean, close: () => void): void {
  const closeRef = useRef(close);
  closeRef.current = close;
  useEffect(() => {
    if (readOnly) closeRef.current();
  }, [readOnly]);
}
