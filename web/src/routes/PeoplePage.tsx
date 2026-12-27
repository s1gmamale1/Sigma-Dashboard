import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useW3Query, w3Api } from "../lib/w3Api";
import { Empty, Facts, Metrics, PageHead, QueryState, Section, Table } from "../components/w3/primitives";
import NotFoundPage from "./NotFoundPage";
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
    {items && (items.length ? <Table caption="People directory" headings={["Person", "Handle", "Status", "Created"]}>{items.map(p => <tr key={p.id}><th scope="row"><Link to={`/people/${encodeURIComponent(p.id)}`}>{p.display_name}</Link></th><td>{p.slug}</td><td>{p.active ? "Active" : "Inactive"}</td><td>{p.created_at}</td></tr>)}</Table> : <Empty>{search ? "No people match your search." : "No people to show."}</Empty>)}
  </>;
}
export function PersonPage() {
  const { personId = "" } = useParams();
  const query = useW3Query("people", ["detail", personId], signal => w3Api.person(personId, signal));
  if (query.denied) return <NotFoundPage />;
  const profile = query.data && (query.data.profile ?? query.data.person ?? query.data) as Record<string, unknown> | undefined;
  const counts = query.data && (query.data.activity_counts ?? query.data.counts ?? query.data.activity) as Record<string, unknown> | undefined;
  return <>
    <PageHead title="Person profile" description="Profile metadata and recorded activity." preview={query.preview}><Link className="action action--quiet" to="/people">Back to People</Link></PageHead>
    <QueryState query={query} />
    {query.data && <div className="cols-2"><Section title="Profile"><Facts data={profile} labels={{ display_name: "Name", slug: "Handle", active: "Active", sort_order: "Directory order", created_at: "Created" }} /></Section><Section title="Activity counts">{counts && Object.keys(counts).length ? <Facts data={counts} labels={Object.fromEntries(Object.keys(counts).filter(key => typeof counts[key] === "number" && Number.isFinite(counts[key]) && (counts[key] as number) >= 0).map(key => [key, key.replace(/_/g, " ")]))} /> : <Empty>Activity counts are unavailable.</Empty>}</Section></div>}
  </>;
}
