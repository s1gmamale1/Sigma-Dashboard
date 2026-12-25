import { createBrowserRouter, Link } from "react-router-dom";
import type { RouteObject } from "react-router-dom";

import { AppShell } from "./AppShell";
import { RedirectIfSignedIn, RequireAdmin, RequireSession } from "./RequireSession";
import HomePage from "../routes/HomePage";
import ProjectsPage from "../routes/ProjectsPage";
import ProjectOverviewPage from "../routes/ProjectOverviewPage";
import ReviewsPage from "../routes/ReviewsPage";
import TeamPage from "../routes/TeamPage";
import AdminPage from "../routes/AdminPage";
import LoginPage from "../routes/LoginPage";
import { useState } from "react";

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
 *
 * Every app route sits behind RequireSession; only /login is public.
 */
export const appRoutes: RouteObject[] = [
  {
    element: <RequireSession />,
    children: [
      {
        path: "/",
        element: <AppShell />,
        children: [
          { index: true, element: <HomePage /> },
          { path: "projects", element: <ProjectsPage /> },
          { path: "projects/:projectId", element: <ProjectOverviewPage /> },
          { path: "reviews", element: <ReviewsPage /> },
          { path: "team", element: <TeamPage /> },
          {
            element: <RequireAdmin />,
            children: [{ path: "admin", element: <AdminPage /> }],
          },
          { path: "*", element: <NotFoundPage /> },
        ],
      },
    ],
  },
  { path: "/login", element: <LoginRoute /> },
];

export const router = createBrowserRouter(appRoutes);

function LoginRoute() {
  const [signedInHere, setSignedInHere] = useState(false);
  return (
    <RedirectIfSignedIn signedInHere={signedInHere}>
      <LoginPage onSignedIn={() => setSignedInHere(true)} />
    </RedirectIfSignedIn>
  );
}
