import { useId } from "react";
import type { ReactNode } from "react";

import "./team.css";

/**
 * The parts every Team section shares: the MOCKED chip, the attendance
 * legend, the record panel wrapper, the column header strip and the honest
 * empty state.
 *
 * They live here so the promise the page makes — no invented names, times,
 * counts, dates or scores — is written once and cannot drift between the
 * Tonight, History and Reports views.
 */

/** The inline placeholder chip. Same purple pair as the docked strip. */
export function MockChip() {
  return <span className="chip chip--mock">MOCKED</span>;
}

/** Names the endpoint a section is waiting on, so "empty" has a reason. */
export function AwaitsChip({ path }: { path: string }) {
  return <span className="chip chip--open path">awaits {path}</span>;
}

/** The em dash that stands in for a figure. Never a number, never a zero. */
export function NoFigure({ label }: { label: string }) {
  return (
    <>
      <span aria-hidden="true">&mdash;</span>
      <span className="sr-only">{label} is not available yet</span>
    </>
  );
}

/** The six backend ATTENDANCE_STATUSES, in backend order. */
export const ATTENDANCE_LEGEND = [
  { status: "on_time", label: "On time", className: "chip--ok" },
  { status: "late", label: "Late", className: "chip--attn" },
  { status: "late_15", label: "Late 15+", className: "chip--attn chip--ring" },
  { status: "no_show", label: "No show", className: "chip--err" },
  { status: "absent", label: "Absent", className: "chip--err chip--ring" },
  { status: "off_day", label: "Off day", className: "" },
] as const;

/**
 * The status key, shown as chips. It is a legend, not data: these are the
 * statuses a row *can* take, which is why it renders while the grid is empty.
 */
export function AttendanceLegend() {
  const labelId = useId();
  return (
    <div className="team-toolbar__group">
      <span className="team-toolbar__label" id={labelId}>
        Attendance:
      </span>
      <div className="team-legend" role="group" aria-labelledby={labelId}>
        {ATTENDANCE_LEGEND.map(({ status, label, className }) => (
          <span key={status} className={`chip ${className}`.trim()}>
            {label}
          </span>
        ))}
      </div>
    </div>
  );
}

/** A titled record surface with its own placeholder chip. */
export function RecordPanel({
  title,
  subtitle,
  path,
  children,
}: {
  title: string;
  subtitle?: string;
  /** The endpoint this panel waits on, shown beside the MOCKED chip. */
  path?: string;
  children: ReactNode;
}) {
  const headingId = useId();
  return (
    <section className="team-record" aria-labelledby={headingId}>
      <div className="team-record__head">
        <div className="team-record__title">
          <h2 className="section-title" id={headingId}>
            {title}
          </h2>
          {subtitle ? <span className="support">{subtitle}</span> : null}
        </div>
        <div className="team-record__chips">
          <MockChip />
          {path ? <AwaitsChip path={path} /> : null}
        </div>
      </div>
      {children}
    </section>
  );
}

export interface Column {
  key: string;
  label: string;
  /** Marks the current shift column so "Tonight" reads as the live edge. */
  now?: boolean;
  /** Right-aligns a trailing action column. */
  end?: boolean;
}

/**
 * The column header strip. Plain cells rather than a <table>: with no rows
 * to show, table semantics would announce an empty grid, and a real <th>
 * would be free to wrap letter-by-letter. Each cell is `nowrap` inside an
 * `overflow-x: auto` scroller, so the headers stay on one line at every width
 * and the page itself never scrolls sideways.
 */
export function ColumnHeaderRow({
  columns,
  variant,
  label,
}: {
  columns: readonly Column[];
  variant: "tonight" | "history" | "reports";
  /** Describes the strip for assistive tech, since it carries no table role. */
  label: string;
}) {
  return (
    <div className="team-scroll">
      <div
        className={`team-head-row team-head-row--${variant}`}
        role="group"
        aria-label={label}
      >
        {columns.map((column) => (
          <span
            key={column.key}
            className={[column.now ? "is-now" : "", column.end ? "is-end" : ""]
              .join(" ")
              .trim()}
          >
            {column.label}
          </span>
        ))}
      </div>
    </div>
  );
}

/**
 * The honest empty state. It says what is missing, why, which endpoint fills
 * it, and — explicitly — that nothing has been invented in the meantime.
 */
export function HonestEmpty({
  icon,
  title,
  body,
  note,
  path,
  tight,
}: {
  icon: ReactNode;
  title: string;
  body: string;
  /** An extra line, e.g. which chase filter is currently narrowing the view. */
  note?: string;
  path?: string;
  tight?: boolean;
}) {
  return (
    <div className={`team-empty${tight ? " team-empty--tight" : ""}`}>
      <span className="team-empty__icon" aria-hidden="true">
        {icon}
      </span>
      <div className="team-empty__body">
        <p className="sub-title">{title}</p>
        <p className="support">{body}</p>
        {note ? <p className="support">{note}</p> : null}
      </div>
      {path ? (
        <div className="team-empty__tags">
          <MockChip />
          <AwaitsChip path={path} />
        </div>
      ) : null}
    </div>
  );
}
