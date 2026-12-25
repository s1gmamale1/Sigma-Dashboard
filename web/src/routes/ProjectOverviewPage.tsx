import { useParams } from "react-router-dom";

import { PendingSection } from "../app/AppShell";

/**
 * The project record. The identity header and the five-section trail are the
 * Direction B layout; the sections below them are empty, including Progress —
 * an accepted-work figure with no API behind it would be the worst possible
 * thing to put on this page.
 */
export default function ProjectOverviewPage() {
  const { projectId } = useParams();

  return (
    <>
      <section className="record" aria-labelledby="h-id">
        <div className="identity">
          <div className="identity__text">
            <span className="overline">Project record</span>
            <h1 className="page-title" id="h-id">
              Project overview
            </h1>
            <p className="support">
              The record layout for one project. The name, lead, dates and every
              count on this page come from the delivery API, which does not exist
              yet, so none of them are shown.
            </p>
            <div className="identity__chips">
              <span className="chip chip--mock">MOCKED</span>
              <span className="chip chip--open">No project loaded</span>
              <span className="tag">
                id <span className="path">{projectId ?? "—"}</span>
              </span>
            </div>
          </div>
        </div>
      </section>

      {/* The five sections the project workspace is cut to. They are in-page
          anchors while each one is still an empty state; W5 turns them into
          real sub-routes. */}
      <nav className="tabs" aria-label="Project sections">
        <a href="#progress" aria-current="page">
          Overview
        </a>
        <a href="#work">Work</a>
        <a href="#milestones">Milestones</a>
        <a href="#documents">Documents</a>
        <a href="#history">Activity</a>
      </nav>

      <PendingSection
        as="record"
        id="progress"
        overline="Accepted work only"
        title="Progress"
        waits="the W4 delivery API (scope, acceptance and progress)"
      />

      <div className="cols-2">
        <PendingSection
          id="milestones"
          overline="Each with its own denominator"
          title="Milestones"
          waits="the W4 delivery API (milestones)"
        />
        <PendingSection
          id="documents"
          overline="What a decision is made on"
          title="Evidence"
          waits="the W6 documents API, with repository evidence in W7"
        />
      </div>

      <div className="cols-2">
        <PendingSection
          id="work"
          overline="Newest first"
          title="Work"
          waits="the W4 delivery API (tasks)"
        />
        <PendingSection
          as="record"
          id="history"
          overline="Newest first"
          title="History"
          waits="the W4 delivery API (record activity)"
        />
      </div>
    </>
  );
}
