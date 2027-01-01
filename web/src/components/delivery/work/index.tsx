/**
 * The work module: the board and the task record.
 *
 * The board renders inside the workspace shell (`/projects/:projectId/work`),
 * so it takes `projectId` as a prop from the shell's outlet rather than reading
 * the router param again. The task record is its own route under the same shell
 * and takes both ids.
 *
 * Three rules shape everything below:
 *
 * - **The columns are the server's.** Four columns in `TASK_STATUSES` order
 *   from `order=board`, and every card sits in the column its own `status`
 *   names. Nothing is bucketed, counted or ordered by a client-side guess.
 * - **Authority is the server's.** Moves come from `allowed_status_targets`,
 *   submit/accept/reopen from `allowed_actions`, edits from `editable_fields`.
 *   No control is derived from a role.
 * - **Totals are honest.** The board states what it has loaded against the
 *   server's `total` and offers the next page while there is one — it never
 *   implies the page it holds is the project.
 *
 * There is no text search: `/tasks` has none, and a client-side filter would
 * search the page rather than the project.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import NotFoundPage from "../../../routes/NotFoundPage";
import { useCrumbTitle } from "../../../app/crumbTitles";
import {
  TASK_STATUSES,
  deliveryApi,
  guardKeys,
  parseRecordId,
  projectReadKeys,
  useDeliveryWrite,
  useVersionFloor,
  useProject,
  useProjectMembers,
  useProjectMilestones,
  useProjectProgress,
  useProjectTaskPages,
  useTask,
  type ActionState,
  type DeliveryWrite,
  type MemberList,
  type MilestoneList,
  type ProgressOut,
  type TaskCreate,
  type TaskDetail,
  type TaskListParams,
  type TaskOut,
  type TaskPatch,
  type TaskRefs,
  type TaskStatus,
  type WriteTarget,
} from "../../../lib/deliveryApi";
import { formatTimestamp } from "../../w3/primitives";
import { ScreenState, useWorkspaceContext } from "../project";
import {
  AcceptDialog,
  ActionButton,
  Dialog,
  DraftConflict,
  DraftWaiting,
  Pagination,
  ReopenDialog,
  countLabel,
  deliveryMessage,
  draftRefresh,
  isActionLive,
  readAnswered,
  rowLabel,
  useClearWhenWithdrawn,
  useCloseWhenReadOnly,
  useMobileReadOnly,
  usePinnedDraft,
  useReseedWhenRecordChanges,
} from "../shared";
import type { DraftRefresh } from "../shared";
/* The board's own notices are a list of per-card outcomes, and that list is one
   component for the whole area — drawn here with the work sheet's own class and
   role names (`NoticeSkin`) rather than copied into a second implementation. */
import { WORK_NOTICE_SKIN, WriteNoticeList } from "../project/parts";
import "./work.css";

export interface WorkBoardProps {
  projectId: number;
}

export interface TaskRecordProps {
  projectId: number;
  taskId: number;
}

const STATUS_LABEL: Record<TaskStatus, string> = {
  todo: "Todo",
  in_progress: "In progress",
  in_review: "In review",
  accepted: "Accepted",
};

/**
 * One page of the board. `GET /tasks` caps `limit` at 100, so a bigger board is
 * reached by asking for the next `offset` — never by asking for a bigger page.
 */
const BOARD_PAGE = 50;

/** One window of a task's history; `history_total` says how many there are. */
const HISTORY_PAGE = 50;

/** The two statuses `TaskPatch.status` accepts; the rest move through actions. */
const PATCHABLE = ["todo", "in_progress"] as const;
type PatchableStatus = (typeof PATCHABLE)[number];

/** Narrows a status to the pair `TaskPatch.status` will actually take. */
function isPatchable(status: TaskStatus): status is PatchableStatus {
  return (PATCHABLE as readonly TaskStatus[]).includes(status);
}

/* -------------------------------------------------------------------------- */
/* Writes                                                                      */
/* -------------------------------------------------------------------------- */

/**
 * A `PATCH /tasks/{id}`, and the version its `If-Match` names.
 *
 * The version is a member of the intent rather than read off `task` as the
 * request goes out, because the two callers mean different moments by it. A
 * board card's status move is a press: the version it acts on is the one the
 * card is showing right now. An open edit dialog is a *draft*: its fields were
 * seeded when it opened, so the version it may write under is the one from that
 * same moment — a background refetch advancing it is exactly how the old code
 * authorized stale fields against a record they had never seen.
 */
interface TaskPatchVars {
  task: TaskRefs;
  body: TaskPatch;
  /** What `If-Match` names. `null` only if the record carried no version. */
  version: number | null;
}

interface TaskWrites {
  patch: DeliveryWrite<TaskPatchVars, TaskOut>;
  create: DeliveryWrite<{ body: TaskCreate }, TaskOut>;
  submit: DeliveryWrite<{ task: TaskRefs; note: string }, TaskOut>;
  accept: DeliveryWrite<{ task: TaskRefs; note: string }, TaskOut>;
  reopen: DeliveryWrite<{ task: TaskRefs; reason: string }, TaskOut>;
  commit: DeliveryWrite<{ task: TaskRefs; reason: string; on: boolean }, TaskOut>;
}

/**
 * What each of those writes is allowed to do, as the screen's **own live read**
 * holds it right now.
 *
 * The board reads a page of `TaskRefs`, the task record reads one `TaskDetail`;
 * both carry the same `TaskActions`, so one resolver by task id serves both. It
 * is deliberately *not* the intent's copy of the row: the intent keeps the
 * record its `If-Match` and `Idempotency-Key` were minted against, and between
 * minting and a retry sits the refetch every write performs — which is exactly
 * where an acceptance handed to someone else, a demotion, or a task that left
 * the page arrives. A task the screen no longer holds answers `undefined`, which
 * fails closed.
 */
interface TaskAuthority {
  actionsFor: (taskId: number) => TaskRefs["allowed_actions"] | undefined;
  /** `task.create` from the live project record. */
  create: ActionState | undefined;
  /** The compact shell renders no write control, and a retry is a write. */
  readOnly: boolean;
}

/**
 * Which record each of these writes is about right now.
 *
 * Two scales, because the two screens have two: the *screen's* record (the
 * project, or the one task a record route is showing) is what navigation
 * changes, and the *selected row* is what a decision dialog changes without any
 * navigation at all. Both are the same mistake — a hook mounted above the thing
 * it is writing to — so both are named here rather than left to whichever
 * surface remembers.
 */
interface TaskWriteTargets {
  /**
   * Patch, create, submit and commit: presses on a row or the collection.
   *
   * A plain name, because this is the record the *screen* is of — the key and
   * the label say the same thing, and `taskName` below is what adds the row.
   */
  screen: { key: readonly unknown[]; label: string };
  /**
   * How a press on one task is named once its screen has moved on.
   *
   * The key cannot hold that task: a move, a submit and a commit are each
   * pressed straight from the card, with nothing on the board selecting it. The
   * *name* can, because it is resolved as the request goes out — and on the
   * board it has to, or a failure reported after the person walks away names the
   * project and leaves out which of its forty cards moved. The record screen is
   * already one task, so there it is simply that task's own title.
   */
  taskName: (task: TaskRefs) => string;
  /** The row the accept dialog is open on — the board picks one card at a time. */
  accept: WriteTarget;
  /** The row the reopen dialog is open on. */
  reopen: WriteTarget;
}

/**
 * Every write the two screens make, in one place.
 *
 * `If-Match` is always the **task's** own version, because the task row is what
 * each of these routes guards, and the version comes from the record the screen
 * is showing — not from a cached copy of something else. Every write invalidates
 * the whole project's reads: a write response carries no `allowed_actions`, so
 * the screen's authority has to be read again.
 *
 * And read again is what `authority` below does, for the request as well as for
 * the button: these six writes are reached from a board card, a task record's
 * action row, two decision dialogs, two forms and five "Try again" controls, and
 * gating them one surface at a time is how four of those surfaces ended up with
 * no gate at all.
 */
