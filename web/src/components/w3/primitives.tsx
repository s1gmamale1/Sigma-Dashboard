import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../../lib/api";
import "./w3.css";

/**
 * `overline` defaults to the breadcrumb every W3 screen carries. Home passes a
 * greeting instead: the title stays "Home" (it is the screen's name, and the
 * app's own landmark for "signed in"), so the personal line belongs above it.
 */
export function PageHead({ title, description, preview, overline = "Workspace / Overview", children }: { title: string; description: string; preview: boolean; overline?: ReactNode; children?: ReactNode }) {
  return <div className="page-head"><div className="page-head__text"><span className="overline">{overline}</span><h1 className="page-title">{title}</h1><p className="support">{description}</p></div><div className="page-head__actions">{preview && <span className="chip chip--mock">MOCKED</span>}{children}</div></div>;
}
export function Empty({ children = "No records to show." }: { children?: ReactNode }) {
  return <div className="empty"><p>{children}</p></div>;
}
/**
 * The read ran out of time: nobody answered, nothing was refused, and asking
 * again is the whole remedy. `w3Api` raises it as a neutral 408 for exactly
 * that reason.
 */
function isTimedOut(error: unknown): boolean {
  return error instanceof ApiError && error.status === 408;
}
/**
 * May this error be offered a Retry? A 401, 403 or 404 is the server refusing
 * the session or the area, so a button inviting the visitor to ask again would
 * both misdescribe what happened and knock on a door that is shut — and the
 * records behind it are buried, which `concealed` is how a page learns. Nothing
 * else is a verdict: a timeout, a 5xx, a dropped connection or a malformed
 * payload are all "ask again".
 */
function isRetryable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  return error.status !== 401 && error.status !== 403 && error.status !== 404;
}
/**
 * Inline state for one read. It never speaks for a 403/404: a denial conceals
 * the whole page, so the route renders <NotFoundPage /> at its boundary before
 * this is reached. An inline not-found line here would have sat beside the
 * cached records it was supposed to replace.
 *
 * Everything it has to say goes inside one host element that is mounted for
 * every state, records included. That is what makes the live region a live
 * region — an `aria-live` node has to exist *before* the text changes for the
 * change to be announced — and it is where the keyboard stands when the thing
 * it was standing on goes away.
 *
 * Focus through a retry, which is the whole of the W5 round-2 finding:
 *
 * - The Retry control is a real `<button>` in the flow of the page, so a
 *   keyboard reaches it in reading order and a screen reader announces it with
 *   the message it belongs to.
 * - While the refetch runs it stays mounted and keeps focus. Two things make
 *   that true. It is marked `aria-disabled` rather than `disabled`, because
 *   disabling the focused element blurs it — "mounted but disabled" drops focus
 *   to `<body>` just as surely as unmounting does — and the click handler is
 *   what actually refuses the second press. And the retry is tracked here,
 *   because React Query cannot be asked: refetching a query that failed with no
 *   data resets `error` to null and `status` to pending (query-core's
 *   `fetchState`), which is exactly the bare "Loading records…" paragraph that
 *   used to replace the button mid-press.
 * - When the retry succeeds the message and the button go with it, so focus is
 *   parked on the host, in the same place in the reading order. It is moved
 *   only from `<body>` — i.e. only when the unmount is what dropped it. A
 *   visitor who has moved on keeps the focus they chose.
 */
