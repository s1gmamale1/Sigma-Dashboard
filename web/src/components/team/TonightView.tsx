import { useId, useState } from "react";
import { Clock, Users } from "lucide-react";

import {
  AttendanceLegend,
  ColumnHeaderRow,
  HonestEmpty,
  MockChip,
  NoFigure,
  RecordPanel,
} from "./primitives";
import type { Column } from "./primitives";

/** The backend CHASE_STATES, plus the "all" pseudo-filter that clears them. */
export const CHASE_FILTERS = [
  { state: "all", label: "All" },
  { state: "needs_chase", label: "Needs chase" },
  { state: "chased", label: "Chased" },
  { state: "resolved", label: "Resolved" },
] as const;

export type ChaseFilter = (typeof CHASE_FILTERS)[number]["state"];

const TONIGHT_COLUMNS: readonly Column[] = [
  { key: "person", label: "Person" },
  { key: "window", label: "Shift window" },
  { key: "attendance", label: "Attendance" },
  { key: "chase", label: "Chase state" },
  { key: "action", label: "Action", end: true },
];

/**
 * The four figures tonight will carry. Each one is an em dash until the W2
 * attendance API answers — a zero would be a claim, and a sample number would
 * be a lie.
 */
const SUMMARY_TILES = [
  { key: "scheduled", label: "Scheduled" },
  { key: "checked_in", label: "Checked in" },
  { key: "late", label: "Late / Late 15+" },
  { key: "needs_chase", label: "Needs chase" },
] as const;

export function TonightView() {
  const [chase, setChase] = useState<ChaseFilter>("all");
  const chaseLabelId = useId();

  const activeFilter = CHASE_FILTERS.find((filter) => filter.state === chase);
  const filterNote =
    chase === "all" || !activeFilter
      ? undefined
      : `The “${activeFilter.label}” filter is active. It will narrow the roster once rows load; nothing is hidden today, because there are no rows yet.`;

  return (
    <>
      <div className="team-toolbar">
        <div className="team-toolbar__row team-toolbar__row--split">
          <span className="team-shiftpill">
            <Clock size={16} strokeWidth={1.8} aria-hidden="true" />
            Shift 18:00&ndash;03:00 (overnight)
          </span>
          <div className="team-toolbar__group">
            <span className="team-toolbar__label" id={chaseLabelId}>
              Chase state:
            </span>
            <div className="team-filters" role="group" aria-labelledby={chaseLabelId}>
              {CHASE_FILTERS.map(({ state, label }) => (
                <button
                  key={state}
                  type="button"
                  className="team-filter"
                  aria-pressed={chase === state}
                  onClick={() => setChase(state)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="team-toolbar__row">
          <AttendanceLegend />
        </div>
      </div>

      <div className="team-summary">
        {SUMMARY_TILES.map(({ key, label }) => (
          <div className="team-stat" key={key}>
            <div className="team-stat__head">
              <span className="team-stat__label">{label}</span>
              <MockChip />
            </div>
            <span className="team-stat__figure">
              <NoFigure label={label} />
            </span>
            <span className="micro">Awaits W2 attendance API</span>
          </div>
        ))}
      </div>

      <RecordPanel
        title="Team Tonight — Roster & Chase State"
        subtitle="Overnight shift · rows arrive once the W2 attendance API reconciles"
        awaits="W2 attendance API"
      >
        <ColumnHeaderRow
          columns={TONIGHT_COLUMNS}
          variant="tonight"
          label="Roster columns"
        />
        <HonestEmpty
          icon={<Users size={20} strokeWidth={1.8} />}
          title="No roster data yet — awaits the W2 attendance API"
          body="Roster rows appear here after the W2 legacy import reconciles and the attendance API lands. No sample names, check-in times or chase counts are shown."
          note={filterNote}
          awaits="W2 attendance API"
        />
      </RecordPanel>
    </>
  );
}
