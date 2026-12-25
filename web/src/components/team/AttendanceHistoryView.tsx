import { useId } from "react";
import { CalendarDays, CalendarRange, Globe } from "lucide-react";

import {
  AttendanceLegend,
  ColumnHeaderRow,
  HonestEmpty,
  MockChip,
  RecordPanel,
} from "./primitives";
import type { Column } from "./primitives";

/**
 * Person × shift-day. Seven columns: six trailing shifts and tonight. The
 * labels are relative ("Shift -6") rather than dates on purpose — a real date
 * would be the first invented fact on the page.
 */
const HISTORY_COLUMNS: readonly Column[] = [
  { key: "person", label: "Person" },
  { key: "s-6", label: "Shift -6" },
  { key: "s-5", label: "Shift -5" },
  { key: "s-4", label: "Shift -4" },
  { key: "s-3", label: "Shift -3" },
  { key: "s-2", label: "Shift -2" },
  { key: "s-1", label: "Shift -1" },
  { key: "tonight", label: "Tonight", now: true },
];

export function AttendanceHistoryView() {
  const rangeHintId = useId();

  return (
    <>
      <div className="team-toolbar">
        <div className="team-toolbar__row team-toolbar__row--split">
          <div className="team-toolbar__group">
            {/* Disabled, not absent: the control's shape is part of the spec,
                but it has no range to offer until the import reconciles. */}
            <button
              type="button"
              className="team-shiftpill"
              disabled
              aria-describedby={rangeHintId}
            >
              <CalendarDays size={16} strokeWidth={1.8} aria-hidden="true" />
              Shift range: —
            </button>
            <span className="sr-only" id={rangeHintId}>
              The shift range picker turns on once the W2 legacy import
              reconciles and there are shifts to choose between.
            </span>
            <span className="team-note">
              <Globe size={16} strokeWidth={1.8} aria-hidden="true" />
              <span>
                18:00–03:00 overnight · naive times localized to shift timezone
              </span>
            </span>
          </div>
          <MockChip />
        </div>
        <div className="team-toolbar__row">
          <AttendanceLegend />
        </div>
      </div>

      <RecordPanel
        title="Attendance History Grid"
        subtitle="Person × shift-day matrix · trailing shift window"
        awaits="reconciled W2 legacy import"
      >
        <ColumnHeaderRow
          columns={HISTORY_COLUMNS}
          variant="history"
          label="Attendance history columns"
        />
        <HonestEmpty
          icon={<CalendarRange size={20} strokeWidth={1.8} />}
          title="No attendance history yet — awaits the reconciled W2 legacy import"
          body="The Person × Shift-day grid populates once the W2 legacy import reconciles. No sample dates, people or status cells are invented here."
          awaits="reconciled W2 legacy import"
        />
      </RecordPanel>
    </>
  );
}
