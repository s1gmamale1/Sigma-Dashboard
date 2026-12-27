import type { ReactNode } from "react";
import { Navigate, Outlet, useLocation } from "react-router-dom";

import NotFoundPage from "../routes/NotFoundPage";
import { canReadArea } from "../lib/areas";
import type { AreaKey } from "../lib/types";
import { useAuth } from "../lib/auth";
import { loginPathFor } from "../lib/redirect";

/** Neutral placeholder while GET /session is still answering. */
export function SessionLoading() {
  return (
    <main className="workarea" id="main" aria-busy="true">
      <p className="support" role="status">
        Checking your session…
      </p>
    </main>
  );
}

/**
 * Wraps every app route except /login. While the session probe is in flight it
 * shows a neutral loading state; a signed-out visitor is sent to
 * /login?next=<path> with replace, so Back never lands on a guarded page.
 */
export function RequireSession() {
  const { status, user } = useAuth();
  const location = useLocation();

  if (status === "loading") return <SessionLoading />;
  if (status !== "authenticated" || !user) {
    return (
      <Navigate
        to={loginPathFor(location.pathname, location.search, location.hash)}
        replace
      />
    );
  }
  return <Outlet />;
}

/** All area denials are indistinguishable from unknown addresses. */
export function RequireArea({ area }: { area: AreaKey }) {
  const { user } = useAuth();
  return canReadArea(user, area) ? <Outlet /> : <NotFoundPage />;
}
export function RequireAdmin() {
  return <RequireArea area="administration" />;
}

/**
 * /login for someone already signed in goes to Home. If the sign-in just
 * happened on this page, the form owns the redirect (to a safe `next`), so
 * this guard steps aside and the two never race to different targets.
 */
export function RedirectIfSignedIn({
  children,
  signedInHere,
}: {
  children: ReactNode;
  signedInHere: boolean;
}) {
  const { status } = useAuth();
  if (status === "loading") return <SessionLoading />;
  if (status === "authenticated" && !signedInHere) return <Navigate to="/" replace />;
  return <>{children}</>;
}