function useTaskWrites(projectId: number, live: TaskAuthority, targets: TaskWriteTargets): TaskWrites {
  const invalidate = () => projectReadKeys(projectId);
  /* Which project a refused write conceals: this one, never the whole area.

     `targets.screen` is the record the *screen* is about — the project for the
     board, the one task for the record screen — and it is what the four
     press-driven writes turn on. Both screens are one mounted component per
     route pattern, so a walk to an already-cached project or task is a prop
     change rather than a remount: without it the board kept project 41's notice
     and its retry while showing 42, and the record screen kept task 41's.

     The two decisions are the surfaces that *also* serve a selection, so they
     get their own target below — the board's accept dialog opens on one card at
     a time, and 41's refusal has no business in 42's dialog. */
  const options = { invalidate, projectId, blocked: live.readOnly, identity: targets.screen };
  const taskAction = (taskId: number, action: keyof TaskRefs["allowed_actions"]) =>
    live.actionsFor(taskId)?.[action];
  /* The screen's key, named by the card the press was made on — see
     `TaskWriteTargets.taskName`. The key stays the screen's because no selection
     on the board points at that card; only the report needs the row. */
  const onCard = <V extends { task: TaskRefs }>(): WriteTarget<V> => ({
    key: targets.screen.key,
    label: (vars) => targets.taskName(vars.task),
  });
  return {
    patch: useDeliveryWrite<TaskPatchVars, TaskOut>({
      run: (v, ctx) =>
        deliveryApi.patchTask(projectId, v.task.id, v.body, { ifMatch: v.version, idempotencyKey: ctx.idempotencyKey }),
      ...options,
      /* Named by the card it moves — see `onCard`. */
      identity: onCard<TaskPatchVars>(),
      authority: (v) => taskAction(v.task.id, "task.update"),
      guards: (v) => guardKeys.task(projectId, v.task.id),
    }),
    create: useDeliveryWrite<{ body: TaskCreate }, TaskOut>({
      // A create guards nothing, so it carries no `If-Match`; the key alone is
      // what makes a retry after a timeout safe.
      run: (v, ctx) => deliveryApi.createTask(projectId, v.body, { idempotencyKey: ctx.idempotencyKey }),
      ...options,
      /* The one write here with no card: a create is named by the collection it
         creates into, which is what `targets.screen` already is. */
      // A create guards nothing: there is no task row yet.
      guards: () => null,
      authority: () => live.create,
    }),
    submit: useDeliveryWrite<{ task: TaskRefs; note: string }, TaskOut>({
      run: (v, ctx) =>
        deliveryApi.submitTask(projectId, v.task.id, { note: v.note }, { ifMatch: v.task.version, idempotencyKey: ctx.idempotencyKey }),
      ...options,
      /* Named by the card it submits — see `onCard`. */
      identity: onCard<{ task: TaskRefs; note: string }>(),
      authority: (v) => taskAction(v.task.id, "task.submit"),
      guards: (v) => guardKeys.task(projectId, v.task.id),
    }),
    accept: useDeliveryWrite<{ task: TaskRefs; note: string }, TaskOut>({
      run: (v, ctx) =>
        deliveryApi.acceptTask(projectId, v.task.id, { note: v.note }, { ifMatch: v.task.version, idempotencyKey: ctx.idempotencyKey }),
      ...options,
      identity: targets.accept,
      authority: (v) => taskAction(v.task.id, "task.accept"),
      guards: (v) => guardKeys.task(projectId, v.task.id),
    }),
    reopen: useDeliveryWrite<{ task: TaskRefs; reason: string }, TaskOut>({
      run: (v, ctx) =>
        deliveryApi.reopenTask(projectId, v.task.id, { reason: v.reason }, { ifMatch: v.task.version, idempotencyKey: ctx.idempotencyKey }),
      ...options,
      identity: targets.reopen,
      authority: (v) => taskAction(v.task.id, "task.reopen"),
      guards: (v) => guardKeys.task(projectId, v.task.id),
    }),
    commit: useDeliveryWrite<{ task: TaskRefs; reason: string; on: boolean }, TaskOut>({
      run: (v, ctx) => {
        const headers = { ifMatch: v.task.version, idempotencyKey: ctx.idempotencyKey };
        return v.on
          ? deliveryApi.commitTask(projectId, v.task.id, { reason: v.reason }, headers)
          : deliveryApi.uncommitTask(projectId, v.task.id, { reason: v.reason }, headers);
      },
      ...options,
      /* Named by the card it commits — see `onCard`. */
      identity: onCard<{ task: TaskRefs; reason: string; on: boolean }>(),
      // Commit and uncommit are one write with two directions, so the intent's
      // own direction picks the action it is authorized by.
      authority: (v) => taskAction(v.task.id, v.on ? "task.commit" : "task.uncommit"),
      guards: (v) => guardKeys.task(projectId, v.task.id),
    }),
  };
}

/**
 * One write's outcome, as a live region.
 *
 * Always mounted so the announcement is reliable, contents conditional, and out
 * of the layout while empty (`[data-empty]` in the sheet) so no gapped grid
 * parent pays a track for it — `display: none` and `visibility: hidden` would
 * both take it out of the accessibility tree, which is the announcement.
 */
