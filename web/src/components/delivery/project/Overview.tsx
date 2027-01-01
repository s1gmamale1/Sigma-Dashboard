/**
 * The Overview tab — `GET /projects/{id}/progress`, plus the milestone titles
 * the progress rollup references.
 *
 * The approved workspace is two columns: delivery progress on the left (the
 * server's ratio as a ring, the committed weight split by status as one stacked
 * bar, what scope has done since the baseline, and the accepted trend) and work
 * by status on the right. Milestones, the baseline record, the scope editor and
 * the members follow underneath. Below 860px the columns stack.
 *
 * Progress here is never a bare percentage. It is the server's ratio, the
 * baseline it was measured against, the *original* baseline before any re-plan,
 * how much scope changed since (both the net delta and the number of changes,
 * because offsetting changes leave the delta at zero while work really moved),
 * and how much work was reopened. `complete` is the only thing that says a
 * project or a milestone is done.
 */
import { useMemo } from "react";
import type { CSSProperties } from "react";

import { useProject, useProjectMilestones, useProjectProgress } from "../../../lib/deliveryApi";
import type { ProgressOut } from "../../../lib/deliveryApi";
import { formatDate, formatTimestamp } from "../../w3/primitives";
import { MembersPanel } from "./Members";
import { ScopeEditor } from "./ScopeEditor";
import { AcceptedTrend, Fact, Panel, ScreenState, ratioText } from "./parts";

type StatusKey = ProgressOut["by_status"][number]["status"];

const STATUS_LABELS: Record<StatusKey, string> = {
  todo: "Todo",
  in_progress: "In progress",
  in_review: "In review",
  accepted: "Accepted",
};

/**
 * Which series hue each status takes, so the stacked bar, the legend and the
 * right-hand column all tell the same story in the same colour. The status is
 * always named in text beside its mark — the colour adds to the reading, it
 * never carries it.
 */
