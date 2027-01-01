/**
 * Edit or archive a project — `PATCH /projects/{id}`.
 *
 * `If-Match` carries the version this draft **opened** on, not the one the live
 * record has reached since — see `shared/draft.tsx`. A 412 says somebody else
 * changed the row first: the panel says so and the reads are refetched, and
 * nothing this dialog holds is written over the newer record.
 *
 * Archiving is the same route (`status`), so it lives here rather than in a
 * second control with its own guard — one write, one version, one outcome.
 */
import { useRef } from "react";

import { deliveryApi, guardKeys, projectReadKeys, useDeliveryWrite, useVersionFloor } from "../../../lib/deliveryApi";
import type { ProjectDetail, ProjectOut, ProjectPatch } from "../../../lib/deliveryApi";
import { Dialog, DraftConflict, DraftWaiting, isActionLive, useMobileReadOnly, usePinnedDraft } from "../shared";
import type { DraftRefresh } from "../shared";
import { WriteNotice, WriteNoticeList } from "./parts";

/** What this dialog holds: the two fields `PATCH /projects/{id}` takes here. */
interface ProjectDraft {
  name: string;
  description: string;
}

export interface ProjectEditDialogProps {
  open: boolean;
  /** The live detail record the shell re-reads — `GET /projects/{id}`. The
   *  PATCH below answers the narrower `ProjectOut`, which is why the write's
   *  result type and this prop are not the same thing. */
  project: ProjectDetail;
  /** The project row's version, from its `ETag`. */
  version: number | null;
  /** The project read, as `draftRefresh()` — what bounds this draft's wait. */
  refresh: DraftRefresh;
  onClose: () => void;
}

