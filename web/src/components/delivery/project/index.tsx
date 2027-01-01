/**
 * The projects area: portfolio, the workspace shell and its Overview,
 * Milestones and Activity tabs.
 *
 * `projectId` is a prop, not a `useParams()` call per screen: the workspace
 * shell parses the router param once, answers an unusable id with the generic
 * not-found *without asking the server*, and passes the number down through the
 * outlet. A screen that takes the number cannot send `/projects/NaN`.
 *
 * The Documents tab is here but lives behind `React.lazy` (`router.tsx`), so its
 * screens, dialogs and §11 copy table are not in the chunk the app boots from.
 * Its route element is the only tab element the shell does not import directly,
 * which is the whole point of the split.
 */
import { useState } from "react";
import { NavLink, Outlet, useOutletContext, useParams } from "react-router-dom";

import NotFoundPage from "../../../routes/NotFoundPage";
import { useCrumbTitle } from "../../../app/crumbTitles";
import { parseRecordId, useProject } from "../../../lib/deliveryApi";
import {
  ActionButton,
  countLabel,
  draftRefresh,
  isActionLive,
  readAnswered,
  useClearWhenWithdrawn,
  useCloseWhenReadOnly,
  useMobileReadOnly,
} from "../shared";
import { IconPanel } from "./IconPanel";
import { ProjectEditDialog } from "./ProjectEditDialog";
import "./project.css";

export { ProjectPortfolio } from "./Portfolio";
export { ProjectOverview } from "./Overview";
export { ProjectMilestones } from "./Milestones";
export { ProjectActivity } from "./Activity";
export { MembersPanel } from "./Members";
export { AddMemberForm } from "./AddMemberForm";
export { ScopeEditor } from "./ScopeEditor";
export { IconPanel } from "./IconPanel";
export { AcceptedTrend, ProgressBar, ScreenState, WriteNotice, ratioText } from "./parts";

import { ProjectOverview } from "./Overview";
import { ProjectMilestones } from "./Milestones";
import { ProjectActivity } from "./Activity";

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
/* Workspace shell — /projects/:projectId                                      */
/* -------------------------------------------------------------------------- */

const WORKSPACE_TABS = [
  { to: ".", end: true, label: "Overview" },
  { to: "work", end: false, label: "Work" },
  { to: "milestones", end: false, label: "Milestones" },
  { to: "documents", end: false, label: "Documents" },
  { to: "activity", end: false, label: "Activity" },
] as const;

/**
 * The shell every project tab renders inside — identity header, the five-tab
 * sub-nav, and the outlet.
 */
