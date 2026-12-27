import { useRef } from "react";
import type { KeyboardEvent } from "react";

import "./team.css";

/** The four Team sections, in the order they appear. The id is the ?tab= value. */
export const TEAM_TABS = [
  { id: "tonight", label: "Tonight" },
  { id: "history", label: "Attendance history" },
  { id: "reports", label: "Reports" },
  { id: "performance", label: "Performance" },
] as const;

export type TeamTabId = (typeof TEAM_TABS)[number]["id"];

export const DEFAULT_TEAM_TAB: TeamTabId = "tonight";

/** Guards the ?tab= value: anything unknown falls back to Tonight. */
export function asTeamTab(value: string | null | undefined): TeamTabId {
  return TEAM_TABS.some((tab) => tab.id === value)
    ? (value as TeamTabId)
    : DEFAULT_TEAM_TAB;
}

export function teamTabId(tab: TeamTabId): string {
  return `team-tab-${tab}`;
}

export function teamPanelId(tab: TeamTabId): string {
  return `team-panel-${tab}`;
}

/**
 * The section tablist. Only the selected tab is in the tab order; the arrow
 * keys move between them and select as they go (automatic activation), which
 * is what the ARIA tabs pattern asks for when switching costs nothing.
 */
export function TeamTabs({
  active,
  onSelect,
}: {
  active: TeamTabId;
  onSelect: (tab: TeamTabId) => void;
}) {
  const tabsRef = useRef<Array<HTMLButtonElement | null>>([]);

  const move = (index: number) => {
    const next = TEAM_TABS[(index + TEAM_TABS.length) % TEAM_TABS.length];
    onSelect(next.id);
    tabsRef.current[(index + TEAM_TABS.length) % TEAM_TABS.length]?.focus();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === "ArrowRight") {
      event.preventDefault();
      move(index + 1);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      move(index - 1);
    } else if (event.key === "Home") {
      event.preventDefault();
      move(0);
    } else if (event.key === "End") {
      event.preventDefault();
      move(TEAM_TABS.length - 1);
    }
  };

  return (
    <div className="team-tabs" role="tablist" aria-label="Team sections">
      {TEAM_TABS.map((tab, index) => {
        const selected = tab.id === active;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            id={teamTabId(tab.id)}
            ref={(node) => {
              tabsRef.current[index] = node;
            }}
            className="team-tab"
            aria-selected={selected}
            aria-controls={teamPanelId(tab.id)}
            tabIndex={selected ? 0 : -1}
            onClick={() => onSelect(tab.id)}
            onKeyDown={(event) => onKeyDown(event, index)}
          >
            {tab.label}
          </button>
        );
      })}
    </div>
  );
}
