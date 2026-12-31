/**
 * The Reviews queue — tasks awaiting acceptance across every project the
 * visitor manages.
 *
 * What the route gives is what the screen shows:
 *
 * - **The summary is the server's.** `summary.*` is computed over the same
 *   filtered, authorized set as `total`, independent of `limit`/`offset`, so
 *   paging never moves a figure. The age chart is `summary.age_buckets` and
 *   nothing else — no trend, no forecast, no per-project median, because
 *   `median_wait_seconds` is one figure for the whole queue and slicing it per
 *   project would be an invented statistic.
 * - **Two filters only.** Project and submitter. The route accepts an assignee
 *   filter too, but the queue is about whose decision is waiting and there is no
 *   picker for it. The order is the route's own fixed oldest-first, so there is
 *   no sort control to mislead with.
 * - **A wait is never shown alone.** Every wait is stated against the queue's
 *   own median, the only comparison the API publishes.
 * - **Authority is the server's.** Accept and reopen come from the row's own
 *   `allowed_actions`; each write carries the *task's* `If-Match` and an
 *   `Idempotency-Key`, and the queue is re-read afterwards because a write
 *   response carries no `allowed_actions`.
 *
 * Unlike the projects screens this one is fully usable on mobile, so it does not
 * call `useMobileReadOnly`: a decision waiting on someone has to be actionable
 * from a phone.
 */
import { useEffect, useMemo, useRef, useState } from "react";

import {
  deliveryApi,
  guardKeys,
  projectReadKeys,
  useDeliveryWrite,
  useProjects,
  useReviews,
  type ReviewItem,
  type ReviewList,
  type ReviewListParams,
  type TaskOut,
  type TaskRefs,
} from "../../../lib/deliveryApi";
import { formatTimestamp } from "../../w3/primitives";
import {
  AcceptDialog,
  ActionButton,
  countLabel,
  isActionLive,
  Pagination,
  ReopenDialog,
  readAnswered,
  useClearWhenWithdrawn,
  useCompactShell,
  useLastValidPage,
  useRetryControl,
} from "../shared";
/* The shared outcome list rather than a second implementation: this queue's
   decisions need exactly what every project panel needs — one entry per row,
   each naming its own task and re-sending its own request. See
   `WriteNoticeList`; `.delivery-notice` is `project.css`'s, which is in the
   same bundle (the projects routes are not lazy). */
import { WriteNoticeList } from "../project/parts";
import "./reviews.css";

const PAGE_SIZE = 50;

/** One page of `GET /projects` for the filter. The route's own ceiling is 100. */
const PROJECT_PICKER_LIMIT = 100;

/** The aggregate block beside the page — one figure set for the whole queue. */
type ReviewSummary = ReviewList["summary"];

/** The four values `AgeBucket.key` can take, with the copy for each. */
const BUCKET_LABEL: Record<string, string> = {
  under_1d: "Under 1 day",
  "1d_to_3d": "1 to 3 days",
  "3d_to_7d": "3 to 7 days",
  over_7d: "Over 7 days",
};

export interface ReviewsQueueProps {
  /** Pre-selected project filter, for a link in from a project workspace. */
  projectId?: number | null;
}

