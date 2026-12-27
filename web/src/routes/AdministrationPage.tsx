import { useRef, useState } from "react";
import { AREA_KEYS } from "../lib/areas";
import { useW3Query, w3Api, type PlatformUser } from "../lib/w3Api";
import { Empty, Facts, Metrics, PageHead, QueryState, Section, Table, formatTimestamp } from "../components/w3/primitives";
import NotFoundPage from "./NotFoundPage";

/** `_USER_FIELDS` from read_routes.py, less the server-side `id`. Keyed off the
 * parsed shape so a renamed backend field fails the build. */
const userLabels: Record<Exclude<keyof PlatformUser, "id">, string> = {
  display_name: "Name", username: "Username", role: "Role", active: "Active",
  must_change_password: "Password change required", created_at: "Created", last_login_at: "Last sign-in",
};

export default function AdministrationPage({ title = "Administration" }: { title?: string }) {
  const inspectTrigger = useRef<HTMLButtonElement | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const overview = useW3Query("administration", ["overview"], signal => w3Api.overview(signal));
  const users = useW3Query("administration", ["users"], signal => w3Api.users(signal));
  const detail = useW3Query("administration", ["user", selected], signal => w3Api.user(selected!, signal), selected !== null);
  // A 403/404 on *any* of the three reads conceals the whole page, the overview
  // and user table included — a denied record may not be disclosed by the rows
  // left standing around it.
  if (overview.denied || users.denied || detail.denied) return <NotFoundPage />;
  // Once a later 503 or dropped connection replaces the denial as the server's
  // last word the page owes the visitor the unavailable state — but the three
  // reads are one page, so none of them may show records while any one of them
  // is still buried.
  const buried = [overview, users, detail].find(query => query.concealed);
  if (buried) return <>
    <PageHead title={title} description="Account visibility and the server’s role permissions." preview={buried.preview} />
    <QueryState query={buried} />
  </>;
  return <>
    <PageHead title={title} description="Account visibility and the server’s role permissions." preview={overview.preview} />
    <Metrics values={overview.data} labels={{ users_total: "Users", active_users: "Active users", admins_count: "Administrators", active_sessions_count: "Active sessions" }} />
    <QueryState query={overview} />
    {overview.data && (Object.keys(overview.data.role_area_map).length ? <Table caption="Role and area permissions" headings={["Role", ...AREA_KEYS.map(a => a.charAt(0).toUpperCase() + a.slice(1))]}>{Object.entries(overview.data.role_area_map).map(([role, map]) => <tr key={role}><th scope="row">{role}</th>{AREA_KEYS.map(area => <td key={area}>{map[area].read ? map[area].write ? "Read and write" : "Read only" : "No access"}</td>)}</tr>)}</Table> : <Empty>No role permissions returned.</Empty>)}
    <Section title="Users"><QueryState query={users} />{users.data && (users.data.items.length ? <Table caption="Platform users" headings={["Name", "Username", "Role", "Status", "Last sign-in"]}>{users.data.items.map(u => <tr key={u.id}><th scope="row"><button className="action action--link" aria-expanded={selected === String(u.id)} onClick={event => { inspectTrigger.current = event.currentTarget; setSelected(String(u.id)); }}>{u.display_name}</button></th><td>{u.username}</td><td>{u.role}</td><td>{u.active ? "Active" : "Inactive"}</td><td>{formatTimestamp(u.last_login_at)}</td></tr>)}</Table> : <Empty>No users to show.</Empty>)}</Section>
    {selected !== null && <Section title="User details"><QueryState query={detail} />{detail.data && <Facts data={{ ...detail.data }} labels={userLabels} render={{ created_at: formatTimestamp, last_login_at: formatTimestamp }} />}<button className="action action--quiet" onClick={() => { setSelected(null); inspectTrigger.current?.focus(); }}>Close details</button></Section>}
  </>;
}
