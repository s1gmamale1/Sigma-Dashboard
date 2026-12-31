/**
 * The scope editor — `POST /projects/{id}/scope/baseline`, plus committing and
 * uncommitting individual tasks.
 *
 * A baseline is a snapshot of the committed scope, and it is the thing every
 * later "scope changed by" statement is measured against, so it is never taken
 * silently: the reason travels with the write and shows up in the scope history
 * below. The baseline write is the one create that carries **both** guards —
 * `Idempotency-Key` and an `If-Match` on the project row it also bumps.
 *
 * Committing and uncommitting a task are guarded on the **task** row's version,
 * not the project's, because that is the row those routes lock.
 */
import { useMemo, useState } from "react";

import {
  deliveryApi,
  guardKeys,
  projectReadKeys,
  useDeliveryWrite,
  useProject,
  useProjectActivity,
  useProjectTasks,
} from "../../../lib/deliveryApi";
import type { ProgressOut, TaskOut, TaskRefs } from "../../../lib/deliveryApi";
import { formatTimestamp } from "../../w3/primitives";
import {
  ActionButton,
  Dialog,
  isActionLive,
  readAnswered,
  rowLabel,
  useClearWhenWithdrawn,
  useCloseWhenReadOnly,
  useMobileReadOnly,
  useReseedWhenRecordChanges,
} from "../shared";
import { Panel, WriteNotice, WriteNoticeList } from "./parts";

const HISTORY_LIMIT = 5;

export interface ScopeEditorProps {
  projectId: number;
  progress: ProgressOut;
}

/**
 * What a reason dialog is currently collecting a reason for.
 *
 * A task intent names the task's **id**, not a copy of the row: these writes
 * are guarded on the task's own `version`, and a 412 refetches the list under
 * the open dialog — a snapshot would keep naming the version the server has
 * moved past, press after press.
 */
type Intent =
  | { kind: "baseline" }
  | { kind: "commit" | "uncommit"; taskId: number };