export function QueryState({ query }: { query: { preview: boolean; isLoading: boolean; error: unknown; denied?: boolean; concealed?: boolean; isFetching?: boolean; refetch?: () => unknown } }) {
  const host = useRef<HTMLDivElement | null>(null);
  const retryControl = useRef<HTMLButtonElement | null>(null);
  /** The visitor pressed Retry, so their focus is this component's to look after. */
  const pressedRetry = useRef(false);
  /**
   * ...and the read they asked for is still out. Held by `refetch`'s own
   * promise rather than by `isFetching`: React Query notifies its observers
   * from a scheduler, so the render right after the press still reads
   * `isFetching === false` and anything deriving this from the query would
   * clear it one render before the loading state it exists to cover.
   */
  const [retrying, setRetrying] = useState(false);
  // Layout effect: focus is restored before paint, so nothing renders a frame
  // with the keyboard sitting on the document. Runs after every render, because
  // what it watches for is the render the control disappeared in.
  useLayoutEffect(() => {
    if (!pressedRetry.current || retryControl.current) return;
    pressedRetry.current = false;
    // `<body>` is the signature of a focus dropped by an unmount. Anything else
    // is a place the visitor went, and may not be taken from them.
    if (document.activeElement === document.body) host.current?.focus();
  });
  const canRetry = (retrying || !!query.error) && !query.denied && !query.concealed && isRetryable(query.error) && !!query.refetch;
  const retry = () => {
    if (retrying) return;
    pressedRetry.current = true;
    setRetrying(true);
    // `refetch` settles with a result object either way — it rejects nothing —
    // so this is the read's own end, not a guess about when it ended.
    void Promise.resolve(query.refetch?.()).finally(() => setRetrying(false));
  };
  // Each branch is the paragraph alone: the host already carries `.empty`, and
  // nesting <Empty /> inside it would stack the same padding twice.
  const content = query.preview ? <p>Preview only. No live data is loaded.</p>
    : query.denied ? null
    // A retry the visitor started outranks the query's own pending state: that
    // state is what takes the control away from under their keyboard.
    : retrying || query.error ? <>
      <p>{retrying ? "Asking again…" : isTimedOut(query.error)
        ? "This read timed out before the server answered."
        : canRetry ? "Data is unavailable." : "Data is unavailable. Try again later."}</p>
      {canRetry && <button type="button" className="action action--quiet" ref={retryControl}
        aria-disabled={retrying || undefined} onClick={retry}>Retry</button>}
    </> : query.isLoading ? <p>Loading records…</p> : null;
  // `.w3-state` is on the host in every state; `.empty` is the padded record
  // block, and only belongs there when there is something inside it to pad.
  // Empty, the host leaves the layout (w3.css) so the gapped grids above it do
  // not keep a track for a box with nothing in it — while staying rendered, and
  // so still announcing and still focusable.
  return <div className={content ? "w3-state empty" : "w3-state"} role="status" tabIndex={-1} ref={host}>{content}</div>;
}
export function Metrics({ values, labels }: { values?: Record<string, unknown>; labels: Record<string, string> }) {
  return <dl className="w3-metrics">{Object.entries(labels).map(([key, label]) => <div className="record" key={key}><dt className="support">{label}</dt><dd className="w3-number">{typeof values?.[key] === "number" ? String(values[key]) : "—"}</dd></div>)}</dl>;
}
/** `meta` is the approved head-right slot: a count, a chip — never an action. */
export function Section({ title, meta, children }: { title: string; meta?: ReactNode; children: ReactNode }) {
  return <section className="record w3-section" aria-label={title}>
    <div className="w3-section__head"><h2 className="section-title">{title}</h2>{meta}</div>
    {children}
  </section>;
}
/**
 * A table inside its own scroll region. Narrow viewports cannot fit the wider
 * tables, and the W3 gate found no sign that columns were off-screen: the hint
 * below says so, but only while the region actually overflows, so a table that
 * fits is not annotated with advice about scrolling it. The region keeps
 * `tabIndex={0}` so a keyboard can reach the scroller itself, and the hint is
 * wired to it with `aria-describedby` so focusing it announces the same thing
 * the hint shows.
 */
