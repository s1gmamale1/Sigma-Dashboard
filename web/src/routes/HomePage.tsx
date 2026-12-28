import { useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { useReviews } from "../lib/deliveryApi";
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
 * How old the follow-ups on this screen are.
 *
 * `chase_state` is not a series: GET /home only ever selects rows that still
 * need a chase (`read_routes.py` filters on it), so a chart of it was one bar
 * saying "all of them", every time. What does vary is *how long* a follow-up
 * has been waiting, and that is a plain subtraction between the row's own
 * `shift_date` and today — no averaging, no trend, no projection. Every bar is
 * "this many of the rows on this screen", and with nothing to count there is no
 * band rather than an axis with nothing under it.
 */
const AGE_BUCKETS: { key: string; label: string; holds: (days: number) => boolean }[] = [
  { key: "future", label: "Upcoming shift", holds: days => days < 0 },
  { key: "today", label: "Today", holds: days => days === 0 },
  { key: "1-3", label: "1–3 days", holds: days => days >= 1 && days <= 3 },
  { key: "4-7", label: "4–7 days", holds: days => days >= 4 && days <= 7 },
  { key: "8-30", label: "8–30 days", holds: days => days >= 8 && days <= 30 },
  { key: "30+", label: "Over 30 days", holds: days => days > 30 },
];
/**
 * Whole days between a date-only `shift_date` and today.
 *
 * The wire value is a calendar date, so it is read from its own three numbers
 * against today's own three — `new Date("2026-12-22")` is midnight UTC, which
 * puts a reader west of UTC a day out. A value that is not a real date (or not
 * a date at all) returns null and the row is counted as undated rather than
 * being placed in a bucket it does not belong to.
 */
function daysWaiting(value: unknown, now: Date = new Date()): number | null {
  if (typeof value !== "string") return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
  if (!match) return null;
  const [, year, month, day] = match.map(Number);
  const shift = Date.UTC(year, month - 1, day);
  const probe = new Date(shift);
  // Date.UTC rolls over (31 February is 3 March), which would silently move a
  // malformed row into a bucket; re-reading every part refuses it instead.
  if (probe.getUTCFullYear() !== year || probe.getUTCMonth() !== month - 1 || probe.getUTCDate() !== day) return null;
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((today - shift) / 86_400_000);
}
export function followupAges(rows: AttentionItem[], now: Date = new Date()) {
  const counts = new Map<string, number>();
  let undated = 0;
  for (const row of rows) {
    const days = daysWaiting((row as AttendanceFollowup).shift_date, now);
    if (days === null) { undated += 1; continue; }
    const bucket = AGE_BUCKETS.find(candidate => candidate.holds(days));
    if (!bucket) { undated += 1; continue; }
    counts.set(bucket.key, (counts.get(bucket.key) ?? 0) + 1);
  }
  const groups = AGE_BUCKETS
    .filter(bucket => counts.has(bucket.key))
    .map(bucket => ({ key: bucket.key, label: bucket.label, count: counts.get(bucket.key) as number }));
  if (undated > 0) groups.push({ key: "undated", label: "No shift date", count: undated });
  return groups;
}
function FollowupAges({ rows }: { rows: AttentionItem[] }) {
  const groups = followupAges(rows);
  if (!groups.length) return null;
  /* Scaled against the total, not against the largest group: a share of the
     whole is what the reader is after ("most of these are over a week old"),
     and against the largest the biggest bar is always full, which says nothing.
     Each bucket also takes its own series hue so two bars of similar length are
     still told apart; the bucket is named beside every bar, so the colour adds
     to the reading rather than carrying it. */
  const total = rows.length || 1;
  return (
    <Section title="Follow-ups by age" meta={<span className="chip chip--open">{rows.length} in total</span>}>
      <ul className="w3-bars" aria-label="Follow-ups by age, counted from each shift date">
        {groups.map((group, index) => (
          <li key={group.key}>
            <span className="w3-bars__label">{group.label}</span>
            <span className="w3-bars__count num">{group.count}</span>
            {/* The bar repeats the count beside it; it is drawn, not read. */}
            <span className="w3-bars__rail" aria-hidden="true">
              <span
                className="w3-bars__fill"
                style={{
                  inlineSize: `${(group.count / total) * 100}%`,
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
/** The windows GET /performance?days=N accepts here; the route takes 1–365. */
const PERFORMANCE_WINDOWS = [7, 30, 90] as const;
/**
 * The performance band, for a session the server lets read it.
 *
 * Every figure is the route's own: `totals.evaluation_count` and
 * `totals.feedback_count`, and one bar per person carrying the composite score
 * of their latest evaluation (`latest_rating`, which `read_routes.py` fills
 * from `Evaluation.composite_score`). The bars are the actual scores against
 * the highest one in the window — nothing is averaged, banded or turned into a
 * letter grade, because no route returns one.
 */
function PerformancePanel() {
  const [days, setDays] = useState<number>(30);
  const query = useW3Query("performance", ["home", days], signal => w3Api.performance(days, undefined, signal));
  const totals = query.data?.totals;
  const scored = (query.data?.items ?? [])
    .filter(item => typeof item.latest_rating === "number")
    .map(item => ({ ...item, score: item.latest_rating as number }))
    .sort((a, b) => b.score - a.score);
  const shown = scored.slice(0, 8);
  const max = Math.max(...shown.map(item => item.score), 1);
  return (
    <Section
      title="Performance"
      meta={
        <div className="w3-switch" role="group" aria-label="Performance window">
          {PERFORMANCE_WINDOWS.map(window => (
            <button
              key={window}
              type="button"
              className="action action--quiet"
              aria-pressed={days === window}
              onClick={() => setDays(window)}
            >
              {window}d
            </button>
          ))}
        </div>
      }
    >
      <QueryState query={query} />
      {totals ? (
        <>
          <p className="support">
            Last {days} days · <span className="num">{totals.evaluation_count}</span>{" "}
            {totals.evaluation_count === 1 ? "evaluation" : "evaluations"} ·{" "}
            <span className="num">{totals.feedback_count}</span>{" "}
            {totals.feedback_count === 1 ? "feedback entry" : "feedback entries"} ·{" "}
            <span className="num">{totals.people_count}</span> {totals.people_count === 1 ? "person" : "people"}
          </p>
          {shown.length ? (
            <ul className="w3-bars" aria-label="Latest composite score per person">
              {shown.map(item => (
                <li key={String(item.person_id)}>
                  <span className="w3-bars__label">
                    <Link to={`/people/${encodeURIComponent(String(item.person_id))}`}>
                      {personLabel(item.display_name, String(item.person_id))}
                    </Link>
                  </span>
                  <span className="w3-bars__count num">{item.score}</span>
                  <span className="w3-bars__rail" aria-hidden="true">
                    <span className="w3-bars__fill" style={{ inlineSize: `${(item.score / max) * 100}%`, background: "var(--series-2)" }} />
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <Empty>No composite scores were recorded in this window.</Empty>
          )}
          {scored.length > shown.length ? (
            <p className="support">Showing {shown.length} of {scored.length} scored people — the full list is on Performance.</p>
          ) : null}
        </>
      ) : null}
    </Section>
  );
}
/**
 * What is waiting in Reviews, for a session that may read it.
 *
 * `GET /reviews` is gated on the projects area, so this panel is too. Only the
 * route's own `total` is shown — the queue itself is one link away.
 */
function ReviewsSummary() {
  const reviews = useReviews({ limit: 1, offset: 0 });
  const total = typeof reviews.data?.total === "number" ? reviews.data.total : null;
  return (
    <Section title="Reviews">
      {total === null ? (
        <p className="support">{reviews.isLoading ? "Loading…" : "The queue is unavailable right now."}</p>
      ) : (
        <p className="support">
          <span className="num">{total}</span> {total === 1 ? "task is" : "tasks are"} waiting for a decision.
        </p>
      )}
      <Link className="action action--quiet" to="/reviews">Open Reviews</Link>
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
      <FollowupAges rows={rows} />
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
      {/* Only for a session the server says may read it — both the capability
          the login reported and the area map this read carried. */}
      {canReadArea(user, "performance") && areas.performance.read ? <PerformancePanel /> : null}
    </div><div className="rail">
      {/* GET /reviews is gated on the projects area, so the panel is too. */}
      {canReadArea(user, "projects") && areas.projects.read ? <ReviewsSummary /> : null}
      <Section title="Your access"><p className="support">{query.data?.role ?? user?.role} · access reported for your session</p><dl className="w3-access">{AREA_KEYS.map(area => <div key={area}><dt>{labels[area]}</dt><dd>{areas[area].read ? areas[area].write ? "Read and write" : "Read only" : "No access"}</dd></div>)}</dl></Section>
      {/* Reviews is not an area of its own: GET /reviews is gated on `projects`
          (delivery/reviews.py `require_area("projects")`), which is why it sits
          beside the Projects link under the same grant rather than in the
          area-keyed list. */}
      <Section title="Quick links"><div className="w3-links">{AREA_KEYS.filter(area => area !== "home" && canReadArea(user, area) && areas[area].read).map(area => <Link key={area} className="action action--quiet" to={links[area]}>{labels[area]}</Link>)}{canReadArea(user, "projects") && areas.projects.read && <Link className="action action--quiet" to="/reviews">Reviews</Link>}</div></Section>
    </div></div>
  </>;
}
