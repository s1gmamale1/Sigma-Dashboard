/**
 * The three documents dialogs: upload (a new document or a new revision),
 * decision (approve or reject) and restore.
 *
 * None of them is a *draft*. `usePinnedDraft` exists because an edit form holds
 * a copy of a server field, and fields and `If-Match` have to be one fact about
 * one moment — but plan §5.3 has no route that replaces a document field (there
 * is no `PATCH`), so every dialog here holds only new text and new bytes.
 * Exactly like the W5 Accept and Reopen dialogs, they therefore read the live
 * version on every render, which is what lets a second press after a 412 get
 * through. What the record screen *does* keep from the draft machinery is the
 * version floor: see `useSupersededWait` there.
 *
 * Client-side pre-checks come from the limits the API itself published
 * (`meta.limits`, §5.0) and nothing else — a number this app chose would be a
 * rule it does not own. Where `meta` is absent or malformed the checks switch
 * off and the server's refusal, with its exact `details`, is the whole answer
 * (§11). The server stays the authority either way: every check below is
 * repeated there.
 */
import { useEffect, useRef, useState } from "react";

import type { ApiError } from "../../../lib/api";
import { isDeclaredMediaType, noteByteLength, normalizeMediaType } from "../../../lib/documentsApi";
import { DECLARED_MEDIA_TYPES } from "../../../lib/documentTypes";
import type { DocumentDecision, DocumentLimits } from "../../../lib/documentTypes";
import { Dialog, useReseedWhenRecordChanges } from "../shared";
import { WriteNotice } from "../project/parts";
import { documentMessage } from "./errors";

/* -------------------------------------------------------------------------- */
/* Which record a dialog is for                                                 */
/* -------------------------------------------------------------------------- */

/**
 * The record this dialog's contents are about — `` `${projectId}` `` for the
 * collection's create, `` `${projectId}/${documentId}` `` for a record's.
 *
 * Both documents screens already drop their open dialog during the render that
 * first sees a new id, so `open` goes false and the effects below clear the
 * fields. This is the same fact said where the fields live, so a dialog that one
 * day stays open across the walk — which is what every other create dialog in
 * the area now does, and what G7 pins for the milestone one — cannot carry a
 * title, a note or a chosen file onto another project's record. See
 * `useReseedWhenRecordChanges`.
 */
export interface DialogRecordProps {
  identity: string;
}

/* -------------------------------------------------------------------------- */
/* Shared field plumbing                                                       */
/* -------------------------------------------------------------------------- */

/**
 * A `note`, with the cap the server published.
 *
 * The cap is in **bytes of UTF-8**, not characters (§11), so the counter
 * measures bytes: a 700-character Cyrillic note is over a 1,000-byte cap and a
 * character counter would call it half full. `maxLength` is deliberately *not*
 * set on the textarea — it counts UTF-16 units, which is a third unit again,
 * and silently truncating what somebody typed is worse than telling them.
 */
function NoteField({
  id,
  label,
  value,
  onChange,
  maxBytes,
  readOnly,
  required = false,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  maxBytes: number | null;
  readOnly: boolean;
  required?: boolean;
}) {
  const used = noteByteLength(value);
  const over = maxBytes !== null && used > maxBytes;
  return (
    <>
      <label className="field-label" htmlFor={id}>
        {label}
        {required ? " (required)" : null}
      </label>
      <textarea
        id={id}
        className="field"
        rows={3}
        value={value}
        readOnly={readOnly}
        aria-describedby={`${id}-count`}
        onChange={(event) => onChange(event.target.value)}
      />
      <p className="support" id={`${id}-count`}>
        {maxBytes === null
          ? `${used.toLocaleString("en-US")} bytes`
          : `${used.toLocaleString("en-US")} of ${maxBytes.toLocaleString("en-US")} bytes`}
        {over ? " — too long to send." : null}
      </p>
    </>
  );
}

/* -------------------------------------------------------------------------- */
/* Upload — a new document, or a new revision of one                           */
/* -------------------------------------------------------------------------- */

