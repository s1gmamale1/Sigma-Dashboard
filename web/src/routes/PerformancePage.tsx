import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useW3Query, w3Api, type Evaluation, type Feedback, type PerformanceItem } from "../lib/w3Api";
import { Empty, Facts, Metrics, PageHead, QueryState, Records, Section, Table, formatDate, formatTimestamp, isRecordId, isUnusableId, personLabel, valueText, type ValueRenderers } from "../components/w3/primitives";
import NotFoundPage from "./NotFoundPage";

/**
 * The detail read's own fields, keyed off the parsed shapes so a renamed
 * backend field fails the build. GET /performance/{person_id} spreads the flat
 * `_performance_summary` and appends `_EVALUATION_FIELDS` and
 * `_FEEDBACK_FIELDS` rows; `id` and `person_id` identify a row to the server,
 * not to the reader, so they are the only fields left unlabelled.
 */
const summaryLabels: Record<Exclude<keyof PerformanceItem, "person_id">, string> = {
  display_name: "Name", slug: "Handle", active: "Active",
  evaluation_count: "Evaluations", latest_rating: "Latest rating", feedback_count: "Feedback",
};
const evaluationLabels: Record<Exclude<keyof Evaluation, "id" | "person_id">, string> = {
  period_start: "Period start", period_end: "Period end", grade: "Grade", composite_score: "Composite score",
  what: "What", how: "How", why: "Why", created_at: "Recorded", updated_at: "Updated",
};
const feedbackLabels: Record<Exclude<keyof Feedback, "id" | "person_id">, string> = {
  feedback_date: "Date", note: "Note", source: "Source", grade_adjustment: "Grade adjustment", created_at: "Recorded",
};
/**
 * Period bounds and a feedback date are date-only; `created_at` and
 * `updated_at` are instants. Rendered by that distinction so neither a period
 * boundary nor a recorded date slides a day for a reader west of UTC.
 */
const evaluationRender: ValueRenderers = {
  period_start: formatDate, period_end: formatDate,
  created_at: formatTimestamp, updated_at: formatTimestamp,
};
const feedbackRender: ValueRenderers = { feedback_date: formatDate, created_at: formatTimestamp };

export default function PerformancePage() {
  const [days, setDays] = useState(30);
  const query = useW3Query("performance", ["list", days], signal => w3Api.performance(days, undefined, signal));
  // A 403/404 conceals the whole page, cached rows included.
  if (query.denied) return <NotFoundPage />;
  return <>
    <PageHead title="Performance" description="Evaluations and feedback, grounded in recorded activity." preview={query.preview} />
    <div className="w3-controls"><label>Period<select className="field" value={days} onChange={event => setDays(Number(event.target.value))}>{[7, 30, 90].map(n => <option key={n} value={n}>{n} days</option>)}</select></label></div>
    <Metrics values={query.data?.totals} labels={{ people_count: "People", evaluation_count: "Evaluations", feedback_count: "Feedback" }} />
    <QueryState query={query} />
    {query.data && (query.data.items.length ? <Table caption="Performance by person" headings={["Person", "Status", "Evaluations", "Latest rating", "Feedback"]}>{query.data.items.map(p => <tr key={p.person_id}><th scope="row"><Link to={`/performance/${encodeURIComponent(p.person_id)}`}>{personLabel(p.display_name, p.person_id)}</Link></th><td>{p.active ? "Active" : "Inactive"}</td><td>{p.evaluation_count}</td><td>{valueText(p.latest_rating)}</td><td>{p.feedback_count}</td></tr>)}</Table> : <Empty>No performance records for this period.</Empty>)}
  </>;
}
export function PerformanceDetailPage() {
  const { personId = "" } = useParams();
  // Same rule as the person profile: an unaskable id is the generic not-found,
  // and a 422 on an askable one is the server saying the record is not there.
  const askable = isRecordId(personId);
  const query = useW3Query("performance", ["detail", personId], signal => w3Api.performanceDetail(personId, signal), askable);
  if (!askable || query.denied || isUnusableId(query.error)) return <NotFoundPage />;
  return <>
    <PageHead title="Performance detail" description="Recorded evaluations and feedback for this person." preview={query.preview}><Link className="action action--quiet" to="/performance">Back to Performance</Link></PageHead>
    <QueryState query={query} />
    {query.data && <>
      <Section title="Person"><Facts data={{ ...query.data }} labels={summaryLabels} /></Section>
      <Section title="Evaluations"><Records items={query.data.evaluations} labels={evaluationLabels} render={evaluationRender} /></Section>
      <Section title="Feedback"><Records items={query.data.feedback} labels={feedbackLabels} render={feedbackRender} /></Section>
    </>}
  </>;
}