export function ProjectEditDialog({ open, project, version, refresh, onClose }: ProjectEditDialogProps) {
  const readOnly = useMobileReadOnly();
  /* The project row's version comes from its `ETag`, which `ProjectDetail` does
     not carry — so the pin below reads it from the prop the shell holds, through
     a ref, exactly as it would read it off a record. */
  const versionRef = useRef(version);
  versionRef.current = version;

  /**
   * The draft, seeded and version-pinned when the dialog opens.
   *
   * The fields used to follow every refetch while `If-Match` read the live
   * `version`, which went wrong in both directions at once: a concurrent change
   * to the description threw away the name being typed, and a version bumped
   * with no change to either field authorized this form's values against a
   * record it had never seen — a `200 OK` where 412 was the right answer. Now
   * fields and version move together, and only on `reload()`.
   */
  const draft = usePinnedDraft<ProjectDraft, ProjectDetail>({
    identity: open ? project.id : null,
    record: open ? project : null,
    seed: (record) => ({ name: record?.name ?? "", description: record?.description ?? "" }),
    versionOf: () => versionRef.current,
    /* Reopened straight after its own save, while the refetch that save set off
       is still out, this dialog would pin the version that save replaced — and
       be refused with a 412 of its own making. It waits for the refetch. */
    floor: useVersionFloor(guardKeys.project(project.id)),
    /* And only for as long as there is a refetch to wait for, and only until it
       has taken too long: a floor this record never reaches must not leave the
       editor loading for good. */
    refresh,
  });
  const { name, description } = draft.fields;
  const set = (patch: Partial<ProjectDraft>) => draft.setFields((prev) => ({ ...prev, ...patch }));

  const patch = useDeliveryWrite<ProjectPatch, ProjectOut>({
    run: (body, ctx) =>
      // The draft's own version, pinned when it opened: these fields may only
      // replace the record they were read from.
      deliveryApi.patchProject(project.id, body, { ifMatch: draft.version, idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(project.id),
    projectId: project.id,
    /* The record this editor is editing. The workspace renders this dialog
       without a key, so a walk to an already-cached sibling re-renders it with
       the sibling's record rather than unmounting it — the same prop change the
       draft above pins its fields on, and the one that has to close the
       generation the previous project's notice and retry belonged to. */
    identity: { key: guardKeys.project(project.id), label: project.name },
    // `project` is the live record the shell re-reads, so this is the authority
    // as the last refetch left it — a manager demoted mid-edit loses the write
    // and its retry together, not just the buttons.
    authority: () => project.allowed_actions?.["project.update"],
    // The project row — the same object this draft's `If-Match` names, so the
    // version this save creates is the floor the next draft opens above.
    guards: () => guardKeys.project(project.id),
    /* The workspace unmounts this dialog at the compact breakpoint; declared
       here anyway so the refusal belongs to the write rather than to a parent
       remembering to take the dialog away. */
    blocked: readOnly,
    onSuccess: () => onClose(),
  });

  const archived = project.status === "archived";
  /**
   * `project.update`, as the latest read left it — both controls below write
   * through that one action, so both read it.
   *
   * `project` is the live record the shell re-reads, not a snapshot, so a
   * refetch that demotes the visitor mid-edit is seen here on the next render.
   * The shell closes this dialog on the same fact; these handlers refuse on it
   * so a press that raced the refetch cannot get a PATCH out either.
   */
  const authorized = isActionLive(project.allowed_actions?.["project.update"]);
  /* `draft.waiting`: a save of this visitor's own has moved the record and the
     refetch has not answered yet, so there is no version for `If-Match` to name
     — and archiving is this same guarded write, not a press of its own. */
  const blocked = patch.pending || !authorized || draft.waiting;

  return (
    <>
    <Dialog
      open={open}
      title="Edit project"
      busy={patch.pending}
      /* Closing is not an answer to the save.
       *
       * This used to `patch.reset()` first, which dropped the outstanding
       * outcome along with the error — so Escape or the backdrop, the only two
       * dismissals this dialog has, erased a failure the panel notice below was
       * built to carry. A 5xx leaves the outcome *unknown*: the PATCH may well
       * have landed, and the person who pressed it had been told nothing. The
       * identity does not move when the dialog closes (same project), so the
       * hook does not route the answer to the shell either; the sentence had
       * nowhere left to go. Nothing is in flight here — the handler refuses
       * while `pending` — so there is no generation that needs closing. */
      onClose={() => { if (!patch.pending) onClose(); }}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={patch.pending || draft.waiting ? true : undefined}
            onClick={() => { if (!blocked) void patch.submit({ status: archived ? "active" : "archived" }); }}
          >
            {archived ? "Restore project" : "Archive project"}
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={patch.pending || draft.waiting ? true : undefined}
            onClick={() => { if (!blocked) void patch.submit({ name: name.trim(), description: description.trim() }); }}
          >
            Save changes
          </button>
        </>
      }
    >
      <form className="delivery-form" onSubmit={(event) => event.preventDefault()}>
        {/* Fields and version are one fact about one moment, and in this window
            there is no moment: a save of this visitor's own has moved the record
            and the refetch has not answered yet, so the dialog says so rather
            than offering the values that save replaced. */}
        <DraftWaiting
          waiting={draft.waiting}
          stalled={draft.stalled}
          onRetry={refresh.retry}
        />
        {draft.waiting ? null : (
          <>
            <label className="field-label" htmlFor="project-name">Project name</label>
            <input
              id="project-name"
              className="field"
              value={name}
              readOnly={patch.pending}
              onChange={(event) => set({ name: event.target.value })}
            />
            <label className="field-label" htmlFor="project-description">Project description</label>
            <textarea
              id="project-description"
              className="field"
              rows={3}
              value={description}
              readOnly={patch.pending}
              onChange={(event) => set({ description: event.target.value })}
            />
          </>
        )}
        {/* The short name is not editable: no field on the patch accepts it. */}
        <p className="support">Short name: {project.slug}</p>
        {/* The record moved while this draft was open. Reloading re-seeds these
            fields *and* re-pins the version, together — which is what makes a
            save possible again after the 412 a stale draft now gets. */}
        <DraftConflict
          behind={draft.behind}
          liveVersion={draft.liveVersion}
          onReload={draft.reload}
          pending={patch.pending}
          readOnly={readOnly}
        />
        {/* The notice's own half of the identity change. The hook drops its
            `error` when the workspace re-renders this unkeyed dialog on a cached
            sibling, but the held message-and-callback pair is this component's
            state and no caller can reach it — so a Try again *in flight* on
            project 41 carried 41's sentence, and a button that re-sends 41's
            `PATCH` under 41's key, into 42's editor. */}
        <WriteNotice
          error={patch.error}
          onRetry={patch.canRetry ? patch.retry : undefined}
          pending={patch.pending}
          identity={`project:${project.id}`}
        />
      </form>
    </Dialog>
    {/* Where the patch's outcome lives once this dialog has closed on its own.
        The workspace keeps this component mounted and drives `open`, closing
        it on the compact breakpoint and on a refetch that withdraws
        `project.update` — the one a failed save's own refetch is most likely
        to bring back. Closing leaves the hook's identity unchanged (same
        project), so the failure is not routed to the shell's outlived notice
        either; it was filed and drawn nowhere. The shared panel list, always
        mounted and out of flow while empty, carries it while the dialog is
        not actually on screen. */}
    <WriteNoticeList
      outcomes={open ? [] : patch.outstanding}
      pending={patch.pending}
      readOnly={readOnly}
    />
    </>
  );
}
