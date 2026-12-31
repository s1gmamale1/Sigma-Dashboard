/**
 * Milestones — `GET`, `POST`, `PATCH` and `DELETE
 * /projects/{id}/milestones`.
 *
 * Create carries an `Idempotency-Key` and no `If-Match` (there is no milestone
 * row yet); update, close/reopen and delete carry `If-Match` on the **milestone
 * row's** own version. Closing and reopening are the same `status` patch, so
 * they are one write with one guard rather than two controls racing each other.
 *
 * Every control is the row's `allowed_actions`, never a role: MILESTONE_NOT_EMPTY
 * is actionable (empty the milestone first), so a delete refused for that reason
 * stays on screen with the reason.
 */
import { useState } from "react";

import {
  deliveryApi,
  guardKeys,
  projectReadKeys,
  useDeliveryWrite,
  useProject,
  useProjectMilestones,
  useVersionFloor,
} from "../../../lib/deliveryApi";
import type { ActionState, DeletedOut, DeliveryWrite, MilestoneList, MilestoneOut, MilestonePatch } from "../../../lib/deliveryApi";
import { formatDate } from "../../w3/primitives";
import {
  ActionButton,
  Dialog,
  DraftConflict,
  DraftWaiting,
  draftRefresh,
  isActionLive,
  readAnswered,
  rowLabel,
  useClearWhenWithdrawn,
  useCloseWhenReadOnly,
  useMobileReadOnly,
  usePinnedDraft,
} from "../shared";
import type { DraftRefresh } from "../shared";
import { Panel, ScreenState, WriteNotice, WriteNoticeList } from "./parts";

type Milestone = MilestoneList["items"][number];

/** What the milestone dialog holds — the three fields both writes carry. */
interface MilestoneDraft {
  title: string;
  description: string;
  dueDate: string;
}

/** The body `POST /projects/{id}/milestones` takes. */
interface MilestoneCreateBody {
  title: string;
  description: string;
  due_date: string | null;
  sort_order: number;
}

export interface ProjectScreenProps {
  projectId: number;
}

