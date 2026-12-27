import { Link } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { AREA_KEYS, canReadArea, getUserAreas } from "../lib/areas";
import { useW3Query, w3Api, type AttendanceFollowup } from "../lib/w3Api";
import { Empty, Metrics, PageHead, QueryState, Records, Section } from "../components/w3/primitives";
import NotFoundPage from "./NotFoundPage";

const links = { home: "/", team: "/team", performance: "/performance", people: "/people", administration: "/administration" };
const labels = { home: "Home", team: "Team", performance: "Performance", people: "People", administration: "Administration" };
/**
 * Every field GET /api/v1/platform/home puts on a `needs_attention` row, in
 * reading order. Keyed off the parsed shape so a renamed backend field fails
 * the build instead of quietly reducing the row to "details are unavailable".
 */
const attentionLabels: Record<keyof AttendanceFollowup, string> = {
  type: "Type", shift_date: "Shift date", chase_state: "Chase state",
  person_id: "Person", attendance_id: "Attendance record",
};
export default function HomePage() {
  const { user } = useAuth();
  const query = useW3Query("home", ["summary"], signal => w3Api.home(signal));
  // A 403/404 on the read conceals the whole page, cached records included:
  // the generic not-found is the only thing the visitor may be told.
  if (query.denied) return <NotFoundPage />;
  const areas = query.data?.areas ?? getUserAreas(user);
  return <>
    <PageHead title="Home" description="What needs me. A clear view of the work and access available to you." preview={query.preview} />
    <Metrics values={query.data?.summary} labels={{ active_people: "Active people", pending_attendance_followups: "Attendance follow-ups", recent_reports_7d: "Reports · last 7 days", users_total: "Users" }} />
    <div className="editorial"><div className="stack">
      <Section title="What needs me">
        <QueryState query={query} />
        {query.data && (query.data.needs_attention.length ? <Records items={query.data.needs_attention} labels={attentionLabels} /> : <Empty>Nothing needs attention.</Empty>)}
      </Section>
      <Section title="Quick links"><div className="w3-links">{AREA_KEYS.filter(area => area !== "home" && canReadArea(user, area) && areas[area].read).map(area => <Link key={area} className="action action--quiet" to={links[area]}>{labels[area]}</Link>)}</div></Section>
    </div><div className="rail"><Section title="Your access"><p className="support">{query.data?.role ?? user?.role} · access reported for your session</p><dl className="w3-access">{AREA_KEYS.map(area => <div key={area}><dt>{labels[area]}</dt><dd>{areas[area].read ? areas[area].write ? "Read and write" : "Read only" : "No access"}</dd></div>)}</dl></Section></div></div>
  </>;
}
