import { createBrowserRouter } from "react-router-dom";
import type { RouteObject } from "react-router-dom";

import { AppShell } from "./AppShell";
import {
  RedirectIfSignedIn,
  RequireAdmin,
  RequireArea,
  RequirePasswordChange,
  RequireSession,
} from "./RequireSession";
import ChangePasswordPage from "../routes/ChangePasswordPage";
import HomePage from "../routes/HomePage";
import ProjectsPage from "../routes/ProjectsPage";
import ProjectOverviewPage from "../routes/ProjectOverviewPage";
import ReviewsPage from "../routes/ReviewsPage";
import TeamPage from "../routes/TeamPage";
import AdminPage from "../routes/AdminPage";
import LoginPage from "../routes/LoginPage";
import NotFoundPage from "../routes/NotFoundPage";
import PerformancePage, { PerformanceDetailPage } from "../routes/PerformancePage";
import PeoplePage, { PersonPage } from "../routes/PeoplePage";
import AdministrationPage from "../routes/AdministrationPage";
import { useState } from "react";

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
          { element: <RequireArea area="home" />, children: [{ index: true, element: <HomePage /> }] },
          { element: <RequireArea area="projects" />, children: [
            { path: "projects", element: <ProjectsPage /> },
            { path: "projects/:projectId", element: <ProjectOverviewPage /> },
          ] },
          { path: "reviews", element: <ReviewsPage /> },
          { element: <RequireArea area="team" />, children: [{ path: "team", element: <TeamPage /> }] },
          { element: <RequireArea area="performance" />, children: [
            { path: "performance", element: <PerformancePage /> },
            { path: "performance/:personId", element: <PerformanceDetailPage /> },
          ] },
          { element: <RequireArea area="people" />, children: [
            { path: "people", element: <PeoplePage /> },
            { path: "people/:personId", element: <PersonPage /> },
          ] },
          { element: <RequireArea area="administration" />, children: [{ path: "administration", element: <AdministrationPage /> }] },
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
  // Outside RequireSession and outside the shell: while a password change is
  // pending the shell may not mount, and no W3 read may be asked for.
  {
    path: "/change-password",
    element: (
      <RequirePasswordChange>
        <ChangePasswordPage />
      </RequirePasswordChange>
    ),
  },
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