export function ProjectWorkspace() {
  const { projectId: raw } = useParams();
  const projectId = parseRecordId(raw);
  const project = useProject(projectId);
  const mobileReadOnly = useMobileReadOnly();
  const [editing, setEditing] = useState(false);
  useCloseWhenReadOnly(mobileReadOnly, () => setEditing(false));
  /**
   * And the flag goes with `project.update`.
   *
   * The dialog's `open` below already closes it when a refetch demotes the
   * visitor — the *render* only. `editing` stayed `true`, so the next read to
   * answer with the action back (a retried read, a tab return, the refetch a
   * failed save's own Try again sets off) put the editor on screen again, draft
   * and all, for an edit nobody re-asked for. `ProjectEditDialog` keeps its own
   * always-mounted notice, so the save's outcome is not lost by closing. See
   * `useClearWhenWithdrawn`.
   *
   * A record the read has not produced is **not** a withdrawal: this shell is
   * one component for every `/projects/:projectId`, so a walk to a sibling is a
   * param change with the next read in flight, and there is no `project.update`
   * on it to be live until it answers.
   *
   * A record the server **refused** is a different answer, not a missing one.
   * The page below is the generic not-found — a refused project is
   * indistinguishable from a missing one by contract — and `editing` outlived
   * it, so a later authorized read (this screen's own retry, a tab return) put
   * the editor back over a project the visitor had just been told was not
   * there. `readAnswered` reads the burial `project.data === undefined` hides.
   */
  useClearWhenWithdrawn(
    !editing || !readAnswered(project) || isActionLive(project.data?.allowed_actions?.["project.update"]),
    () => setEditing(false),
  );
  // The trail says "Academy Platform", not "12". Published while this shell is
  // mounted and dropped with it, so no name outlives the record it came from.
  useCrumbTitle(projectId === null ? null : `/projects/${projectId}`, project.data?.name);

  // An id this app cannot turn into a record id is answered here, with no
  // request at all — asking would only get the same generic 404 back.
  if (projectId === null) return <NotFoundPage />;
  // A refused project is indistinguishable from a missing one by contract, so
  // the page is the generic not-found, decided before anything else renders.
  if (project.denied) return <NotFoundPage />;

  const record = project.data;
  // The version the project's own writes are guarded on. The `ETag` is the
  // authority; the body's `version` is the fallback for a proxy that strips it.
  const version = project.version ?? record?.version ?? null;

  return (
    <div className="delivery-workspace" data-read-only={mobileReadOnly ? "true" : undefined}>
      <header className="delivery-workspace__head">
        {record ? (
          <IconPanel
            projectId={projectId}
            projectName={record.name}
            icon={record.icon}
            projectVersion={version}
            uploadAction={record.allowed_actions?.["icon.upload"]}
            readOnly={mobileReadOnly}
          />
        ) : null}
        <div className="delivery-workspace__identity">
          {/* One title row and one meta line — the approved header is two lines
              tall, and every fact the three-line version carried is still here,
              joined rather than stacked. */}
          <div className="delivery-workspace__titlerow">
            <h1 className="page-title delivery-workspace__title">{record?.name ?? "Project"}</h1>
            {record ? (
              <span className={`chip ${record.status === "active" ? "chip--ok" : "chip--open"}`}>
                {record.status === "active" ? "Active" : "Archived"}
              </span>
            ) : null}
          </div>
          {record ? (
            <p className="delivery-workspace__meta support">
              <span className="delivery-workspace__slug">{record.slug}</span>
              <span>{countLabel(record.counts.members, "member")}</span>
              {record.managers.length > 0 ? (
                <span>
                  {record.managers.length === 1 ? "Manager" : "Managers"}:{" "}
                  {record.managers.map((manager) => manager.display_name).join(", ")}
                </span>
              ) : null}
              {record.description ? <span>{record.description}</span> : null}
            </p>
          ) : project.isLoading ? (
            <p className="support" role="status">Loading records…</p>
          ) : (
            <p className="support" role="status">This project is unavailable right now.</p>
          )}
        </div>
        {record && !mobileReadOnly ? (
          <div className="delivery-workspace__actions">
            <ActionButton action={record.allowed_actions?.["project.update"]} onClick={() => setEditing(true)}>
              Edit project
            </ActionButton>
          </div>
        ) : null}
      </header>

      <nav className="delivery-workspace__tabs tabs" aria-label="Project sections">
        {WORKSPACE_TABS.map((tab) => (
          <NavLink key={tab.label} to={tab.to} end={tab.end} relative="path">
            {tab.label}
          </NavLink>
        ))}
      </nav>

      <Outlet context={{ projectId } satisfies WorkspaceContext} />

      {/* Open while the shell is wide *and* the server still offers the edit: a
          refetch that demotes the visitor takes the Edit button above with it,
          and this dialog is a write control too. */}
      {record ? (
        <ProjectEditDialog
          open={editing && !mobileReadOnly && isActionLive(record.allowed_actions?.["project.update"])}
          project={record}
          version={version}
          // What bounds the dialog's wait for a record its own save moved on:
          // while this read is out there is an answer coming, once it is not the
          // newest record this app holds is the newest there is, and if it never
          // answers the dialog offers to ask again rather than spinning.
          refresh={draftRefresh(project)}
          onClose={() => setEditing(false)}
        />
      ) : null}
    </div>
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
