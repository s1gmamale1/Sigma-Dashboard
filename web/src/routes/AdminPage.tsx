import { PendingSection } from "../app/AppShell";

/**
 * Administration. Reached from the account menu in the sidebar footer, not
 * from the primary rail — it is a role-gated destination, and the role itself
 * comes from the auth layer, so the page says so instead of guessing.
 */
export default function AdminPage() {
  return (
    <>
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Admin</h1>
          <p className="support">
            People, roles, integrations and the audit trail. This page is in the
            account menu rather than the primary destinations, and it will be
            role-gated once the auth layer can say who you are.
          </p>
        </div>
        <div className="page-head__actions">
          <span className="chip chip--mock">MOCKED</span>
          <span className="chip chip--open">Not role-gated yet</span>
        </div>
      </div>

      <PendingSection
        overline="Who can do what"
        title="People and roles"
        waits="the W3 administration API, over the W2 people-to-users link"
      />

      <div className="cols-2">
        <PendingSection
          overline="Plumbing"
          title="Integrations"
          waits="the W2 attendance import and the W7 GitHub evidence app"
        />
        <PendingSection
          overline="Every write, with a name against it"
          title="Audit log"
          waits="the W3 administration API"
        />
      </div>
    </>
  );
}