export interface UploadDialogProps extends DialogRecordProps {
  open: boolean;
  /** A create takes a `title`; a new revision takes the multipart minus it. */
  mode: "create" | "revision";
  /** The document a new revision is going on, for the dialog's description. */
  documentTitle?: string;
  /** `meta.limits` as the last read published it, or `null`. */
  limits: DocumentLimits | null;
  pending: boolean;
  error: ApiError | null;
  onRetry: (() => void | Promise<unknown>) | undefined;
  /** The compact shell renders no write control, and a retry is a write. */
  readOnly: boolean;
  /** The record has moved under this screen; nothing may be sent yet. */
  waiting?: boolean;
  onClose: () => void;
  onSubmit: (body: { file: File; title?: string; note: string }) => void;
}

export function UploadDialog({
  open,
  identity,
  mode,
  documentTitle,
  limits,
  pending,
  error,
  onRetry,
  readOnly,
  waiting = false,
  onClose,
  onSubmit,
}: UploadDialogProps) {
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [note, setNote] = useState("");
  const input = useRef<HTMLInputElement | null>(null);

  // A dialog that reopens holding the last attempt's file would upload it again
  // on a press meant for a new one. Cleared on open, not on close, so a failed
  // attempt is still readable while the notice explains it.
  useEffect(() => {
    if (!open) return;
    setFile(null);
    setTitle("");
    setNote("");
    if (input.current) input.current.value = "";
  }, [open]);
  /* And when the record under the dialog changes, which `open` does not see —
     a render-phase re-seed, so no press can land between the new record and the
     old record's file. The input element's own value is a DOM write and cannot
     be made here; the submit is gated on `file`, which this clears. */
  useReseedWhenRecordChanges(identity, () => {
    setFile(null);
    setTitle("");
    setNote("");
  });

  const declared = file === null ? null : normalizeMediaType(file.type);
  /**
   * The three pre-checks, each from a number the server published.
   *
   * A browser reports no media type at all for some files (`file.type === ""`),
   * and that is **not** a refusal here: the server reads the part's own
   * `Content-Type` and answers 415 with the list it accepts, which is a better
   * answer than this app guessing from an extension it has no mapping for.
   */
  const unsupported = declared !== null && declared !== "" && !isDeclaredMediaType(declared);
  const typeLimit = declared !== null && isDeclaredMediaType(declared) ? limits?.limits[declared] ?? null : null;
  const tooLarge = file !== null && typeLimit !== null && file.size > typeLimit.max_bytes;
  const titleMax = limits?.max_title_length ?? null;
  /**
   * §11 counts the title in **characters**, so this does too: `.length` is
   * UTF-16 code units, which reads 101 emoji as 202 and refuses a title well
   * inside the contract before anything is sent.
   */
  const titleLength = [...title.trim()].length;
  const titleOver = titleMax !== null && titleLength > titleMax;
  const noteOver = limits !== null && noteByteLength(note) > limits.max_note_bytes;
  const titleMissing = mode === "create" && title.trim() === "";

  const blocked =
    pending || waiting || readOnly || file === null || unsupported || tooLarge || titleOver || noteOver || titleMissing;

  const submit = () => {
    if (blocked || file === null) return;
    onSubmit({ file, ...(mode === "create" ? { title: title.trim() } : {}), note });
  };

  return (
    <Dialog
      open={open}
      title={mode === "create" ? "New document" : "Upload new revision"}
      description={
        mode === "create"
          ? "The file becomes revision 1. Revisions are never replaced or deleted — a change is a new revision."
          : documentTitle
            ? `A new revision of “${documentTitle}”. The existing revisions stay exactly as they are.`
            : undefined
      }
      busy={pending}
      onClose={() => {
        if (!pending) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={pending ? true : undefined}
            onClick={() => {
              if (!pending) onClose();
            }}
          >
            Cancel
          </button>
          <button type="button" className="action" aria-disabled={blocked ? true : undefined} onClick={submit}>
            {mode === "create" ? "Create document" : "Upload revision"}
          </button>
        </>
      }
    >
      <form
        className="delivery-form"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {mode === "create" ? (
          <>
            <label className="field-label" htmlFor="document-title">
              Title
            </label>
            <input
              id="document-title"
              className="field"
              value={title}
              readOnly={pending}
              aria-describedby="document-title-hint"
              onChange={(event) => setTitle(event.target.value)}
            />
            <p className="support" id="document-title-hint">
              {titleMax === null
                ? "A short name for this document."
                : `${titleLength} of ${titleMax} characters.`}
              {titleOver ? " Too long to send." : null}
            </p>
          </>
        ) : null}

        <label className="field-label" htmlFor="document-file">
          File
        </label>
        <input
          id="document-file"
          className="field docs-file-input"
          type="file"
          ref={input}
          disabled={pending}
          aria-describedby="document-file-hint"
          onChange={(event) => setFile(event.target.files?.[0] ?? null)}
        />
        <p className="support" id="document-file-hint">
          {/* The six **declared** types of §4.1, which is what a client
              validates what it is about to send against — not the four stored
              ones. Images are re-encoded as PNG on the way in (§4.3). */}
          Accepted: {DECLARED_MEDIA_TYPES.join(", ")}.
          {limits === null
            ? " The server states the size limit for each type when it refuses one."
            : ` Up to ${limits.limits["text/plain"]?.max_bytes.toLocaleString("en-US") ?? "—"} bytes for text, ${
                limits.limits["image/png"]?.max_bytes.toLocaleString("en-US") ?? "—"
              } bytes for an image and ${
                limits.limits["application/pdf"]?.max_bytes.toLocaleString("en-US") ?? "—"
              } bytes for a PDF.`}
        </p>
        {/* Each of these is the *client's* reading of a limit the server
            published, said before a 20 MiB upload goes out and is refused.
            Every one of them is enforced again server-side. */}
        <div className="delivery-notice" role="status" data-empty={unsupported || tooLarge ? undefined : "true"}>
          {unsupported ? (
            <p className="delivery-notice__message">
              This project does not accept {declared} files, so this one will be refused.
            </p>
          ) : null}
          {tooLarge && typeLimit !== null ? (
            <p className="delivery-notice__message">
              That file is {file?.size.toLocaleString("en-US")} bytes, over the{" "}
              {typeLimit.max_bytes.toLocaleString("en-US")}-byte limit the server published for {declared}.
            </p>
          ) : null}
        </div>

        <NoteField
          id="document-note"
          label="Note"
          value={note}
          onChange={setNote}
          maxBytes={limits?.max_note_bytes ?? null}
          readOnly={pending}
        />

        <WriteNotice
          error={error}
          onRetry={onRetry}
          pending={pending}
          readOnly={readOnly}
          describe={documentMessage}
        />
      </form>
    </Dialog>
  );
}

/* -------------------------------------------------------------------------- */
/* Decision — approve or reject one revision                                   */
/* -------------------------------------------------------------------------- */

export interface DecisionDialogProps extends DialogRecordProps {
  open: boolean;
  decision: DocumentDecision;
  revisionNo: number;
  /** `max_note_bytes` as the API published it, or `null`. */
  maxNoteBytes: number | null;
  pending: boolean;
  error: ApiError | null;
  onRetry: (() => void | Promise<unknown>) | undefined;
  readOnly: boolean;
  waiting?: boolean;
  onClose: () => void;
  onSubmit: (note: string) => void;
}

/**
 * A decision is about **one revision** and is not reversible (§3.5, D2) — the
 * dialog says both, because a person pressing Reject has no undo and a reversal
 * is a whole new revision.
 *
 * `note` is required for a rejection (§3.5: non-empty at the API level) and
 * optional for an approval.
 */
export function DecisionDialog({
  open,
  identity,
  decision,
  revisionNo,
  maxNoteBytes,
  pending,
  error,
  onRetry,
  readOnly,
  waiting = false,
  onClose,
  onSubmit,
}: DecisionDialogProps) {
  const [note, setNote] = useState("");
  useEffect(() => {
    if (open) setNote("");
  }, [open, decision, revisionNo]);
  /* And when the document under the dialog changes — see `DialogRecordProps`. */
  useReseedWhenRecordChanges(identity, () => setNote(""));

  const over = maxNoteBytes !== null && noteByteLength(note) > maxNoteBytes;
  const missing = decision === "rejected" && note.trim() === "";
  const blocked = pending || waiting || readOnly || over || missing;

  return (
    <Dialog
      open={open}
      title={decision === "approved" ? `Approve r${revisionNo}` : `Reject r${revisionNo}`}
      description="A decision is recorded against this one revision and cannot be reversed. To change it, upload a new revision and decide on that one."
      busy={pending}
      onClose={() => {
        if (!pending) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={pending ? true : undefined}
            onClick={() => {
              if (!pending) onClose();
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            className={decision === "approved" ? "action" : "action action--quiet"}
            aria-disabled={blocked ? true : undefined}
            onClick={() => {
              if (!blocked) onSubmit(note);
            }}
          >
            {decision === "approved" ? "Record approval" : "Record rejection"}
          </button>
        </>
      }
    >
      <form
        className="delivery-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (!blocked) onSubmit(note);
        }}
      >
        <NoteField
          id="decision-note"
          label="Note"
          value={note}
          onChange={setNote}
          maxBytes={maxNoteBytes}
          readOnly={pending}
          required={decision === "rejected"}
        />
        {missing ? (
          <p className="support">A rejection has to say why — the note is stored with the decision.</p>
        ) : null}
        <WriteNotice
          error={error}
          onRetry={onRetry}
          pending={pending}
          readOnly={readOnly}
          describe={documentMessage}
        />
      </form>
    </Dialog>
  );
}

/* -------------------------------------------------------------------------- */
/* Restore — copy an earlier revision forward                                  */
/* -------------------------------------------------------------------------- */

export interface RestoreDialogProps extends DialogRecordProps {
  open: boolean;
  revisionNo: number;
  nextRevisionNo: number;
  maxNoteBytes: number | null;
  pending: boolean;
  error: ApiError | null;
  onRetry: (() => void | Promise<unknown>) | undefined;
  readOnly: boolean;
  waiting?: boolean;
  onClose: () => void;
  onSubmit: (note: string) => void;
}

/**
 * Restore adds a **new** revision carrying the named revision's bytes (§5.6);
 * nothing is rewound and the history is untouched — which the description says,
 * because "restore" in most applications means the opposite.
 */
export function RestoreDialog({
  open,
  identity,
  revisionNo,
  nextRevisionNo,
  maxNoteBytes,
  pending,
  error,
  onRetry,
  readOnly,
  waiting = false,
  onClose,
  onSubmit,
}: RestoreDialogProps) {
  const [note, setNote] = useState("");
  useEffect(() => {
    if (open) setNote("");
  }, [open, revisionNo]);
  /* And when the document under the dialog changes — see `DialogRecordProps`. */
  useReseedWhenRecordChanges(identity, () => setNote(""));

  const over = maxNoteBytes !== null && noteByteLength(note) > maxNoteBytes;
  const blocked = pending || waiting || readOnly || over;

  return (
    <Dialog
      open={open}
      title={`Restore r${revisionNo}`}
      description={`This adds r${nextRevisionNo} carrying r${revisionNo}'s file. Nothing in the history changes: r${revisionNo} stays where it is, with its own decision.`}
      busy={pending}
      onClose={() => {
        if (!pending) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={pending ? true : undefined}
            onClick={() => {
              if (!pending) onClose();
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={blocked ? true : undefined}
            onClick={() => {
              if (!blocked) onSubmit(note);
            }}
          >
            Restore as r{nextRevisionNo}
          </button>
        </>
      }
    >
      <form
        className="delivery-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (!blocked) onSubmit(note);
        }}
      >
        <NoteField
          id="restore-note"
          label="Note"
          value={note}
          onChange={setNote}
          maxBytes={maxNoteBytes}
          readOnly={pending}
        />
        <WriteNotice
          error={error}
          onRetry={onRetry}
          pending={pending}
          readOnly={readOnly}
          describe={documentMessage}
        />
      </form>
    </Dialog>
  );
}