function WriteNotice({
  write,
  label,
  onRetry,
  readOnly = false,
  identity,
}: {
  /**
   * `canRetry` is the authority the Try again control is drawn from: the same
   * question the launching button asks, re-read from the live record on every
   * render. Before it, these two panel notices — the board's move/submit
   * notices and the task record's submit/update/scope notices — called
   * `write.retry()` with no authority check of any kind, so a 503 followed by a
   * refetch that withdrew the action left a live control that sent the write.
   */
  write: { error: unknown; retry: () => unknown; canRetry: boolean };
  label: string;
  /**
   * What the retry runs instead of the bare `write.retry()`.
   *
   * A retry that succeeds is the same outcome as the first attempt succeeding,
   * so a caller whose completion is more than "the write landed" — a dialog
   * that has to empty its fields and close — hands that whole handler in here.
   * Without it a successful retry left the dialog open with its Create button
   * live, and the next press was a *new* intent the server has no receipt for.
   *
   * It hands back the write's own promise, so the button below can stay mounted
   * and `aria-disabled` for exactly as long as the request is in flight.
   */
  onRetry?: () => void | Promise<unknown>;
  /**
   * The compact shell renders no write control, and a retry is a write.
   *
   * The message stays — it is what happened, and a person who rotated their
   * phone after a failed save deserves to read it — but the control that would
   * re-send the request goes with every other one. Before this, a desktop write
   * that answered 503 left "Try again" live on a surface marked
   * `data-read-only="true"`, and pressing it issued the write.
   */
  readOnly?: boolean;
  /**
   * What the held message below is **about**.
   *
   * The hook drops its own `error` when the record changes, but the held message
   * is this component's state and no caller can reach it: a Try again in flight
   * on project 41's board, or on task 41's record screen, carried 41's sentence
   * onto the screen that replaced it. Both screens are one mounted component per
   * route pattern, so the move is a prop change and this notice is never
   * remounted.
   */
  identity?: string;
}) {
  const detail = deliveryMessage(write.error);
  /**
   * The retry this notice itself started.
   *
   * Pressing Try again clears `write.error`, which empties this notice — and
   * the element that was deleted is the one the keyboard was on, which inside a
   * dialog drops focus outside the trap entirely. So the notice holds its last
   * message while its own retry is in flight and keeps the button mounted,
   * focusable and `aria-disabled`, with the handler refusing the repeat.
   */
  const [retrying, setRetrying] = useState(false);
  const held = useRef<ReturnType<typeof deliveryMessage>>(null);
  /* Which retry `retrying` is about. Raised per press and lowered only by the
     press that raised it: the completion of a retry started on the record before
     this one otherwise clears a flag that is not its own. */
  const run = useRef(0);
  /* Dropped during the render that first sees a new record — React's documented
     "adjust state while rendering", never an effect, so nothing is committed
     holding the old record's sentence against the new one. The request already
     out still settles; it simply has nowhere left to report. */
  const [shownFor, setShownFor] = useState(identity);
  if (shownFor !== identity) {
    setShownFor(identity);
    held.current = null;
    run.current += 1;
    setRetrying(false);
  }
  if (detail) held.current = detail;
  const shown = detail ?? (retrying ? held.current : null);
  /* Drawn from the live action, and refused on it again in the handler — a
     retry is the same write once more. `readOnly` takes it too: the compact
     shell renders no write control, and the message it explains stays. */
  const offered = write.canRetry && !readOnly;

  const again = () => {
    if (retrying || !offered) return;
    const mine = (run.current += 1);
    setRetrying(true);
    void Promise.resolve(onRetry ? onRetry() : write.retry()).finally(() => {
      if (run.current === mine) setRetrying(false);
    });
  };

  /**
   * Where the keyboard stands once the retry it was on has finished.
   *
   * The button really does go away then — the write landed, there is nothing
   * left to retry — and on this screen nothing takes its place, so focus falls
   * to `<body>`. This host is mounted in every state, so it can hold it: only
   * from `<body>`, so a visitor who moved on keeps their place, and never on a
   * dialog's own notice, whose unmount hands focus back to the trigger.
   */
  const host = useRef<HTMLDivElement | null>(null);
  const wasShowing = useRef(false);
  const showing = shown !== null;
  useEffect(() => {
    const went = wasShowing.current && !showing;
    wasShowing.current = showing;
    if (!went) return;
    if (document.activeElement !== document.body) return;
    host.current?.focus();
  }, [showing]);

  return (
    <div
      className="delivery-work__notice"
      role="alert"
      data-label={label}
      data-empty={shown ? undefined : "true"}
      ref={host}
      tabIndex={-1}
    >
      {shown ? (
        <>
          <p className="delivery-work__notice-text">{shown.message}</p>
          {shown.hint ? <p className="support">{shown.hint}</p> : null}
          {/* `retrying` keeps it mounted through its own request: the keyboard
              is on this button, and an authority withdrawn mid-flight must not
              delete the element holding it. */}
          {shown.retryable && (offered || retrying) ? (
            <button
              type="button"
              className="action action--quiet"
              aria-disabled={retrying ? true : undefined}
              onClick={again}
            >
              Try again
            </button>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* The board                                                                   */
/* -------------------------------------------------------------------------- */

export function WorkBoard({ projectId }: WorkBoardProps) {
  const readOnly = useMobileReadOnly();
  const [pages, setPages] = useState(1);
  const [milestoneId, setMilestoneId] = useState<number | null>(null);
  const [assigneeId, setAssigneeId] = useState<number | null>(null);
  const [committed, setCommitted] = useState<boolean | null>(null);
  const [creating, setCreating] = useState(false);
  /**
   * What a decision dialog is deciding on is a task **id**, never a copy of the
   * card: a snapshot keeps disclosing a record the server has since refused,
   * and keeps naming the version a 412's refetch has already replaced.
   */
  const [acceptingId, setAcceptingId] = useState<number | null>(null);
  const [reopeningId, setReopeningId] = useState<number | null>(null);
  /**
   * Everything this board holds that is about *one* project.
   *
   * One board serves every `/projects/:projectId/work`, so a walk to an
   * already-cached sibling is a prop change: the two filters name milestones and
   * members of the project that has left (filtering 13's board by 12's
   * milestone 7 asks the server about a row that is not 13's), and the window is
   * a page of the old board.
   *
   * The two decision ids need no clearing — a task id is unique across projects,
   * so `byId` finds nothing in the new board and `useClearWhenWithdrawn` below
   * drops them — but `creating` does: `createOpen` reads the **new** project's
   * own `task.create`, so for anyone who manages both, the New task dialog
   * stayed on screen holding the title typed for the project they left, one
   * press away from creating that task here. The dialog stays open and
   * `CreateTaskDialog` re-seeds its fields on the same fact, which is what G7
   * pins for the milestone create one tab over — see
   * `useReseedWhenRecordChanges` for why this is a re-seed and not a close.
   */
  useReseedWhenRecordChanges(projectId, () => {
    setPages(1);
    setMilestoneId(null);
    setAssigneeId(null);
    setCommitted(null);
  });

  const params = useMemo<Omit<TaskListParams, "limit" | "offset">>(
    () => ({
      // Only filters `/tasks` really has. `status` is deliberately absent: the
      // board *is* the four statuses, so filtering one away would empty a column
      // the screen still draws.
      order: "board",
      milestone_id: milestoneId,
      assignee_user_id: assigneeId,
      committed,
    }),
    [milestoneId, assigneeId, committed],
  );
  const tasks = useProjectTaskPages(projectId, params, pages, BOARD_PAGE);
  const milestones = useProjectMilestones(projectId);
  const members = useProjectMembers(projectId);
  const project = useProject(projectId);

  const loaded = tasks.data?.items;
  const byId = (taskId: number | null) =>
    taskId === null ? null : loaded?.find((task) => task.id === taskId) ?? null;
  /* Every write on this screen — including each "Try again" — is authorized
     from the board as the last refetch left it, not from the card the press was
     made on. A new closure each render is the point: the hook reads it through
     a ref as the request goes out. */
  /** The card a decision is open on, as its own write target. */
  const decisionTarget = (taskId: number | null): WriteTarget => ({
    key: [...guardKeys.project(projectId), "task", taskId],
    /* The project *and* the card, like every other entry this board's notice
       draws — a decision's outcome is read on that list once its dialog has
       closed, and a bare title there has nothing to place it against. */
    label: taskId === null
      ? project.data?.name ?? `Project ${projectId}`
      : rowLabel(project.data?.name ?? `Project ${projectId}`, byId(taskId)?.title ?? `Task ${taskId}`),
  });
  const writes = useTaskWrites(
    projectId,
    {
      actionsFor: (taskId) => byId(taskId)?.allowed_actions,
      create: project.data?.allowed_actions?.["task.create"],
      readOnly,
    },
    {
      // The board's cards, its create and its moves are the project's.
      screen: { key: guardKeys.project(projectId), label: project.data?.name ?? `Project ${projectId}` },
      /* A move, a submit or a commit is pressed on one card, and that card is
         the half of the target the key cannot hold: nothing on the board selects
         it. Resolved as the request goes out, so a failure read after the person
         has left names the card and not only the project. */
      taskName: (task) => rowLabel(project.data?.name ?? `Project ${projectId}`, task.title),
      // Its decisions are one card's. Accepting task 41, failing, cancelling and
      // then opening Accept on 42 put 41's sentence and 41's Try again in 42's
      // dialog: the project never changed, and this hook lives above the cards.
      accept: decisionTarget(acceptingId),
      reopen: decisionTarget(reopeningId),
    },
  );
  /**
   * The card a decision dialog is deciding on — and only while the server still
   * offers that decision on it.
   *
   * "The card is still on the board" is not the same question. Every write
   * refetches the board, and a refetch may answer with the same card carrying a
   * narrower authority; the card's own button reads that `ActionState` and
   * disappears with it, so a dialog gated on the record alone was the one
   * control left acting on authority the server had withdrawn.
   */
  const decidable = (taskId: number | null, action: "task.accept" | "task.reopen") => {
    const task = byId(taskId);
    if (!task) return null;
    return isActionLive(task.allowed_actions?.[action]) ? task : null;
  };
  const accepting = decidable(acceptingId, "task.accept");
  const reopening = decidable(reopeningId, "task.reopen");
  /**
   * Is each decision dialog actually on screen? The same expression it is drawn
   * with, named once so the panel notice below cannot drift from it.
   */
  const acceptOpen = accepting !== null && !readOnly;
  const reopenOpen = reopening !== null && !readOnly;
  /** The new-task dialog is a write control too, under the project's own action. */
  const canCreate = isActionLive(project.data?.allowed_actions?.["task.create"]);
  /**
   * Is the new-task dialog actually on screen? The same expression it is drawn
   * with, named once — not `creating`, which is the *selection* and outlives
   * the dialog when a refetch withdraws `task.create` out from under it.
   */
  const createOpen = creating && !readOnly && canCreate;
  const closeDialogs = useCallback(() => {
    setCreating(false);
    setAcceptingId(null);
    setReopeningId(null);
  }, []);
  // The breakpoint hides every write control, so it also dismisses the ones
  // already open: a dialog opened at a desktop width is a write control.
  useCloseWhenReadOnly(readOnly, closeDialogs);
  /**
   * And a withdrawal takes the selection with the dialog it closed.
   *
   * `decidable` and `canCreate` above close the dialog on a refetch that
   * withdraws the action — the *render* only. `acceptingId` stayed pointing at
   * the card, and `creating` stayed `true`, so the next read to answer with the
   * action back (a retried read, a tab return, the refetch a failed decision's
   * own Try again sets off) put the confirmation on screen again, note and all,
   * for a decision nobody re-asked for. Each outcome survives the clear — an
   * absent key member is read as *unchanged* — so the panel notice above keeps
   * the sentence under the card's own name. See `useClearWhenWithdrawn`.
   *
   * A read that has not answered is **not** a withdrawal: with the board or the
   * project record in flight there is no `allowed_actions` to be live, and this
   * one component serves every project. A read the server **refused** has
   * answered — see `readAnswered`: the cards are buried behind the not-found,
   * and a selection held across that put the confirmation back on screen the
   * moment a later read answered authorized.
   */
  const boardAnswered = readAnswered(tasks);
  const projectAnswered = readAnswered(project);
  useClearWhenWithdrawn(acceptingId === null || !boardAnswered || accepting !== null, () => setAcceptingId(null));
  useClearWhenWithdrawn(reopeningId === null || !boardAnswered || reopening !== null, () => setReopeningId(null));
  useClearWhenWithdrawn(!creating || !projectAnswered || canCreate, () => setCreating(false));

  /**
   * The card a transition has just been asked for, so the keyboard can follow it.
   *
   * A move is a PATCH of `status` and a submit is `POST /submit`; both are
   * refetched, and the refetch puts the card in another column — which unmounts
   * the button that was pressed, leaving a keyboard-only visitor on `<body>`
   * with no way back to the card they just moved.
   */
  const [followTaskId, setFollowTaskId] = useState<number | null>(null);
  const followRef = useRef<number | null>(null);
  followRef.current = followTaskId;
  useEffect(() => {
    const taskId = followRef.current;
    if (taskId === null) return;
    // Only when the press really did cost the keyboard its place. Anywhere else
    // — the button survived because the card did not change column, or the
    // visitor has moved on — there is nothing to restore, and the request is
    // dropped so no later read can pull focus back to this card.
    if (document.activeElement !== null && document.activeElement !== document.body) {
      setFollowTaskId(null);
      return;
    }
    const card = document.querySelector<HTMLElement>(`[data-task-card="${taskId}"]`);
    const target = card?.querySelector<HTMLElement>("a[href], button") ?? null;
    if (!target) return;
    target.focus();
    setFollowTaskId(null);
  }, [loaded]);

  /**
   * Every press on this board still waiting on an answer, decisions included.
   *
   * A decision dialog closes on things that are not the person reading its
   * sentence: `useCloseWhenReadOnly` closes it when the window narrows past the
   * compact breakpoint, and `decidable` closes it the moment a refetch withdraws
   * the action — which is exactly what a refusal of that action tends to cause.
   * Fail an Accept, start its Try again, narrow the window, and the second
   * failure had nowhere to be: the dialog had gone, and because closing leaves
   * the hook's identity member `null` (read as *unchanged*, deliberately) the
   * failure was not routed to the shell's outlived notice either. It was filed,
   * and drawn nowhere. The same sentence as `ScopeEditor`'s and the reviews
   * queue's, which carry this list for the same reason.
   *
   * Only while the dialog that owns it is shut: while it is open the sentence
   * belongs in it, and rendering both would say it twice.
   *
   * The create is the same case one dialog over: `CreateTaskDialog` drew its
   * only notice, and that dialog closes on the compact breakpoint and on a
   * refetch that withdraws `task.create` — the fact a failed create's own
   * refetch is the most likely to bring back. Each gate is the expression its
   * dialog is *drawn* with, never the selection behind it.
   */
  const outcomes = [
    ...writes.patch.outstanding,
    ...writes.submit.outstanding,
    ...(createOpen ? [] : writes.create.outstanding),
    ...(acceptOpen ? [] : writes.accept.outstanding),
    ...(reopenOpen ? [] : writes.reopen.outstanding),
  ].sort((a, b) => a.at - b.at);

  /** A filter change starts the board again: a wider page of the old filter is
      not a page of the new one. */
  const refilter = (apply: () => void) => {
    apply();
    setPages(1);
  };

  return (
    <div className="delivery-board" data-read-only={readOnly ? "true" : undefined}>
      <BoardFilters
        milestones={milestones.data}
        members={members.data}
        milestoneId={milestoneId}
        assigneeId={assigneeId}
        committed={committed}
        onMilestone={(value) => refilter(() => setMilestoneId(value))}
        onAssignee={(value) => refilter(() => setAssigneeId(value))}
        onCommitted={(value) => refilter(() => setCommitted(value))}
      />
      {/* One entry per card and operation, each naming its own card and each
          re-sending its own request.

          Two notices, one per write, could only ever report the press made last:
          both hooks sit above every card and each holds a single `error`, so
          moving card 7, failing, and then moving card 9 replaced 7's sentence
          with a request about another card — and when 9 succeeded the board went
          quiet over a move that never landed. See `WriteNoticeList`.

          The board is one mounted component for every project; the entries go
          when the project does, because the hook's own identity closes them.

          The create and the two decisions join it whenever their own dialog is
          shut — see `outcomes` above. */}
      <WriteNoticeList
        outcomes={outcomes}
        pending={
          writes.patch.pending ||
          writes.submit.pending ||
          writes.create.pending ||
          writes.accept.pending ||
          writes.reopen.pending
        }
        readOnly={readOnly}
        skin={WORK_NOTICE_SKIN}
      />
      <ScreenState
        state={tasks}
        empty="No tasks on this project."
        ready={(data) => (
          <>
            <div className="delivery-board__columns">
              {TASK_STATUSES.map((status) => {
                const items = data.items.filter((task) => task.status === status);
                const weight = items.reduce((sum, task) => sum + task.weight, 0);
                const whole = data.items.length >= data.total;
                return (
                  <section key={status} className="delivery-board__column" data-status={status} aria-label={STATUS_LABEL[status]}>
                    <header className="delivery-board__column-head">
                      <h3 className="delivery-board__column-title">{STATUS_LABEL[status]}</h3>
                      <p className="support">
                        {whole ? countLabel(items.length, "task") : `${items.length} shown`} · {weight}w
                      </p>
                      {status === "todo" && !readOnly ? (
                        <ActionButton
                          action={project.data?.allowed_actions?.["task.create"]}
                          className="action action--quiet"
                          onClick={() => setCreating(true)}
                        >
                          Add a task
                        </ActionButton>
                      ) : null}
                    </header>
                    {items.length === 0 ? (
                      <p className="support delivery-board__empty">Nothing in this column.</p>
                    ) : (
                      <ul className="delivery-board__cards">
                        {items.map((task) => (
                          <BoardCard
                            key={task.id}
                            task={task}
                            readOnly={readOnly}
                            writes={writes}
                            onAccept={() => setAcceptingId(task.id)}
                            onReopen={() => setReopeningId(task.id)}
                            onTransition={() => setFollowTaskId(task.id)}
                          />
                        ))}
                      </ul>
                    )}
                  </section>
                );
              })}
            </div>
            <BoardTotals
              shown={data.items.length}
              total={data.total}
              busy={tasks.isFetching}
              onMore={() => setPages(pages + 1)}
            />
          </>
        )}
      />
      <CreateTaskDialog
        open={createOpen}
        projectId={projectId}
        authorized={canCreate}
        onClose={() => setCreating(false)}
        milestones={milestones.data}
        members={members.data}
        write={writes.create}
      />
      {/* Open while the *live* board still offers this decision on this row, and
          never while the shell is read-only. Both handlers ask that same
          question again as they run — a retry is the same request once more, so
          it is refused on the same fact the confirm is. */}
      <AcceptDialog
        open={acceptOpen}
        taskTitle={accepting?.title ?? ""}
        /* The row this decision is on — the held message's own half of the
           hook's `identity`, which no caller can reach from outside. */
        identity={`${projectId}:${accepting?.id ?? "none"}`}
        onClose={() => setAcceptingId(null)}
        pending={writes.accept.pending}
        error={writes.accept.error}
        onRetry={writes.accept.canRetry ? async () => (await writes.accept.retry()).ok : undefined}
        onConfirm={async (note) => {
          if (!accepting) return false;
          return (await writes.accept.submit({ task: accepting, note })).ok;
        }}
      />
      <ReopenDialog
        open={reopenOpen}
        taskTitle={reopening?.title ?? ""}
        identity={`${projectId}:${reopening?.id ?? "none"}`}
        onClose={() => setReopeningId(null)}
        pending={writes.reopen.pending}
        error={writes.reopen.error}
        onRetry={writes.reopen.canRetry ? async () => (await writes.reopen.retry()).ok : undefined}
        onConfirm={async (reason) => {
          if (!reopening) return false;
          return (await writes.reopen.submit({ task: reopening, reason })).ok;
        }}
      />
    </div>
  );
}

/**
 * What the board loaded, against what the server says exists.
 *
 * The board grows a page at a time rather than paginating four columns against
 * each other, where "page 2" would mean four different things. Each press adds
 * one `offset` window, so the route's 100-item `limit` ceiling is not the
 * board's ceiling: the control stays while the server counts more than is here.
 */
function BoardTotals({
  shown,
  total,
  busy,
  onMore,
}: {
  shown: number;
  total: number;
  busy: boolean;
  onMore: () => void;
}) {
  return (
    <div className="delivery-board__totals">
      <p className="support">
        Showing {shown} of {countLabel(total, "task")}.
      </p>
      {shown < total ? (
        <button
          type="button"
          className="action action--quiet"
          aria-disabled={busy ? true : undefined}
          onClick={() => {
            if (busy) return;
            onMore();
          }}
        >
          Load more tasks
        </button>
      ) : null}
    </div>
  );
}

function BoardFilters({
  milestones,
  members,
  milestoneId,
  assigneeId,
  committed,
  onMilestone,
  onAssignee,
  onCommitted,
}: {
  milestones: MilestoneList | undefined;
  members: MemberList | undefined;
  milestoneId: number | null;
  assigneeId: number | null;
  committed: boolean | null;
  onMilestone: (value: number | null) => void;
  onAssignee: (value: number | null) => void;
  onCommitted: (value: boolean | null) => void;
}) {
  return (
    <div className="d-filters delivery-board__filters">
      <label>
        Milestone
        <select
          className="field"
          value={milestoneId === null ? "" : String(milestoneId)}
          onChange={(event) => onMilestone(event.target.value === "" ? null : Number(event.target.value))}
        >
          <option value="">All milestones</option>
          {(milestones?.items ?? []).map((milestone) => (
            <option key={milestone.id} value={milestone.id}>
              {milestone.title}
            </option>
          ))}
        </select>
      </label>
      <label>
        Assignee
        <select
          className="field"
          value={assigneeId === null ? "" : String(assigneeId)}
          onChange={(event) => onAssignee(event.target.value === "" ? null : Number(event.target.value))}
        >
          <option value="">Everyone</option>
          {(members?.items ?? []).map((member) => (
            <option key={member.id} value={member.user_id}>
              {member.display_name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Commitment
        <select
          className="field"
          value={committed === null ? "" : committed ? "yes" : "no"}
          onChange={(event) => onCommitted(event.target.value === "" ? null : event.target.value === "yes")}
        >
          <option value="">Committed and not</option>
          <option value="yes">Committed only</option>
          <option value="no">Uncommitted only</option>
        </select>
      </label>
    </div>
  );
}

function BoardCard({
  task,
  readOnly,
  writes,
  onAccept,
  onReopen,
  onTransition,
}: {
  task: TaskRefs;
  readOnly: boolean;
  writes: TaskWrites;
  onAccept: () => void;
  onReopen: () => void;
  /**
   * Told before a write that changes this card's status goes out, so the board
   * can follow the card into its new column. Both the moves and the submit: a
   * submit sends the card to In review just as surely as a PATCH does.
   */
  onTransition: () => void;
}) {
  /**
   * A move is a PATCH of `status`, which the contract allows only into `todo`
   * or `in_progress` and which `task.update` authorizes. A target outside that
   * pair is reached through its own action — submit, accept or reopen — so it is
   * not offered twice.
   */
  const canUpdate = isActionLive(task.allowed_actions?.["task.update"]);
  const moves: PatchableStatus[] = canUpdate
    ? task.allowed_status_targets.filter(
        (target): target is PatchableStatus => isPatchable(target) && isPatchable(task.status),
      )
    : [];

  return (
    /* Named so the board can find this card again after a move has taken its
       old position — and with it the control that was pressed — away. */
    <li className="d-card delivery-board__card" data-task-card={task.id}>
      <div className="delivery-board__card-head">
        <h4 className="delivery-board__card-title">
          <Link to={String(task.id)}>{task.title}</Link>
        </h4>
        <span className="delivery-board__weight num">{task.weight}w</span>
      </div>
      {/* One meta line: who it is on, and which milestone it belongs to. The
          avatar is decorative — the name is the next thing in the row — and its
          initials come from the name the server sent, never from an id. */}
      <p className="delivery-board__card-meta">
        <span className="delivery-board__avatar" aria-hidden="true">
          {task.assignee ? initials(task.assignee.display_name) : "–"}
        </span>
        <span className="delivery-board__assignee">
          {task.assignee ? task.assignee.display_name : "Unassigned"}
        </span>
        {task.milestone ? <span className="delivery-board__milestone">{task.milestone.title}</span> : null}
      </p>
      <div className="d-chips delivery-board__card-chips">
        <span className={`chip ${task.committed ? "d-chip--ok" : "d-chip--none"}`}>
          {task.committed ? "Committed" : "Uncommitted"}
        </span>
        {task.reopen_count > 0 ? <span className="chip d-chip--attn">Reopened ×{task.reopen_count}</span> : null}
        {task.submitted_at ? <span className="d-topic">Submitted {formatTimestamp(task.submitted_at)}</span> : null}
      </div>
      {readOnly ? null : (
        <div className="d-actions">
          {moves.map((target) => (
            <button
              key={target}
              type="button"
              className="action action--quiet"
              aria-disabled={writes.patch.pending ? true : undefined}
              onClick={() => {
                if (writes.patch.pending) return;
                onTransition();
                // A press, not a draft: the version it acts on is the one this
                // card is showing.
                void writes.patch.submit({ task, body: { status: target }, version: task.version });
              }}
            >
              Move to {STATUS_LABEL[target]}
            </button>
          ))}
          <ActionButton
            action={task.allowed_actions?.["task.submit"]}
            className="action action--quiet"
            pending={writes.submit.pending}
            onClick={() => {
              // The card leaves this column for In review, which takes this
              // very button with it: the board is told first, so the keyboard
              // lands on the card rather than on `<body>`.
              onTransition();
              void writes.submit.submit({ task, note: "" });
            }}
          >
            Submit for review
          </ActionButton>
          <ActionButton action={task.allowed_actions?.["task.accept"]} className="action action--quiet" onClick={onAccept}>
            Accept
          </ActionButton>
          <ActionButton action={task.allowed_actions?.["task.reopen"]} className="action action--quiet" onClick={onReopen}>
            Reopen
          </ActionButton>
        </div>
      )}
    </li>
  );
}

/**
 * New task, from the Todo column only.
 *
 * The milestone and assignee choices are this project's own milestones and
 * members — never a free-typed id, which is what `ASSIGNEE_NOT_MEMBER` exists
 * to refuse.
 */
function CreateTaskDialog({
  open,
  projectId,
  authorized,
  onClose,
  milestones,
  members,
  write,
}: {
  open: boolean;
  /** The collection this create creates into — what the notice's held message
      is about, since one mounted board serves every project. */
  projectId: number;
  /**
   * `task.create`, as the latest read left it. The caller already closes this
   * dialog when the server withdraws it; the handlers below refuse on the same
   * fact, so a press that raced the refetch cannot get a request out either.
   */
  authorized: boolean;
  onClose: () => void;
  milestones: MilestoneList | undefined;
  members: MemberList | undefined;
  write: TaskWrites["create"];
}) {
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [weight, setWeight] = useState("1");
  const [milestoneId, setMilestoneId] = useState("");
  const [assigneeId, setAssigneeId] = useState("");
  /**
   * The draft belongs to the collection it creates into.
   *
   * This dialog is mounted for as long as the board is (`Dialog` returns `null`
   * when closed, so only its contents come and go), and one board serves every
   * project — so a title typed for project 12, with the dialog left open across
   * a walk to 13, was still in the fields while `write.submit` posts to 13. The
   * milestone create next door had the same defect and Raphael's live check
   * drove it end to end there. The chosen milestone and assignee are worse than
   * stale: they are rows of the project that has left, which is what
   * `ASSIGNEE_NOT_MEMBER` exists to refuse. Re-seeded, like every other draft
   * whose record changed — see `useReseedWhenRecordChanges`.
   */
  useReseedWhenRecordChanges(projectId, () => {
    setTitle("");
    setDescription("");
    setWeight("1");
    setMilestoneId("");
    setAssigneeId("");
  });
  const detail = deliveryMessage(write.error);
  const fields = detail?.fields ?? {};
  const weightNumber = Number(weight);
  const usable = title.trim().length > 0 && Number.isFinite(weightNumber);

  /**
   * What finishing this intent means — emptied fields and a closed dialog.
   *
   * The retry below runs the *same* handler: a retried create that lands is a
   * created task, and leaving the dialog open with Create still live invited a
   * second press, which is a new intent under a new key and so a second task.
   */
  const complete = (result: { ok: boolean }) => {
    if (!result.ok) return;
    setTitle("");
    setDescription("");
    setWeight("1");
    setMilestoneId("");
    setAssigneeId("");
    onClose();
  };

  const send = () => {
    if (write.pending || !usable || !authorized) return;
    void write
      .submit({
        body: {
          title: title.trim(),
          description,
          weight: weightNumber,
          milestone_id: milestoneId === "" ? null : Number(milestoneId),
          assignee_user_id: assigneeId === "" ? null : Number(assigneeId),
        },
      })
      .then(complete);
  };

  /* `canRetry` rather than the `authorized` prop: the same authority, but read
     through the write that is actually being re-sent, so it also answers "there
     is an intent to re-send" and matches the gate the request itself applies. */
  const again = () => (write.canRetry ? write.retry().then(complete) : Promise.resolve());

  return (
    <Dialog
      open={open}
      busy={write.pending}
      title="New task"
      description="It starts in Todo, uncommitted, and is recorded against this project."
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={write.pending ? true : undefined}
            onClick={() => {
              if (!write.pending) onClose();
            }}
          >
            Cancel
          </button>
          <button type="button" className="action" aria-disabled={write.pending || !usable ? true : undefined} onClick={send}>
            {write.pending ? "Creating…" : "Create task"}
          </button>
        </>
      }
    >
      <div className="d-field">
        <label htmlFor="new-task-title">Title</label>
        <input
          id="new-task-title"
          className="field"
          value={title}
          readOnly={write.pending}
          aria-invalid={fields.title ? true : undefined}
          onChange={(event) => setTitle(event.target.value)}
        />
        {fields.title ? <p className="d-field__error">{fields.title}</p> : null}
      </div>
      <div className="d-field">
        <label htmlFor="new-task-description">Description (optional)</label>
        <textarea
          id="new-task-description"
          className="field"
          rows={3}
          value={description}
          readOnly={write.pending}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>
      <div className="d-field">
        <label htmlFor="new-task-weight">Weight</label>
        <input
          id="new-task-weight"
          className="field"
          type="number"
          min={0}
          value={weight}
          readOnly={write.pending}
          aria-invalid={fields.weight ? true : undefined}
          onChange={(event) => setWeight(event.target.value)}
        />
        {fields.weight ? <p className="d-field__error">{fields.weight}</p> : null}
      </div>
      <div className="d-field">
        <label htmlFor="new-task-milestone">Milestone</label>
        <select
          id="new-task-milestone"
          className="field"
          value={milestoneId}
          onChange={(event) => setMilestoneId(event.target.value)}
        >
          <option value="">No milestone</option>
          {(milestones?.items ?? []).map((milestone) => (
            <option key={milestone.id} value={milestone.id}>
              {milestone.title}
            </option>
          ))}
        </select>
      </div>
      <div className="d-field">
        <label htmlFor="new-task-assignee">Assignee</label>
        <select
          id="new-task-assignee"
          className="field"
          value={assigneeId}
          onChange={(event) => setAssigneeId(event.target.value)}
        >
          <option value="">Unassigned</option>
          {(members?.items ?? []).map((member) => (
            <option key={member.id} value={member.user_id}>
              {member.display_name}
            </option>
          ))}
        </select>
        {fields.assignee_user_id ? <p className="d-field__error">{fields.assignee_user_id}</p> : null}
      </div>
      <WriteNotice write={write} label="create" onRetry={write.canRetry ? again : undefined} identity={String(projectId)} />
    </Dialog>
  );
}

/* -------------------------------------------------------------------------- */
/* The task record                                                             */
/* -------------------------------------------------------------------------- */

export function TaskRecord({ projectId, taskId }: TaskRecordProps) {
  /**
   * The history window. `GET /projects/{id}/tasks/{taskId}` pages its history
   * with the same `limit`/`offset` every list route takes, and the record
   * reports `history_total` — so a task with more than one page of changes has
   * to be able to reach them, or the total is an acknowledgement of records the
   * screen hides.
   */
  const [historyOffset, setHistoryOffset] = useState(0);
  /**
   * The window is a page of *this* task's history.
   *
   * One component serves every `/projects/:p/work/:taskId`, so a walk to a
   * sibling record is a prop change: page 3 of 301's changes is not page 3 of
   * 302's, and asking for it is a read of a window the new record may not have.
   * The four dialog flags are deliberately **not** cleared — `w6-identity-review1`
   * finding 2 pins that a decision dialog stays open across exactly this step —
   * so what re-seeds is the text inside them, keyed on the record by each
   * dialog's own `identity`.
   */
  useReseedWhenRecordChanges(`${projectId}/${taskId}`, () => setHistoryOffset(0));
  const historyParams = useMemo(
    () => ({ limit: HISTORY_PAGE, offset: historyOffset }),
    [historyOffset],
  );
  const task = useTask(projectId, taskId, historyParams);
  const progress = useProjectProgress(projectId);
  const milestones = useProjectMilestones(projectId);
  const members = useProjectMembers(projectId);
  const readOnly = useMobileReadOnly();
  /* This screen is one task's. `/projects/:p/work/:t` is served by one
     component, so both ids are part of what it is about — and the decisions
     here are about that same one task, selection and all, so there is no second
     scale to name. */
  /* A plain name rather than a `WriteTarget`'s union: this one target serves
     the screen (which takes a string) and both decisions alike. */
  const record: { key: readonly unknown[]; label: string } = {
    key: guardKeys.task(projectId, taskId),
    label: task.data?.title ?? `Task ${taskId}`,
  };
  /* One record rather than a page, so the resolver answers for that one id. A
     task the read has not produced (loading, concealed, refused) answers
     `undefined`, and every write and retry on this screen fails closed. */
  const writes = useTaskWrites(
    projectId,
    {
      actionsFor: (id) => (task.data?.id === id ? task.data.allowed_actions : undefined),
      create: undefined,
      readOnly,
    },
    /* This screen is one task's, so the row and the record are the same thing:
       the card's own name is the screen's name, with nothing to add to it. */
    { screen: record, taskName: () => record.label, accept: record, reopen: record },
  );
  // The trail names the task, not its id, for as long as this record is open.
  useCrumbTitle(`/projects/${projectId}/work/${taskId}`, task.data?.title);
  const [editing, setEditing] = useState(false);
  const [accepting, setAccepting] = useState(false);
  const [reopening, setReopening] = useState(false);
  const [scoping, setScoping] = useState(false);
  // Read-only is read-only for what is already open too, not only for the
  // controls that open it.
  useCloseWhenReadOnly(readOnly, () => {
    setEditing(false);
    setAccepting(false);
    setReopening(false);
    setScoping(false);
  });
  /**
   * And each flag goes with the authority behind it.
   *
   * `live.*` inside the render below already closes each dialog on a withdrawal
   * — the render only. The flag stayed `true`, so the next read to answer with
   * `task.accept` (or `task.reopen`, `task.update`, the scope action) back put
   * the dialog on screen again on its own, for a decision nobody re-asked for.
   * Read from `task.data` rather than from the `ready` callback's `data`,
   * because a hook cannot be called inside it.
   *
   * A record the read has not produced is **not** a withdrawal, though — and on
   * this screen that is not a corner case: one component serves every
   * `/projects/:p/work/:t`, so a walk from 301 to 302 is a prop change with
   * 302's read in flight, and clearing there closed the dialog review-1's
   * finding 2 pins open across exactly that step. `answered` is what tells the
   * two apart; while it is false nothing is drawn either way. A record the
   * server **refused** is not in that window: `readAnswered` counts the burial
   * as the answer it is (the screen below is the generic not-found), so a later
   * authorized read cannot put the dialog back over it.
   *
   * Each decision's outcome survives the clear (an absent key member is read as
   * *unchanged*; this screen's identity is the task either way), so the panel's
   * `WriteNoticeList` keeps the sentence. See `useClearWhenWithdrawn`.
   */
  const answered = readAnswered(task);
  const liveTaskActions = task.data?.allowed_actions;
  const liveScopeAction = task.data?.committed === true ? "task.uncommit" : "task.commit";
  const stillOffered = (held: boolean, action: ActionState | undefined) =>
    !held || !answered || isActionLive(action);
  useClearWhenWithdrawn(stillOffered(editing, liveTaskActions?.["task.update"]), () => setEditing(false));
  useClearWhenWithdrawn(stillOffered(accepting, liveTaskActions?.["task.accept"]), () => setAccepting(false));
  useClearWhenWithdrawn(stillOffered(reopening, liveTaskActions?.["task.reopen"]), () => setReopening(false));
  useClearWhenWithdrawn(stillOffered(scoping, liveTaskActions?.[liveScopeAction]), () => setScoping(false));

  if (task.denied) return <NotFoundPage />;

  return (
    <article className="delivery-task" aria-label="Task record">
      <ScreenState
        state={task}
        empty="This task is not available."
        ready={(data) => {
          /**
           * Each dialog's own action, as the *latest* read left it.
           *
           * The board holds a task id and re-reads the row; this screen holds a
           * boolean, so the record it is open over is `data` and the authority
           * has to be re-asked on every render from `data` itself. Without it a
           * refetch that withdrew `task.accept` — an acceptance handed to
           * someone else, a submitter who may not accept their own work — left
           * the dialog open and still submitting, while the Accept button
           * behind it had already gone.
           */
          const live = {
            accept: isActionLive(data.allowed_actions?.["task.accept"]),
            reopen: isActionLive(data.allowed_actions?.["task.reopen"]),
            update: isActionLive(data.allowed_actions?.["task.update"]),
            scope: isActionLive(data.allowed_actions?.[data.committed ? "task.uncommit" : "task.commit"]),
          };
          /** The expression each decision dialog is drawn with, named once. */
          const acceptOpen = accepting && !readOnly && live.accept;
          const reopenOpen = reopening && !readOnly && live.reopen;
          /**
           * Both decisions, wherever their dialog is not.
           *
           * The dialog is the only place a decision's outcome was ever said, and
           * it closes on things that are not the person reading that sentence:
           * `useCloseWhenReadOnly` closes it when the window narrows past the
           * compact breakpoint, and `live.accept`/`live.reopen` close it the
           * moment a refetch withdraws the action — which is what a refusal of
           * that action tends to cause. Fail an Accept, start its Try again,
           * narrow the window, and the second failure was filed and drawn
           * nowhere: closing leaves the hook's identity *unchanged* (this screen
           * is one task's either way), so the shell's outlived notice never sees
           * it either.
           *
           * Only while the owning dialog is shut, or the sentence is said twice.
           */
          const decisions = [
            ...(acceptOpen ? [] : writes.accept.outstanding),
            ...(reopenOpen ? [] : writes.reopen.outstanding),
          ].sort((a, b) => a.at - b.at);
          return (
          <>
            <header className="delivery-task__head">
              <h2 className="delivery-task__title">{data.title}</h2>
              <div className="d-chips">
                <span className="chip d-chip--status">{STATUS_LABEL[data.status]}</span>
                <span className="d-topic">{data.weight}w</span>
                <span className={`chip ${data.committed ? "d-chip--ok" : "d-chip--none"}`}>
                  {data.committed ? "Committed" : "Uncommitted"}
                </span>
                {data.reopen_count > 0 ? <span className="chip d-chip--attn">Reopened ×{data.reopen_count}</span> : null}
              </div>
            </header>

            {readOnly ? null : (
              <div className="d-actions delivery-task__actions">
                <ActionButton
                  action={data.allowed_actions?.["task.update"]}
                  className="action action--quiet"
                  onClick={() => setEditing(true)}
                >
                  Edit task
                </ActionButton>
                <ActionButton
                  action={data.allowed_actions?.["task.submit"]}
                  className="action action--quiet"
                  pending={writes.submit.pending}
                  onClick={() => void writes.submit.submit({ task: data, note: "" })}
                >
                  Submit for review
                </ActionButton>
                <ActionButton action={data.allowed_actions?.["task.accept"]} className="action" onClick={() => setAccepting(true)}>
                  Accept
                </ActionButton>
                <ActionButton
                  action={data.allowed_actions?.["task.reopen"]}
                  className="action action--quiet"
                  onClick={() => setReopening(true)}
                >
                  Reopen
                </ActionButton>
                <ActionButton
                  action={data.allowed_actions?.[data.committed ? "task.uncommit" : "task.commit"]}
                  className="action action--quiet"
                  onClick={() => setScoping(true)}
                >
                  {data.committed ? "Take out of scope" : "Commit to scope"}
                </ActionButton>
              </div>
            )}
            {/* One mounted component serves every task, so a walk from task
                41 to 42 is a prop change: the held message is told. */}
            <WriteNotice write={writes.submit} label="submit" readOnly={readOnly} identity={`${projectId}:${taskId}`} />
            <WriteNotice write={writes.patch} label="update" readOnly={readOnly} identity={`${projectId}:${taskId}`} />
            <WriteNotice write={writes.commit} label="scope" readOnly={readOnly} identity={`${projectId}:${taskId}`} />
            {/* Where an Accept's or a Reopen's outcome lives once its dialog has
                closed on its own — one entry per decision, each naming the task
                it was pressed on, each offering a re-send only while the server
                still offers that decision and the shell still draws write
                controls. See `decisions` above. */}
            <WriteNoticeList
              outcomes={decisions}
              pending={writes.accept.pending || writes.reopen.pending}
              readOnly={readOnly}
              skin={WORK_NOTICE_SKIN}
            />

            <section className="d-card delivery-task__facts" aria-label="Task fields">
              <dl className="delivery-task__fields">
                <Field label="Assignee" value={data.assignee?.display_name ?? "Unassigned"} />
                <Field label="Milestone" value={data.milestone?.title ?? "No milestone"} />
                <Field label="Weight" value={`${data.weight}w`} />
                <Field label="Description" value={data.description === "" ? "No description" : data.description} wide />
                <Field label="Created" value={formatTimestamp(data.created_at)} />
                <Field label="Last changed" value={formatTimestamp(data.updated_at)} />
                <Field
                  label="Submitted"
                  value={
                    data.submitted_at
                      ? `${formatTimestamp(data.submitted_at)}${data.submitted_by ? ` by ${data.submitted_by.display_name}` : ""}`
                      : "Not submitted"
                  }
                />
                <Field
                  label="Accepted"
                  value={
                    data.accepted_at
                      ? `${formatTimestamp(data.accepted_at)}${data.accepted_by ? ` by ${data.accepted_by.display_name}` : ""}`
                      : "Not accepted"
                  }
                />
              </dl>
            </section>

            <BaselineContext progress={progress.data} />

            <section className="d-card delivery-task__history" aria-label="Task history">
              <h3 className="d-card__title">History</h3>
              {data.history.length === 0 ? (
                <p className="support">Nothing has changed on this task yet.</p>
              ) : (
                <ul className="delivery-task__events">
                  {data.history.map((event) => (
                    <li key={event.id} className="delivery-task__event">
                      <p className="d-row__title">{HISTORY_LABEL[event.kind] ?? event.kind}</p>
                      <p className="d-row__meta">
                        {event.actor ? event.actor.display_name : `User ${event.actor_user_id}`} ·{" "}
                        {formatTimestamp(event.created_at)}
                      </p>
                      {event.reason ? <p className="support">{event.reason}</p> : null}
                    </li>
                  ))}
                </ul>
              )}
              <p className="support">
                Showing {data.history.length} of {data.history_total} recorded changes.
              </p>
              <Pagination
                label="Task history"
                offset={historyOffset}
                limit={HISTORY_PAGE}
                total={data.history_total}
                onOffsetChange={setHistoryOffset}
                busy={task.isFetching}
              />
            </section>

            {editing && !readOnly && live.update ? (
              <EditTaskDialog
                task={data}
                authorized={live.update}
                milestones={milestones.data}
                members={members.data}
                write={writes.patch}
                // The record comes out of this read, so this read answers both
                // "is there still a refetch to wait for?" and "did it ever come
                // back?" — see `shared/draft.tsx`.
                refresh={draftRefresh(task)}
                onClose={() => setEditing(false)}
              />
            ) : null}

            <AcceptDialog
              open={acceptOpen}
              taskTitle={data.title}
              identity={`${projectId}:${data.id}`}
              onClose={() => setAccepting(false)}
              pending={writes.accept.pending}
              error={writes.accept.error}
              onRetry={writes.accept.canRetry ? async () => (await writes.accept.retry()).ok : undefined}
              onConfirm={async (note) =>
                live.accept ? (await writes.accept.submit({ task: data, note })).ok : false
              }
            />
            <ReopenDialog
              open={reopenOpen}
              taskTitle={data.title}
              identity={`${projectId}:${data.id}`}
              onClose={() => setReopening(false)}
              pending={writes.reopen.pending}
              error={writes.reopen.error}
              onRetry={writes.reopen.canRetry ? async () => (await writes.reopen.retry()).ok : undefined}
              onConfirm={async (reason) =>
                live.reopen ? (await writes.reopen.submit({ task: data, reason })).ok : false
              }
            />
            <ScopeDialog
              open={scoping && !readOnly && live.scope}
              authorized={live.scope}
              committed={data.committed}
              onClose={() => setScoping(false)}
              write={writes.commit}
              task={data}
            />
          </>
          );
        }}
      />
    </article>
  );
}

/**
 * Up to two initials from the name the server joined onto the task.
 *
 * Only ever from a real display name — there is no initial for "Unassigned",
 * and an id is not a name, so the card draws a dash instead.
 */
function initials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "–";
  const first = [...words[0]][0];
  if (words.length === 1) return first.toUpperCase();
  return `${first}${[...words[words.length - 1]][0]}`.toUpperCase();
}

const HISTORY_LABEL: Record<string, string> = {
  baseline_set: "Baseline set",
  task_committed: "Committed to scope",
  task_uncommitted: "Taken out of scope",
  weight_changed: "Weight changed",
  task_removed: "Removed from scope",
  reopened: "Reopened",
};

function Field({ label, value, wide = false }: { label: string; value: string; wide?: boolean }) {
  return (
    <div className={`delivery-task__field${wide ? " delivery-task__field--wide" : ""}`}>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

/**
 * The project's scope context behind this task.
 *
 * Completion is keyed on `complete`, never on a rounded ratio, and the screen
 * shows `scope_changes` next to `scope_delta` because offsetting changes can
 * leave the delta at zero while scope really did move.
 */
function BaselineContext({ progress }: { progress: ProgressOut | undefined }) {
  if (!progress) return null;
  const baseline = progress.baseline;
  return (
    <section className="d-card delivery-task__scope" aria-label="Scope and baseline">
      <h3 className="d-card__title">Scope and baseline</h3>
      <p>
        {progress.complete ? "Complete" : "Not complete"} — {progress.ratio.numerator} of {progress.ratio.denominator}{" "}
        committed weight accepted.
      </p>
      {baseline ? (
        <p className="support">
          Baseline {baseline.sequence}: {baseline.committed_weight}w over {baseline.committed_task_count} tasks, set{" "}
          {formatTimestamp(baseline.created_at)}
          {baseline.created_by ? ` by ${baseline.created_by.display_name}` : ""}.
        </p>
      ) : (
        <p className="support">No baseline has been set on this project.</p>
      )}
      <p className="support">
        {progress.scope_changes.total} scope changes since the baseline:{" "}
        {progress.scope_changes.committed_weight_added}w added, {progress.scope_changes.committed_weight_removed}w removed,{" "}
        {progress.scope_changes.weight_changed_count} re-weighted.
        {progress.scope_delta ? ` Net ${progress.scope_delta.weight}w over ${progress.scope_delta.task_count} tasks.` : ""}
      </p>
      <p className="support">
        {progress.reopens.total} reopen{progress.reopens.total === 1 ? "" : "s"} recorded on this project.
      </p>
    </section>
  );
}

/** What the edit dialog holds: the five patchable fields, as text. */
interface TaskDraft {
  title: string;
  description: string;
  weight: string;
  milestoneId: string;
  assigneeId: string;
}

/** A fresh draft of a task — the record's own values, or empty without one. */
function seedTaskDraft(task: TaskDetail | null): TaskDraft {
  return {
    title: task?.title ?? "",
    description: task?.description ?? "",
    weight: task === null ? "" : String(task.weight),
    milestoneId: task?.milestone_id == null ? "" : String(task.milestone_id),
    assigneeId: task?.assignee_user_id == null ? "" : String(task.assignee_user_id),
  };
}

/** The editable fields are exactly `editable_fields`, and nothing else. */
const EDITABLE_LABEL: Record<string, string> = {
  title: "Title",
  description: "Description",
  weight: "Weight",
  milestone_id: "Milestone",
  assignee_user_id: "Assignee",
};

function EditTaskDialog({
  task,
  authorized,
  milestones,
  members,
  write,
  refresh,
  onClose,
}: {
  task: TaskDetail;
  /** `task.update`, as the latest read left it. The caller unmounts this dialog
      when the server withdraws it; the handlers refuse on the same fact. */
  authorized: boolean;
  milestones: MilestoneList | undefined;
  members: MemberList | undefined;
  write: TaskWrites["patch"];
  /** The task read, as `draftRefresh()` — what bounds this draft's wait. */
  refresh: DraftRefresh;
  onClose: () => void;
}) {
  /**
   * The draft, pinned to the version the task was at when it opened.
   *
   * The fields and the `If-Match` version are one fact about one moment. The
   * version used to be read off `task` as the request went out, so a tab switch
   * — `revalidateFront` runs a refetch — advanced it under these very fields and
   * a Save answered `200 OK` over a concurrent editor's change instead of 412.
   *
   * `floor` is the other half of the same fact: reopened straight after its own
   * save, while the refetch that save set off is still out, this dialog would
   * pin the version that save *replaced* — and be refused with a 412 of its own
   * making. It waits for the refetch instead — and only for as long as there is
   * one out and it is answering, so a floor this record never reaches cannot
   * leave it waiting for good.
   */
  const draft = usePinnedDraft<TaskDraft, TaskDetail>({
    identity: task.id,
    record: task,
    seed: seedTaskDraft,
    versionOf: (record) => record.version,
    floor: useVersionFloor(guardKeys.task(task.project_id, task.id)),
    refresh,
  });
  const { title, description, weight, milestoneId, assigneeId } = draft.fields;
  const set = (patch: Partial<TaskDraft>) => draft.setFields((prev) => ({ ...prev, ...patch }));
  const editable = new Set(task.editable_fields.filter((field) => field in EDITABLE_LABEL));
  const detail = deliveryMessage(write.error);
  const fields = detail?.fields ?? {};

  /** A saved edit closes this dialog, whether it was the first attempt or a
      retry of it: the same intent landing has the same ending. */
  const complete = (result: { ok: boolean }) => {
    if (result.ok) onClose();
  };

  const send = () => {
    // Nothing goes out while the draft is waiting for the record this app has
    // already moved past: there are no fields to send and no version to name.
    if (write.pending || !authorized || draft.waiting) return;
    const body: TaskPatch = {};
    if (editable.has("title")) body.title = title;
    if (editable.has("description")) body.description = description;
    if (editable.has("weight")) body.weight = Number(weight);
    if (editable.has("milestone_id")) body.milestone_id = milestoneId === "" ? null : Number(milestoneId);
    if (editable.has("assignee_user_id")) body.assignee_user_id = assigneeId === "" ? null : Number(assigneeId);
    // The draft's own version, not the task's: these fields were read at that
    // version, so that is the only record they may replace.
    void write.submit({ task, body, version: draft.version }).then(complete);
  };

  return (
    <Dialog
      open
      busy={write.pending}
      title="Edit task"
      description="Only the fields the server says you may change are shown."
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={write.pending ? true : undefined}
            onClick={() => {
              if (!write.pending) onClose();
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={write.pending || draft.waiting ? true : undefined}
            onClick={send}
          >
            {write.pending ? "Saving…" : "Save changes"}
          </button>
        </>
      }
    >
      <form className="d-form" aria-label="Edit task" onSubmit={(event) => event.preventDefault()}>
        {/* Fields and version are one fact about one moment, and in this window
            there is no moment: a save of this visitor's own has moved the row
            and the refetch has not answered yet, so the dialog says so rather
            than offering the values that save replaced. */}
        <DraftWaiting
          waiting={draft.waiting}
          stalled={draft.stalled}
          onRetry={refresh.retry}
        />
        {draft.waiting ? null : (
        <>
        {editable.has("title") ? (
          <div className="d-field">
            <label htmlFor="edit-task-title">Title</label>
            <input
              id="edit-task-title"
              className="field"
              value={title}
              readOnly={write.pending}
              onChange={(event) => set({ title: event.target.value })}
            />
            {fields.title ? <p className="d-field__error">{fields.title}</p> : null}
          </div>
        ) : null}
        {editable.has("description") ? (
          <div className="d-field">
            <label htmlFor="edit-task-description">Description</label>
            <textarea
              id="edit-task-description"
              className="field"
              rows={3}
              value={description}
              readOnly={write.pending}
              onChange={(event) => set({ description: event.target.value })}
            />
          </div>
        ) : null}
        {editable.has("weight") ? (
          <div className="d-field">
            <label htmlFor="edit-task-weight">Weight</label>
            <input
              id="edit-task-weight"
              className="field"
              type="number"
              min={0}
              value={weight}
              readOnly={write.pending}
              onChange={(event) => set({ weight: event.target.value })}
            />
            {fields.weight ? <p className="d-field__error">{fields.weight}</p> : null}
          </div>
        ) : null}
        {editable.has("milestone_id") ? (
          <div className="d-field">
            <label htmlFor="edit-task-milestone">Milestone</label>
            <select
              id="edit-task-milestone"
              className="field"
              value={milestoneId}
              onChange={(event) => set({ milestoneId: event.target.value })}
            >
              <option value="">No milestone</option>
              {(milestones?.items ?? []).map((milestone) => (
                <option key={milestone.id} value={milestone.id}>
                  {milestone.title}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        {editable.has("assignee_user_id") ? (
          <div className="d-field">
            <label htmlFor="edit-task-assignee">Assignee</label>
            <select
              id="edit-task-assignee"
              className="field"
              value={assigneeId}
              onChange={(event) => set({ assigneeId: event.target.value })}
            >
              <option value="">Unassigned</option>
              {(members?.items ?? []).map((member) => (
                <option key={member.id} value={member.user_id}>
                  {member.display_name}
                </option>
              ))}
            </select>
            {fields.assignee_user_id ? <p className="d-field__error">{fields.assignee_user_id}</p> : null}
          </div>
        ) : null}
        {editable.size === 0 ? <p className="support">There is nothing on this task you may change.</p> : null}
        </>
        )}
        {/* The record moved while this draft was open. Reloading re-seeds these
            fields *and* re-pins the version, together — which is also what makes
            a save possible again after the 412 a stale draft now gets. */}
        <DraftConflict
          behind={draft.behind}
          liveVersion={draft.liveVersion}
          onReload={draft.reload}
          pending={write.pending}
        />
      </form>
      {/* The notice draws its control from `write.canRetry` and the hook
          refuses the request on the same fact, so the retry only has to carry
          what *finishing* this intent means. */}
      <WriteNotice write={write} label="update" onRetry={() => write.retry().then(complete)} identity={String(task.id)} />
    </Dialog>
  );
}

/** Commit and uncommit: one route each, one required reason, one dialog. */
function ScopeDialog({
  open,
  authorized,
  committed,
  onClose,
  write,
  task,
}: {
  open: boolean;
  /** `task.commit` or `task.uncommit` — whichever this dialog is about — as the
      latest read left it. */
  authorized: boolean;
  committed: boolean;
  onClose: () => void;
  write: TaskWrites["commit"];
  task: TaskDetail;
}) {
  const [reason, setReason] = useState("");
  /**
   * The reason is about the task it is being recorded against.
   *
   * This dialog is mounted for as long as the record screen is, and one screen
   * serves every `/projects/:p/work/:taskId` — and `scoping` is deliberately
   * kept across that walk (`w6-identity-review1` finding 2), so without this the
   * reason written about 301 was still in the textarea when the commit went out
   * for 302, into 302's scope history. Re-seeded instead of closed, for the
   * reason `useReseedWhenRecordChanges` states.
   */
  useReseedWhenRecordChanges(`${task.project_id}/${task.id}`, () => setReason(""));
  const label = committed ? "Take out of scope" : "Commit to scope";
  const empty = reason.trim().length === 0;

  /**
   * What finishing this intent means — an emptied reason and a closed dialog.
   *
   * The retry below runs the *same* handler: a retried commit that lands is a
   * committed task, and leaving the dialog open with its reason and a live
   * button invited a second press, which is a new intent under a new key and so
   * a second scope change on the project's history.
   */
  const complete = (result: { ok: boolean }) => {
    if (!result.ok) return;
    setReason("");
    onClose();
  };

  return (
    <Dialog
      open={open}
      busy={write.pending}
      title={label}
      description={
        committed
          ? "Taking work out of scope is recorded against the project's baseline."
          : "Committing work adds its weight to the project's committed scope."
      }
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={write.pending ? true : undefined}
            onClick={() => {
              if (!write.pending) onClose();
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={write.pending || empty ? true : undefined}
            onClick={() => {
              if (write.pending || empty || !authorized) return;
              void write.submit({ task, reason, on: !committed }).then(complete);
            }}
          >
            {write.pending ? "Saving…" : label}
          </button>
        </>
      }
    >
      <div className="d-field">
        <label htmlFor="scope-reason">Reason</label>
        <textarea
          id="scope-reason"
          className="field"
          rows={3}
          value={reason}
          readOnly={write.pending}
          onChange={(event) => setReason(event.target.value)}
        />
      </div>
      <WriteNotice write={write} label="scope" onRetry={() => write.retry().then(complete)} identity={String(task.id)} />
    </Dialog>
  );
}

/* -------------------------------------------------------------------------- */
/* Route adapters                                                              */
/* -------------------------------------------------------------------------- */

export function WorkBoardRoute() {
  return <WorkBoard projectId={useWorkspaceContext().projectId} />;
}

export function TaskRecordRoute() {
  const { projectId } = useWorkspaceContext();
  const taskId = parseRecordId(useParams().taskId);
  // An unusable task id asks nothing: the server's answer would be the same
  // generic 404, and sending it would only confirm the project exists.
  if (taskId === null) return <NotFoundPage />;
  return <TaskRecord projectId={projectId} taskId={taskId} />;
}