export function ProjectMilestones({ projectId }: ProjectScreenProps) {
  const milestones = useProjectMilestones(projectId);
  const project = useProject(projectId);
  const readOnly = useMobileReadOnly();
  /**
   * What is being edited is a milestone **id**, not a copy of the row.
   *
   * The dialog's write is guarded on the row's `version`, and a 412 refetches
   * the list underneath it — so a snapshot taken when the dialog opened sends
   * the version the server has already moved past, every time, however many
   * times the person presses Save. The row is read out of the live list
   * instead, which is also what closes the dialog when the record is refused or
   * deleted out from under it.
   */
  const [editingId, setEditingId] = useState<number | "new" | null>(null);
  const rows = milestones.data?.items;
  const row: Milestone | null = editingId === "new" ? null : rows?.find((item) => item.id === editingId) ?? null;
  /**
   * The create action, as the latest read left it — and the edited row's own.
   *
   * "The row is still in the list" is not the same question as "the server is
   * still offering this edit": a refetch may answer with the same milestone
   * carrying a narrower authority, and the card's Edit button reads that
   * `ActionState` and disappears with it. A dialog gated on the record alone was
   * the one control left acting on authority the server had withdrawn.
   */
  const createAction = project.data?.allowed_actions?.["milestone.create"];
  const canCreate = isActionLive(createAction);
  const canEdit = row !== null && isActionLive(row.allowed_actions?.["milestone.update"]);
  const editing: Milestone | "new" | null =
    editingId === "new" ? (canCreate ? "new" : null) : canEdit ? row : null;
  useCloseWhenReadOnly(readOnly, () => setEditingId(null));
  /**
   * And the selection goes with the authority behind it.
   *
   * `editing` above already closes the dialog on a withdrawal — but it closed
   * only the *render*: `editingId` was still 51, or still `"new"`, so the next
   * read to answer with `milestone.update`/`milestone.create` back (a retried
   * read, a tab return, the refetch a failed save's own Try again sets off) put
   * the editor on screen again, seeded, for an action nobody re-asked for. The
   * failure it was carrying survives the clear: an absent key member is read as
   * *unchanged*, so `patch.outstanding` keeps its entry under the row's own
   * name on the panel notice below. See `useClearWhenWithdrawn`.
   *
   * A read that has not answered is **not** a withdrawal: `canEdit` and
   * `canCreate` are both `false` while the list or the project record is in
   * flight, and one component serves every project — so a walk to a sibling's
   * milestones with the create dialog open would otherwise close it for good,
   * which is the opposite of what G7 pins.
   *
   * A read the server **refused** has answered, though: its records are buried
   * and the screen says so, and `editingId` outliving that put the editor back
   * the moment a later read answered authorized. `readAnswered` is the term that
   * tells the two apart — an absent `data` alone does not.
   */
  const selectionOffered =
    editingId === null
      ? true
      : editingId === "new"
        ? !readAnswered(project) || canCreate
        : !readAnswered(milestones) || canEdit;
  useClearWhenWithdrawn(selectionOffered, () => setEditingId(null));
  /**
   * What the one dialog is actually open on — the same expression it is drawn
   * with (`target` below), named once so nothing else can drift from it.
   *
   * Not `editingId`. That is the **selection**, and it outlives the dialog: a
   * refetch that withdraws `milestone.update` on the edited row closes the
   * editor through `canEdit` above while `editingId` is still that row, and a
   * create whose action the server stopped offering closes the same way with
   * `editingId` still `"new"`. The compact shell is the one closure that also
   * clears the selection; the other two leave it behind. A panel notice that
   * excluded the dialog's outcomes on `editingId === null` was therefore
   * excluding them for a dialog nobody could see — fail milestone 51's save,
   * press Try again, let that 503's refetch withdraw the edit, and the second
   * failure was filed and drawn nowhere.
   */
  const dialogTarget: Milestone | "new" | null = readOnly ? null : editing;
  /** Is the editor on screen? Its patch reports in it while it is. */
  const editOpen = dialogTarget !== null && dialogTarget !== "new";
  /** Is the create form on screen? Its create reports in it while it is. */
  const createOpen = dialogTarget === "new";

  /**
   * The milestone row as the **latest** read holds it, by id.
   *
   * The intent keeps the row the person pressed on — its `version` is what the
   * `Idempotency-Key` was minted against — but its `allowed_actions` are a
   * snapshot, and the refetch every write performs is where a withdrawal
   * arrives. A row that has left the list answers `undefined`: closed.
   */
  const liveActions = (milestoneId: number) =>
    rows?.find((item) => item.id === milestoneId)?.allowed_actions;

  /**
   * The record this screen's writes are about: the project whose milestones
   * these are, named as the workspace names it.
   *
   * One mounted screen serves every project, so a walk to an already-cached
   * sibling is a prop change rather than a remount; this is what closes the
   * generation the previous project's notice and retry belonged to.
   */
  const identity = { key: guardKeys.project(projectId), label: project.data?.name ?? `Project ${projectId}` };

  /**
   * The *edited row*, on top of the project — the dialog patch's full write
   * target.
   *
   * `editingId` is the row the dialog is open on. A patch refused for milestone
   * X, cancelled, and then opened on Y handed Y's dialog X's sentence and X's
   * Try again, because this hook belongs to the screen and the screen never
   * changed. Closing the dialog leaves this member `null`, which the hook reads
   * as *unchanged*: the sentence survives on the panel notice until another row
   * is really opened.
   *
   * `"new"` is **not** that absence. It belongs to the create — a different
   * write, into the collection rather than into a row — and it is the one state
   * in which this patch has no target at all, so it is named here rather than
   * folded in with "the dialog is closed". Read as unchanged it kept the patch
   * alive across the one sequence where that matters: save milestone 51, leave
   * the response hanging, let the breakpoint close the editor, then open New
   * milestone and start typing. 51's answer landed into a generation that was
   * still 51's, and `onSuccess` — `setEditingId(null)` — closed the create
   * dialog over the person's own draft, as if they had cancelled it.
   *
   * This is only true while the *only* presses going through that hook are the
   * dialog's. A card's Close/Reopen is not a selection — it **is** the press, on
   * a row nothing has selected — so it used to go out under whichever row the
   * dialog had last been open on: edit 51, Cancel, fail Close on 52, reopen 51's
   * editor, and 51's dialog offered a Try again that closes **52**. A write
   * target the surface cannot name is a write that does not belong in a keyed
   * hook, so the card press has `toggle` below, keyed on the project like every
   * other direct action on this screen.
   */
  const editedIdentity = {
    key: [...guardKeys.project(projectId), "milestone", editingId],
    /* The project *and* the row, like every other entry on the panel notice
       this write reports to once its dialog has closed — `toggle` and `remove`
       below name theirs through `rowLabel` too, and a bare milestone title on
       a list where every neighbour reads `project — row` has nothing to place
       it against. The shell's outlived notice reads the same name. */
    label:
      typeof editingId === "number"
        ? rowLabel(identity.label, rows?.find((item) => item.id === editingId)?.title ?? `Milestone ${editingId}`)
        : identity.label,
  };

  /**
   * `version` travels with the intent instead of being read off `milestone` as
   * the request goes out, because the dialog means a particular moment by it:
   * its fields were seeded when it opened, so the only record those fields may
   * replace is the one they were read from. Letting a background refetch advance
   * it is how a stale draft came to be authorized against a record it had never
   * seen.
   */
  const patch = useDeliveryWrite<{ milestone: Milestone; body: MilestonePatch; version: number | null }, MilestoneOut>({
    run: ({ milestone, body, version }, ctx) =>
      deliveryApi.patchMilestone(projectId, milestone.id, body, {
        ifMatch: version,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /* The project *and* the edited row — see `editedIdentity`. A walk to a
       cached sibling project and a move from one open editor to the next are
       the same mistake at two scales, and this hook belongs to the screen above
       both. */
    identity: editedIdentity,
    authority: ({ milestone }) => liveActions(milestone.id)?.["milestone.update"],
    guards: ({ milestone }) => guardKeys.milestone(projectId, milestone.id),
    blocked: readOnly,
    onSuccess: () => setEditingId(null),
  });

  /**
   * The card's Close/Reopen — the same guarded `PATCH`, pressed on a row the
   * dialog knows nothing about.
   *
   * Its own hook rather than the dialog's, because its target is a *submit-time*
   * value: nothing on this screen selects the card being closed, so there is no
   * render state for `identity` to name, and sharing the dialog's hook put each
   * one's refusal in front of the other's reader. The project is the whole
   * *key* here, exactly as it is for the delete beside it; the row is carried by
   * the label, resolved as the press goes out. The panel notice below is where
   * this press reports, under its own card's name — see `WriteNoticeList`.
   *
   * The version is the one the card is showing: this is a press, not a draft.
   */
  const toggle = useDeliveryWrite<Milestone, MilestoneOut>({
    run: (milestone, ctx) =>
      deliveryApi.patchMilestone(
        projectId,
        milestone.id,
        { status: milestone.status === "open" ? "closed" : "open" },
        { ifMatch: milestone.version, idempotencyKey: ctx.idempotencyKey },
      ),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /* The project is the key — nothing on this screen selects the card being
       closed — but the *name* is resolved as the press goes out, so a notice
       raised after the person has left says which milestone it was. */
    identity: { key: identity.key, label: (milestone) => rowLabel(identity.label, milestone.title) },
    authority: (milestone) => liveActions(milestone.id)?.["milestone.update"],
    guards: (milestone) => guardKeys.milestone(projectId, milestone.id),
    blocked: readOnly,
  });

  const remove = useDeliveryWrite<Milestone, DeletedOut>({
    run: (milestone, ctx) =>
      deliveryApi.deleteMilestone(projectId, milestone.id, {
        ifMatch: milestone.version,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /* Named by the row it deletes, for the same reason `toggle` is. */
    identity: { key: identity.key, label: (milestone) => rowLabel(identity.label, milestone.title) },
    authority: (milestone) => liveActions(milestone.id)?.["milestone.delete"],
    guards: (milestone) => guardKeys.milestone(projectId, milestone.id),
    blocked: readOnly,
  });

  /**
   * Which selection the one dialog is open on — the create's target as much as
   * the project is.
   *
   * A create names the collection it creates into, and that is still true; what
   * it left out is that its completion acts on *this dialog*, which serves the
   * edit of every milestone as well. The audit's repro: press Create milestone,
   * leave the response hanging, let the compact breakpoint close the editor,
   * widen the window again, open milestone 51 and start typing. The create was
   * still in the generation it was pressed in, because the project never
   * changed — so its `onSuccess`, which closes the dialog, closed 51's editor
   * over the person's own draft, exactly as the symmetrical case closed the
   * create dialog before `editedIdentity` named the edited row.
   *
   * `null` — no dialog at all — is read as *unchanged*, like every other absent
   * selection: the breakpoint closure is not the person navigating, and a
   * refusal that withdrew the action it refused closed this dialog itself.
   * Pressing New milestone again is `"new"` once more, which is the same
   * generation deliberately: the dialog it reopens is busy for as long as the
   * first create is out (`pending` holds the fields read-only and refuses
   * Save), so there is no second draft of a person's for a late answer to close.
   */
  const selection: number | "new" | null =
    dialogTarget === null ? null : dialogTarget === "new" ? "new" : dialogTarget.id;

  /**
   * The create — the second write behind the one dialog, owned here beside the
   * patch rather than inside `MilestoneDialog`.
   *
   * It used to live in the dialog, which drew its only notice. The dialog stays
   * mounted when it closes (it takes `open`, it is not unmounted), so a create
   * whose dialog closed on its own — the server stopped offering
   * `milestone.create`, or the shell went compact — kept its failure in a hook
   * nothing rendered: `WriteNoticeList` below is where that failure is read
   * now, exactly as the patch's is, and only the screen can hand it there.
   *
   * The label stays the project's — a create has no row of its own to be named
   * by, and this is what a notice on a screen it outlives calls it.
   */
  const create = useDeliveryWrite<MilestoneCreateBody, MilestoneOut>({
    run: (body, ctx) => deliveryApi.createMilestone(projectId, body, { idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    /* The collection it creates into *and* the dialog it was pressed in — see
       `selection`. This dialog is mounted for as long as the screen is, so a
       draft typed under project 41 must not post against 42 or carry 41's
       refusal onto it, and a create still out when the editor moves to a
       milestone must not close that editor when it lands. */
    identity: { key: [...identity.key, "milestone", selection], label: identity.label },
    // `createAction` is the project record's own `milestone.create` as the last
    // read left it, re-read on every render — so a withdrawal refuses the
    // create *and* its retry here, not only the button above.
    authority: () => createAction,
    // A create guards nothing: there is no row yet for an `If-Match` to name.
    guards: () => null,
    blocked: readOnly,
    onSuccess: () => setEditingId(null),
  });

  /* What holds the cards' controls: the three writes that act on a row. The
     create is deliberately not in here — it never was, when it lived in the
     dialog — so a create left hanging does not stop a person opening another
     milestone's editor (review-3 pins that sequence). */
  const pending = patch.pending || toggle.pending || remove.pending;

  /**
   * Every outcome this panel is still waiting on — one per milestone and
   * operation.
   *
   * Both direct-action hooks sit above every card and each holds a single
   * `error`, so a notice about one write could only ever report the press made
   * last: a failed Close on milestone 51 went the moment 52's Close was pressed,
   * and a delete of 52 that succeeded left nothing on screen for 51 at all. See
   * `OutstandingWrite`.
   *
   * The dialog's two writes are in here too, each only while the dialog is
   * **not actually showing it**: the patch reports in the editor while the
   * editor is open and the create in the create form while that is open —
   * saying it twice would be the duplicate the documents panel avoids the same
   * way — and the dialog is closed by things that are not the person reading
   * the sentence. The compact breakpoint closes it through
   * `useCloseWhenReadOnly`, and a refusal can withdraw the very action it
   * refused. The gate is `editOpen`/`createOpen` — what is *drawn* — and not
   * the selection, because the withdrawal leaves the selection behind: see
   * `dialogTarget`.
   */
  const outcomes = [
    ...toggle.outstanding,
    ...remove.outstanding,
    ...(editOpen ? [] : patch.outstanding),
    ...(createOpen ? [] : create.outstanding),
  ].sort((a, b) => a.at - b.at);

  return (
    <section className="delivery-screen" aria-label="Milestones">
      <Panel
        title="Milestones"
        actions={
          readOnly ? null : (
            <ActionButton
              action={project.data?.allowed_actions?.["milestone.create"]}
              onClick={() => setEditingId("new")}
            >
              New milestone
            </ActionButton>
          )
        }
      >
        <ScreenState
          state={milestones}
          empty="No milestones on this project."
          ready={(list: MilestoneList) =>
            list.items.length === 0 ? (
              <p className="support">No milestones on this project.</p>
            ) : (
              <ul className="delivery-cards">
                {list.items.map((milestone) => (
                  <li key={milestone.id}>
                    <MilestoneCard
                      milestone={milestone}
                      readOnly={readOnly}
                      pending={pending}
                      onEdit={() => setEditingId(milestone.id)}
                      onToggle={() => void toggle.submit(milestone)}
                      onDelete={() => void remove.submit(milestone)}
                    />
                  </li>
                ))}
              </ul>
            )
          }
        />
        {/* A retry is a write: the compact shell takes its control, and so does
            a refetch that withdraws the action behind the row it would re-send.
            One entry per milestone and operation, each naming its own card —
            the dialog's own writes report in the dialog while it is on screen,
            and here once it is not. See `outcomes`. */}
        <WriteNoticeList
          outcomes={outcomes}
          /* Every write this list serves, the create included: a request is
             out on this surface, so no Try again may start a second one. */
          pending={pending || create.pending}
          readOnly={readOnly}
        />
      </Panel>

      {/* Gated on the shell, not only on the launch button: a dialog opened at
          a desktop width keeps its Save control through a rotation otherwise.
          `dialogTarget` is that gate, named once above so the panel notice is
          excluded on exactly what is drawn here. */}
      <MilestoneDialog
        projectId={projectId}
        target={dialogTarget}
        createAction={createAction}
        create={create}
        readOnly={readOnly}
        // The list is where the edited row comes from, so the list's own read
        // answers both "is there still a refetch to wait for?" and "did it ever
        // come back?".
        refresh={draftRefresh(milestones)}
        onClose={() => setEditingId(null)}
        onPatch={(body, version) => {
          // The row may have been refused, deleted, or had this edit withdrawn
          // while the dialog was open.
          if (readOnly || !canEdit || row === null) return;
          // `version` is the draft's own, pinned when it opened — never `row`'s,
          // which a background refetch may have moved past these very fields.
          void patch.submit({ milestone: row, body, version });
        }}
        patchPending={patch.pending}
        patchError={patch.error}
        onPatchRetry={patch.canRetry ? patch.retry : undefined}
      />
    </section>
  );
}

function MilestoneCard({
  milestone, readOnly, pending, onEdit, onToggle, onDelete,
}: {
  milestone: Milestone;
  readOnly: boolean;
  pending: boolean;
  onEdit: () => void;
  onToggle: () => void;
  onDelete: () => void;
}) {
  const headingId = `milestone-${milestone.id}-title`;
  const { rollup } = milestone;
  return (
    <article className="delivery-card" aria-labelledby={headingId}>
      <header className="delivery-card__head">
        <h3 className="delivery-card__title" id={headingId}>{milestone.title}</h3>
        <span className={`chip ${milestone.status === "open" ? "chip--open" : "chip--ok"}`}>
          {milestone.status === "open" ? "Open" : "Closed"}
        </span>
      </header>
      {milestone.description ? <p className="delivery-card__description">{milestone.description}</p> : null}
      <p className="support">
        {rollup.accepted_task_count} of {rollup.committed_task_count} committed tasks accepted ·{" "}
        {rollup.accepted_weight} of {rollup.committed_weight} weight
        {milestone.due_date ? ` · due ${formatDate(milestone.due_date)}` : ""}
        {rollup.complete ? " · complete" : ""}
      </p>
      {readOnly ? null : (
        <div className="delivery-card__actions">
          <ActionButton action={milestone.allowed_actions?.["milestone.update"]} pending={pending} className="action action--quiet" onClick={onEdit}>
            Edit
          </ActionButton>
          <ActionButton action={milestone.allowed_actions?.["milestone.update"]} pending={pending} className="action action--quiet" onClick={onToggle}>
            {milestone.status === "open" ? "Close" : "Reopen"}
          </ActionButton>
          <ActionButton action={milestone.allowed_actions?.["milestone.delete"]} pending={pending} className="action action--quiet" onClick={onDelete}>
            Delete
          </ActionButton>
        </div>
      )}
    </article>
  );
}

/** One dialog for both create and edit: the same fields, two different writes. */
function MilestoneDialog({
  projectId, target, createAction, create, readOnly, refresh, onClose, onPatch, patchPending, patchError, onPatchRetry,
}: {
  projectId: number;
  target: Milestone | "new" | null;
  /** `milestone.create`, as the latest read left it — the `ActionState` itself
      rather than a boolean, because the write hook re-asks it as each request
      goes out. The caller already closes this dialog when the server withdraws
      it; the create and its retry are refused on the same fact, so a press that
      raced the refetch sends nothing. */
  createAction: ActionState | undefined;
  /** The create, owned by the screen so its outcome can be read on the panel
      once this dialog has closed on its own — see `ProjectMilestones`. */
  create: DeliveryWrite<MilestoneCreateBody, MilestoneOut>;
  /** The compact shell renders no write control, and a retry is a write. */
  readOnly: boolean;
  /** The milestone list read, as `draftRefresh()` — what bounds this wait. */
  refresh: DraftRefresh;
  onClose: () => void;
  /** `version` is the draft's pinned version, which is what `If-Match` names. */
  onPatch: (body: MilestonePatch, version: number | null) => void;
  patchPending: boolean;
  patchError: import("../../../lib/api").ApiError | null;
  /** `undefined` once the server stops offering the edit behind the intent. */
  onPatchRetry: (() => void) | undefined;
}) {
  const creating = target === "new";
  const existing = target !== null && target !== "new" ? target : null;

  /**
   * The draft, seeded from the row being edited and pinned to the version that
   * row was at — once per target, so a refetch under an open dialog throws away
   * neither what is being typed nor the version it was typed against.
   *
   * Before the pin, only the fields were seeded once: the version was read off
   * the live row as the request went out, so a tab switch (`revalidateFront`
   * refetches) advanced it under these fields and a Save answered `200 OK` over
   * somebody else's change where a 412 was the correct answer.
   */
  const draft = usePinnedDraft<MilestoneDraft, Milestone>({
    /**
     * Which *collection* a create is for, not merely "a create".
     *
     * `"new"` alone was the same identity on every project, and this dialog is
     * mounted for as long as the screen is while one screen serves every
     * `/projects/:projectId/milestones` — so a title typed on project 12, with
     * the dialog left open across a walk to 13, was still in the fields when
     * Create milestone was pressed, and `create.submit` posts to the
     * **current** `projectId`. Raphael's live check drove exactly that and read
     * the milestone back off the other project. Keyed on the project, the walk
     * re-seeds the draft empty, which is what `ProjectEditDialog` has always
     * done with the record's own fields — see `useReseedWhenRecordChanges` for
     * why this is a re-seed and not a close (G7 keeps the dialog open).
     *
     * An edit is keyed on the milestone row, which is unique across projects
     * and resolved out of *this* project's list, so it needs no second half.
     */
    identity: creating ? `new:${projectId}` : existing?.id ?? null,
    record: existing,
    seed: (row) => ({
      title: row?.title ?? "",
      description: row?.description ?? "",
      dueDate: row?.due_date ?? "",
    }),
    versionOf: (row) => row.version,
    /* Reopened straight after its own save, while the list refetch that save
       set off is still out, this dialog would pin the version that save
       replaced — and be refused with a 412 of its own making. A create guards
       nothing, so it has no floor to be behind. */
    floor: useVersionFloor(existing === null ? null : guardKeys.milestone(projectId, existing.id)),
    /* And only while there is a refetch to wait for, and only until it has
       taken too long: a floor this row never reaches must not leave the dialog
       loading for good. */
    refresh,
  });
  const { title, description, dueDate } = draft.fields;
  const set = (patch: Partial<MilestoneDraft>) => draft.setFields((prev) => ({ ...prev, ...patch }));

  const canCreate = isActionLive(createAction) && !readOnly;
  const pending = creating ? create.pending : patchPending;

  const submit = () => {
    // Nothing goes out while the draft waits for the row this app has already
    // moved past: there are no fields to send and no version to name.
    if (pending || draft.waiting) return;
    if (creating) {
      if (!canCreate) return;
      void create.submit({
        title: title.trim(),
        description: description.trim(),
        due_date: dueDate.trim() === "" ? null : dueDate.trim(),
        sort_order: 0,
      });
      return;
    }
    onPatch(
      {
        title: title.trim(),
        description: description.trim(),
        due_date: dueDate.trim() === "" ? null : dueDate.trim(),
      },
      draft.version,
    );
  };

  return (
    <Dialog
      open={target !== null}
      title={creating ? "New milestone" : "Edit milestone"}
      busy={pending}
      /* Cancel and Escape close the dialog; they do not answer the write.
       *
       * Both used to `create.reset()` first, which dropped the create's
       * outstanding outcome with it — so a create that failed and was then
       * cancelled said nothing anywhere, while the same create closed by the
       * compact breakpoint or by a withdrawal reported on the panel notice. A
       * 5xx leaves the outcome unknown, so that is a milestone that may exist
       * and nobody was told. The selection is what closes (`onClose`); the
       * outcome stays until it is answered, retried or navigated away from,
       * exactly like the card presses on the same panel. */
      onClose={() => { if (!pending) onClose(); }}
      footer={
        <>
          <button type="button" className="action action--quiet" aria-disabled={pending ? true : undefined} onClick={() => { if (!pending) onClose(); }}>
            Cancel
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={pending || draft.waiting ? true : undefined}
            onClick={submit}
          >
            {creating ? "Create milestone" : "Save milestone"}
          </button>
        </>
      }
    >
      <form className="delivery-form" onSubmit={(event) => { event.preventDefault(); submit(); }}>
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
            <label className="field-label" htmlFor="milestone-title">Title</label>
            <input id="milestone-title" className="field" value={title} readOnly={pending} onChange={(event) => set({ title: event.target.value })} />
            <label className="field-label" htmlFor="milestone-description">Description</label>
            <textarea id="milestone-description" className="field" rows={3} value={description} readOnly={pending} onChange={(event) => set({ description: event.target.value })} />
            <label className="field-label" htmlFor="milestone-due">Due date</label>
            <input id="milestone-due" className="field" type="date" value={dueDate} readOnly={pending} onChange={(event) => set({ dueDate: event.target.value })} />
          </>
        )}
        {/* The row moved while this draft was open. Reloading re-seeds these
            fields *and* re-pins the version, together — which is what makes a
            save possible again after the 412 a stale draft now gets. */}
        <DraftConflict
          behind={draft.behind}
          liveVersion={draft.liveVersion}
          onReload={draft.reload}
          pending={pending}
          readOnly={readOnly}
        />
        {/* One dialog, two writes and many rows: the held message-and-callback
            pair is this notice's own state, so it needs telling when the row —
            or the write — under it changes. */}
        <WriteNotice
          error={creating ? create.error : patchError}
          onRetry={creating ? (create.canRetry ? create.retry : undefined) : onPatchRetry}
          pending={pending}
          readOnly={readOnly}
          identity={`${projectId}:${creating ? "new" : existing?.id ?? "none"}`}
        />
      </form>
    </Dialog>
  );
}
