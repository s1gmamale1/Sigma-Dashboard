import { createBrowserRouter, Link } from "react-router-dom";
import type { RouteObject } from "react-router-dom";

import { AppShell } from "./AppShell";
import HomePage from "../routes/HomePage";
import ProjectsPage from "../routes/ProjectsPage";
import ProjectOverviewPage from "../routes/ProjectOverviewPage";
import ReviewsPage from "../routes/ReviewsPage";
import TeamPage from "../routes/TeamPage";
import AdminPage from "../routes/AdminPage";

/**
 * Placeholder for "/login". The real LoginPage is another slot's file and gets
 * wired in on merge; this only keeps Sign out from landing on a dead route.
 */
function LoginPlaceholder() {
  return (
    <main className="workarea" id="main">
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Sign in</h1>
          <p className="support">
            Placeholder route. The sign-in form arrives with the auth slot; this
            page exists so the shell has somewhere to send Sign out.
          </p>
        </div>
        <div className="page-head__actions">
          <span className="chip chip--mock">MOCKED</span>
        </div>
      </div>
      <div className="record">
        <Link className="action action--quiet" to="/">
          Back to Home
        </Link>
      </div>
    </main>
  );
}

function NotFoundPage() {
  return (
    <>
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Page not found</h1>
          <p className="support">
            That address is not one of this build&rsquo;s routes.
          </p>
        </div>
      </div>
      <div className="record">
        <Link className="action action--quiet" to="/">
          Back to Home
        </Link>
      </div>
    </>
  );
}

/**
 * Exported as plain route objects so tests can mount them under
 * createMemoryRouter without a browser history.
 */
export const appRoutes: RouteObject[] = [
  {
    path: "/",
    element: <AppShell />,
    children: [
      { index: true, element: <HomePage /> },
      { path: "projects", element: <ProjectsPage /> },
      { path: "projects/:projectId", element: <ProjectOverviewPage /> },
      { path: "reviews", element: <ReviewsPage /> },
      { path: "team", element: <TeamPage /> },
      { path: "admin", element: <AdminPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
  { path: "/login", element: <LoginPlaceholder /> },
];

export const router = createBrowserRouter(appRoutes);
