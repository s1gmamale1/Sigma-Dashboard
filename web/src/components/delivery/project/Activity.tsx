/**
 * The Activity tab — `GET /projects/{id}/activity`.
 *
 * Newest first, and never truncated by a baseline: this is the one read that
 * keeps scope history across re-plans, which is why the Overview's counters and
 * this feed can disagree and both be right.
 *
 * The kind filter is the server's own `kind` parameter, so a filtered page is a
 * page of the whole project, not of the rows that happened to be fetched.
 */
import { useMemo, useState } from "react";

import { useProjectActivity } from "../../../lib/deliveryApi";
import type { ActivityList } from "../../../lib/deliveryApi";
import { formatTimestamp } from "../../w3/primitives";
import { Pagination } from "../shared";
import { Panel, ScreenState } from "./parts";

const PAGE_SIZE = 50;

/** Exactly the kinds the contract's `ScopeEventItem.kind` enumerates. */
const KINDS: { value: string; label: string }[] = [
  { value: "baseline_set", label: "Baseline set" },
  { value: "task_committed", label: "Task committed" },
  { value: "task_uncommitted", label: "Task uncommitted" },
  { value: "weight_changed", label: "Weight changed" },
  { value: "task_removed", label: "Task removed" },
  { value: "reopened", label: "Reopened" },
];

const KIND_LABELS = new Map(KINDS.map((kind) => [kind.value, kind.label]));

export interface ProjectScreenProps {
  projectId: number;
}

export function ProjectActivity({ projectId }: ProjectScreenProps) {
  const [kind, setKind] = useState("");
  const [offset, setOffset] = useState(0);
  const params = useMemo(
    () => ({ kind: kind === "" ? null : kind, limit: PAGE_SIZE, offset }),
    [kind, offset],
  );
  const activity = useProjectActivity(projectId, params);

  return (
    <section className="delivery-screen" aria-label="Activity">
      <Panel title="Scope and reopen history">
        <div className="delivery-filters">
          <label className="field-label" htmlFor="activity-kind">Kind</label>
          <select
            id="activity-kind"
            className="field"
            value={kind}
            onChange={(event) => { setKind(event.target.value); setOffset(0); }}
          >
            <option value="">All kinds</option>
            {KINDS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </div>

        <ScreenState
          state={activity}
          empty="No recorded activity on this project."
          ready={(list: ActivityList) =>
            list.items.length === 0 ? (
              <p className="support">No recorded activity on this project.</p>
            ) : (
              <>
                <ol className="delivery-feed">
                  {list.items.map((event) => (
                    <li key={event.id} className="delivery-feed__item">
                      <p className="delivery-feed__head">
                        <span className="pill pill--quiet">{KIND_LABELS.get(event.kind) ?? event.kind}</span>
                        {event.task_title ? <span className="delivery-feed__title">{event.task_title}</span> : null}
                      </p>
                      <p className="support">
                        {formatTimestamp(event.created_at)}
                        {event.actor ? ` · ${event.actor.display_name}` : ""}
                        {event.from_weight !== null || event.to_weight !== null
                          ? ` · weight ${event.from_weight ?? "—"} → ${event.to_weight ?? "—"}`
                          : ""}
                        {event.from_status !== null || event.to_status !== null
                          ? ` · ${event.from_status ?? "—"} → ${event.to_status ?? "—"}`
                          : ""}
                        {` · committed weight after: ${event.committed_weight_after}`}
                      </p>
                      {event.reason ? <p className="delivery-feed__reason">{event.reason}</p> : null}
                    </li>
                  ))}
                </ol>
                <Pagination
                  label="Activity"
                  offset={offset}
                  limit={PAGE_SIZE}
                  total={list.total}
                  onOffsetChange={setOffset}
                  busy={activity.isFetching}
                />
              </>
            )
          }
        />
      </Panel>
    </section>
  );
}
