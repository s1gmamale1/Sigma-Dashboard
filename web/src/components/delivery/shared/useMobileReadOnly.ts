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
import { useEffect, useState } from "react";

export const MOBILE_QUERY = "(max-width: 860px)";

function matches(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return window.matchMedia(MOBILE_QUERY).matches;
}

export function useMobileReadOnly(): boolean {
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
