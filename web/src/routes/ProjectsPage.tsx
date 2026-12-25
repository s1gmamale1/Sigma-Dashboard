import { Link } from "react-router-dom";

import { PendingSection } from "../app/AppShell";

/**
 * The portfolio list. There is no project list to show, so the page shows the
 * shape of one and a single preview link into the project record, which is how
 * ProjectOverviewPage stays reachable by click as well as by URL.
 */
export default function ProjectsPage() {
  return (
    <>
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Projects</h1>
          <p className="support">
            The portfolio list and its filters arrive with the delivery API. No
            project rows are invented in the meantime.
          </p>
        </div>
        <div className="page-head__actions">
          <span className="chip chip--mock">MOCKED</span>
        </div>
      </div>

      <PendingSection
        overline="Portfolio"
        title="All projects"
        waits="the W4 delivery API (projects, leads, scope and acceptance)"
      />

      <section className="record" aria-labelledby="h-preview">
        <div className="record__head">
          <div>
            <span className="overline">Layout preview</span>
            <h2 className="section-title" id="h-preview">
              Project overview
            </h2>
          </div>
          <span className="chip chip--mock">MOCKED</span>
        </div>
        <div className="stack">
          <p className="support">
            There is no project behind this link. It opens the project record
            layout at a fixed preview id so the screen can be reviewed, at any
            width, before the API exists.
          </p>
          <div className="page-head__actions">
            <Link className="action action--quiet" to="/projects/demo">
              Open the preview record
            </Link>
            <span className="tag">
              route <span className="path">/projects/demo</span>
            </span>
          </div>
        </div>
      </section>
    </>
  );
}
