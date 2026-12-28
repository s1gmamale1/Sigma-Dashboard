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
import type { ProjectDetail, ProjectPatch } from "../../../lib/deliveryApi";
import { Dialog } from "../shared";
import { WriteNotice } from "./parts";

export interface ProjectEditDialogProps {
  open: boolean;
  project: ProjectDetail;
  /** The project row's version, from its `ETag`. */
  version: number | null;
  onClose: () => void;
}

export function ProjectEditDialog({ open, project, version, onClose }: ProjectEditDialogProps) {
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description);

  // A refetch after someone else's change reloads the record under the dialog;
  // the fields follow it rather than keeping a value the server has moved past.
  useEffect(() => {
    if (!open) return;
    setName(project.name);
    setDescription(project.description);
  }, [open, project.name, project.description]);

  const patch = useDeliveryWrite<ProjectPatch, ProjectDetail>({
    run: (body, ctx) =>
      deliveryApi.patchProject(project.id, body, { ifMatch: version, idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(project.id),
    projectId: project.id,
    onSuccess: () => onClose(),
  });

  const archived = project.status === "archived";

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
            onClick={() => { if (!patch.pending) void patch.submit({ status: archived ? "active" : "archived" }); }}
          >
            {archived ? "Restore project" : "Archive project"}
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={patch.pending ? true : undefined}
            onClick={() => { if (!patch.pending) void patch.submit({ name: name.trim(), description: description.trim() }); }}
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
        <WriteNotice error={patch.error} onRetry={patch.retry} pending={patch.pending} />
      </form>
    </Dialog>
  );
}
