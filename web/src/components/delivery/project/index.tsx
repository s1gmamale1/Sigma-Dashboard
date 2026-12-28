/**
 * The projects area: portfolio, the workspace shell and its Overview,
 * Milestones and Activity tabs.
 *
 * Stage 1 fixes the module boundary — the exported component names, their props
 * and the route wiring — so the later stages can fill Overview, Milestones and
 * Activity in parallel without colliding. Each screen below renders its real
 * reads' loading, empty and error states and nothing else: no invented project,
 * no placeholder row, no MOCKED badge.
 *
 * `projectId` is a prop, not a `useParams()` call per screen: the workspace
 * shell parses the router param once, answers an unusable id with the generic
 * not-found *without asking the server*, and passes the number down through the
 * outlet. A screen that takes the number cannot send `/projects/NaN`.
 */
import { NavLink, Outlet, useOutletContext, useParams } from "react-router-dom";

import NotFoundPage from "../../../routes/NotFoundPage";
import { parseRecordId, useProject, useProjectActivity, useProjectMilestones, useProjects } from "../../../lib/deliveryApi";
import { useMobileReadOnly } from "../shared";
import "./project.css";

/** What the workspace shell hands to every tab below it. */
export interface WorkspaceContext {
  projectId: number;
}

export function useWorkspaceContext(): WorkspaceContext {
  return useOutletContext<WorkspaceContext>();
}

export interface ProjectScreenProps {
  projectId: number;
}

/* -------------------------------------------------------------------------- */
/* Portfolio — /projects                                                       */
/* -------------------------------------------------------------------------- */

export function ProjectPortfolio() {
  const projects = useProjects();
  return (
    <section className="delivery-screen" aria-labelledby="delivery-portfolio-title">
      <h1 className="page-title" id="delivery-portfolio-title">Projects</h1>
      <ScreenState
        state={projects}
        empty="No projects to show."
        /* Stage 2 renders the portfolio cards here, from `projects.data.items`. */
        ready={() => null}
      />
    </section>
  );
}

/* -------------------------------------------------------------------------- */
/* Workspace shell — /projects/:projectId                                      */
/* -------------------------------------------------------------------------- */

const WORKSPACE_TABS = [
  { to: ".", end: true, label: "Overview" },
  { to: "work", end: false, label: "Work" },
  { to: "milestones", end: false, label: "Milestones" },
  { to: "activity", end: false, label: "Activity" },
] as const;

/**
 * The shell every project tab renders inside — identity header, the four-tab
 * sub-nav, and the outlet. There is no Documents tab: the documents API does not
 * exist, and a dimmed tab that cannot be opened is a promise this build cannot
 * keep.
 */
export function ProjectWorkspace() {
  const { projectId: raw } = useParams();
  const projectId = parseRecordId(raw);
  const project = useProject(projectId);
  const mobileReadOnly = useMobileReadOnly();

  // An id this app cannot turn into a record id is answered here, with no
  // request at all — asking would only get the same generic 404 back.
  if (projectId === null) return <NotFoundPage />;
  // A refused project is indistinguishable from a missing one by contract, so
  // the page is the generic not-found, decided before anything else renders.
  if (project.denied) return <NotFoundPage />;

  return (
    <div className="delivery-workspace" data-read-only={mobileReadOnly ? "true" : undefined}>
      <header className="delivery-workspace__head">
        <h1 className="page-title">{project.data?.name ?? "Project"}</h1>
      </header>
      <nav className="delivery-workspace__tabs tabs" aria-label="Project sections">
        {WORKSPACE_TABS.map((tab) => (
          <NavLink key={tab.label} to={tab.to} end={tab.end} relative="path">
            {tab.label}
          </NavLink>
        ))}
      </nav>
      <Outlet context={{ projectId } satisfies WorkspaceContext} />
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* The tabs                                                                    */
/* -------------------------------------------------------------------------- */

export function ProjectOverview({ projectId }: ProjectScreenProps) {
  const project = useProject(projectId);
  return (
    <section className="delivery-screen" aria-label="Project overview">
      <ScreenState state={project} empty="Nothing to show for this project." ready={() => null} />
    </section>
  );
}

export function ProjectMilestones({ projectId }: ProjectScreenProps) {
  const milestones = useProjectMilestones(projectId);
  return (
    <section className="delivery-screen" aria-label="Milestones">
      <ScreenState state={milestones} empty="No milestones on this project." ready={() => null} />
    </section>
  );
}

export function ProjectActivity({ projectId }: ProjectScreenProps) {
  const activity = useProjectActivity(projectId);
  return (
    <section className="delivery-screen" aria-label="Activity">
      <ScreenState state={activity} empty="No recorded activity on this project." ready={() => null} />
    </section>
  );
}

/* -------------------------------------------------------------------------- */
/* Route adapters                                                              */
/* -------------------------------------------------------------------------- */

/** Each tab's route element: read the shell's id, hand it over as a prop. */
export function ProjectOverviewRoute() {
  return <ProjectOverview projectId={useWorkspaceContext().projectId} />;
}
export function ProjectMilestonesRoute() {
  return <ProjectMilestones projectId={useWorkspaceContext().projectId} />;
}
export function ProjectActivityRoute() {
  return <ProjectActivity projectId={useWorkspaceContext().projectId} />;
}

/* -------------------------------------------------------------------------- */
/* Shared read state                                                           */
/* -------------------------------------------------------------------------- */

interface ReadState<T> {
  data: T | undefined;
  isLoading: boolean;
  error: unknown;
  denied?: boolean;
  concealed?: boolean;
  preview?: boolean;
}

/**
 * Loading, unavailable, empty or ready — in that order, and decided before the
 * first row renders. React Query keeps the last successful `data` through a
 * later failure, which is why "ready" is last and never shares the screen with
 * an error banner.
 */
export function ScreenState<T>({ state, empty, ready }: { state: ReadState<T>; empty: string; ready: (data: T) => React.ReactNode }) {
  if (state.preview) return <p className="support">Sign in to see delivery records.</p>;
  if (state.isLoading) return <p className="support" role="status">Loading records…</p>;
  if (state.error !== null && state.error !== undefined) {
    return <p className="support" role="status">These records are unavailable right now.</p>;
  }
  if (state.concealed || state.data === undefined) return <p className="support">{empty}</p>;
  return <>{ready(state.data)}</>;
}