export function ScopeEditor({ projectId, progress }: ScopeEditorProps) {
  const project = useProject(projectId);
  const readOnly = useMobileReadOnly();
  const [intent, setIntent] = useState<Intent | null>(null);
  const [reason, setReason] = useState("");
  /**
   * The reason belongs to the project it is being written about.
   *
   * One editor serves every `/projects/:projectId/scope`, so a walk to an
   * already-cached sibling is a prop change: the baseline dialog's `open` is
   * `intentLive`, which reads the *new* project's own `scope.baseline_set` — so
   * where the visitor manages both, the dialog stayed on screen holding the
   * reason they typed about the first project, and Save baseline recorded it
   * against the second. Raphael's live check measured the carry-over on this
   * surface beside the milestone draft.
   *
   * A *task* intent cannot survive the walk — `intentTask` resolves out of this
   * project's own task list, so `intentLive` is false and
   * `useClearWhenWithdrawn` drops it — and the baseline intent is kept on
   * purpose: the new project has a baseline too, and the dialog the person
   * opened stays open, re-seeded, exactly as `ProjectEditDialog` does. See
   * `useReseedWhenRecordChanges`.
   */
  useReseedWhenRecordChanges(projectId, () => setReason(""));

  const taskParams = useMemo(() => ({ limit: 100, order: "id" as const }), []);
  const tasks = useProjectTasks(projectId, taskParams);
  const historyParams = useMemo(() => ({ limit: HISTORY_LIMIT, offset: 0 }), []);
  const history = useProjectActivity(projectId, historyParams);
  /** The row the open intent is about, as the last read left it. */
  const intentTask: TaskRefs | null =
    intent && intent.kind !== "baseline"
      ? tasks.data?.items.find((task) => task.id === intent.taskId) ?? null
      : null;
  /**
   * Is the server still offering *this* intent?
   *
   * "The row is still in the list" is not the same question. Every write
   * refetches the project's reads, and a refetch may answer with the same task
   * carrying a narrower authority — or with the baseline action withdrawn
   * because this visitor was demoted. The row's own button reads that
   * `ActionState` and disappears with it, so a dialog gated on the record alone
   * was the one control left acting on authority the server had withdrawn.
   */
  const intentLive =
    intent === null
      ? false
      : intent.kind === "baseline"
        ? isActionLive(project.data?.allowed_actions?.["scope.baseline_set"])
        : intentTask !== null &&
          isActionLive(intentTask.allowed_actions?.[intent.kind === "commit" ? "task.commit" : "task.uncommit"]);

  /** The task row as the **latest** read holds it, by id — never the intent's
      snapshot, whose `allowed_actions` were read before the last refetch. */
  const liveActions = (taskId: number) =>
    tasks.data?.items.find((task) => task.id === taskId)?.allowed_actions;

  /**
   * The record both writes are about: this project, named as the workspace
   * names it.
   *
   * One mounted editor serves every project — a walk to an already-cached
   * sibling re-renders it rather than remounting it — so this is what closes the
   * generation the previous project's notice and retry belonged to. The
   * baseline is the project's own record, so for that write this is the whole
   * target.
   */
  const identity = { key: guardKeys.project(projectId), label: project.data?.name ?? `Project ${projectId}` };

  /**
   * A task scope change names the *task* as well — the reason dialog is open on
   * one row at a time.
   *
   * The audit's repro: fail a commit for task X, narrow past the compact
   * breakpoint (which closes the dialog without resetting the write), widen, and
   * open task Y's dialog. Y inherited X's sentence and X's Try again. Closing
   * leaves this member `null`, which the hook reads as *unchanged*, so the
   * breakpoint closure itself does not erase the explanation.
   *
   * `"baseline"` is a selection of its **own**, not that absence. Folding the
   * two together left a task's write in the generation it was pressed in while
   * the dialog had moved on to the baseline: start task 311's scope change,
   * narrow past the breakpoint, widen, open Set baseline — and 311's answer
   * arrives into a live generation, where its `onSuccess` (`closeDialog()`)
   * closes the baseline dialog the person is writing a reason in.
   */
  const dialogSelection: number | "baseline" | null =
    intent === null ? null : intent.kind === "baseline" ? "baseline" : intent.taskId;

  const taskIdentity = {
    key: [...guardKeys.project(projectId), "scope", dialogSelection],
    /* The project *and* the task, like the key. A bare task title has nothing
       to place it against on the screen a failure outlives, and a bare project
       name is true of every press this editor makes. */
    label: intentTask ? rowLabel(identity.label, intentTask.title) : identity.label,
  };

  /**
   * The baseline's target: the project it is taken on, and the dialog it was
   * pressed in.
   *
   * The baseline *is* the project's own record — that is what `If-Match` and
   * `guards` name, and the label stays the project's because there is no row to
   * name it by. The key carries the dialog selection for the reason
   * `taskIdentity` does: this write's completion closes a dialog that by then
   * may be collecting a reason for a task. The mirror of the repro above is the
   * same sentence with the names swapped.
   */
  const baselineIdentity = {
    key: [...guardKeys.project(projectId), "scope", dialogSelection],
    label: identity.label,
  };

  const baseline = useDeliveryWrite<{ reason: string }, unknown>({
    run: (body, ctx) =>
      deliveryApi.setBaseline(projectId, body, {
        ifMatch: project.version ?? project.data?.version ?? null,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    identity: baselineIdentity,
    authority: () => project.data?.allowed_actions?.["scope.baseline_set"],
    // Guarded on the project row, like the project's own patch.
    guards: () => guardKeys.project(projectId),
    blocked: readOnly,
    onSuccess: () => closeDialog(),
  });

  const scopeTask = useDeliveryWrite<{ task: TaskRefs; commit: boolean; reason: string }, TaskOut>({
    run: ({ task, commit, reason: text }, ctx) => {
      const ctxHeaders = { ifMatch: task.version, idempotencyKey: ctx.idempotencyKey };
      return commit
        ? deliveryApi.commitTask(projectId, task.id, { reason: text }, ctxHeaders)
        : deliveryApi.uncommitTask(projectId, task.id, { reason: text }, ctxHeaders);
    },
    invalidate: () => projectReadKeys(projectId),
    projectId,
    identity: taskIdentity,
    authority: ({ task, commit }) => liveActions(task.id)?.[commit ? "task.commit" : "task.uncommit"],
    guards: ({ task }) => guardKeys.task(projectId, task.id),
    blocked: readOnly,
    onSuccess: () => closeDialog(),
  });

  function closeDialog() {
    setIntent(null);
    setReason("");
  }

  useCloseWhenReadOnly(readOnly, closeDialog);
  /**
   * And the intent goes with the authority behind it.
   *
   * `intentLive` closes the reason dialog the moment a refetch withdraws the
   * action — the *render* only. `intent` stayed naming the task (or the
   * baseline), so the next read to answer with `task.commit`/`task.uncommit`/
   * `scope.baseline_set` back put the dialog on screen again, reason and all,
   * for a change nobody re-asked for — and a refused scope change is exactly
   * the press whose own refetch brings the action back. The outcome survives
   * the clear: an absent key member is read as *unchanged*, so the panel notice
   * below keeps the sentence under the row's own name. See
   * `useClearWhenWithdrawn`.
   *
   * A read that has not answered is **not** a withdrawal: `intentLive` is false
   * while either read is in flight, and one editor serves every project. A read
   * the server **refused** has answered — `readAnswered` is that distinction
   * named, and without it the dialog came back over buried records as soon as a
   * later read answered authorized.
   */
  const intentOffered =
    intent === null
      ? true
      : intent.kind === "baseline"
        ? !readAnswered(project) || intentLive
        : !readAnswered(tasks) || intentLive;
  useClearWhenWithdrawn(intentOffered, closeDialog);

  const pending = baseline.pending || scopeTask.pending;
  /** Is the reason dialog actually on screen? The same expression it is drawn with. */
  const dialogOpen = intentLive && !readOnly;
  /**
   * Every scope change still waiting on an answer, shown on the panel rather
   * than only inside the reason dialog.
   *
   * The dialog closes on things that are not the person reading the sentence:
   * `useCloseWhenReadOnly` closes it when the window narrows past the compact
   * breakpoint, and `intentLive` closes it the moment a refetch withdraws the
   * action — which is exactly what a refusal of that action tends to cause.
   * Start a retry on task X, narrow the window, and X's second failure had
   * nowhere to be: the dialog had gone, and because closing leaves the identity
   * member `null` (read as *unchanged*, deliberately), the hook did not route it
   * to the shell's outlived notice either. The press disappeared.
   *
   * Only the write whose outcome the dialog is not already showing: while the
   * dialog is open it shows the write it is open *on*, and saying it twice is
   * the duplicate the milestones panel avoids the same way.
   */
  const outcomes = [
    ...(dialogOpen && intent?.kind === "baseline" ? [] : baseline.outstanding),
    ...(dialogOpen && intent !== null && intent.kind !== "baseline" ? [] : scopeTask.outstanding),
  ].sort((a, b) => a.at - b.at);

  const submit = () => {
    // Refused closed on the live action, not only on the record: the row may
    // have been refused or deleted, or this change withdrawn, while the dialog
    // was open.
    if (!intent || pending || readOnly || !intentLive) return;
    if (intent.kind === "baseline") {
      void baseline.submit({ reason: reason.trim() });
      return;
    }
    if (!intentTask) return;
    void scopeTask.submit({ task: intentTask, commit: intent.kind === "commit", reason: reason.trim() });
  };

  return (
    <Panel
      title="Scope"
      actions={
        readOnly ? null : (
          <ActionButton
            action={project.data?.allowed_actions?.["scope.baseline_set"]}
            pending={baseline.pending}
            onClick={() => { setReason(""); setIntent({ kind: "baseline" }); }}
          >
            Set baseline
          </ActionButton>
        )
      }
    >
      <p className="support">
        {progress.baseline
          ? `Committed scope is measured against baseline ${progress.baseline.sequence}.`
          : "No baseline has been taken, so there is nothing to measure scope change against yet."}
      </p>

      {readOnly ? null : (
        <ul className="delivery-list delivery-list--rows">
          {(tasks.data?.items ?? []).map((task) => (
            <li key={task.id} className="delivery-scope-row">
              <span className="delivery-scope-row__title">{task.title}</span>
              <span className="support">
                {task.weight} weight · {task.committed ? "in scope" : "not in scope"}
              </span>
              {task.committed ? (
                <ActionButton
                  action={task.allowed_actions?.["task.uncommit"]}
                  pending={pending}
                  className="action action--quiet"
                  onClick={() => { setReason(""); setIntent({ kind: "uncommit", taskId: task.id }); }}
                >
                  Take out of scope
                </ActionButton>
              ) : (
                <ActionButton
                  action={task.allowed_actions?.["task.commit"]}
                  pending={pending}
                  className="action action--quiet"
                  onClick={() => { setReason(""); setIntent({ kind: "commit", taskId: task.id }); }}
                >
                  Commit to scope
                </ActionButton>
              )}
            </li>
          ))}
        </ul>
      )}

      {/* Where a scope change's outcome lives once its dialog has closed on its
          own — one entry per task and operation, each naming its own row, each
          offering a re-send only while the server still offers that change. A
          retry is a write, so the compact shell takes its control and leaves the
          sentence. */}
      <WriteNoticeList outcomes={outcomes} pending={pending} readOnly={readOnly} />

      <h3 className="delivery-subhead">Scope history</h3>
      {(history.data?.items.length ?? 0) === 0 ? (
        <p className="support">No scope changes have been recorded.</p>
      ) : (
        <ul className="delivery-list">
          {(history.data?.items ?? []).map((event) => (
            <li key={event.id}>
              <span className="delivery-event__kind">{event.kind.replace(/_/g, " ")}</span>{" "}
              {event.task_title ? `— ${event.task_title} ` : ""}
              <span className="support">
                {formatTimestamp(event.created_at)}
                {event.actor ? ` · ${event.actor.display_name}` : ""}
              </span>
              {event.reason ? <p className="support">{event.reason}</p> : null}
            </li>
          ))}
        </ul>
      )}

      <Dialog
        /* `dialogOpen`, the one expression the panel notice above is excluded
           on — passed rather than restated, so the two cannot drift apart. */
        open={dialogOpen}
        title={
          intent?.kind === "baseline"
            ? "Set the scope baseline"
            : intent?.kind === "commit"
              ? "Commit this task to scope"
              : "Take this task out of scope"
        }
        description="The reason is recorded in the scope history."
        busy={pending}
        /* Cancel and Escape close the dialog; they do not answer either write.
         *
         * Both used to `reset()` *both* hooks first, which dropped the
         * outstanding outcome along with the error — so a scope change or a
         * baseline that failed and was then cancelled said nothing anywhere,
         * while the same failure closed by the compact breakpoint or by a
         * withdrawal reported on the panel notice below. A 5xx leaves the
         * outcome unknown, so that is a committed task, or a baseline every
         * later "scope changed by" is measured against, that may exist with
         * nobody told. Clearing the intent is enough: it leaves the key member
         * `null`, read as *unchanged*, so the outcome keeps its name and its
         * ordinal and `WriteNoticeList` above draws it. Opening another row is
         * what ends it, which is `taskIdentity`'s job and G5's contract. */
        onClose={() => { if (!pending) closeDialog(); }}
        footer={
          <>
            <button type="button" className="action action--quiet" aria-disabled={pending ? true : undefined} onClick={() => { if (!pending) closeDialog(); }}>
              Cancel
            </button>
            <button type="button" className="action" aria-disabled={pending ? true : undefined} onClick={submit}>
              {intent?.kind === "baseline" ? "Save baseline" : "Save change"}
            </button>
          </>
        }
      >
        <form className="delivery-form" onSubmit={(event) => { event.preventDefault(); submit(); }}>
          <label className="field-label" htmlFor="scope-reason">Reason</label>
          <textarea
            id="scope-reason"
            className="field"
            rows={3}
            value={reason}
            readOnly={pending}
            onChange={(event) => setReason(event.target.value)}
          />
          {/* The write this dialog is *open on* decides what it shows, not
              whichever write happens to be holding an error.

              The two differ after the compact-breakpoint closure, which closes
              this dialog without resetting either write: fail a baseline, narrow
              the window, widen it, open task Y's dialog — and Y's dialog carried
              the baseline's sentence over the baseline's Try again, because
              `baseline.error` is first in the expression. The retry still reads
              its own write's live `canRetry`, which is the authority the launch
              button reads. */}
          <WriteNotice
            error={(intent?.kind === "baseline" ? baseline : scopeTask).error}
            onRetry={
              intent?.kind === "baseline"
                ? baseline.canRetry ? baseline.retry : undefined
                : scopeTask.canRetry ? scopeTask.retry : undefined
            }
            pending={pending}
            readOnly={readOnly}
            /* The held message-and-callback pair is this notice's own state, so
               it is told which intent it belongs to: a Try again in flight on
               task X otherwise carried X's sentence into Y's dialog. */
            identity={
              intent === null
                ? `${projectId}:none`
                : intent.kind === "baseline"
                  ? `${projectId}:baseline`
                  : `${projectId}:task:${intent.taskId}`
            }
          />
        </form>
      </Dialog>
    </Panel>
  );
}
