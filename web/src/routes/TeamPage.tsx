import { PendingSection } from "../app/AppShell";

/**
 * The roster and its attendance sections. This is the page the "never invent
 * attendance" rule was written for: no names, no check-in times, no late
 * counts, no reports appear until the W2 import is reconciled.
 */
export default function TeamPage() {
  return (
    <>
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Team</h1>
          <p className="support">
            Roster, tonight&rsquo;s attendance, history and reports. Every figure
            here comes from legacy attendance data that W2 migrates and
            reconciles; until then each section stays empty rather than showing a
            sample roster.
          </p>
        </div>
        <div className="page-head__actions">
          <span className="chip chip--mock">MOCKED</span>
        </div>
      </div>

      <nav className="tabs" aria-label="Team sections">
        <a href="#directory" aria-current="page">
          Directory
        </a>
        <a href="#history">Attendance history</a>
        <a href="#reports">Reports</a>
        <a href="#performance">Performance</a>
      </nav>

      <PendingSection
        id="directory"
        overline="Sorted by tonight's state"
        title="Directory"
        waits="the W2 attendance API (people, roster and chase state)"
      />

      <div className="cols-2">
        <PendingSection
          id="history"
          overline="Per shift"
          title="Attendance history"
          waits="the W2 attendance API, after the legacy import reconciles"
        />
        <PendingSection
          id="reports"
          overline="Per shift"
          title="Reports"
          waits="the W2 reports API"
        />
      </div>

      <PendingSection
        id="performance"
        overline="Ratings and goals"
        title="Performance"
        waits="the W3 performance and goals API"
      />
    </>
  );
}
