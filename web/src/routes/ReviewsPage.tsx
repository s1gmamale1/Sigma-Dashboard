import { useId } from "react";

import { PendingSection } from "../app/AppShell";

/**
 * The decision queue. Direction B's split — dense queue on the left, the
 * selected record on the right — is laid out here with both halves empty: an
 * invented review row is an invented decision someone could act on.
 */
export default function ReviewsPage() {
  const queueHeadingId = useId();
  const detailHeadingId = useId();

  return (
    <>
      <div className="page-head">
        <div className="page-head__text">
          <h1 className="page-title">Reviews</h1>
          <p className="support">
            Everything waiting on a human decision will land here. The queue,
            its filters and the decision actions all come from the delivery API.
          </p>
        </div>
        <div className="page-head__actions">
          <span className="chip chip--mock">MOCKED</span>
        </div>
      </div>

      <div className="split">
        <div className="split__list">
          <div className="split__head">
            <span className="overline" id={queueHeadingId}>
              Queue
            </span>
            <span className="chip chip--mock">MOCKED</span>
          </div>
          <div className="empty" aria-labelledby={queueHeadingId}>
            <div className="empty__body">
              <p className="sub-title">No items in the queue</p>
              <p className="support">
                Empty because there is nothing to read from yet, not because the
                queue is clear. The W4 delivery API fills it.
              </p>
            </div>
          </div>
        </div>

        <article className="split__detail" aria-labelledby={detailHeadingId}>
          <div className="identity">
            <div className="identity__text">
              <span className="overline">Nothing selected</span>
              <h2 className="section-title" id={detailHeadingId}>
                Pick an item to decide on
              </h2>
              <p className="support">
                The detail pane shows what changes, what evidence is attached and
                the accept, return and reject actions. Those actions write to the
                record&rsquo;s history, so they stay absent until the API that
                records them exists.
              </p>
              <div className="identity__chips">
                <span className="chip chip--mock">MOCKED</span>
                <span className="chip chip--open">No decision available</span>
              </div>
            </div>
          </div>
        </article>
      </div>

      <PendingSection
        overline="Audit trail"
        title="Recently decided"
        waits="the W4 delivery API (decision history)"
      />
    </>
  );
}
