/**
 * Create a project — `POST /projects`.
 *
 * The one create that carries an `Idempotency-Key` and **no** `If-Match`: there
 * is no project row to guard yet. A retry after a timeout re-sends the same key,
 * so a project that did land replays its receipt instead of being created twice.
 *
 * The slug is typed, not derived: the server owns uniqueness (`SLUG_TAKEN`), and
 * a slug quietly rewritten from the name is a value the person never agreed to.
 */
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { deliveryApi, deliveryKeys, useDeliveryWrite } from "../../../lib/deliveryApi";
import type { ActionState, ProjectCreate, ProjectOut } from "../../../lib/deliveryApi";
import { Dialog, isActionLive, useMobileReadOnly } from "../shared";
import { WriteNotice, WriteNoticeList } from "./parts";

export interface CreateProjectDialogProps {
  open: boolean;
  /**
   * `project.create` from the live list read.
   *
   * The portfolio closes this dialog when the server withdraws it; the handlers
   * here refuse on the same fact, so a press that raced the refetch sends
   * nothing. An absent action fails closed, which is also the authority rule.
   */
  action: ActionState | undefined;
  onClose: () => void;
}

export function CreateProjectDialog({ open, action, onClose }: CreateProjectDialogProps) {
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [description, setDescription] = useState("");
  const readOnly = useMobileReadOnly();

  const create = useDeliveryWrite<ProjectCreate, ProjectOut>({
    run: (body, ctx) => deliveryApi.createProject(body, { idempotencyKey: ctx.idempotencyKey }),
    // The create response carries no `allowed_actions`, so the list is re-read
    // rather than patched from it.
    invalidate: () => [deliveryKeys.projects()],
    /* The portfolio itself: a create has no row yet, and there is no second
       collection this dialog could be re-pointed at, so this identity never
       changes — which is the honest answer rather than a missing one. */
    identity: { key: deliveryKeys.projects(), label: "New project" },
    // `project.create` from the live list read the portfolio re-reads on every
    // render: the create and its retry are refused the moment the server stops
    // offering it, not only when the portfolio gets round to closing this.
    authority: () => action,
    // A create guards nothing: there is no project row yet.
    guards: () => null,
    /* The portfolio unmounts this dialog at the compact breakpoint, where the
       projects screens are read-only, so this gate is never the one a person
       meets. It is declared anyway: every write in the area answers the same
       two questions, and a surface whose refusal depends on a parent
       remembering to unmount it is a surface the next caller can get wrong. */
    blocked: readOnly,
    onSuccess: (result) => {
      onClose();
      setName("");
      setSlug("");
      setDescription("");
      // A project a person just created is the one they want to be in.
      if (typeof result.data?.id === "number") navigate(`/projects/${result.data.id}`);
    },
  });

  const authorized = isActionLive(action);

  const submit = () => {
    if (create.pending || !authorized) return;
    void create.submit({ name: name.trim(), slug: slug.trim(), description: description.trim() });
  };

  return (
    <>
    <Dialog
      open={open}
      title="New project"
      description="The short name appears in links and cannot be changed later."
      busy={create.pending}
      /* Cancel and Escape close the dialog; they do not answer the create.
       *
       * Both used to `create.reset()` first, which dropped the outstanding
       * outcome with the error — so a create that failed and was then cancelled
       * said nothing anywhere, while the same create closed by the compact
       * breakpoint or by a withdrawn `project.create` reported on the panel
       * notice below. A 5xx leaves the outcome unknown, and an unknown create
       * is the one answer a person most needs: the project may exist. The
       * fields are kept too — they always were, since nothing clears them short
       * of a create that landed — so re-opening shows the same draft under the
       * same explanation. */
      onClose={() => { if (!create.pending) onClose(); }}
      footer={
        <>
          <button type="button" className="action action--quiet" aria-disabled={create.pending ? true : undefined} onClick={() => { if (!create.pending) onClose(); }}>
            Cancel
          </button>
          <button type="button" className="action" aria-disabled={create.pending ? true : undefined} onClick={submit}>
            Create project
          </button>
        </>
      }
    >
      <form
        className="delivery-form"
        onSubmit={(event) => { event.preventDefault(); submit(); }}
      >
        <label className="field-label" htmlFor="create-project-name">Name</label>
        <input
          id="create-project-name"
          className="field"
          value={name}
          readOnly={create.pending}
          onChange={(event) => setName(event.target.value)}
        />
        <label className="field-label" htmlFor="create-project-slug">Short name</label>
        <input
          id="create-project-slug"
          className="field"
          value={slug}
          readOnly={create.pending}
          onChange={(event) => setSlug(event.target.value)}
        />
        <label className="field-label" htmlFor="create-project-description">Description</label>
        <textarea
          id="create-project-description"
          className="field"
          rows={3}
          value={description}
          readOnly={create.pending}
          onChange={(event) => setDescription(event.target.value)}
        />
        <WriteNotice
          error={create.error}
          onRetry={create.canRetry ? create.retry : undefined}
          pending={create.pending}
        />
      </form>
    </Dialog>
    {/* Where the create's outcome lives once this dialog has closed on its
        own. The portfolio keeps this component mounted and drives `open`, and
        it closes the dialog on things that are not the person reading the
        sentence — the compact breakpoint, and a refetch that withdraws
        `project.create`, which a failed create's own refetch is the one most
        likely to bring back. The hook is this component's, so only this
        component can hand the failure to a notice that is still drawn: the
        shared panel list, always mounted and out of flow while empty, with
        the outcomes only while the dialog is not actually on screen. */}
    <WriteNoticeList
      outcomes={open ? [] : create.outstanding}
      pending={create.pending}
      readOnly={readOnly}
    />
    </>
  );
}
