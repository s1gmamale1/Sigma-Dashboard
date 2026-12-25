import type { ReactNode } from "react";
import { Navigate, Outlet, useLocation } from "react-router-dom";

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

/**
 * /admin is limited to the "admin" role from GET /session (Leonardo's contract
 * returns `role` and `permissions`; only admin has the users area). The
 * mocked preview user is a viewer, so it does not see Admin either.
 */
export function RequireAdmin() {
  const { user } = useAuth();
  if (!user || user.role !== "admin") return <Navigate to="/" replace />;
  return <Outlet />;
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
