/**
 * One document and its revision history — `GET …/documents/{id}` and
 * `GET …/documents/{id}/revisions` (plan §5.3).
 *
 * The history is the point of this screen, and it is the server's order:
 * **newest first** (`revision_no DESC, id DESC`), paginated, metadata only —
 * content never travels on a list read. Each entry shows what was stored, who
 * put it there, its note, its digest, where it was restored from, and its
 * decision with that decision's own note. Nothing is rolled up into a single
 * "status": a decision is about one revision (§3.5), and supersession is
 * derived from `is_latest`, never stored.
 *
 * The four writes this screen owns — a new revision, a decision, a restore, and
 * archive/unarchive — all take `If-Match` on the **document's** `version` and
 * `Idempotency-Key`, exactly as §5.3 lists them; the decision and restore
 * dialogs read that version live on every render rather than pinning it, because
 * they hold no copy of a server field and a second press after a 412 has to be
 * able to get through.
 *
 * At ≤ 860 px: list, history, approval state and a single-revision download
 * only (§5.8, D10). No inline preview anywhere (§15, Spec-only).
 */
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import NotFoundPage from "../../../routes/NotFoundPage";
import { useCrumbTitle } from "../../../app/crumbTitles";
import {
  deliveryKeys,
  guardKeys,
  isActionLive,
  projectReadKeys,
  useDeliveryWrite,
  useVersionFloor,
} from "../../../lib/deliveryApi";
import type { WriteTarget } from "../../../lib/deliveryApi";
import {
  documentsApi,
  readLimits,
  useDocumentRevisions,
  useProjectDocument,
} from "../../../lib/documentsApi";
import type {
  DocumentOnly,
  DocumentRead,
  DocumentWithApproval,
  DocumentWithRevision,
  RevisionList,
  RevisionRead,
} from "../../../lib/documentTypes";
import { formatTimestamp } from "../../w3/primitives";
import {
  ActionButton,
  DraftWaiting,
  Pagination,
  countLabel,
  draftRefresh,
  useClearWhenWithdrawn,
  useCloseWhenReadOnly,
  useLastValidPage,
  useMobileReadOnly,
  useSupersededWait,
} from "../shared";
import { Panel, ScreenState, WriteNotice, WriteNoticeList } from "../project/parts";
import { DecisionDialog, RestoreDialog, UploadDialog } from "./dialogs";
import {
  DOWNLOAD_FAILURE_MESSAGE,
  documentMessage,
  documentReadMessage,
  documentReadsStale,
  documentReasonText,
  documentRefusalConceals,
  isExplainedReason,
} from "./errors";
import { ApprovalLine, ArchivedChip, DecisionChip, Fact, Sha256, StoredFile } from "./parts";
import { useAttachment } from "./useAttachment";
import type { AttachmentTarget } from "./useAttachment";
import "./documents.css";

/** One page of history. `limit` is 1–100 with 50 the default (§5.0). */
const HISTORY_PAGE = 20;

export interface DocumentRecordProps {
  projectId: number;
  documentId: number;
}

type DialogTarget =
  | { kind: "revision" }
  | { kind: "decision"; revision: RevisionRead; decision: "approved" | "rejected" }
  | { kind: "restore"; revision: RevisionRead }
  | null;

