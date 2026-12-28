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
  /* Scaled against the total, not against the largest group: a share of the
     whole is what the reader is after ("most of these are waiting on a chase"),
     and against the largest the biggest bar is always full, which says nothing.
     Each group also takes its own series hue so two bars of similar length are
     still told apart at a glance; the state is named beside every bar, so the
     colour adds to the reading rather than carrying it. */
  const total = rows.length || 1;
  return (
    <Section title="Follow-ups by chase state" meta={<span className="chip chip--open">{rows.length} in total</span>}>
      <ul className="w3-bars" aria-label="Follow-ups by chase state">
        {groups.map(([state, count], index) => (
          <li key={state}>
            <span className="w3-bars__label">{readableValue(state)}</span>
            <span className="w3-bars__count num">{count}</span>
            {/* The bar repeats the count beside it; it is drawn, not read. */}
            <span className="w3-bars__rail" aria-hidden="true">
              <span
                className="w3-bars__fill"
                style={{
                  inlineSize: `${(count / total) * 100}%`,
                  background: `var(--series-${(index % 5) + 1})`,
                }}
              />
            </span>
          </li>
        ))}
      </ul>
    </Section>
  );
}
/**
 * One attendance follow-up, as a row rather than a field list.
 *
 * The labelled Type / Shift date / Chase state / Person / Attendance record
 * stack spent five lines per row restating field names the reader already
 * knows, and showed the raw `attendance_id` — an internal reference nobody can
 * act on. The row keeps every fact that is actionable (who, which shift, what
 * kind, how far along) and drops the id to the React key.
 *
 * Nothing here is derived from anything the API did not send: the initials come
 * from the name the server joined on, and the row falls back to the id
 * reference when it sent none.
 */
function FollowupRow({ row, canOpenPerson }: { row: AttendanceFollowup; canOpenPerson: boolean }) {
  const id = String(row.person_id);
  const named = typeof row.person_display_name === "string" && row.person_display_name.trim().length > 0;
  const name = personLabel(row.person_display_name, id);
  return (
    <li className="w3-followup">
      {/* Decorative: the name is the next thing in the row. Initials are taken
          from a real name only — `personLabel`'s fallback is a reference, not a
          name, and its initials ("P#") are not anyone's. */}
      <span className="w3-followup__avatar" aria-hidden="true">{named ? initials(name) : "?"}</span>
      <span className="w3-followup__who">
        <span className="w3-followup__name">
          {canOpenPerson && isRecordId(id) ? <Link to={`/people/${encodeURIComponent(id)}`}>{name}</Link> : name}
        </span>
        {/* The date and the kind are each their own node: a reader looking for
            one of them should find that value, not the joined sentence. */}
        <span className="w3-followup__sub">
          <span>{formatDate(row.shift_date)}</span>
          {" · "}
          <span>{readableValue(row.type)}</span>
        </span>
      </span>
      <span className={`chip ${chaseTone(row.chase_state)}`}>{readableValue(row.chase_state)}</span>
    </li>
  );
}
/**
 * The chip tone for a chase state. Only the states this build knows are toned;
 * anything else stays neutral rather than being guessed at a colour.
 */
function chaseTone(state: unknown): string {
  if (state === "needs_chase") return "chip--attn";
  if (state === "escalated") return "chip--err";
  if (state === "resolved" || state === "closed") return "chip--ok";
  return "chip--open";
}
/** Up to two initials, from the name the server sent. */
function initials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  const first = [...words[0]][0];
  if (words.length === 1) return first.toUpperCase();
  return `${first}${[...words[words.length - 1]][0]}`.toUpperCase();
}
/** A row this build can draw as a person-and-shift row, rather than as fields. */
function isFollowup(row: AttentionItem): row is AttendanceFollowup {
  return typeof (row as AttendanceFollowup).attendance_id !== "undefined"
    && typeof (row as AttendanceFollowup).chase_state === "string";
}
/**
 * Today, in the reader's own clock. Not a record — the date the page is being
 * read on — so it is formatted locally rather than parsed from a wire value.
 */
function todayLabel(): string {
  return new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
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
  /* The session's own display name. Nothing stands in for it: with no name the
     greeting is simply not shown rather than addressing a username or an id. */
  const displayName = typeof user?.displayName === "string" && user.displayName.trim().length
    ? user.displayName.trim()
    : null;
  /**
   * The approved Home: a row of figure tiles, then a wide left column (the
   * band the mockup draws a chart in, then "What needs me") beside a narrow
   * rail (access, then the quick links). Below 860px the two columns stack,
   * which the shell's own `.editorial` rule does.
   */
  return <>
    <PageHead
      title="Home"
      overline={displayName ? `Hello, ${displayName}` : "Workspace / Overview"}
      description={`${todayLabel()} · What needs me, and the work and access available to you.`}
      preview={query.preview}
    />
    <Metrics values={summary} labels={{ active_people: "Active people", pending_attendance_followups: "Attendance follow-ups", recent_reports_7d: "Reports · last 7 days", ...(showUsers ? { users_total: "Users" } : {}) }} />
    <div className="editorial"><div className="stack">
      <ChaseBreakdown rows={rows} />
      <Section title="What needs me" meta={query.data ? <span className="chip chip--open">{rows.length} open</span> : undefined}>
        <QueryState query={query} />
        {query.data && (rows.length
          ? <>
              {/* A row this build cannot read as a follow-up keeps the field
                  list: it is still a record, just not one with a shape the
                  compact row knows. */}
              {rows.some(isFollowup) && (
                <ul className="w3-followups" aria-label="Attendance follow-ups">
                  {rows.filter(isFollowup).map(row => (
                    <FollowupRow key={String(row.attendance_id)} row={row} canOpenPerson={canOpenPerson} />
                  ))}
                </ul>
              )}
              {rows.some(row => !isFollowup(row)) && (
                <Records items={rows.filter(row => !isFollowup(row))} labels={attentionLabels} render={attentionRender} />
              )}
            </>
          : <Empty>Nothing needs attention.</Empty>)}
      </Section>
    </div><div className="rail">
      <Section title="Your access"><p className="support">{query.data?.role ?? user?.role} · access reported for your session</p><dl className="w3-access">{AREA_KEYS.map(area => <div key={area}><dt>{labels[area]}</dt><dd>{areas[area].read ? areas[area].write ? "Read and write" : "Read only" : "No access"}</dd></div>)}</dl></Section>
      {/* Reviews is not an area of its own: GET /reviews is gated on `projects`
          (delivery/reviews.py `require_area("projects")`), which is why it sits
          beside the Projects link under the same grant rather than in the
          area-keyed list. */}
      <Section title="Quick links"><div className="w3-links">{AREA_KEYS.filter(area => area !== "home" && canReadArea(user, area) && areas[area].read).map(area => <Link key={area} className="action action--quiet" to={links[area]}>{labels[area]}</Link>)}{canReadArea(user, "projects") && areas.projects.read && <Link className="action action--quiet" to="/reviews">Reviews</Link>}</div></Section>
    </div></div>
  </>;
}
