import type { ReactNode } from "react";
import { isDenial } from "../../lib/w3Api";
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
  if (query.denied || isDenial(query.error)) return null;
  if (query.error) return <div className="empty" role="status">Data is unavailable. Try again later.</div>;
  return null;
}
export function Metrics({ values, labels }: { values?: Record<string, unknown>; labels: Record<string, string> }) {
  return <dl className="w3-metrics">{Object.entries(labels).map(([key, label]) => <div className="record" key={key}><dt className="support">{label}</dt><dd className="w3-number">{typeof values?.[key] === "number" ? String(values[key]) : "—"}</dd></div>)}</dl>;
}
export function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="record w3-section" aria-label={title}><h2 className="section-title">{title}</h2>{children}</section>;
}
export function Table({ caption, headings, children }: { caption: string; headings: string[]; children: ReactNode }) {
  return <div className="w3-table" tabIndex={0} role="region" aria-label={caption}><table><caption>{caption}</caption><thead><tr>{headings.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead><tbody>{children}</tbody></table></div>;
}
export function valueText(value: unknown): string {
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return "—";
}
/** Explicit display fields only: never dump arbitrary server objects into UI. */
export function Facts({ data, labels }: { data?: Record<string, unknown>; labels: Record<string, string> }) {
  return <dl className="facts">{Object.entries(labels).map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{valueText(data?.[key])}</dd></div>)}</dl>;
}
export function Records({ items, labels }: { items: Record<string, unknown>[]; labels: Record<string, string> }) {
  if (!items.length) return <Empty />;
  return <div className="stack">{items.map((item, index) => {
    const fields = Object.fromEntries(Object.entries(labels).filter(([key]) => key in item));
    return <div className="w3-entry" key={index}>{Object.keys(fields).length
      ? <Facts data={item} labels={fields} />
      : <Empty>Record details are unavailable.</Empty>}</div>;
  })}</div>;
}
