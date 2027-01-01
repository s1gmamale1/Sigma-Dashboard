import { Suspense, lazy } from "react";
import type { ReactNode } from "react";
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
import {
  ProjectActivityRoute,
  ProjectMilestonesRoute,
  ProjectOverviewRoute,
  ProjectPortfolio,
  ProjectWorkspace,
} from "../components/delivery/project";
import { TaskRecordRoute, WorkBoardRoute } from "../components/delivery/work";
import { ReviewsQueue } from "../components/delivery/reviews";
import TeamPage from "../routes/TeamPage";
import AdminPage from "../routes/AdminPage";
import LoginPage from "../routes/LoginPage";
import NotFoundPage from "../routes/NotFoundPage";
import PerformancePage, { PerformanceDetailPage } from "../routes/PerformancePage";
import PeoplePage, { PersonPage } from "../routes/PeoplePage";
import AdministrationPage from "../routes/AdministrationPage";
import { useState } from "react";

/* -------------------------------------------------------------------------- */
/* The Documents tab — loaded on demand                                         */
/* -------------------------------------------------------------------------- */

/**
 * Both documents screens come out of **one** dynamic import, so the tab is one
 * chunk and one request: the second `lazy()` resolves from the module cache.
 * `lazy()` wants a module whose `default` is a component, which is why each one
 * maps the named adapter onto `default` rather than the module exporting one —
 * `components/delivery/documents/index.tsx` has two entry points and no single
 * "the" component.
 *
 * The split exists because this tab is the one part of the app a visitor may
 * never open: its two screens, three dialogs and the 43-state copy table of plan
 * §11 are around a tenth of the bundle, and none of it is needed to render Home.
 */
const ProjectDocumentsRoute = lazy(() =>
  import("../components/delivery/documents").then((module) => ({ default: module.ProjectDocumentsRoute })),
);
const DocumentRecordRoute = lazy(() =>
  import("../components/delivery/documents").then((module) => ({ default: module.DocumentRecordRoute })),
);

/**
 * What stands in while that chunk is on the wire.
 *
 * A real state rather than a blank frame: the workspace shell, its identity
 * header and the tab rail are already on screen — this is the panel below them,
 * and it says which tab is arriving. `role="status"` so a screen reader is told
 * too, and the same `d-card` the loaded panel uses, so nothing jumps when the
 * chunk lands.
 */
function LazyTab({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Suspense
      fallback={
        <section className="delivery-screen" aria-label={label}>
          <section className="d-card delivery-panel">
            <p className="support" role="status">
              Loading the {label} tab…
            </p>
          </section>
        </section>
      }
    >
      {children}
    </Suspense>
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
          { element: <RequireArea area="home" />, children: [{ index: true, element: <HomePage /> }] },
          { element: <RequireArea area="projects" />, children: [
            { path: "projects", element: <ProjectPortfolio /> },
            {
              // The workspace shell owns the identity header and the sub-nav;
              // each tab is a real sub-route under it, so a tab is linkable,
              // reloadable and back-navigable.
              path: "projects/:projectId",
              element: <ProjectWorkspace />,
              children: [
                { index: true, element: <ProjectOverviewRoute /> },
                { path: "work", element: <WorkBoardRoute /> },
                { path: "work/:taskId", element: <TaskRecordRoute /> },
                { path: "milestones", element: <ProjectMilestonesRoute /> },
                {
                  path: "documents",
                  element: (
                    <LazyTab label="Documents">
                      <ProjectDocumentsRoute />
                    </LazyTab>
                  ),
                },
                {
                  path: "documents/:documentId",
                  element: (
                    <LazyTab label="Documents">
                      <DocumentRecordRoute />
                    </LazyTab>
                  ),
                },
                { path: "activity", element: <ProjectActivityRoute /> },
              ],
            },
            // GET /api/v1/platform/reviews is gated on the projects area
            // (`delivery/reviews.py:47`, `require_area("projects")`), so the
            // screen is gated on it too — otherwise the page renders for someone
            // whose every read answers the generic 404.
            { path: "reviews", element: <ReviewsQueue /> },
          ] },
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