const STATUS_SERIES: Record<StatusKey, number> = {
  todo: 4,
  in_progress: 3,
  in_review: 2,
  accepted: 1,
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
    <section className="delivery-screen delivery-overview" aria-label="Project overview">
      <ScreenState
        state={progress}
        empty="Nothing to show for this project."
        ready={(data: ProgressOut) => (
          <>
            <div className="delivery-overview__top">
              <Panel title="Delivery progress">
                <div className="delivery-overview__progress">
                  <ProgressRing ratio={data.ratio} complete={data.complete} />
                  <div className="delivery-overview__progress-facts">
                    <p className="delivery-overview__headline">
                      <span className="num">{ratioText(data.ratio)}</span> committed weight accepted
                    </p>
                    <p className="support">
                      {data.accepted_task_count} of {data.committed_task_count} committed tasks accepted ·{" "}
                      {data.committed_weight} committed weight · {data.uncommitted.weight} weight across{" "}
                      {data.uncommitted.task_count} tasks not committed
                    </p>
                    <CommittedStack rows={data.by_status} />
                  </div>
                </div>

                {/* Since the baseline. The net delta can be zero after
                    offsetting changes, so the number of changes stands beside
                    it, never instead of it — and reopens are their own fact. */}
                <ul className="delivery-overview__chips" aria-label="Since the baseline">
                  <li className="chip chip--open">
                    {data.scope_delta
                      ? `Scope ${signed(data.scope_delta.weight)} weight · ${signed(data.scope_delta.task_count)} tasks`
                      : "No baseline to compare against"}
                  </li>
                  <li className="chip chip--open">
                    {data.scope_changes.total} scope {data.scope_changes.total === 1 ? "change" : "changes"} ·{" "}
                    {data.scope_changes.committed_weight_added} added · {data.scope_changes.committed_weight_removed} removed ·{" "}
                    {data.scope_changes.weight_changed_count} re-weighted
                  </li>
                  <li className={`chip ${data.reopens.total > 0 ? "chip--attn" : "chip--open"}`}>
                    {data.reopens.total} {data.reopens.total === 1 ? "reopen" : "reopens"} ·{" "}
                    {data.reopens.tasks.length} {data.reopens.tasks.length === 1 ? "task" : "tasks"}
                  </li>
                </ul>

                <AcceptedTrend points={data.accepted_trend} />
              </Panel>

              <div className="delivery-overview__rail">
                <Panel title="Work by status">
                  <StatusBars rows={data.by_status} />
                </Panel>

                <Panel title="Baseline and history">
                  <dl className="delivery-facts delivery-facts--stacked">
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
                          {data.original_baseline.committed_task_count} tasks, set{" "}
                          {formatTimestamp(data.original_baseline.created_at)}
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
                    <Fact label="Scope history">
                      {data.scope_changes.total} scope changes — {data.scope_changes.committed_weight_added} added,{" "}
                      {data.scope_changes.committed_weight_removed} removed, {data.scope_changes.weight_changed_count}{" "}
                      re-weighted
                      {data.scope_changes.last_at ? `, last ${formatTimestamp(data.scope_changes.last_at)}` : ""}
                    </Fact>
                    <Fact label="Reopened work">
                      {data.reopens.total} reopens
                      {data.reopens.tasks.length > 0 ? (
                        <ul className="delivery-list">
                          {data.reopens.tasks.map((task) => (
                            <li key={task.task_id}>
                              {task.task_title ?? `Task #${task.task_id}`} — {task.count}×, last{" "}
                              {formatTimestamp(task.last_at)}
                            </li>
                          ))}
                        </ul>
                      ) : null}
                    </Fact>
                  </dl>
                </Panel>
              </div>
            </div>

            <Panel title="Milestones">
              {data.milestones.length === 0 ? (
                <p className="support">No milestones on this project.</p>
              ) : (
                <ol className="delivery-milestones">
                  {data.milestones.map((rollup) => {
                    const named = titles.get(rollup.milestone_id);
                    const share =
                      rollup.committed_weight > 0 ? rollup.accepted_weight / rollup.committed_weight : 0;
                    return (
                      <li key={rollup.milestone_id} className="delivery-milestone">
                        <p className="delivery-milestone__title">
                          {named?.title ?? `Milestone #${rollup.milestone_id}`}
                          {rollup.complete ? <span className="chip chip--ok">Complete</span> : null}
                          {named?.due ? <span className="support">due {formatDate(named.due)}</span> : null}
                        </p>
                        {/* The fill is decorative; the counts beside it are the
                            value, and "Complete" comes from `complete` alone. */}
                        <div
                          className="d-track delivery-milestone__track"
                          style={{ "--len": `${clampPercent(share * 100)}%` } as CSSProperties}
                          role="progressbar"
                          aria-label={`${named?.title ?? `Milestone #${rollup.milestone_id}`} accepted weight`}
                          aria-valuemin={0}
                          aria-valuemax={rollup.committed_weight}
                          aria-valuenow={rollup.accepted_weight}
                          aria-valuetext={`${rollup.accepted_weight} of ${rollup.committed_weight} committed weight accepted`}
                        >
                          <span />
                        </div>
                        <p className="support delivery-milestone__counts">
                          {rollup.accepted_weight} of {rollup.committed_weight} weight ·{" "}
                          {rollup.accepted_task_count} of {rollup.committed_task_count} committed tasks accepted
                        </p>
                      </li>
                    );
                  })}
                </ol>
              )}
            </Panel>

            <ScopeEditor projectId={projectId} progress={data} />
            <MembersPanel
              projectId={projectId}
              addAction={project.data?.allowed_actions?.["member.add"]}
              projectName={project.data?.name}
            />
          </>
        )}
      />
    </section>
  );
}

/**
 * The server's ratio, drawn as a ring.
 *
 * The ring's sweep is the only rounded thing here and it is decorative — the
 * numbers inside it are the server's own numerator and denominator, and the
 * "Complete" chip comes from `complete`, never from the sweep reaching the top.
 */
