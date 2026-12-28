/**
 * The Overview tab — `GET /projects/{id}/progress`, plus the milestone titles
 * the progress rollup references.
 *
 * Progress here is never a bare percentage. It is the server's ratio, the
 * baseline it was measured against, the *original* baseline before any re-plan,
 * how much scope changed since (both the net delta and the number of changes,
 * because offsetting changes leave the delta at zero while work really moved),
 * and how much work was reopened. `complete` is the only thing that says a
 * project or a milestone is done.
 */
import { useMemo } from "react";

import { useProject, useProjectMilestones, useProjectProgress } from "../../../lib/deliveryApi";
import type { ProgressOut } from "../../../lib/deliveryApi";
import { formatDate, formatTimestamp } from "../../w3/primitives";
import { MembersPanel } from "./Members";
import { ScopeEditor } from "./ScopeEditor";
import { AcceptedTrend, Fact, Panel, ProgressBar, ScreenState } from "./parts";

const STATUS_LABELS: Record<ProgressOut["by_status"][number]["status"], string> = {
  todo: "Todo",
  in_progress: "In progress",
  in_review: "In review",
  accepted: "Accepted",
};

export interface ProjectScreenProps {
  projectId: number;
}

export function ProjectOverview({ projectId }: ProjectScreenProps) {
  const progress = useProjectProgress(projectId);
  const milestones = useProjectMilestones(projectId);
  const project = useProject(projectId);

  // The rollup names milestones by id only; their titles come from the
  // milestone list, and a rollup whose milestone this read has not returned
  // keeps its id rather than borrowing a title from the wrong row.
  const titles = useMemo(() => {
    const map = new Map<number, { title: string; due: string | null; status: string }>();
    for (const item of milestones.data?.items ?? []) {
      map.set(item.id, { title: item.title, due: item.due_date, status: item.status });
    }
    return map;
  }, [milestones.data]);

  return (
    <section className="delivery-screen" aria-label="Project overview">
      <ScreenState
        state={progress}
        empty="Nothing to show for this project."
        ready={(data: ProgressOut) => (
          <>
            <Panel title="Progress">
              <ProgressBar ratio={data.ratio} complete={data.complete} label="Accepted weight on this project" />
              <dl className="delivery-facts">
                <Fact label="Committed">{data.committed_weight} weight across {data.committed_task_count} tasks</Fact>
                <Fact label="Accepted">{data.accepted_weight} weight across {data.accepted_task_count} tasks</Fact>
                <Fact label="Not committed">{data.uncommitted.weight} weight across {data.uncommitted.task_count} tasks</Fact>
              </dl>
            </Panel>

            <Panel title="Work by status">
              <table className="delivery-table">
                <caption>Work by status</caption>
                <thead>
                  <tr>
                    <th scope="col">Status</th>
                    <th scope="col">Tasks</th>
                    <th scope="col">Weight</th>
                    <th scope="col">Committed weight</th>
                  </tr>
                </thead>
                <tbody>
                  {data.by_status.map((row) => (
                    <tr key={row.status}>
                      <th scope="row">{STATUS_LABELS[row.status]}</th>
                      <td>{row.task_count}</td>
                      <td>{row.weight}</td>
                      <td>{row.committed_weight}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Panel>

            <Panel title="Accepted weight by week">
              <AcceptedTrend points={data.accepted_trend} />
            </Panel>

            <Panel title="Baseline">
              <dl className="delivery-facts">
                <Fact label="Current baseline">
                  {data.baseline ? (
                    <>
                      Baseline {data.baseline.sequence} — {data.baseline.committed_weight} weight across{" "}
                      {data.baseline.committed_task_count} tasks, set {formatTimestamp(data.baseline.created_at)}
                      {data.baseline.created_by ? ` by ${data.baseline.created_by.display_name}` : ""}
                    </>
                  ) : (
                    "No baseline has been set."
                  )}
                </Fact>
                <Fact label="Original baseline">
                  {data.original_baseline ? (
                    <>
                      Baseline {data.original_baseline.sequence} — {data.original_baseline.committed_weight} weight across{" "}
                      {data.original_baseline.committed_task_count} tasks, set {formatTimestamp(data.original_baseline.created_at)}
                    </>
                  ) : (
                    "No baseline has been set."
                  )}
                </Fact>
                <Fact label="Scope since the baseline">
                  {data.scope_delta
                    ? `${signed(data.scope_delta.weight)} weight, ${signed(data.scope_delta.task_count)} tasks`
                    : "No baseline to compare against."}
                </Fact>
                {/* The net delta can be zero after offsetting changes, so the
                    number of changes is stated beside it, never instead of it. */}
                <Fact label="Scope history">
                  {data.scope_changes.total} scope changes — {data.scope_changes.committed_weight_added} added,{" "}
                  {data.scope_changes.committed_weight_removed} removed, {data.scope_changes.weight_changed_count} re-weighted
                  {data.scope_changes.last_at ? `, last ${formatTimestamp(data.scope_changes.last_at)}` : ""}
                </Fact>
                <Fact label="Reopened work">
                  {data.reopens.total} reopens
                  {data.reopens.tasks.length > 0 ? (
                    <ul className="delivery-list">
                      {data.reopens.tasks.map((task) => (
                        <li key={task.task_id}>
                          {task.task_title ?? `Task #${task.task_id}`} — {task.count}×, last {formatTimestamp(task.last_at)}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </Fact>
              </dl>
            </Panel>

            <Panel title="Milestones">
              {data.milestones.length === 0 ? (
                <p className="support">No milestones on this project.</p>
              ) : (
                <ol className="delivery-timeline">
                  {data.milestones.map((rollup) => {
                    const named = titles.get(rollup.milestone_id);
                    return (
                      <li key={rollup.milestone_id} className="delivery-timeline__item">
                        <p className="delivery-timeline__title">
                          {named?.title ?? `Milestone #${rollup.milestone_id}`}
                          {rollup.complete ? <span className="pill pill--good">Complete</span> : null}
                        </p>
                        <p className="support">
                          {rollup.accepted_task_count} of {rollup.committed_task_count} committed tasks accepted ·{" "}
                          {rollup.accepted_weight} of {rollup.committed_weight} weight
                          {named?.due ? ` · due ${formatDate(named.due)}` : ""}
                        </p>
                      </li>
                    );
                  })}
                </ol>
              )}
            </Panel>

            <ScopeEditor projectId={projectId} progress={data} />
            <MembersPanel projectId={projectId} addAction={project.data?.allowed_actions?.["member.add"]} />
          </>
        )}
      />
    </section>
  );
}

/** A delta is signed: "+40" and "−40" are different facts, "40" is neither. */
function signed(value: number): string {
  if (value > 0) return `+${value}`;
  if (value < 0) return `−${Math.abs(value)}`;
  return "0";
}
