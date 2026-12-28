/**
 * Edit or archive a project — `PATCH /projects/{id}`.
 *
 * `If-Match` carries the project version the screen is holding. A 412 says
 * somebody else changed the row first: the panel says so and the reads are
 * refetched, and nothing this dialog holds is written over the newer record.
 *
 * Archiving is the same route (`status`), so it lives here rather than in a
 * second control with its own guard — one write, one version, one outcome.
 */
import { useEffect, useState } from "react";

import { deliveryApi, projectReadKeys, useDeliveryWrite } from "../../../lib/deliveryApi";
import type { ProjectDetail, ProjectOut, ProjectPatch } from "../../../lib/deliveryApi";
import { Dialog, isActionLive, useMobileReadOnly } from "../shared";
import { WriteNotice } from "./parts";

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
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description);
  const readOnly = useMobileReadOnly();

  // A refetch after someone else's change reloads the record under the dialog;
  // the fields follow it rather than keeping a value the server has moved past.
  useEffect(() => {
    if (!open) return;
    setName(project.name);
    setDescription(project.description);
  }, [open, project.name, project.description]);

  const patch = useDeliveryWrite<ProjectPatch, ProjectOut>({
    run: (body, ctx) =>
      deliveryApi.patchProject(project.id, body, { ifMatch: version, idempotencyKey: ctx.idempotencyKey }),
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
          onChange={(event) => setName(event.target.value)}
        />
        <label className="field-label" htmlFor="project-description">Project description</label>
        <textarea
          id="project-description"
          className="field"
          rows={3}
          value={description}
          readOnly={patch.pending}
          onChange={(event) => setDescription(event.target.value)}
        />
        {/* The short name is not editable: no field on the patch accepts it. */}
        <p className="support">Short name: {project.slug}</p>
        <WriteNotice
          error={patch.error}
          onRetry={patch.canRetry ? patch.retry : undefined}
          pending={patch.pending}
        />
      </form>
    </Dialog>
  );
}
