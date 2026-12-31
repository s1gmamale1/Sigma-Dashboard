/**
 * The portfolio — `GET /projects`.
 *
 * Admin sees every project; everybody else sees the ones they are a member of,
 * so there is nothing on this screen about projects the visitor cannot see: an
 * unassigned manager's empty list and a non-member's empty list are the same
 * list, and the empty state says only that.
 *
 * Each card states the server's own progress pair and `complete`; the managers
 * are the `managers` array, not a guess from `my_authority`.
 */
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { useProjects } from "../../../lib/deliveryApi";
import type { ProjectList, ProjectSummary } from "../../../lib/deliveryApi";
import {
  ActionButton,
  countLabel,
  isActionLive,
  Pagination,
  readAnswered,
  useClearWhenWithdrawn,
  useCloseWhenReadOnly,
  useLastValidPage,
  useMobileReadOnly,
} from "../shared";
import { CreateProjectDialog } from "./CreateProjectDialog";
import { ProgressBar, ScreenState } from "./parts";

const PAGE_SIZE = 20;

type StatusFilter = "" | "active" | "archived";

export function ProjectPortfolio() {
  const [status, setStatus] = useState<StatusFilter>("");
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const readOnly = useMobileReadOnly();
  // The breakpoint renders no write control at all, which includes a dialog
  // that was opened before the window changed.
  useCloseWhenReadOnly(readOnly, () => setCreating(false));

  // The params object is the query key, so it has to be stable across renders.
  const params = useMemo(
    () => ({ status: status === "" ? null : status, limit: PAGE_SIZE, offset }),
    [status, offset],
  );
  const projects = useProjects(params);
  /* The create action, as the latest list read left it — read on every render,
     because the dialog it opens is a write control and a refetch that withdraws
     the action has to take that with the button. */
  const createAction = projects.data?.allowed_actions?.["project.create"];
  /** Is the create dialog actually on screen? The expression it is drawn with. */
  const createOpen = creating && !readOnly && isActionLive(createAction);
  /**
   * And the flag goes with the action behind it.
   *
   * `createOpen` already closes the dialog when a refetch withdraws
   * `project.create` — the *render* only. `creating` stayed `true`, so the next
   * list read to answer with the action back put the form on screen again, draft
   * and all, for a create nobody re-asked for. `CreateProjectDialog` keeps its
   * own always-mounted notice (it owns the write), so nothing is lost by
   * closing. See `useClearWhenWithdrawn`.
   *
   * A list read that has not answered is **not** a withdrawal: there is no
   * `allowed_actions` on it to be live while it is in flight, and a filter
   * change puts it back in flight under an open dialog. A list the server
   * **refused** has answered, though, and burying it is the widest withdrawal
   * this screen has — `readAnswered` is what tells a concealed read from a
   * pending one, which an absent `data` alone does not.
   */
  useClearWhenWithdrawn(
    !creating || !readAnswered(projects) || isActionLive(createAction),
    () => setCreating(false),
  );
  /* The same drain the Reviews queue has: a filter's last page can empty while
     somebody is on it (a project archived out of "Active"), and an empty page 20
     of 21 projects is a page that drained, not an empty portfolio. */
  const pastEnd = useLastValidPage({
    offset,
    limit: PAGE_SIZE,
    total: projects.data?.total,
    onOffsetChange: setOffset,
  });

  return (
    <section className="delivery-screen" aria-labelledby="delivery-portfolio-title">
      <header className="delivery-screen__head">
        <h1 className="page-title" id="delivery-portfolio-title">Projects</h1>
        {readOnly ? null : (
          <ActionButton action={createAction} onClick={() => setCreating(true)}>
            New project
          </ActionButton>
        )}
      </header>

      <div className="delivery-filters">
        <label className="field-label" htmlFor="portfolio-status">Status</label>
        <select
          id="portfolio-status"
          className="field"
          value={status}
          onChange={(event) => {
            setStatus(event.target.value as StatusFilter);
            setOffset(0);
          }}
        >
          <option value="">All</option>
          <option value="active">Active</option>
          <option value="archived">Archived</option>
        </select>
      </div>

      <ScreenState
        state={projects}
        empty="No projects to show."
        ready={(list: ProjectList) =>
          list.items.length === 0 ? (
            pastEnd ? (
              <Pagination
                label="Projects"
                offset={offset}
                limit={PAGE_SIZE}
                total={list.total}
                onOffsetChange={setOffset}
                busy={projects.isFetching}
              />
            ) : (
              <p className="support">No projects to show.</p>
            )
          ) : (
            <>
              <ul className="delivery-cards">
                {list.items.map((project) => (
                  <li key={project.id}>
                    <PortfolioCard project={project} />
                  </li>
                ))}
              </ul>
              <Pagination
                label="Projects"
                offset={offset}
                limit={PAGE_SIZE}
                total={list.total}
                onOffsetChange={setOffset}
                busy={projects.isFetching}
              />
            </>
          )
        }
      />

      <CreateProjectDialog
        open={createOpen}
        action={createAction}
        onClose={() => setCreating(false)}
      />
    </section>
  );
}

function PortfolioCard({ project }: { project: ProjectSummary }) {
  const headingId = `project-${project.id}-name`;
  return (
    <article className="delivery-card" aria-labelledby={headingId}>
      <header className="delivery-card__head">
        <h2 className="delivery-card__title" id={headingId}>
          <Link to={`/projects/${project.id}`}>{project.name}</Link>
        </h2>
        <span className={`chip ${project.status === "active" ? "chip--ok" : "chip--open"}`}>
          {project.status === "active" ? "Active" : "Archived"}
        </span>
      </header>
      {project.description ? <p className="delivery-card__description">{project.description}</p> : null}
      <ProgressBar
        ratio={project.progress.ratio}
        complete={project.progress.complete}
        label={`Accepted weight on ${project.name}`}
      />
      <p className="support">
        {project.counts.committed_tasks} of {countLabel(project.counts.tasks, "task")} committed ·{" "}
        {countLabel(project.counts.milestones, "milestone")} · {countLabel(project.counts.members, "member")}
      </p>
      {project.managers.length > 0 ? (
        <p className="support">
          {project.managers.length === 1 ? "Manager" : "Managers"}:{" "}
          {project.managers.map((manager) => manager.display_name).join(", ")}
        </p>
      ) : null}
    </article>
  );
}
