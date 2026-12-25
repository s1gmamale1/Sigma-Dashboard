import { Link } from "react-router-dom";

import { PendingSection } from "../app/AppShell";

/**
 * The operations home. Direction B's editorial split (work on the left, facts
 * on the right) is in place; every section is an honest empty state, because
 * inventing an attendance or acceptance figure here is exactly the failure
 * this screen exists to prevent.
 */
export default function HomePage() {
  return (
    <>
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Home</h1>
          <p className="support">
            The shell for the shift view. Nothing below is populated yet: no
            attendance, no progress, no acceptance counts are shown until the
            APIs that own them exist.
          </p>
        </div>
        <div className="page-head__actions">
          <span className="chip chip--mock">MOCKED</span>
          <Link className="action action--quiet action--small" to="/team">
            Team
          </Link>
          <Link className="action" to="/reviews">
            Review queue
          </Link>
        </div>
      </div>

      <div className="editorial">
        <div className="stack">
          <PendingSection
            overline="Oldest first"
            title="Needs you"
            waits="the W4 delivery API (reviews and acceptance)"
          />
          <PendingSection
            overline="Portfolio"
            title="Projects at a glance"
            waits="the W4 delivery API (projects, scope, progress)"
          />
        </div>

        <div className="rail">
          <PendingSection
            as="record"
            overline="Tonight"
            title="Shift facts"
            waits="the W2 attendance API"
          />
          <PendingSection
            as="record"
            overline="Plumbing"
            title="Sync"
            waits="the W2 attendance import, with repository evidence in W7"
          />
          <section className="record" aria-labelledby="h-shell">
            <div className="record__head">
              <div>
                <span className="overline">This build</span>
                <h2 className="section-title" id="h-shell">
                  What is real here
                </h2>
              </div>
              <span className="chip chip--open">Shell only</span>
            </div>
            <dl className="facts">
              <div>
                <dt>Built</dt>
                <dd>Tokens, app shell, routing, theme switching, empty states.</dd>
              </div>
              <div>
                <dt>Mocked</dt>
                <dd>Search, the account name, every figure a section would show.</dd>
              </div>
              <div>
                <dt>Not here</dt>
                <dd>Any live data. The sections stay empty by design.</dd>
              </div>
            </dl>
          </section>
        </div>
      </div>
    </>
  );
}
