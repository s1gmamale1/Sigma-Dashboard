/**
 * The Reviews queue — tasks awaiting acceptance across every project the
 * visitor manages.
 *
 * Fixed here for the later stage: only the project and submitter filters (the
 * route accepts an assignee filter too, but the screen has no picker for it),
 * a fixed oldest-first order with no sort control, and no per-project median —
 * `summary.median_wait_seconds` is one figure for the whole queue, and slicing
 * it per project would be an invented statistic.
 *
 * Unlike the projects screens this one is fully usable on mobile, so it does not
 * call `useMobileReadOnly`: a decision waiting on someone has to be actionable
 * from a phone.
 */
import { useMemo, useState } from "react";

import { useReviews, type ReviewListParams } from "../../../lib/deliveryApi";
import { Pagination } from "../shared";
import "./reviews.css";

const PAGE_SIZE = 50;

export interface ReviewsQueueProps {
  /** Pre-selected project filter, for a link in from a project workspace. */
  projectId?: number | null;
}

export function ReviewsQueue({ projectId = null }: ReviewsQueueProps) {
  const [project, setProject] = useState<number | null>(projectId);
  const [submitter, setSubmitter] = useState<number | null>(null);
  const [offset, setOffset] = useState(0);

  const params = useMemo<ReviewListParams>(
    () => ({ project_id: project, submitted_by_user_id: submitter, limit: PAGE_SIZE, offset }),
    [project, submitter, offset],
  );
  const reviews = useReviews(params);

  return (
    <section className="delivery-reviews" aria-labelledby="delivery-reviews-title">
      <h1 className="page-title" id="delivery-reviews-title">Reviews</h1>
      {/* Stage 4 fills the filters and the queue. The state and the setters are
          fixed here so both halves agree on what a filter change does: it resets
          the offset, because page 3 of the old filter is not page 3 of the new
          one. */}
      <div className="delivery-reviews__filters" data-project={project ?? undefined} data-submitter={submitter ?? undefined}>
        <ResetOnFilterChange onProject={setProject} onSubmitter={setSubmitter} onReset={() => setOffset(0)} />
      </div>
      <div className="delivery-reviews__queue">
        {reviews.isLoading ? <p className="support" role="status">Loading the queue…</p> : null}
        {reviews.error ? <p className="support" role="status">The queue is unavailable right now.</p> : null}
        {!reviews.isLoading && !reviews.error && reviews.data?.items.length === 0 ? (
          <p className="support">Nothing is waiting for a decision.</p>
        ) : null}
      </div>
      <Pagination
        label="Reviews"
        offset={offset}
        limit={PAGE_SIZE}
        total={reviews.data?.total}
        onOffsetChange={setOffset}
        busy={reviews.isFetching}
      />
    </section>
  );
}

/**
 * The filter wiring, kept as one component so stage 4 replaces the controls
 * without re-deriving "a filter change resets the page".
 */
function ResetOnFilterChange({
  onProject,
  onSubmitter,
  onReset,
}: {
  onProject: (value: number | null) => void;
  onSubmitter: (value: number | null) => void;
  onReset: () => void;
}) {
  // Stage 4 renders the two selects here and calls these.
  void onProject;
  void onSubmitter;
  void onReset;
  return null;
}
