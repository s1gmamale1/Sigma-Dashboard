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
  const { status, user, passwordChangeRequired } = useAuth();
  const location = useLocation();

  if (status === "loading") return <SessionLoading />;
  // Before the Outlet, so the shell never mounts and not one W3 read is asked
  // for: the server would refuse every one of them with the same generic 403 a
  // denied area gets, and the visitor would be told the one thing they cannot
  // act on. `next` is deliberately not carried — after the change every session
  // is revoked and they sign in again from /login.
  if (passwordChangeRequired) return <Navigate to="/change-password" replace />;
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
 * The change-password screen's own gate, outside the shell. It is reachable
 * only while a signed-in, non-preview visitor actually owes the server a new
 * password: anybody else is sent where they belong, so the screen can never be
 * used as a way to render something over a session that does not exist.
 */
export function RequirePasswordChange({ children }: { children: ReactNode }) {
  const { status, user, passwordChangeRequired } = useAuth();
  if (status === "loading") return <SessionLoading />;
  if (status !== "authenticated" || !user) return <Navigate to="/login" replace />;
  if (!passwordChangeRequired) return <Navigate to="/" replace />;
  return <>{children}</>;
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
  const { status, passwordChangeRequired } = useAuth();
  if (status === "loading") return <SessionLoading />;
  // A pending change is where a signed-in visitor goes, here too: bouncing them
  // via "/" would only have RequireSession send them on in a second hop.
  if (status === "authenticated" && passwordChangeRequired) {
    return <Navigate to="/change-password" replace />;
  }
  if (status === "authenticated" && !signedInHere) return <Navigate to="/" replace />;
  return <>{children}</>;
}
