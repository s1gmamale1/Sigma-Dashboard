import { useSearchParams } from "react-router-dom";

import { AttendanceHistoryView } from "../components/team/AttendanceHistoryView";
import { PerformanceView } from "../components/team/PerformanceView";
import { ReportsView } from "../components/team/ReportsView";
import { TonightView } from "../components/team/TonightView";
import {
  TeamTabs,
  asTeamTab,
  teamPanelId,
  teamTabId,
} from "../components/team/TeamTabs";
import type { TeamTabId } from "../components/team/TeamTabs";

/**
 * The roster and its attendance sections. This is the page the "never invent
 * attendance" rule was written for: no names, no check-in times, no late
 * counts, no reports appear until the W2 import is reconciled.
 *
 * The section is held in ?tab= rather than component state, so a deep link
 * (and a screenshot run) can open any section directly. Tab switching replaces
 * the current history entry, so Back returns to the previous page.
 */
export default function TeamPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const active = asTeamTab(searchParams.get("tab"));

  const selectTab = (tab: TeamTabId) => {
    const next = new URLSearchParams(searchParams);
    next.set("tab", tab);
    // Replace, not push: four tabs would otherwise bury the previous page
    // under a trail of same-page entries.
    setSearchParams(next, { replace: true });
  };

  return (
    <>
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Team</h1>
          <p className="support">
            Roster, tonight&rsquo;s attendance, history and reports. Every
            figure here comes from legacy attendance data that W2 migrates and
            reconciles; until then each section stays empty rather than showing
            a sample roster.
          </p>
        </div>
        <div className="page-head__actions">
          <span className="chip chip--mock">MOCKED</span>
        </div>
      </div>

      <TeamTabs active={active} onSelect={selectTab} />

      {/* One panel at a time. The unselected sections are unmounted rather
          than hidden, so nothing off-screen can be read out or tabbed into.

          tabIndex=0, not -1: the panel is the only way a keyboard user reaches
          a section whose content is static (Tonight's empty roster has no
          focusable element at all), so Tab has to land on it. It gets its own
          :focus-visible ring in team.css. */}
      <div
        className="team-panel"
        role="tabpanel"
        key={active}
        id={teamPanelId(active)}
        aria-labelledby={teamTabId(active)}
        tabIndex={0}
      >
        {active === "tonight" ? <TonightView /> : null}
        {active === "history" ? <AttendanceHistoryView /> : null}
        {active === "reports" ? <ReportsView /> : null}
        {active === "performance" ? <PerformanceView /> : null}
      </div>
    </>
  );
}
