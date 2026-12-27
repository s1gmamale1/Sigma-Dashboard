import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../../lib/api";
import "./w3.css";

export function PageHead({ title, description, preview, children }: { title: string; description: string; preview: boolean; children?: ReactNode }) {
  return <div className="page-head"><div className="page-head__text"><span className="overline">Workspace / Overview</span><h1 className="page-title">{title}</h1><p className="support">{description}</p></div><div className="page-head__actions">{preview && <span className="chip chip--mock">MOCKED</span>}{children}</div></div>;
}
export function Empty({ children = "No records to show." }: { children?: ReactNode }) {
  return <div className="empty"><p>{children}</p></div>;
}
/**
 * Inline state for one read. It never speaks for a 403/404: a denial conceals
 * the whole page, so the route renders <NotFoundPage /> at its boundary before
 * this is reached. An inline not-found line here would have sat beside the
 * cached records it was supposed to replace.
 */
export function QueryState({ query }: { query: { preview: boolean; isLoading: boolean; error: unknown; denied?: boolean } }) {
  if (query.preview) return <Empty>Preview only. No live data is loaded.</Empty>;
  if (query.isLoading) return <p className="empty" role="status">Loading records…</p>;
  if (query.denied) return null;
  if (query.error) return <div className="empty" role="status">Data is unavailable. Try again later.</div>;
  return null;
}
export function Metrics({ values, labels }: { values?: Record<string, unknown>; labels: Record<string, string> }) {
  return <dl className="w3-metrics">{Object.entries(labels).map(([key, label]) => <div className="record" key={key}><dt className="support">{label}</dt><dd className="w3-number">{typeof values?.[key] === "number" ? String(values[key]) : "—"}</dd></div>)}</dl>;
}
export function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="record w3-section" aria-label={title}><h2 className="section-title">{title}</h2>{children}</section>;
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
/** A value rendered by the field's own renderer, or as plain text. */
export type ValueRenderers = Record<string, (value: unknown) => ReactNode>;
/** Explicit display fields only: never dump arbitrary server objects into UI. */
export function Facts({ data, labels, render }: { data?: Record<string, unknown>; labels: Record<string, string>; render?: ValueRenderers }) {
  return <dl className="facts">{Object.entries(labels).map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{render?.[key] ? render[key](data?.[key]) : valueText(data?.[key])}</dd></div>)}</dl>;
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