export function ReviewsQueue({ projectId = null }: ReviewsQueueProps) {
  const [project, setProject] = useState<number | null>(projectId);
  const [submitter, setSubmitter] = useState<number | null>(null);
  const [offset, setOffset] = useState(0);
  const [selectedTaskId, setSelectedTaskId] = useState<number | null>(null);
  /**
   * What a dialog is deciding on is a task **id**, never a copy of the row.
   *
   * A snapshot outlives the record it was taken from: a queue concealed by a
   * 403/404 mid-decision still disclosed the title and still offered to
   * confirm, and a 412's refetch left the next submission carrying the version
   * the dialog opened with. Holding the id and reading the row out of the live
   * queue below is what makes both impossible — concealment empties the queue,
   * so the dialog closes with it, and a refreshed row is the row the dialog is
   * looking at.
   */
  const [acceptingTaskId, setAcceptingTaskId] = useState<number | null>(null);
  const [reopeningTaskId, setReopeningTaskId] = useState<number | null>(null);
  const compact = useCompactShell();

  const params = useMemo<ReviewListParams>(
    () => ({ project_id: project, submitted_by_user_id: submitter, limit: PAGE_SIZE, offset }),
    [project, submitter, offset],
  );
  const reviews = useReviews(params);
  const data = reviews.data;
  const items = data?.items ?? [];
  // The transport validates the envelope and `items`, not the aggregate block
  // beside it. A reply without a usable `summary` or `submitters` is malformed,
  // so the queue renders without those parts rather than throwing over the rows
  // it did receive.
  const summary = usableSummary(data);
  const submitters = data && Array.isArray(data.submitters) ? data.submitters : [];
  const submittersTotal = typeof data?.submitters_total === "number" ? data.submitters_total : submitters.length;

  /**
   * The projects the filter offers: `GET /projects`, the route that answers
   * "which projects may this visitor see".
   *
   * `/reviews` publishes no project list — only `summary.project_count` and the
   * `project` on each row — so a picker built from the loaded pages could not
   * offer a project whose review sits on page 2, or one with nothing waiting at
   * all. The rows this queue has named are still folded in, so a project the
   * list read has not answered for (or cannot) never removes a choice the queue
   * itself is showing.
   */
  const projects = useProjectFilterOptions(data);
  const projectOptions = projects.options;

  /**
   * May the screen choose a review for the person?
   *
   * `true` while nothing has been taken from them: before the first page, after
   * a filter or a page change, and after a decision of their own drained the row
   * they were reading. `false` once a selection was **withdrawn** — see
   * `decided` and the clear below.
   */
  const [offerFirst, setOfferFirst] = useState(true);
  /**
   * Which rows left the queue because *this* visitor finished with them.
   *
   * A row leaves on an accept or a reopen, and falling to the next review there
   * is the queue-working flow the panel was built for. It also leaves when the
   * actor's authority over its project is withdrawn — `/reviews` returns only
   * tasks in projects where the caller resolves to admin or manager
   * (docs/authz-matrix.md), so a demotion takes every one of that project's rows
   * out — and that is the opposite case: nothing was finished, something was
   * removed, and selecting another project's review for them puts an Accept they
   * never asked for under their cursor. Raphael's live check watched the panel
   * walk from one task to the next on a demotion.
   *
   * A ref rather than state: it is read and emptied in the same breath as the
   * selection it explains, and it must not be a render of its own.
   */
  const decided = useRef<Set<number>>(new Set());

  /** A filter change starts again: page 3 of the old filter is not page 3 of the new one. */
  const refilter = (apply: () => void) => {
    apply();
    setOffset(0);
    setSelectedTaskId(null);
    setOfferFirst(true);
  };

  /**
   * Beside the queue, the detail panel is a column of the screen, so an empty
   * one is a column of nothing: the first review — the oldest, which the fixed
   * order puts at the top — is selected as soon as a page answers.
   *
   * Only on a wide shell. On a phone the panel is what a press *reveals*, under
   * the row it belongs to, so selecting one for the visitor would open a
   * decision nobody asked for. Nothing is selected while the page is empty, and
   * a selection the page no longer holds (a filter, a decision, a refusal)
   * falls to the new first row rather than to nothing.
   */
  const firstTaskId = items.length > 0 ? items[0].task.id : null;
  const hasSelection = selectedTaskId !== null && items.some((item) => item.task.id === selectedTaskId);
  /**
   * A selection the queue stopped holding, and whether it was taken or finished.
   *
   * Decided during the render that first sees the row gone — React's documented
   * "adjust state while rendering" — so the panel never commits a row nobody
   * selected.
   *
   * The gate is "the server answered with a **list**", which is narrower than
   * `readAnswered` on purpose, and the two differ in exactly the case that
   * matters. `items` is empty before the first reply and between two filters,
   * where nothing left anything. It is also empty when the read was **refused**:
   * `readAnswered` counts that as an answer, rightly — the records are buried
   * and the queue says it is unavailable — but a burial is not a row leaving a
   * list, and holding the panel empty across it would mean a visitor whose
   * refused read later recovered found no review selected and no reason why.
   * A refusal is already answered one line down, where it closes the dialog.
   */
  if (data !== undefined && selectedTaskId !== null && !hasSelection) {
    const finished = decided.current.delete(selectedTaskId);
    setSelectedTaskId(null);
    /* Withdrawn, not finished: the panel empties and stays empty until the
       person picks a review themselves. Choosing one for them is what put
       another project's Accept in front of somebody who had just had this
       project's taken away. */
    if (!finished) setOfferFirst(false);
  }
  useEffect(() => {
    if (compact || firstTaskId === null || hasSelection || !offerFirst) return;
    setSelectedTaskId(firstTaskId);
  }, [compact, firstTaskId, hasSelection, offerFirst]);

  const byTaskId = (taskId: number | null) =>
    taskId === null ? null : items.find((item) => item.task.id === taskId) ?? null;
  const selected = byTaskId(selectedTaskId);
  /**
   * The row a decision dialog is deciding on — and only while the server still
   * offers that decision on it.
   *
   * "The row is still in the queue" is not the same question. Every write
   * refetches the queue, and a refetch may answer with the same row carrying a
   * narrower authority: an acceptance handed to someone else is
   * `authorized: false`, a submitter accepting their own work is
   * `SELF_ACCEPTANCE_FORBIDDEN`. The panel's own button reads that same
   * `ActionState` and disappears with it, so a dialog that kept confirming
   * would be the one control on the screen still acting on authority the server
   * has withdrawn. `isActionLive` is the shared form of that rule — every write
   * surface in the area asks it, so there is one answer rather than seven.
   */
  /** The task's `allowed_actions` as the latest queue read holds them. */
  const liveActions = (taskId: number) => byTaskId(taskId)?.task.allowed_actions;
  const decidable = (taskId: number | null, action: "task.accept" | "task.reopen") => {
    const item = byTaskId(taskId);
    if (!item) return null;
    return isActionLive(item.task.allowed_actions?.[action]) ? item : null;
  };
  const accepting = decidable(acceptingTaskId, "task.accept");
  const reopening = decidable(reopeningTaskId, "task.reopen");
  /**
   * Is each decision dialog actually on screen? The same expression it is drawn
   * with, named once so the panel notice below cannot drift from it — and not
   * the selection (`acceptingTaskId`), which outlives the dialog when a refetch
   * withdraws the decision. No read-only gate here: this screen is usable on a
   * phone (see the header), so the dialog is drawn wherever the row is live.
   */
  const acceptOpen = accepting !== null;
  const reopenOpen = reopening !== null;
  /**
   * And the selection goes with the decision it was for.
   *
   * `decidable` closes the dialog whenever the queue stops offering that
   * decision on that row — the *render* only. `acceptingTaskId` stayed pointing
   * at the task, so the next read to answer with `task.accept` back on it put
   * the confirmation on screen again, note and all, for a decision nobody
   * re-asked for: a refused accept refetches the queue, and the row coming back
   * with its action restored is exactly what that refetch may answer. The
   * outcome survives the clear — an absent key member is read as *unchanged* —
   * so the notice below keeps the sentence under the task's own name. See
   * `useClearWhenWithdrawn`.
   *
   * A queue read that has not answered is **not** a withdrawal — `items` is
   * empty before the first reply and between two filters, and an empty queue
   * has no row's `allowed_actions` to be live. A queue the server **refused**
   * has answered: the rows are buried, the screen says so, and a later
   * authorized read would otherwise put the confirmation back over them. See
   * `readAnswered`, which is that distinction named.
   */
  const queueAnswered = readAnswered(reviews);
  useClearWhenWithdrawn(
    acceptingTaskId === null || !queueAnswered || accepting !== null,
    () => setAcceptingTaskId(null),
  );
  useClearWhenWithdrawn(
    reopeningTaskId === null || !queueAnswered || reopening !== null,
    () => setReopeningTaskId(null),
  );

  /**
   * The decision surface's identity: which decision, on which row, named by the
   * task the person is looking at.
   *
   * The id comes from the dialog's own selection rather than from `decidable`,
   * which also answers "is the server still offering this": a row whose action
   * the last refetch withdrew is still the row this notice is about, and
   * changing identity on a withdrawal would drop the sentence explaining it.
   */
  const identityOf = (decision: "accept" | "reopen", taskId: number | null) => ({
    key: ["reviews", decision, taskId] as const,
    label: taskId === null ? "this review" : byTaskId(taskId)?.task.title ?? `Task ${taskId}`,
  });

  const accept = useDeliveryWrite<{ item: ReviewItem; note: string }, TaskOut>({
    run: (v, ctx) =>
      deliveryApi.acceptTask(
        v.item.project.id,
        v.item.task.id,
        { note: v.note },
        { ifMatch: v.item.task.version, idempotencyKey: ctx.idempotencyKey },
      ),
    // Every read under that project moves, and `projectReadKeys` covers the
    // queue itself: the decided row leaves it and the rest re-read their actions.
    invalidate: (v) => projectReadKeys(v.item.project.id),
    // This queue spans projects, so which project a refusal conceals is the
    // row's, not the screen's.
    projectId: (v) => v.item.project.id,
    /**
     * The row this queue is deciding on right now.
     *
     * This hook belongs to the queue, not to the dialog — one mounted screen
     * serves every row, every filter and every page — so the selected task is
     * what its state is *about*: an acceptance refused for task 41, cancelled,
     * and then opened on 42 put 41's sentence and 41's Try again in 42's
     * dialog. Nothing is selected between decisions, which is an identity of
     * its own and no write can start in it.
     */
    identity: identityOf("accept", acceptingTaskId),
    // The row as the *queue* holds it now, by task id: the intent keeps the
    // record its `If-Match` and key were minted against, while the authority
    // comes from the latest read. A decided or refused row has left the queue,
    // which answers `undefined` — closed.
    authority: (v) => liveActions(v.item.task.id)?.["task.accept"],
    // The task row this queue is deciding — its version is what `If-Match`
    // names, and what an edit draft opened on that task has to be above.
    guards: (v) => guardKeys.task(v.item.project.id, v.item.task.id),
    /* The row is about to leave the queue because this person finished with it,
       so the next review is the right place for them to land — see `decided`.
       Recorded on the landed write rather than on the press: an accept that was
       refused leaves the row exactly where it was. */
    onSuccess: (_result, v) => decided.current.add(v.item.task.id),
  });
  const reopen = useDeliveryWrite<{ item: ReviewItem; reason: string }, TaskOut>({
    run: (v, ctx) =>
      deliveryApi.reopenTask(
        v.item.project.id,
        v.item.task.id,
        { reason: v.reason },
        { ifMatch: v.item.task.version, idempotencyKey: ctx.idempotencyKey },
      ),
    invalidate: (v) => projectReadKeys(v.item.project.id),
    projectId: (v) => v.item.project.id,
    identity: identityOf("reopen", reopeningTaskId),
    authority: (v) => liveActions(v.item.task.id)?.["task.reopen"],
    guards: (v) => guardKeys.task(v.item.project.id, v.item.task.id),
    /* Same as the accept beside it: a reopened task leaves the queue because
       this person reopened it. */
    onSuccess: (_result, v) => decided.current.add(v.item.task.id),
  });

  /**
   * Every decision this queue is still waiting on an answer for — one entry per
   * task and decision, shown beside the queue rather than inside a dialog.
   *
   * A dialog is the wrong — and often the only — place a decision's outcome can
   * be read. `accepting` is the **live row and its live authority**, so the
   * dialog closes on its own whenever the queue stops holding that row: every
   * write refetches the queue, and the decided, refused or handed-over row is
   * exactly the row that leaves it. Start a retry on task X, let that refetch
   * take X out of the queue, and X's second failure had nowhere to be: the
   * dialog had gone, the queue has no panel notice, and `acceptingTaskId` was
   * still X — so the hook's identity had not moved either, which is what routes
   * a failure to the shell's outlived notice. The press simply disappeared.
   *
   * Only while the dialog that owns it is shut: while it is open the sentence
   * belongs in it, and rendering both would say it twice. Each entry carries the
   * task's own name, resolved when its request went out, and offers a retry only
   * while the queue still holds that task's own action — never a Try again
   * aimed at whichever row is selected now.
   */
  const outcomes = [
    ...(acceptOpen ? [] : accept.outstanding),
    ...(reopenOpen ? [] : reopen.outstanding),
  ].sort((a, b) => a.at - b.at);

  /**
   * "Nothing is waiting" is a claim about the server's answer, so it waits for
   * one. Before the first answer the read may be idle rather than loading — the
   * scoped query asks nothing until the visitor is known — and an empty `items`
   * at that point is the absence of a reply, not an empty queue.
   */
  const answered = data !== undefined;
  const unavailable = reviews.denied === true || reviews.error != null;
  const loading = !answered && !unavailable;

  /**
   * The page this queue is on, after a decision drained it.
   *
   * Accepting the last review on page 2 drops the total to 50 while `offset` is
   * still 50, so the server answers an empty page: the rows are all on page 1,
   * and rendering that answer claimed "nothing is waiting" about a queue of
   * fifty, under a range line reading `51–50 of 50`. The window steps back to
   * the last page that has rows, and the claim is held until it has.
   */
  const pastEnd = useLastValidPage({
    offset,
    limit: PAGE_SIZE,
    total: data?.total,
    onOffsetChange: (next) => {
      setOffset(next);
      setSelectedTaskId(null);
      /* A new page is a new set of rows, so the panel may fill itself again. */
      setOfferFirst(true);
    },
  });

  /**
   * The one selected-review panel, placed by the layout below rather than
   * rendered twice: two copies would mean two elements carrying
   * `id="delivery-reviews-panel"` and two Accept buttons for one decision.
   */
  const panel =
    items.length > 0 ? (
      <ReviewPanel
        item={selected}
        median={summary?.median_wait_seconds ?? null}
        onAccept={() => setAcceptingTaskId(selectedTaskId)}
        onReopen={() => setReopeningTaskId(selectedTaskId)}
        acceptPending={accept.pending}
        reopenPending={reopen.pending}
        // On a phone the panel is the thing the press revealed, so the keyboard
        // and the screen reader go with it. Beside the queue it is already in
        // view and moving focus would take it away from the row list.
        focusOnSelect={compact}
      />
    ) : null;

  return (
    <section className="delivery-reviews" aria-labelledby="delivery-reviews-title">
      <h1 className="page-title" id="delivery-reviews-title">
        Reviews
      </h1>

      {data && data.total > 0 && summary ? <QueueSummary total={data.total} summary={summary} /> : null}

      <div className="d-filters delivery-reviews__filters">
        <label>
          Project
          <select
            className="field"
            value={project === null ? "" : String(project)}
            onChange={(event) =>
              refilter(() => setProject(event.target.value === "" ? null : Number(event.target.value)))
            }
          >
            <option value="">All projects</option>
            {projectOptions.map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Submitter
          <select
            className="field"
            value={submitter === null ? "" : String(submitter)}
            onChange={(event) =>
              refilter(() => setSubmitter(event.target.value === "" ? null : Number(event.target.value)))
            }
          >
            <option value="">Everyone</option>
            {submitters.map((person) => (
              <option key={person.user_id} value={person.user_id}>
                {person.display_name} ({person.count})
              </option>
            ))}
          </select>
        </label>
        {projects.listed < projects.total ? (
          <p className="support">
            {projects.listed} of {projects.total} projects listed.
          </p>
        ) : null}
        {submitters.length < submittersTotal ? (
          <p className="support">
            {submitters.length} of {submittersTotal} submitters listed.
          </p>
        ) : null}
      </div>

      <div className="delivery-reviews__body">
        <div className="delivery-reviews__queue">
          <QueueState
            loading={loading}
            unavailable={unavailable}
            /* A refusal is the server's answer, not an outage: re-asking a
               concealed read would be a 403 on a loop. Same rule, and the same
               wording, as `ScreenState` on the projects screens. */
            refetch={reviews.error != null && !reviews.denied && !reviews.concealed ? reviews.refetch : undefined}
            /* Not while the window is past the end: an empty page 2 of a queue
               of fifty is a page that drained, not an empty queue, and the
               step-back above is already on its way. */
            empty={answered && !unavailable && !pastEnd && items.length === 0}
          />
          {items.length > 0 ? (
            <ul className="delivery-reviews__rows" aria-label="Review queue, oldest first">
              {items.map((item) => (
                <li key={`${item.project.id}-${item.task.id}`}>
                  <button
                    type="button"
                    className="d-card delivery-reviews__row"
                    aria-current={item.task.id === selectedTaskId ? "true" : undefined}
                    aria-controls="delivery-reviews-panel"
                    onClick={() => {
                      setSelectedTaskId(item.task.id);
                      /* Their own choice ends the hold a withdrawal put on the
                         panel filling itself — see `offerFirst`. */
                      setOfferFirst(true);
                    }}
                  >
                    <span className="delivery-reviews__row-title">{item.task.title}</span>
                    <span className="d-row__meta">
                      {item.project.name} · {item.task.weight}w · waiting {formatWait(waitSeconds(item))}
                    </span>
                    {item.task.reopen_count > 0 ? (
                      <span className="chip d-chip--attn">Reopened ×{item.task.reopen_count}</span>
                    ) : null}
                  </button>
                  {/* On a phone the decision belongs *to this row*. Rendered
                      after the whole page of rows it was unreachable: selecting
                      the first of fifty revealed nothing, because the actions
                      were fifty rows further down. */}
                  {compact && item.task.id === selectedTaskId ? panel : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>

        {compact ? null : panel}
      </div>

      {/* Where a decision's outcome lives once its dialog has closed on its own.
          One entry per task and decision, each naming the task it is about, each
          with its own re-send — and no re-send at all for a task whose action
          the queue no longer offers. This screen is usable on a phone (§ the
          header), so there is no read-only gate here: a decision waiting on
          someone has to be recoverable from the same place it was made. */}
      <WriteNoticeList outcomes={outcomes} pending={accept.pending || reopen.pending} />

      <Pagination
        label="Reviews"
        offset={offset}
        limit={PAGE_SIZE}
        total={data?.total}
        onOffsetChange={(next) => {
          setOffset(next);
          setSelectedTaskId(null);
        }}
        busy={reviews.isFetching}
      />

      {/* `open` is the *live* row and its *live* authority, not the press: a row
          the server has since refused, decided, or stopped offering this
          decision on takes its dialog with it. Both handlers re-ask it as they
          run — a retry is the same request once more, so it is refused on the
          same fact the confirm is. */}
      <AcceptDialog
        open={acceptOpen}
        taskTitle={accepting?.task.title ?? ""}
        /* The row this decision is on; the queue serves many through one
           mounted dialog, and the held message is the dialog's own state. */
        identity={`${accepting?.project.id ?? "none"}:${accepting?.task.id ?? "none"}`}
        onClose={() => setAcceptingTaskId(null)}
        pending={accept.pending}
        error={accept.error}
        onRetry={accept.canRetry ? async () => (await accept.retry()).ok : undefined}
        onConfirm={async (note) => {
          if (!accepting) return false;
          return (await accept.submit({ item: accepting, note })).ok;
        }}
      />
      <ReopenDialog
        open={reopenOpen}
        taskTitle={reopening?.task.title ?? ""}
        identity={`${reopening?.project.id ?? "none"}:${reopening?.task.id ?? "none"}`}
        onClose={() => setReopeningTaskId(null)}
        pending={reopen.pending}
        error={reopen.error}
        onRetry={reopen.canRetry ? async () => (await reopen.retry()).ok : undefined}
        onConfirm={async (reason) => {
          if (!reopening) return false;
          return (await reopen.submit({ item: reopening, reason })).ok;
        }}
      />
    </section>
  );
}

/**
 * The choices the project filter offers, as `[id, name]` pairs.
 *
 * `GET /projects` is the authority on which projects the visitor can see, so it
 * is the list. Its own page ceiling is 100; when the visitor can see more than
 * that the screen says how many are listed rather than implying the picker is
 * complete. Projects named by the loaded queue rows are folded in so a row on
 * screen always has a matching choice, including while the list read is still
 * in flight or if it fails — the queue stays usable either way.
 */
function useProjectFilterOptions(data: ReviewList | undefined): {
  options: readonly (readonly [number, string])[];
  listed: number;
  total: number;
} {
  const params = useMemo(() => ({ limit: PROJECT_PICKER_LIMIT, offset: 0 }), []);
  const projects = useProjects(params);
  const listed = projects.data?.items;
  const rows = data?.items;
  return useMemo(() => {
    const byId = new Map<number, string>();
    for (const project of listed ?? []) byId.set(project.id, project.name);
    for (const item of rows ?? []) if (!byId.has(item.project.id)) byId.set(item.project.id, item.project.name);
    const options = [...byId].sort((a, b) => a[1].localeCompare(b[1]));
    const total = typeof projects.data?.total === "number" ? projects.data.total : options.length;
    return { options, listed: listed?.length ?? options.length, total: Math.max(total, options.length) };
  }, [listed, rows, projects.data]);
}

/* -------------------------------------------------------------------------- */
/* Read state                                                                  */
/* -------------------------------------------------------------------------- */

/**
 * What the queue says when it has no rows to show, and what can be done about
 * it — the projects screens' `ScreenState`, for a screen that renders its rows
 * itself.
 *
 * The queue is not rendered through `ScreenState`: that component *replaces*
 * the subtree below it, and this screen's rows, pagination and decision panel
 * are laid out around this notice rather than inside it. What it does share is
 * the part that matters — a failed read that offers nothing to press is a dead
 * end whose only way out is a browser reload, and this is the one delivery
 * screen a person is expected to use from a phone. Same copy, same control,
 * same `action--quiet` styling, same held press and focus park
 * (`useRetryControl`).
 *
 * Mounted in every state with only its contents conditional: a `role="status"`
 * that arrives with its text is not reliably announced, and the Retry is the
 * element the keyboard is on when the rows it asked for finally render, so this
 * host is where that focus parks. Empty, the sheet takes it out of flow so the
 * queue's own grid pays no track for it.
 */
function QueueState({
  loading,
  unavailable,
  empty,
  refetch,
}: {
  loading: boolean;
  unavailable: boolean;
  empty: boolean;
  /** Ask the queue again, or `undefined` when there is nothing to re-ask. */
  refetch?: () => unknown;
}) {
  const { host, control, retrying, retry } = useRetryControl(refetch);
  /* A retry the visitor started outranks the query's own pending state: that
     state is what takes the control away from under their keyboard. */
  const notice =
    retrying || unavailable ? (
      <>
        <p className="support">{retrying ? "Asking again…" : "The queue is unavailable right now."}</p>
        {refetch || retrying ? (
          <button
            type="button"
            className="action action--quiet"
            ref={control}
            aria-disabled={retrying || undefined}
            onClick={retry}
          >
            Retry
          </button>
        ) : null}
      </>
    ) : loading ? (
      <p className="support">Loading the queue…</p>
    ) : empty ? (
      <p className="support">Nothing is waiting for a decision.</p>
    ) : null;

  return (
    <div
      className="delivery-read-state"
      role="status"
      data-empty={notice ? undefined : "true"}
      ref={host}
      tabIndex={-1}
    >
      {notice}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Summary and chart                                                           */
/* -------------------------------------------------------------------------- */

/**
 * The server's aggregates, each one a field.
 *
 * Every tile is a single text node on purpose: a figure split from its unit
 * into two elements reads as two unrelated things, and each of these is one
 * statement.
 */
function QueueSummary({ total, summary }: { total: number; summary: ReviewSummary }) {
  return (
    <>
      <section className="delivery-reviews__summary" aria-label="Queue summary">
        {/* Figure and label are two nodes inside one `<p>`, so the accessible
            name is still the single sentence ("12 in review") while the figure
            can be set at display size. Splitting them into sibling elements is
            what would read as two unrelated things. */}
        <Kpi figure={total} label="in review" />
        <Kpi figure={summary.project_count} label={summary.project_count === 1 ? "project" : "projects"} />
        <Kpi figure={summary.total_weight} label="weight" />
        <Kpi figure={summary.reopened_count} label="reopened" />
        <Kpi figure={summary.self_submitted_count} label="submitted by you" />
        <p className="support delivery-reviews__stat-note">
          {summary.median_wait_seconds === null
            ? "No queue median wait yet."
            : `Median wait ${formatWait(summary.median_wait_seconds)}.`}
          {summary.oldest_submitted_at ? ` Oldest submitted ${formatTimestamp(summary.oldest_submitted_at)}.` : ""}
        </p>
      </section>
      <AgeChart buckets={summary.age_buckets} />
    </>
  );
}

/** One summary tile: the figure at display size over its own short label. */
function Kpi({ figure, label }: { figure: number; label: string }) {
  return (
    <p className="delivery-reviews__stat">
      {/* The space is load-bearing: without it the tile's own text is
          "12in review", which is what a screen reader reads out. */}
      <span className="delivery-reviews__stat-figure">{figure}</span>{" "}
      <span className="delivery-reviews__stat-label">{label}</span>
    </p>
  );
}

/**
 * The age buckets, as bars.
 *
 * One `role="img"` carrying every bucket and count, because four bars read one
 * at a time are four numbers without the comparison that makes them a chart.
 * The same text sits under each bar, so nothing is available to one sense only.
 */
function AgeChart({ buckets }: { buckets: ReviewSummary["age_buckets"] }) {
  if (buckets.length === 0) return null;
  const tallest = Math.max(1, ...buckets.map((bucket) => bucket.count));
  const label = `Queue age: ${buckets
    .map((bucket) => `${BUCKET_LABEL[bucket.key] ?? bucket.key}: ${bucket.count}`)
    .join(", ")}`;
  return (
    <div className="d-card delivery-reviews__chart" role="img" aria-label={label}>
      {buckets.map((bucket) => (
        <div key={bucket.key} className={`delivery-reviews__bar delivery-reviews__bar--${bucket.key}`}>
          <span className="delivery-reviews__bar-label">{BUCKET_LABEL[bucket.key] ?? bucket.key}</span>
          {/* `.d-track` is the shared bar: the length is a share of the tallest
              bucket, which is why the count sits beside it rather than inside.
              The fill colour is the bucket's own: four identical bars make the
              oldest band look no different from today's. */}
          <span
            className="d-track"
            style={{ ["--len" as string]: `${Math.round((bucket.count / tallest) * 100)}%` }}
          >
            <span />
          </span>
          <span className="delivery-reviews__bar-count">{bucket.count}</span>
        </div>
      ))}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* The detail panel                                                            */
/* -------------------------------------------------------------------------- */

function ReviewPanel({
  item,
  median,
  onAccept,
  onReopen,
  acceptPending,
  reopenPending,
  focusOnSelect = false,
}: {
  item: ReviewItem | null;
  median: number | null;
  onAccept: () => void;
  onReopen: () => void;
  acceptPending: boolean;
  reopenPending: boolean;
  /** Move the keyboard to the panel each time a different review is selected. */
  focusOnSelect?: boolean;
}) {
  const panelRef = useRef<HTMLElement | null>(null);
  const taskId = item?.task.id ?? null;
  useEffect(() => {
    if (!focusOnSelect || taskId === null) return;
    panelRef.current?.focus();
  }, [focusOnSelect, taskId]);

  if (!item) {
    return (
      <section
        className="d-card delivery-reviews__panel"
        id="delivery-reviews-panel"
        aria-label="Selected review"
        ref={panelRef}
        tabIndex={-1}
      >
        <p className="support">Choose a review from the queue to see it here.</p>
      </section>
    );
  }
  const task: TaskRefs = item.task;
  return (
    <section
      className="d-card delivery-reviews__panel"
      id="delivery-reviews-panel"
      aria-label="Selected review"
      ref={panelRef}
      // Programmatically focusable only: the panel is a destination the queue
      // sends the keyboard to, never an extra stop on the way past it.
      tabIndex={-1}
    >
      <h2 className="d-card__title">{task.title}</h2>
      <p className="d-row__meta">{item.project.name}</p>
      <p className="support">
        Submitted by{" "}
        {task.submitted_by ? task.submitted_by.display_name : `user ${task.submitted_by_user_id ?? "unknown"}`}
        {task.assignee ? `, assigned to ${task.assignee.display_name}` : ", unassigned"}
      </p>
      <p className="delivery-reviews__wait">{waitAgainstMedian(waitSeconds(item), median)}</p>
      <div className="d-chips">
        <span className="d-topic">{task.weight}w</span>
        <span className={`chip ${task.committed ? "d-chip--ok" : "d-chip--none"}`}>
          {task.committed ? "Committed" : "Uncommitted"}
        </span>
        {task.reopen_count > 0 ? <span className="chip d-chip--attn">Reopened ×{task.reopen_count}</span> : null}
        {task.milestone ? <span className="d-topic">{task.milestone.title}</span> : null}
      </div>
      <p className="support">Waiting since {formatTimestamp(item.waiting_since)}.</p>
      {task.description === "" ? null : <p className="delivery-reviews__description">{task.description}</p>}
      <div className="d-actions">
        {/* `?.[]`: a 200 whose row omits `allowed_actions` must fail closed —
            `ActionButton` hides an undefined action — not throw. */}
        <ActionButton
          action={task.allowed_actions?.["task.accept"]}
          className="action"
          pending={acceptPending}
          onClick={onAccept}
        >
          Accept
        </ActionButton>
        <ActionButton
          action={task.allowed_actions?.["task.reopen"]}
          className="action action--quiet"
          pending={reopenPending}
          onClick={onReopen}
        >
          Reopen
        </ActionButton>
      </div>
    </section>
  );
}

/* -------------------------------------------------------------------------- */
/* Derivations — each one from a field the server sent                         */
/* -------------------------------------------------------------------------- */

/**
 * The summary, only if it is one.
 *
 * `expectList` validates the envelope and `items`; it does not walk the
 * aggregate block. A reply whose `summary` is missing or whose `age_buckets` is
 * not a list is malformed, and the screen shows the rows it did get rather than
 * throwing — or, worse, rendering a chart of nothing.
 */
function usableSummary(data: ReviewList | undefined): ReviewSummary | null {
  const summary: unknown = data?.summary;
  if (summary === null || typeof summary !== "object") return null;
  const buckets = (summary as { age_buckets?: unknown }).age_buckets;
  return Array.isArray(buckets) ? (summary as ReviewSummary) : null;
}

/** How long this row has waited: `waiting_since` against the clock. */
function waitSeconds(item: ReviewItem): number {
  const since = Date.parse(item.waiting_since);
  if (Number.isNaN(since)) return 0;
  return Math.max(0, (Date.now() - since) / 1000);
}

function formatWait(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const days = Math.floor(total / 86_400);
  const hours = Math.floor((total % 86_400) / 3_600);
  const minutes = Math.floor((total % 3_600) / 60);
  if (days > 0) return hours > 0 ? `${countLabel(days, "day")} ${countLabel(hours, "hour")}` : countLabel(days, "day");
  if (hours > 0) return minutes > 0 ? `${countLabel(hours, "hour")} ${countLabel(minutes, "minute")}` : countLabel(hours, "hour");
  return countLabel(minutes, "minute");
}

/**
 * A wait, never alone.
 *
 * The queue median is the one comparison `/reviews` publishes, so it is the one
 * this screen makes. With no median there is nothing to compare against, and the
 * panel says so rather than implying the wait is normal or not.
 */
function waitAgainstMedian(wait: number, median: number | null): string {
  if (median === null) return `Waiting ${formatWait(wait)} — no queue median to compare with yet.`;
  const comparison = wait > median ? "longer than" : wait < median ? "shorter than" : "the same as";
  return `Waiting ${formatWait(wait)} — ${comparison} the queue median of ${formatWait(median)}.`;
}
