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

import { deliveryApi, projectReadKeys, useDeliveryWrite } from "../../../lib/deliveryApi";
import type { ProjectDetail, ProjectOut, ProjectPatch } from "../../../lib/deliveryApi";
import { Dialog, DraftConflict, isActionLive, useMobileReadOnly, usePinnedDraft } from "../shared";
import { WriteNotice } from "./parts";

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
  onClose: () => void;
}

export function ProjectEditDialog({ open, project, version, onClose }: ProjectEditDialogProps) {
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
    // `project` is the live record the shell re-reads, so this is the authority
    // as the last refetch left it — a manager demoted mid-edit loses the write
    // and its retry together, not just the buttons.
    authority: () => project.allowed_actions?.["project.update"],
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
  const blocked = patch.pending || !authorized;

  return (
    <Dialog
      open={open}
      title="Edit project"
      busy={patch.pending}
      onClose={() => { if (!patch.pending) { patch.reset(); onClose(); } }}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={patch.pending ? true : undefined}
            onClick={() => { if (!blocked) void patch.submit({ status: archived ? "active" : "archived" }); }}
          >
            {archived ? "Restore project" : "Archive project"}
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={patch.pending ? true : undefined}
            onClick={() => { if (!blocked) void patch.submit({ name: name.trim(), description: description.trim() }); }}
          >
            Save changes
          </button>
        </>
      }
    >
      <form className="delivery-form" onSubmit={(event) => event.preventDefault()}>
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
        <WriteNotice
          error={patch.error}
          onRetry={patch.canRetry ? patch.retry : undefined}
          pending={patch.pending}
        />
      </form>
    </Dialog>
  );
}
