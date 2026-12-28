import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useW3Query, w3Api, type Person, type PersonActivity } from "../lib/w3Api";
import { Empty, Facts, Metrics, PageHead, QueryState, Section, Table, formatTimestamp, isRecordId, isUnusableId, personLabel } from "../components/w3/primitives";
import NotFoundPage from "./NotFoundPage";

/**
 * GET /people/{person_id} returns `_PERSON_FIELDS` flat beside an
 * `activity_counts` object with these four all-time counts. Keyed off the
 * parsed shapes so a renamed backend field fails the build.
 */
const profileLabels: Record<Exclude<keyof Person, "id">, string> = {
  display_name: "Name", slug: "Handle", active: "Active", sort_order: "Directory order", created_at: "Created",
};
const activityLabels: Record<keyof PersonActivity, string> = {
  evaluations: "Evaluations", feedback: "Feedback", reports: "Reports", attendance: "Attendance",
};
export default function PeoplePage() {
  const [activeOnly, setActiveOnly] = useState(false);
  const [search, setSearch] = useState("");
  const query = useW3Query("people", ["list", activeOnly], signal => w3Api.people(activeOnly, signal));
  // A 403/404 conceals the whole page, cached rows included.
  if (query.denied) return <NotFoundPage />;
  const items = query.data?.items.filter(p => `${p.display_name} ${p.slug}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  return <>
    <PageHead title="People" description="The people directory. Open a profile to inspect recorded activity." preview={query.preview} />
    <div className="w3-controls"><label>Search people<input className="field" type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Name or handle" /></label><label><input type="checkbox" checked={activeOnly} onChange={e => setActiveOnly(e.target.checked)} />Active only</label></div>
    <Metrics values={query.data ? { total: query.data.total } : undefined} labels={{ total: "People in directory" }} />
    <QueryState query={query} />
    {items && (items.length ? <Table caption="People directory" headings={["Person", "Handle", "Status", "Created"]}>{items.map(p => <tr key={p.id}><th scope="row"><Link to={`/people/${encodeURIComponent(p.id)}`}>{personLabel(p.display_name, p.id)}</Link></th><td>{p.slug}</td><td>{p.active ? "Active" : "Inactive"}</td><td>{formatTimestamp(p.created_at)}</td></tr>)}</Table> : <Empty>{search ? "No people match your search." : "No people to show."}</Empty>)}
  </>;
}
export function PersonPage() {
  const { personId = "" } = useParams();
  // An id the route cannot be asked about (`/people/abc`, `/people/0`) is the
  // generic not-found without a request: the server could only answer 422.
  const askable = isRecordId(personId);
  const query = useW3Query("people", ["detail", personId], signal => w3Api.person(personId, signal), askable);
  if (!askable || query.denied || isUnusableId(query.error)) return <NotFoundPage />;
  return <>
    <PageHead title="Person profile" description="Profile metadata and recorded activity." preview={query.preview}><Link className="action action--quiet" to="/people">Back to People</Link></PageHead>
    <QueryState query={query} />
    {query.data && <div className="cols-2">
      <Section title="Profile"><Facts data={{ ...query.data }} labels={profileLabels} render={{ created_at: formatTimestamp }} /></Section>
      <Section title="Activity counts"><Facts data={query.data.activity_counts} labels={activityLabels} /></Section>
    </div>}
  </>;
}
