import { useId } from "react";
import { BarChart3, CalendarDays, FileText, Info } from "lucide-react";

import {
  ColumnHeaderRow,
  HonestEmpty,
  MockChip,
  NoFigure,
  RecordPanel,
} from "./primitives";
import type { Column } from "./primitives";

const REPORT_COLUMNS: readonly Column[] = [
  { key: "person", label: "Person" },
  { key: "date", label: "Shift date" },
  { key: "rating", label: "Rating (0–100)" },
  { key: "summary", label: "Summary" },
  { key: "status", label: "Status", end: true },
];

/** The rollup the reports endpoint will feed. Three dashes until it does. */
const ROLLUP_ROWS = [
  { key: "submitted", label: "Reports submitted" },
  { key: "average", label: "Average rating" },
  { key: "pending", label: "Pending review" },
] as const;

export function ReportsView() {
  const shiftHintId = useId();

  return (
    <>
      <div className="team-toolbar">
        <div className="team-toolbar__row team-toolbar__row--split">
          <div className="team-toolbar__group">
            <button
              type="button"
              className="team-shiftpill"
              disabled
              aria-describedby={shiftHintId}
            >
              <CalendarDays size={16} strokeWidth={1.8} aria-hidden="true" />
              Shift: —
            </button>
            <span className="sr-only" id={shiftHintId}>
              The shift selector turns on once the W2 reports API returns
              shifts to choose between.
            </span>
            <span className="team-note">
              <Info size={16} strokeWidth={1.8} aria-hidden="true" />
              <span>Ratings normalized 0–100 from legacy rebuild</span>
            </span>
          </div>
          <MockChip />
        </div>
      </div>

      <div className="team-cols">
        <RecordPanel
          title="Per-shift Reports"
          subtitle="One row per person per shift · reviewed by QA leads"
          awaits="W2 reports API"
        >
          <ColumnHeaderRow
            columns={REPORT_COLUMNS}
            variant="reports"
            label="Report columns"
          />
          <HonestEmpty
            icon={<FileText size={20} strokeWidth={1.8} />}
            title="No shift reports yet — awaits the W2 reports API"
            body="Submitted reports appear here once the W2 reports API returns rows. No sample reports, ratings or summaries are fabricated."
            awaits="W2 reports API"
          />
        </RecordPanel>

        <RecordPanel title="Shift Summary">
          <div className="team-rollup">
            {ROLLUP_ROWS.map(({ key, label }) => (
              <div className="team-rollup__row" key={key}>
                <span className="team-rollup__label">{label}</span>
                <span className="team-rollup__value">
                  <NoFigure label={label} />
                </span>
              </div>
            ))}
          </div>
          <HonestEmpty
            tight
            icon={<BarChart3 size={20} strokeWidth={1.8} />}
            title="No rollup yet"
            body="Submitted count, average rating and pending review all derive from the W2 reports API once it returns rows. Nothing above is counted, averaged or estimated in the meantime."
          />
        </RecordPanel>
      </div>
    </>
  );
}
