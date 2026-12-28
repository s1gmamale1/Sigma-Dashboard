import { Link } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { AREA_KEYS, canReadArea, getUserAreas } from "../lib/areas";
import { useW3Query, w3Api, type AttendanceFollowup, type AttentionItem } from "../lib/w3Api";
import type { AreaKey } from "../lib/types";
import { Empty, Metrics, PageHead, QueryState, Records, Section, formatDate, isRecordId, personLabel, readableValue, type ValueRenderers } from "../components/w3/primitives";
import NotFoundPage from "./NotFoundPage";

const links: Record<AreaKey, string> = { home: "/", team: "/team", performance: "/performance", people: "/people", projects: "/projects", administration: "/administration" };
const labels: Record<AreaKey, string> = { home: "Home", team: "Team", performance: "Performance", people: "People", projects: "Projects", administration: "Administration" };
/**
 * Every field GET /api/v1/platform/home puts on a `needs_attention` row, in
 * reading order. Keyed off the parsed shape so a renamed backend field fails
 * the build instead of quietly reducing the row to "details are unavailable".
 */
const attentionLabels: Record<Exclude<keyof AttendanceFollowup, "person_display_name" | "person_slug">, string> = {
  type: "Type", shift_date: "Shift date", chase_state: "Chase state",
  person_id: "Person", attendance_id: "Attendance record",
};
/**
 * GET /home now joins the directory onto the row: `person_display_name` is the
 * person's name, or null when the id matches nobody, and `person_slug` is the
 * directory handle, which no reader needs to see. So the one Person row shows
 * the name the server sent and falls back to the id reference when it sent
 * none — a blank name is no name either. Nothing is invented from the slug or
 * the id, and neither join field gets a row of its own.
 *
 * The reference becomes a link only for a visitor the server lets read the
 * people area; for anyone else it stays plain text, since the profile behind it
 * would answer the generic not-found.
 */
function personReference(value: unknown, canOpen: boolean, name: unknown) {
  if (typeof value !== "string" && typeof value !== "number") return readableValue(value);
  const id = String(value);
  // Link text that still names the person reference when read on its own, out
  // of the row, the way a screen reader's link list presents it.
  const text = personLabel(name, id);
  return canOpen && isRecordId(id) ? <Link to={`/people/${encodeURIComponent(id)}`}>{text}</Link> : text;
}
/**
 * The approved Home carries a chart band under the figure tiles. The only
 * series this API can honestly draw is a count of the rows it just sent:
 * `needs_attention` grouped by `chase_state`, bars scaled to the largest
 * group. Nothing is averaged, trended or projected — every bar is "this many
 * of the rows on this screen" — and with no rows to count there is no band,
 * rather than an axis with nothing under it. The mockup's 30-day attendance
 * curve and its grade ring stay out: no API returns a history or a grade.
 */
function ChaseBreakdown({ rows }: { rows: AttentionItem[] }) {
  const counts = new Map<string, number>();
  for (const row of rows) {
    const state = typeof row.chase_state === "string" ? row.chase_state : "";
    if (state) counts.set(state, (counts.get(state) ?? 0) + 1);
  }
  if (!counts.size) return null;
  const groups = [...counts.entries()].sort((a, b) => b[1] - a[1]);
  const most = groups[0][1];
  return (
    <Section title="Follow-ups by chase state" meta={<span className="chip chip--open">{rows.length} in total</span>}>
      <ul className="w3-bars" aria-label="Follow-ups by chase state">
        {groups.map(([state, count]) => (
          <li key={state}>
            <span className="w3-bars__label">{readableValue(state)}</span>
            <span className="w3-bars__count num">{count}</span>
            {/* The bar repeats the count beside it; it is drawn, not read. */}
            <span className="w3-bars__rail" aria-hidden="true">
              <span className="w3-bars__fill" style={{ inlineSize: `${(count / most) * 100}%` }} />
            </span>
          </li>
        ))}
      </ul>
    </Section>
  );
}
export default function HomePage() {
  const { user } = useAuth();
  const query = useW3Query("home", ["summary"], signal => w3Api.home(signal));
  // A 403/404 on the read conceals the whole page, cached records included:
  // the generic not-found is the only thing the visitor may be told.
  if (query.denied) return <NotFoundPage />;
  const areas = query.data?.areas ?? getUserAreas(user);
  const canOpenPerson = canReadArea(user, "people") && areas.people.read;
  const attentionRender: ValueRenderers = {
    type: readableValue, chase_state: readableValue,
    // Date-only: the day a shift was worked, which may not move with the clock.
    shift_date: formatDate,
    person_id: (value, row) => personReference(value, canOpenPerson, row.person_display_name),
  };
  /**
   * GET /home gates `users_total` on the administration capability: a count for
   * an admin, null for everyone else. An em dash in that tile told a manager
   * their user count was merely missing, so the tile is shown only when the
   * payload carries a number — and, before the payload lands, only to a visitor
   * whose session may read administration, so nobody else sees it flash.
   */
  const summary = query.data?.summary;
  const showUsers = summary ? typeof summary.users_total === "number" : areas.administration.read;
  const rows = query.data?.needs_attention ?? [];
  /**
   * The approved Home: a row of figure tiles, then a wide left column (the
   * band the mockup draws a chart in, then "What needs me") beside a narrow
   * rail (access, then the quick links). Below 860px the two columns stack,
   * which the shell's own `.editorial` rule does.
   */
  return <>
    <PageHead title="Home" description="What needs me. A clear view of the work and access available to you." preview={query.preview} />
    <Metrics values={summary} labels={{ active_people: "Active people", pending_attendance_followups: "Attendance follow-ups", recent_reports_7d: "Reports · last 7 days", ...(showUsers ? { users_total: "Users" } : {}) }} />
    <div className="editorial"><div className="stack">
      <ChaseBreakdown rows={rows} />
      <Section title="What needs me" meta={query.data ? <span className="chip chip--open">{rows.length} open</span> : undefined}>
        <QueryState query={query} />
        {query.data && (rows.length ? <Records items={rows} labels={attentionLabels} render={attentionRender} /> : <Empty>Nothing needs attention.</Empty>)}
      </Section>
    </div><div className="rail">
      <Section title="Your access"><p className="support">{query.data?.role ?? user?.role} · access reported for your session</p><dl className="w3-access">{AREA_KEYS.map(area => <div key={area}><dt>{labels[area]}</dt><dd>{areas[area].read ? areas[area].write ? "Read and write" : "Read only" : "No access"}</dd></div>)}</dl></Section>
      <Section title="Quick links"><div className="w3-links">{AREA_KEYS.filter(area => area !== "home" && canReadArea(user, area) && areas[area].read).map(area => <Link key={area} className="action action--quiet" to={links[area]}>{labels[area]}</Link>)}</div></Section>
    </div></div>
  </>;
}