export function Table({ caption, headings, children }: { caption: string; headings: string[]; children: ReactNode }) {
  const scroller = useRef<HTMLDivElement | null>(null);
  const [overflowing, setOverflowing] = useState(false);
  const hintId = useId();
  const measure = useCallback(() => {
    const el = scroller.current;
    // A sub-pixel difference is a rounding artifact, not an off-screen column.
    if (el) setOverflowing(el.scrollWidth - el.clientWidth > 1);
  }, []);
  // Layout effect: measured before paint, so the hint never appears a frame late.
  useLayoutEffect(measure);
  useEffect(() => {
    const el = scroller.current;
    if (!el || typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    // Observes the table too: a column's content, not just the viewport, decides
    // whether anything is off-screen.
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    if (el.firstElementChild) observer.observe(el.firstElementChild);
    return () => observer.disconnect();
  }, [measure]);
  return <div className="w3-table-wrap">
    <div className="w3-table" ref={scroller} tabIndex={0} role="region" aria-label={caption} aria-describedby={overflowing ? hintId : undefined}>
      <table><caption>{caption}</caption><thead><tr>{headings.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead><tbody>{children}</tbody></table>
    </div>
    {overflowing && <p className="w3-scroll-hint" id={hintId}><span aria-hidden="true">↔</span>Scroll sideways to see more columns.</p>}
  </div>;
}
export function valueText(value: unknown): string {
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return "—";
}
/**
 * A wire enum read as prose. The backend sends machine values
 * (`attendance_followup`, `needs_chase`), and the W3 gate found them on screen
 * verbatim. Known values get the wording the product uses; anything this build
 * has no label for is humanized rather than hidden, so a value added server-side
 * still reads as words instead of disappearing.
 */
const VALUE_LABELS: Record<string, string> = {
  attendance_followup: "Attendance follow-up",
  needs_chase: "Needs chase",
};
export function humanize(value: string): string {
  const words = value.trim().replace(/[_-]+/g, " ").replace(/\s+/g, " ");
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "—";
}
export function readableValue(value: unknown): string {
  if (typeof value !== "string") return valueText(value);
  return VALUE_LABELS[value] ?? humanize(value);
}
/**
 * A date with no time of day, as the platform API serializes `shift_date`,
 * `period_start`, `period_end` and `feedback_date`: `2026-01-05`.
 */
const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
/** An instant: a date followed by a time, with or without an offset. */
const TIMESTAMP = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/;
/**
 * An instant that names no zone: no trailing `Z` and no `±HH:MM`. The platform
 * API serializes an offset on PostgreSQL but not on SQLite, and those bytes mean
 * the same instant either way — UTC, which is what the server stores.
 */
const NAIVE_INSTANT = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?$/;
/**
 * The instant a timestamp string names. A value carrying its own zone is the
 * server's own conversion and is parsed as it arrived; one with no zone is read
 * as UTC rather than as the reader's clock — `new Date("2026-12-28T01:30:00")`
 * is 1:30 AM *locally*, which in `Asia/Riyadh` is three hours off and in
 * `America/Los_Angeles` is the previous day. A value whose numbers are not a
 * real instant (`2026-02-31T10:00`, hour 25) is nobody's day and is refused
 * here, exactly as `formatDate` refuses February 31st.
 */
function instantFrom(text: string): Date | null {
  const parts = NAIVE_INSTANT.exec(text);
  if (!parts) {
    const dated = new Date(text);
    return Number.isNaN(dated.getTime()) ? null : dated;
  }
  const [, year, month, day, hour, minute, second = "0"] = parts;
  // Fractional seconds are as long as the server cares to send (Python writes
  // six digits); milliseconds is the finest thing a `Date` holds.
  const fraction = (parts[7] ?? "").padEnd(3, "0").slice(0, 3);
  const date = new Date(Date.UTC(+year, +month - 1, +day, +hour, +minute, +second, +fraction));
  if (Number.isNaN(date.getTime())) return null;
  // `Date.UTC` rolls every out-of-range number forward instead of refusing it.
  const rolled = date.getUTCFullYear() !== +year || date.getUTCMonth() !== +month - 1 || date.getUTCDate() !== +day
    || date.getUTCHours() !== +hour || date.getUTCMinutes() !== +minute || date.getUTCSeconds() !== +second;
  return rolled ? null : date;
}
/**
 * A date the reader can read, with no clock attached.
 *
 * Formatted **in UTC from its own three numbers**, never through the local
 * clock: `new Date("2026-01-05")` is midnight UTC, and a reader west of UTC
 * renders that as the 4th. A shift date is the day it is written on, in every
 * time zone, so the day may not move. Anything that is not a real calendar date
 * (`2026-02-31`, a sentence, a number the server sent as text) is handed back
 * exactly as it arrived rather than guessed at or hidden.
 */
export function formatDate(value: unknown): string {
  if (typeof value !== "string") return valueText(value);
  const parts = DATE_ONLY.exec(value.trim());
  // A value in a date field that carries a time is still an instant.
  if (!parts) return formatTimestamp(value);
  const [, year, month, day] = parts.map(Number);
  const date = new Date(Date.UTC(year, month - 1, day));
  // `Date.UTC` rolls February 31st into March; that is not this date.
  if (Number.isNaN(date.getTime()) || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) return value;
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" }).format(date);
}
/**
 * An instant the reader can read, in their own clock. The platform API
 * serializes these with an offset on PostgreSQL (`2026-12-20T20:26:47.620615
 * +03:00`), where the conversion is the server's own; on SQLite the same column
 * arrives with **no** offset, and those bytes are UTC — read through the local
 * clock instead they are off by the reader's own offset, which also moves the
 * day. A date-only value reaching a timestamp field keeps the no-shift rule
 * above; anything unparseable is handed back as it arrived.
 */
export function formatTimestamp(value: unknown): string {
  if (typeof value !== "string") return valueText(value);
  const text = value.trim();
  if (DATE_ONLY.test(text)) return formatDate(text);
  if (!TIMESTAMP.test(text)) return valueText(value);
  const date = instantFrom(text);
  if (!date) return valueText(value);
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}
/**
 * A row id the platform read routes accept: a positive integer. `/people/abc`
 * and `/performance/0` can only ever be a 422, so the route answers them with
 * the same generic not-found every other refusal uses and asks nothing.
 */
export function isRecordId(value: string): boolean {
  return /^[1-9][0-9]*$/.test(value);
}
/**
 * The server refused the id itself: FastAPI answers 422 when a path id is not
 * the integer the route declares. That is "there is no such record here", not
 * "the data is unavailable", so a detail route answers it exactly as it answers
 * a 403/404 — with the generic not-found. No other status changes meaning.
 */
export function isUnusableId(error: unknown): boolean {
  return error instanceof ApiError && error.status === 422;
}
/**
 * What a link to a person is called. A name the server really sent is the
 * label; a blank one is no name, so the id reference stands in — the same one
 * Home's follow-up uses, which is where a visitor arriving in the directory has
 * just read it. Never blank: an unnamed link has no text to click and reads as
 * an empty entry in a screen reader's link list.
 */
export function personLabel(name: unknown, id: string | number): string {
  return typeof name === "string" && name.trim().length ? name.trim() : `Person #${id}`;
}
/**
 * A value rendered by the field's own renderer, or as plain text. The row the
 * value came from is handed over too, so one field can be shown using another
 * the same record carries — Home's Person value reads the name beside the id —
 * without that other field becoming a row of its own.
 */
export type ValueRenderers = Record<string, (value: unknown, row: Record<string, unknown>) => ReactNode>;
/** Explicit display fields only: never dump arbitrary server objects into UI. */
export function Facts({ data, labels, render }: { data?: Record<string, unknown>; labels: Record<string, string>; render?: ValueRenderers }) {
  return <dl className="facts">{Object.entries(labels).map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{render?.[key] ? render[key](data?.[key], data ?? {}) : valueText(data?.[key])}</dd></div>)}</dl>;
}
export function Records({ items, labels, render }: { items: Record<string, unknown>[]; labels: Record<string, string>; render?: ValueRenderers }) {
  if (!items.length) return <Empty />;
  return <div className="stack">{items.map((item, index) => {
    const fields = Object.fromEntries(Object.entries(labels).filter(([key]) => key in item));
    return <div className="w3-entry" key={index}>{Object.keys(fields).length
      ? <Facts data={item} labels={fields} render={render} />
      : <Empty>Record details are unavailable.</Empty>}</div>;
  })}</div>;
}