function ProgressRing({ ratio, complete }: { ratio: ProgressOut["ratio"]; complete: boolean }) {
  const share = ratio.denominator > 0 ? ratio.numerator / ratio.denominator : 0;
  const circumference = 2 * Math.PI * 42;
  const drawn = (clampPercent(share * 100) / 100) * circumference;
  return (
    <div className="delivery-ring">
      <svg viewBox="0 0 100 100" className="delivery-ring__svg" aria-hidden="true" focusable="false">
        <circle className="delivery-ring__track" cx="50" cy="50" r="42" />
        <circle
          className="delivery-ring__fill"
          cx="50"
          cy="50"
          r="42"
          strokeDasharray={`${drawn} ${circumference - drawn}`}
        />
      </svg>
      <p className="delivery-ring__value">
        <span className="delivery-ring__num num">{ratio.numerator}</span>
        <span className="delivery-ring__den support">of {ratio.denominator}</span>
      </p>
      <p className={`chip ${complete ? "chip--ok" : "chip--open"} delivery-ring__chip`}>
        {complete ? "Complete" : "Not complete"}
      </p>
    </div>
  );
}

/**
 * The committed weight of every status in one bar.
 *
 * The whole bar is the committed weight the statuses account for, so each
 * segment really is its share of it; a status with no committed weight draws no
 * segment rather than a sliver that would claim one.
 */
function CommittedStack({ rows }: { rows: ProgressOut["by_status"] }) {
  const total = rows.reduce((sum, row) => sum + row.committed_weight, 0);
  if (total <= 0) return <p className="support">No committed weight on this project yet.</p>;
  const summary = rows
    .filter((row) => row.committed_weight > 0)
    .map((row) => `${STATUS_LABELS[row.status]}: ${row.committed_weight}`)
    .join(", ");
  return (
    <div className="delivery-stack">
      <div className="delivery-stack__bar" role="img" aria-label={`Committed weight by status — ${summary}`}>
        {rows
          .filter((row) => row.committed_weight > 0)
          .map((row) => (
            <span
              key={row.status}
              className="delivery-stack__seg"
              style={
                {
                  inlineSize: `${(row.committed_weight / total) * 100}%`,
                  background: `var(--series-${STATUS_SERIES[row.status]})`,
                } as CSSProperties
              }
            />
          ))}
      </div>
      <ul className="delivery-stack__legend">
        {rows.map((row) => (
          <li key={row.status}>
            <span
              className="delivery-stack__dot"
              aria-hidden="true"
              style={{ background: `var(--series-${STATUS_SERIES[row.status]})` } as CSSProperties}
            />
            {STATUS_LABELS[row.status]} <span className="num">{row.committed_weight}w</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** One coloured bar per status, with its task count and both weights beside it. */
function StatusBars({ rows }: { rows: ProgressOut["by_status"] }) {
  const max = Math.max(...rows.map((row) => row.weight), 1);
  return (
    <ul className="delivery-statusbars">
      {rows.map((row) => (
        <li key={row.status} className="delivery-statusbars__row">
          <span className="delivery-statusbars__label">
            <span
              className="delivery-stack__dot"
              aria-hidden="true"
              style={{ background: `var(--series-${STATUS_SERIES[row.status]})` } as CSSProperties}
            />
            {STATUS_LABELS[row.status]}
          </span>
          <span className="delivery-statusbars__counts support">
            {row.task_count} {row.task_count === 1 ? "task" : "tasks"} · {row.weight}w · {row.committed_weight}w committed
          </span>
          {/* Drawn against the largest status, and the numbers are beside it. */}
          <span className="delivery-statusbars__rail" aria-hidden="true">
            <span
              className="delivery-statusbars__fill"
              style={
                {
                  inlineSize: `${clampPercent((row.weight / max) * 100)}%`,
                  background: `var(--series-${STATUS_SERIES[row.status]})`,
                } as CSSProperties
              }
            />
          </span>
        </li>
      ))}
    </ul>
  );
}

function clampPercent(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(100, Math.max(0, value));
}

/** A delta is signed: "+40" and "−40" are different facts, "40" is neither. */
function signed(value: number): string {
  if (value > 0) return `+${value}`;
  if (value < 0) return `−${Math.abs(value)}`;
  return "0";
}