export function DocumentRecord({ projectId, documentId }: DocumentRecordProps) {
  const [historyOffset, setHistoryOffset] = useState(0);
  const historyParams = useMemo(
    () => ({ limit: HISTORY_PAGE, offset: historyOffset }),
    [historyOffset],
  );
  const document = useProjectDocument(projectId, documentId);
  const revisions = useDocumentRevisions(projectId, documentId, historyParams);
  const limits = readLimits(document.meta);
  const readOnly = useMobileReadOnly();
  const [dialog, setDialog] = useState<DialogTarget>(null);
  useCloseWhenReadOnly(readOnly, () => setDialog(null));
  useLastValidPage({
    offset: historyOffset,
    limit: HISTORY_PAGE,
    total: revisions.data?.total,
    onOffsetChange: setHistoryOffset,
  });
  // The trail names the document, not its id, while this record is open.
  useCrumbTitle(`/projects/${projectId}/documents/${documentId}`, document.data?.title);

  const record = document.data;
  /**
   * The version every write on this screen guards (§10's CAS).
   *
   * The `ETag` is the authority and the body's `version` is the fallback for a
   * proxy that strips it — the same rule the workspace shell uses for the
   * project row.
   */
  const version = document.version ?? record?.version ?? null;

  /**
   * The record this app holds is behind a write it landed itself.
   *
   * No draft is involved — this screen has no edit form, because §5.3 has no
   * route that replaces a field — but every write here names `If-Match` off the
   * live record, so the window between a landed write and its refetch is exactly
   * where a press would send the validator that write replaced. While it is
   * open the write controls are withheld and the wait is stated; it ends the
   * three ways `useSupersededWait` documents.
   */
  const wait = useSupersededWait({
    record: record ?? null,
    floor: useVersionFloor(guardKeys.document(projectId, documentId)),
    versionOf: (row: DocumentRead) => row.version,
    refresh: draftRefresh(document),
  });
  /** Nothing is sent, and no write control is drawn, while that wait is on. */
  const held = readOnly || wait.waiting;

  /** The revision as the latest history read holds it, by id. */
  const liveRevision = (revisionId: number) =>
    revisions.data?.items.find((item) => item.id === revisionId);

  /**
   * The action behind the open dialog, re-read from the live record on every
   * render — and whether the server is still offering it.
   *
   * `useDeliveryWrite` refuses the request on the same question as it goes out,
   * which is what stops a withdrawn action from being *performed*; this is what
   * stops it from being **drawn**. Every control on this tab comes from
   * `allowed_actions` and nothing else (§5.2, §6), and a confirmation still
   * offering "Record approval" after a refetch decided the revision is a control
   * drawn from authority the server has taken back — keyboard-reachable, and
   * answering a press with a refusal the person had no way to see coming.
   *
   * The effect below is what clears the *state*: without it the dialog would be
   * closed while `dialog` still named it, and the next refetch to offer the
   * action again would silently reopen it.
   */
  const dialogAction =
    dialog === null
      ? null
      : dialog.kind === "revision"
        ? record?.allowed_actions?.["document.upload_revision"]
        : dialog.kind === "decision"
          ? liveRevision(dialog.revision.id)?.allowed_actions?.[
              dialog.decision === "approved" ? "revision.approve" : "revision.reject"
            ]
          : liveRevision(dialog.revision.id)?.allowed_actions?.["revision.restore"];
  const offered = dialog === null || isActionLive(dialogAction);
  /* The shared form of that rule — see `useClearWhenWithdrawn`, which is this
     effect named so every other write surface in the area states it the same
     way instead of each remembering its own. */
  useClearWhenWithdrawn(offered, () => setDialog(null));
  /**
   * Is each dialog actually on screen? The same expression each is drawn with,
   * named once so the panel notices are excluded on exactly that.
   *
   * Not `dialog !== null`: that is the *selection*, and there are two windows
   * in which it is set while nothing is drawn — the render between a withdrawal
   * and the effect above clearing it, and the whole of `wait.waiting`, where a
   * landed write of this screen's own (an archive pressed beside an open
   * decision) holds every dialog shut until the record catches up. A notice
   * excluded on the selection was silent for both, and the second one lasts as
   * long as the refetch does.
   */
  const uploadOpen = dialog?.kind === "revision" && !held && offered;
  const decisionOpen = dialog?.kind === "decision" && !held && offered;
  const restoreOpen = dialog?.kind === "restore" && !held && offered;

  /**
   * The record every write on this screen is about, named as the header names
   * it — the §11 copy table supplies the sentence, this supplies the record.
   *
   * One component serves every `/projects/:projectId/documents/:documentId`, so
   * a move between two records is a prop change, not a remount; the write hook
   * closes its generation on this, which is what used to be four `reset()`
   * calls below that a fifth write would have had to remember.
   */
  const target: WriteTarget = {
    key: guardKeys.document(projectId, documentId),
    label: record?.title ?? `Document ${documentId}`,
  };

  /**
   * A decision and a restore are about one **revision**, so that is part of
   * their target too — the document alone is only half of it.
   *
   * The audit's repro: reject revision 3, have the dialog close (the compact
   * breakpoint closes it, and so does a refusal that withdraws the very action
   * it refused), then open the same operation on revision 4. Revision 4's dialog
   * inherited 3's sentence and, while 3's action stayed live, 3's Try again.
   *
   * `null` between two selections is read as *unchanged*, which is what keeps
   * the withdrawal case honest: the refusal that closed its own dialog still has
   * its explanation on the panel notice below.
   *
   * **Which decision** is part of that selection, not a detail of it. Approve
   * and Reject are two opposite requests about one revision through one hook, so
   * a key naming only the revision read a move from one to the other as no move
   * at all: fail Approve r3, have the dialog close (the compact breakpoint, or a
   * refusal that withdraws the very action it refused), then open Reject on that
   * same r3 — and Reject's dialog inherited Approve's sentence over a Try again
   * that re-sent `{decision: "approved"}`. The press recorded the opposite of
   * what it said. With the decision in the key that switch is a new episode: the
   * retained intent stops being offered, and the sentence it was filed under goes
   * with the generation it belonged to.
   */
  const revisionTarget = (kind: "decision" | "restore"): WriteTarget => ({
    key: [
      ...guardKeys.document(projectId, documentId),
      "revision",
      dialog?.kind === kind ? dialog.revision.id : null,
      // A restore has one shape, so this member is always `null` there — read as
      // unchanged, so it never opens an episode of its own.
      kind === "decision" && dialog?.kind === "decision" ? dialog.decision : null,
    ],
    label:
      dialog?.kind === kind
        ? `${record?.title ?? `Document ${documentId}`} revision ${dialog.revision.revision_no}`
        : target.label,
  });

  /**
   * Does this answer still belong to the dialog that is open?
   *
   * Every write on this screen closes the *same* dialog on success, and that
   * dialog serves three operations — so "my request landed" is not on its own a
   * licence to close whatever is on screen now. The generation answers it
   * wherever the key can see the move (revision 3's decision to revision 4's),
   * but `null` between two selections is read as unchanged on purpose, so it
   * cannot see a move from one *kind* to another: an upload left hanging, the
   * compact breakpoint closing its dialog, the window widened and a decision
   * opened on revision 4 — the upload lands and takes that confirmation with it.
   *
   * Asked here rather than keyed into `identity`, because the key is also what
   * holds the sentence: making every kind of dialog a new episode would clear a
   * refusal's own explanation off the panel notice the moment the person opened
   * something else. This closes the dialog only when it is still the one the
   * request was pressed in, and keeps everything else exactly as it was.
   */
  const stillOpenOn = (kind: "revision" | "decision" | "restore", revisionId?: number) =>
    dialog !== null && dialog.kind === kind && (dialog.kind === "revision" || dialog.revision.id === revisionId);

  const upload = useDeliveryWrite<{ file: File; note: string }, DocumentWithRevision>({
    run: (body, ctx) =>
      documentsApi.uploadRevision(projectId, documentId, body, {
        ifMatch: version,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    authority: () => record?.allowed_actions?.["document.upload_revision"],
    guards: () => guardKeys.document(projectId, documentId),
    blocked: held,
    identity: target,
    // The same §11 table this screen's notices are drawn from, for the notice
    // raised on whatever screen a failure that outlived this one lands on.
    describe: documentMessage,
    staleAfter: documentReadsStale,
    conceals: documentRefusalConceals,
    /* Only the dialog this upload was pressed in — see `stillOpenOn`. Its key
       is the document, which cannot see a move to a decision or a restore. */
    onSuccess: () => { if (stillOpenOn("revision")) setDialog(null); },
  });

  const decide = useDeliveryWrite<
    { revision: RevisionRead; decision: "approved" | "rejected"; note: string },
    DocumentWithApproval
  >({
    run: ({ revision, decision, note }, ctx) =>
      documentsApi.decide(
        projectId,
        documentId,
        revision.id,
        { decision, note },
        { ifMatch: version, idempotencyKey: ctx.idempotencyKey },
      ),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    authority: ({ revision, decision }) =>
      liveRevision(revision.id)?.allowed_actions?.[decision === "approved" ? "revision.approve" : "revision.reject"],
    guards: () => guardKeys.document(projectId, documentId),
    blocked: held,
    identity: revisionTarget("decision"),
    // The same §11 table this screen's notices are drawn from, for the notice
    // raised on whatever screen a failure that outlived this one lands on.
    describe: documentMessage,
    staleAfter: documentReadsStale,
    conceals: documentRefusalConceals,
    /* The dialog may have moved to another kind on the same revision, which the
       key reads as unchanged — see `stillOpenOn`. */
    onSuccess: (_result, { revision }) => { if (stillOpenOn("decision", revision.id)) setDialog(null); },
  });

  const restore = useDeliveryWrite<{ revision: RevisionRead; note: string }, DocumentWithRevision>({
    run: ({ revision, note }, ctx) =>
      documentsApi.restore(
        projectId,
        documentId,
        revision.id,
        { note },
        { ifMatch: version, idempotencyKey: ctx.idempotencyKey },
      ),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    authority: ({ revision }) => liveRevision(revision.id)?.allowed_actions?.["revision.restore"],
    guards: () => guardKeys.document(projectId, documentId),
    blocked: held,
    identity: revisionTarget("restore"),
    // The same §11 table this screen's notices are drawn from, for the notice
    // raised on whatever screen a failure that outlived this one lands on.
    describe: documentMessage,
    staleAfter: documentReadsStale,
    conceals: documentRefusalConceals,
    /* As the decision above: this dialog serves three operations and the key
       sees a move only within one of them — see `stillOpenOn`. */
    onSuccess: (_result, { revision }) => { if (stillOpenOn("restore", revision.id)) setDialog(null); },
  });

  const archive = useDeliveryWrite<{ archived: boolean }, DocumentOnly>({
    run: ({ archived }, ctx) =>
      (archived ? documentsApi.unarchive : documentsApi.archive)(projectId, documentId, {
        ifMatch: version,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    authority: ({ archived }) =>
      record?.allowed_actions?.[archived ? "document.unarchive" : "document.archive"],
    guards: () => guardKeys.document(projectId, documentId),
    blocked: held,
    identity: target,
    // The same §11 table this screen's notices are drawn from, for the notice
    // raised on whatever screen a failure that outlived this one lands on.
    describe: documentMessage,
    staleAfter: documentReadsStale,
    conceals: documentRefusalConceals,
  });

  /**
   * What each download subject means in *this* render (§5.7, §8) — see
   * `DocumentsList`, where the same resolver carries the same reason: a retry
   * reads the live revision, the live action and the live viewport, not the
   * render its press was drawn in.
   */
  const resolveAttachment = (subject: string): AttachmentTarget | null => {
    if (subject === "export:document") {
      return {
        fetch: () => documentsApi.exportDocument(projectId, documentId),
        readKey: deliveryKeys.documentExport(projectId, documentId),
        authority: () => document.data?.allowed_actions?.["document.export"],
        blocked: readOnly,
      };
    }
    const match = /^revision:(\d+)$/.exec(subject);
    if (match) {
      const revision = liveRevision(Number(match[1]));
      if (!revision) return null;
      return {
        fetch: () => documentsApi.revisionContent(projectId, documentId, revision),
        readKey: deliveryKeys.revisionContent(projectId, documentId, revision.id),
        authority: () => liveRevision(revision.id)?.allowed_actions?.["revision.download"],
      };
    }
    return null;
  };
  const attachment = useAttachment(projectId, resolveAttachment);

  /**
   * The record this screen's open dialog and held messages belong to.
   *
   * One component serves every `/projects/:projectId/documents/:documentId`, so
   * moving between two records is a **prop change, not a remount**: an upload
   * dialog holding a file chosen for document 41 stayed open across a navigation
   * to 42 and sent that file to 42 under 42's own `If-Match`, and a held
   * message's Try again — which re-sends the request the error is about — would
   * have gone to the new record too. A dialog is about the record it was opened
   * on; so is every sentence about a request.
   *
   * Adjusted during the render that first sees the new id (React's documented
   * "adjust state while rendering" — no effect, so nothing is drawn from the old
   * record against the new one) rather than afterwards.
   *
   * The four writes used to be reset here too. They answer for themselves now:
   * each one is given this record as its `identity`, and the hook opens a new
   * generation when that changes, so a fifth write cannot be added without one.
   * What is left here is what only this screen knows — the open dialog and the
   * file chosen for it.
   */
  const openId = `${projectId}/${documentId}`;
  const [openedOn, setOpenedOn] = useState(openId);
  if (openedOn !== openId) {
    setOpenedOn(openId);
    setDialog(null);
    attachment.reset();
  }

  // A refused document is indistinguishable from a missing one by contract
  // (§1.2), so the page is the generic not-found, decided before anything else.
  if (document.denied) return <NotFoundPage />;

  const archived = record?.archived_at !== null && record?.archived_at !== undefined;

  return (
    <section className="delivery-screen docs-record" aria-label="Document record">
      <p className="support docs-record__back">
        <Link to={`/projects/${projectId}/documents`}>← All documents</Link>
      </p>
      <Panel
        title={record?.title ?? "Document"}
        actions={
          readOnly || !record ? null : (
            <>
              <ActionButton
                action={record.allowed_actions?.["document.upload_revision"]}
                pending={upload.pending}
                onClick={() => setDialog({ kind: "revision" })}
              >
                Upload new revision
              </ActionButton>
              <ActionButton
                action={record.allowed_actions?.["document.export"]}
                className="action action--quiet"
                pending={attachment.pendingSubject === "export:document"}
                onClick={() => void attachment.start("export:document")}
              >
                Export document (ZIP)
              </ActionButton>
              {wait.waiting ? null : (
                <ActionButton
                  action={record.allowed_actions?.[archived ? "document.unarchive" : "document.archive"]}
                  className="action action--quiet"
                  pending={archive.pending}
                  onClick={() => void archive.submit({ archived })}
                >
                  {archived ? "Unarchive" : "Archive"}
                </ActionButton>
              )}
            </>
          )
        }
      >
        <ScreenState
          state={document}
          empty="That document is not available."
          /* §11's table as the answer to a *read* — see `documentReadMessage`.
             This panel is what told a reader whose record read was dropped that
             it was "not known whether this change was saved" (W6-I4). */
          describe={documentReadMessage}
          ready={(data: DocumentRead) => (
            <>
              <div className="d-chips docs-record__chips">
                <DecisionChip decision={data.latest_decision} revisionNo={data.latest_revision_no} />
                <ArchivedChip archivedAt={data.archived_at} />
              </div>
              <dl className="delivery-facts docs-record__facts">
                <Fact label="Latest revision">
                  r{data.latest_revision_no} of {data.revision_count}
                </Fact>
                <Fact label="History">
                  {countLabel(data.revision_count, "revision")} · {data.approvals_total} decided
                </Fact>
                <Fact label="Latest file">
                  <StoredFile revision={data.latest_revision} />
                </Fact>
                <Fact label="Added by">
                  {data.created_by.display_name} · {formatTimestamp(data.created_at)}
                </Fact>
                <Fact label="Updated">{formatTimestamp(data.updated_at)}</Fact>
                <Fact label="Record version">{data.version}</Fact>
              </dl>
            </>
          )}
        />

        <DraftWaiting waiting={wait.waiting} stalled={wait.stalled} onRetry={() => document.refetch()} />

        {/* `identity` is the other half of the reset above: the held sentence
            and the callback behind its Try again are this component's own
            state, so the screen cannot clear them from out here. */}
        <WriteNotice
          error={archive.error}
          onRetry={archive.canRetry ? archive.retry : undefined}
          pending={archive.pending}
          readOnly={readOnly}
          identity={openId}
          describe={documentMessage}
        />
        {/* Read-only is per *subject* here: the compact shell keeps a
            single-revision download and draws no export control at all
            (§5.8, D10), and an action the server has withdrawn is drawn
            nowhere, so the notice follows the held subject rather than the
            screen — a blanket `false` left an export's Try again focusable at
            860 px for as long as its own retry was in flight. */}
        <WriteNotice
          error={attachment.error}
          onRetry={attachment.canRetry ? attachment.retry : undefined}
          pending={attachment.pending}
          readOnly={attachment.retryBlocked}
          identity={openId}
          /* A download and an export are **reads** (`useAttachment`), so this
             notice says what could not be fetched and nothing about a change. */
          describe={(error) => documentReadMessage(error, DOWNLOAD_FAILURE_MESSAGE)}
        />
        {/* A refusal can withdraw the very action it refused — a 409
            `REVISION_ALREADY_DECIDED` is answered, the reads it left stale are
            re-asked, and the refetch comes back with `revision.approve` gone, so
            the dialog that carried the explanation closes. The sentence is what
            happened, so it stays, on the record the dialog was opened from.

            One notice per write path, each with its own held retry (a retry is
            the same request once more, so the callback cannot be another
            write's), and each shown only while the dialog that shows that same
            write is not actually on screen: while it is, the message belongs in
            it, and rendering both would say it twice. The gate is what is
            *drawn* (`uploadOpen` and its siblings), not the selection — see
            there for the two windows in which the two differ.

            Drawn from `outstanding` rather than from `error`, so each one
            **names** what did not land. A bare `WriteNotice` renders no subject
            line, and on this screen that was not harmless: a decision is about
            one revision, and approving r3 and approving r1 are two different
            presses through one hook. `revisionTarget` already resolves the name
            as the request goes out — "Statement of work revision 3" — so the
            sentence carries it rather than leaving the reader to guess from
            whichever dialog they last had open. */}
        <WriteNoticeList
          outcomes={uploadOpen ? [] : upload.outstanding}
          pending={upload.pending}
          readOnly={readOnly}
          describe={documentMessage}
        />
        <WriteNoticeList
          outcomes={decisionOpen ? [] : decide.outstanding}
          pending={decide.pending}
          readOnly={readOnly}
          describe={documentMessage}
        />
        <WriteNoticeList
          outcomes={restoreOpen ? [] : restore.outstanding}
          pending={restore.pending}
          readOnly={readOnly}
          describe={documentMessage}
        />
      </Panel>

      <Panel title="Revision history">
        <p className="support">Newest first. A revision is never replaced or deleted — a change is a new revision.</p>
        <ScreenState
          state={revisions}
          empty="No revisions to show."
          /* The history is a read of its own, refused on its own — see
             `documentReadMessage`. */
          describe={documentReadMessage}
          ready={(list: RevisionList) => (
            <ul className="docs-history">
              {list.items.map((revision) => (
                <RevisionEntry
                  key={revision.id}
                  revision={revision}
                  /* The revision a restore names, resolved to its number where
                     this page holds it — `restored_from_revision_id` is an id,
                     and printing an id as if it were a revision number would be
                     a different claim. */
                  restoredFromNo={
                    revision.restored_from_revision_id === null
                      ? null
                      : list.items.find((item) => item.id === revision.restored_from_revision_id)?.revision_no ?? null
                  }
                  readOnly={readOnly}
                  held={held}
                  downloadingSubject={attachment.pendingSubject}
                  pending={decide.pending || restore.pending}
                  onDownload={() => void attachment.start(`revision:${revision.id}`)}
                  onDecide={(decision) => setDialog({ kind: "decision", revision, decision })}
                  onRestore={() => setDialog({ kind: "restore", revision })}
                />
              ))}
            </ul>
          )}
        />
        <Pagination
          label="Revision history"
          offset={historyOffset}
          limit={HISTORY_PAGE}
          total={revisions.data?.total}
          onOffsetChange={setHistoryOffset}
          busy={revisions.isLoading}
        />
      </Panel>

      <UploadDialog
        open={uploadOpen}
        /* The record this dialog's file and note are for — see
           `DialogRecordProps`. The same value the writes take as their
           `identity` and this screen re-seeds on. */
        identity={openId}
        mode="revision"
        documentTitle={record?.title}
        limits={limits}
        pending={upload.pending}
        error={upload.error}
        onRetry={upload.canRetry ? upload.retry : undefined}
        readOnly={readOnly}
        waiting={wait.waiting}
        /* Closing is not an answer to the write — the three handlers below used
           to `reset()` theirs first, which dropped the outstanding outcome with
           the error, so a failure that was then cancelled said nothing anywhere
           while the same failure closed by a withdrawal reported on the panel
           notices above. §11's "the document was busy" is an *unknown*
           outcome. Clearing the dialog leaves the identity's revision member
           `null`, read as unchanged, so the sentence keeps its name; opening
           the next revision's dialog is what ends it (G11). */
        onClose={() => setDialog(null)}
        onSubmit={({ file, note }) => void upload.submit({ file, note })}
      />

      <DecisionDialog
        open={decisionOpen}
        identity={openId}
        decision={dialog?.kind === "decision" ? dialog.decision : "approved"}
        revisionNo={dialog?.kind === "decision" ? dialog.revision.revision_no : 0}
        maxNoteBytes={limits?.max_note_bytes ?? null}
        pending={decide.pending}
        error={decide.error}
        onRetry={decide.canRetry ? decide.retry : undefined}
        readOnly={readOnly}
        waiting={wait.waiting}
        onClose={() => setDialog(null)}
        onSubmit={(note) => {
          if (dialog?.kind !== "decision") return;
          void decide.submit({ revision: dialog.revision, decision: dialog.decision, note });
        }}
      />

      <RestoreDialog
        open={restoreOpen}
        identity={openId}
        revisionNo={dialog?.kind === "restore" ? dialog.revision.revision_no : 0}
        nextRevisionNo={(record?.latest_revision_no ?? 0) + 1}
        maxNoteBytes={limits?.max_note_bytes ?? null}
        pending={restore.pending}
        error={restore.error}
        onRetry={restore.canRetry ? restore.retry : undefined}
        readOnly={readOnly}
        waiting={wait.waiting}
        onClose={() => setDialog(null)}
        onSubmit={(note) => {
          if (dialog?.kind !== "restore") return;
          void restore.submit({ revision: dialog.revision, note });
        }}
      />
    </section>
  );
}

/* -------------------------------------------------------------------------- */
/* One revision                                                                */
/* -------------------------------------------------------------------------- */

function RevisionEntry({
  revision,
  restoredFromNo,
  readOnly,
  held,
  downloadingSubject,
  pending,
  onDownload,
  onDecide,
  onRestore,
}: {
  revision: RevisionRead;
  restoredFromNo: number | null;
  readOnly: boolean;
  /** No write control is drawn while the record is behind this app's own write. */
  held: boolean;
  downloadingSubject: string | null;
  pending: boolean;
  onDownload: () => void;
  onDecide: (decision: "approved" | "rejected") => void;
  onRestore: () => void;
}) {
  const restoreAction = revision.allowed_actions?.["revision.restore"];
  /**
   * The refusals worth saying out loud, as one line each.
   *
   * `resolveAction` hides an `eligible: false` control whose reason is not in
   * its own explained set, and that set is W5's — none of plan §5.2's documents
   * reasons is in it. For most of them hiding is right, because the screen says
   * the same thing beside the control (a superseded revision is visibly not the
   * latest, a decided one shows its decision). The three in `EXPLAINED_REASONS`
   * are the ones that name something the person can *do*, and
   * `SELF_APPROVAL_FORBIDDEN` is the clearest case: with it unexplained, a
   * manager looking at their own upload simply finds no Approve button and no
   * reason anywhere on the screen.
   */
  const explained = (
    [
      ["revision.approve", "Approve"],
      ["revision.reject", "Reject"],
      ["revision.restore", "Restore"],
    ] as const
  ).flatMap(([key, label]) => {
    const state = revision.allowed_actions?.[key];
    if (!state || state.authorized !== true || state.eligible !== false) return [];
    if (!isExplainedReason(state.reason)) return [];
    return [{ key, label, text: documentReasonText(state.reason) }];
  });
  return (
    <li className={revision.restored_from_revision_id === null ? "docs-revision" : "docs-revision docs-revision--restored"}>
      <div className="docs-revision__head">
        <span className="docs-revision__no">r{revision.revision_no}</span>
        <span className="d-chips">
          {revision.is_latest ? <span className="chip chip--ok">Latest</span> : null}
          {revision.approval === null ? (
            <span className="chip">Awaiting decision</span>
          ) : (
            <span className={`chip ${revision.approval.decision === "approved" ? "chip--ok" : "chip--err"}`}>
              {revision.approval.decision === "approved" ? "Approved" : "Rejected"}
            </span>
          )}
          {revision.restored_from_revision_id === null ? null : (
            <span className="chip">
              {restoredFromNo === null
                ? `Restored from revision #${revision.restored_from_revision_id}`
                : `Restored from r${restoredFromNo}`}
            </span>
          )}
        </span>
      </div>
      <p className="docs-revision__meta support">
        <StoredFile revision={revision} />
        <span>
          {revision.created_by.display_name} · {formatTimestamp(revision.created_at)}
        </span>
      </p>
      {revision.note === "" ? null : <p className="docs-revision__note">{revision.note}</p>}
      {revision.approval === null ? null : <ApprovalLine approval={revision.approval} />}
      <Sha256 value={revision.sha256} />
      <div className="d-actions docs-revision__actions">
        <ActionButton
          action={revision.allowed_actions?.["revision.download"]}
          className="action action--quiet"
          pending={downloadingSubject === `revision:${revision.id}`}
          onClick={onDownload}
        >
          Download
        </ActionButton>
        {readOnly || held ? null : (
          <>
            <ActionButton
              action={revision.allowed_actions?.["revision.approve"]}
              pending={pending}
              onClick={() => onDecide("approved")}
            >
              Approve
            </ActionButton>
            <ActionButton
              action={revision.allowed_actions?.["revision.reject"]}
              className="action action--quiet"
              pending={pending}
              onClick={() => onDecide("rejected")}
            >
              Reject
            </ActionButton>
            <ActionButton
              action={restoreAction}
              className="action action--quiet"
              pending={pending}
              onClick={onRestore}
            >
              Restore this revision
            </ActionButton>
            {/* `allowed_actions.reason` is worth showing only where the person
                can act on it: a capacity refusal and a self-approval refusal
                each name something to do about it, while "this revision is
                already the latest" is restating the Latest chip two lines up
                (§5.2 precedence). */}
            {explained.map((entry) => (
              <span key={entry.key} className="support docs-revision__reason">
                {entry.label}: {entry.text}
              </span>
            ))}
          </>
        )}
      </div>
    </li>
  );
}
