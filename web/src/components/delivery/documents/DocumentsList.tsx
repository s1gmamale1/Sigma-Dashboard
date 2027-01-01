/**
 * The Documents tab — `GET /projects/{id}/documents` (plan §5.3).
 *
 * One dense table of the project's documents, each row a title that opens the
 * record, the stored file, where its history stands and what the latest
 * revision's decision is. Every control on it is rendered from the server's own
 * `allowed_actions` — `document.create` and `documents.export` off the
 * collection, `document.archive`/`unarchive`/`export` off the row, and
 * `revision.download` off the row's `latest_revision` — and never from a role
 * (§5.2, §6).
 *
 * Writes carry the headers §5.3 fixes and nothing else: a create takes
 * `Idempotency-Key` and **no** `If-Match` (§1.4), archive and unarchive take
 * `If-Match` on the document's own `version` with the key optional. Every write
 * refetches the project's reads afterwards, because a write body carries no
 * `allowed_actions` (§5.0).
 *
 * At ≤ 860 px this screen is read-only (§5.8, D10): the list, the approval state
 * and a single-revision download, with upload, archive, unarchive and both
 * exports rendering no control at all — not hidden with CSS, which would leave
 * them in the tab order.
 */
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import {
  deliveryKeys,
  guardKeys,
  isActionLive,
  projectReadKeys,
  useDeliveryWrite,
  useVersionFloor,
} from "../../../lib/deliveryApi";
import type { WriteTarget } from "../../../lib/deliveryApi";
import { documentsApi, readLimits, useProjectDocuments } from "../../../lib/documentsApi";
import type {
  DocumentList,
  DocumentOrder,
  DocumentRead,
  DocumentWithRevision,
  DocumentOnly,
} from "../../../lib/documentTypes";
import { formatTimestamp } from "../../w3/primitives";
import {
  ActionButton,
  DraftWaiting,
  Pagination,
  countLabel,
  draftRefresh,
  rowLabel,
  useClearWhenWithdrawn,
  useCloseWhenReadOnly,
  useLastValidPage,
  useMobileReadOnly,
  useSupersededWait,
} from "../shared";
import { Panel, ScreenState, WriteNotice, WriteNoticeList } from "../project/parts";
import { UploadDialog } from "./dialogs";
import {
  DOWNLOAD_FAILURE_MESSAGE,
  documentMessage,
  documentReadMessage,
  documentReadsStale,
  documentRefusalConceals,
} from "./errors";
import { ArchivedChip, DecisionChip, StoredFile, historyText, latestRevisionText } from "./parts";
import { useAttachment } from "./useAttachment";
import type { AttachmentTarget } from "./useAttachment";
import "./documents.css";

/** `limit` 1–100, default 50 (§5.0). 25 is this screen's page. */
const PAGE = 25;

const ORDERS: { value: DocumentOrder; label: string }[] = [
  { value: "-updated_at", label: "Recently updated" },
  { value: "title", label: "Title" },
  { value: "created_at", label: "Oldest first" },
];

export interface ProjectDocumentsProps {
  projectId: number;
}

export function ProjectDocuments({ projectId }: ProjectDocumentsProps) {
  const [offset, setOffset] = useState(0);
  const [order, setOrder] = useState<DocumentOrder>("-updated_at");
  const [includeArchived, setIncludeArchived] = useState(false);
  const params = useMemo(
    () => ({ limit: PAGE, offset, order, include_archived: includeArchived }),
    [offset, order, includeArchived],
  );
  const documents = useProjectDocuments(projectId, params);
  /* `meta.limits` (§5.0) travels on this read and the detail read only. A
     `meta` that is absent or malformed reads as `null`, which switches the
     client pre-checks off rather than inventing a limit. */
  const limits = readLimits(documents.meta);
  const readOnly = useMobileReadOnly();
  const [creating, setCreating] = useState(false);
  useCloseWhenReadOnly(readOnly, () => setCreating(false));
  useLastValidPage({ offset, limit: PAGE, total: documents.data?.total, onOffsetChange: setOffset });

  const rows = documents.data?.items;
  const liveRow = (documentId: number) => rows?.find((item) => item.id === documentId);

  /**
   * Is the server still offering the create this dialog was opened on?
   *
   * The write hook asks the same question as the request goes out, which stops a
   * withdrawn action from being *performed*. This is what stops it from being
   * **drawn**: every control on this tab comes from `allowed_actions` and nothing
   * else (§5.2, §6), so a refetch that withdraws `document.create` takes the
   * confirmation with it, exactly as it takes the button that opened it. The
   * effect clears the state as well as the render, or the next refetch to offer
   * the action again would silently reopen the dialog.
   */
  const offered = !creating || isActionLive(documents.data?.allowed_actions?.["document.create"]);
  /* The shared form of that rule — `useClearWhenWithdrawn` is this effect,
     named, so the other eight write surfaces in the area cannot each forget it
     and the predicate's shape ("nothing selected, or the action is live") is
     written once. */
  useClearWhenWithdrawn(offered, () => setCreating(false));
  /**
   * Is the create dialog actually on screen? The same expression it is drawn
   * with, named once so the panel notice below is excluded on exactly that and
   * not on `creating` — the selection, which the effect above clears a render
   * after the dialog has already gone.
   */
  const createOpen = creating && !readOnly && offered;

  /**
   * The row this screen last wrote to, and whether the list has caught up.
   *
   * A landed archive bumps `version` and is *invalidated*, not patched, so for
   * the length of the refetch this row reads one version behind the server — and
   * a second press in that window would send the validator its own write
   * replaced and collect a 412 nobody else caused. One id at a time, because one
   * press at a time is what a person makes, and `useVersionFloor` is a hook that
   * cannot be called per row.
   */
  const [acting, setActing] = useState<number | null>(null);
  const actingRow = acting === null ? null : liveRow(acting) ?? null;
  const wait = useSupersededWait({
    record: actingRow,
    floor: useVersionFloor(acting === null ? null : guardKeys.document(projectId, acting)),
    versionOf: (row: DocumentRead) => row.version,
    refresh: draftRefresh(documents),
  });
  /** Is this row's own state still the one the server answered with? */
  const settled = (documentId: number) => !(wait.waiting && acting === documentId);

  /**
   * The record both writes are about: this project's document collection,
   * named as the workspace names the project.
   *
   * One component serves every `/projects/:projectId/documents`, so a walk to
   * another project is a prop change rather than a remount — the create dialog
   * holding a chosen file stayed open across one, and its submit read the new
   * project's id. The write hook closes its generation on this now, which is
   * what the two `reset()` calls below used to do by hand.
   *
   * The label is the kind and the id rather than the project's name: this
   * screen does not read the project record, and adding a read of it only for a
   * label would hand every documents test a second query — and a refused one
   * would conceal this tab's own reads. `Project 12` is at least true, which is
   * the same answer the shell's breadcrumb trail gives for a record it cannot
   * name yet.
   */
  /* Named separately from `target` so a per-row label can build on it: a
     `WriteTarget`'s own `label` is the union of a string and a function of the
     variables, which is not a string a row name may be appended to. */
  const targetName = `Project ${projectId}`;
  const target: WriteTarget = {
    key: guardKeys.project(projectId),
    label: targetName,
  };

  const create = useDeliveryWrite<{ file: File; title?: string; note: string }, DocumentWithRevision>({
    // A create takes the key and **no** `If-Match`: there is no row yet for a
    // validator to name (§1.4, §10).
    run: (body, ctx) => documentsApi.createDocument(projectId, body, { idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    authority: () => documents.data?.allowed_actions?.["document.create"],
    guards: () => null,
    identity: target,
    // The same §11 table this screen's notices are drawn from, for the notice
    // raised on whatever screen a failure that outlived this one lands on.
    describe: documentMessage,
    staleAfter: documentReadsStale,
    conceals: documentRefusalConceals,
    blocked: readOnly,
    onSuccess: () => setCreating(false),
  });

  const archive = useDeliveryWrite<{ document: DocumentRead; archived: boolean }, DocumentOnly>({
    run: ({ document, archived }, ctx) =>
      (archived ? documentsApi.unarchive : documentsApi.archive)(projectId, document.id, {
        // The press acts on the version this row is showing (§10's CAS).
        ifMatch: document.version,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    authority: ({ document, archived }) =>
      liveRow(document.id)?.allowed_actions?.[archived ? "document.unarchive" : "document.archive"],
    guards: ({ document }) => guardKeys.document(projectId, document.id),
    /* The key is the project — nothing on this screen selects the row being
       archived, the press *is* the selection — but the name is resolved as the
       request goes out, so a failure reported once the person has moved on says
       which document it was about rather than only which project. */
    identity: { key: target.key, label: ({ document }) => rowLabel(targetName, document.title) },
    // The same §11 table this screen's notices are drawn from, for the notice
    // raised on whatever screen a failure that outlived this one lands on.
    describe: documentMessage,
    staleAfter: documentReadsStale,
    conceals: documentRefusalConceals,
    blocked: readOnly,
  });

  /**
   * What each download subject means in *this* render (§5.7, §8).
   *
   * Rebuilt every render on purpose: the viewport, the live row and its
   * `allowed_actions` are all read here, so a retry after a refetch — or after
   * the window narrowed past 860 px, where this screen renders no export at all
   * — is refused on what is true now rather than on what the press was drawn
   * from. A subject with no row left to name resolves to `null`.
   */
  const resolveAttachment = (subject: string): AttachmentTarget | null => {
    if (subject === "export:project") {
      return {
        fetch: () => documentsApi.exportProject(projectId),
        readKey: deliveryKeys.projectExport(projectId),
        authority: () => documents.data?.allowed_actions?.["documents.export"],
        blocked: readOnly,
      };
    }
    const exported = /^export:document:(\d+)$/.exec(subject);
    if (exported) {
      const id = Number(exported[1]);
      if (!liveRow(id)) return null;
      return {
        fetch: () => documentsApi.exportDocument(projectId, id),
        readKey: deliveryKeys.documentExport(projectId, id),
        authority: () => liveRow(id)?.allowed_actions?.["document.export"],
        blocked: readOnly,
      };
    }
    const revision = /^revision:(\d+)$/.exec(subject);
    if (revision) {
      const id = Number(revision[1]);
      // A row is named here by the revision it is showing: that is the one this
      // list can download, and a new revision replaces the subject rather than
      // re-sending the old one.
      const row = rows?.find((item) => item.latest_revision.id === id);
      if (!row) return null;
      return {
        fetch: () => documentsApi.revisionContent(projectId, row.id, row.latest_revision),
        readKey: deliveryKeys.revisionContent(projectId, row.id, id),
        authority: () => row.latest_revision.allowed_actions?.["revision.download"],
      };
    }
    return null;
  };
  const attachment = useAttachment(projectId, resolveAttachment);

  /**
   * The project this tab's open form and held messages belong to.
   *
   * One component serves every `/projects/:projectId/documents`, and the
   * workspace shell above it stays mounted, so moving between two projects is a
   * **prop change, not a remount** — the same finding the record screen already
   * carries, one level up. A create dialog holding a title and a chosen file
   * stayed open across a navigation while its submit read the *new* `projectId`
   * (§5.3's route is the project's own collection), so a file picked for 12 was
   * one press away from being POSTed to 13; a held message's Try again, which
   * re-sends the request the error is about, would have followed it there.
   *
   * Adjusted during the render that first sees the new id (React's documented
   * "adjust state while rendering" — no effect, so no control is ever committed
   * with the old project's state against the new one). The page goes back to the
   * first with it, because an offset is about the list it was paged through;
   * `order` and "Include archived" stay, since those are what the reader asked
   * this tab to show.
   */
  const [openedOn, setOpenedOn] = useState(projectId);
  if (openedOn !== projectId) {
    setOpenedOn(projectId);
    setCreating(false);
    setActing(null);
    setOffset(0);
    attachment.reset();
  }

  return (
    <section className="delivery-screen docs" aria-label="Documents">
      <Panel
        title="Documents"
        actions={
          readOnly ? null : (
            <>
              <ActionButton
                action={documents.data?.allowed_actions?.["document.create"]}
                pending={create.pending}
                onClick={() => setCreating(true)}
              >
                New document
              </ActionButton>
              <ActionButton
                action={documents.data?.allowed_actions?.["documents.export"]}
                className="action action--quiet"
                pending={attachment.pendingSubject === "export:project"}
                onClick={() => void attachment.start("export:project")}
              >
                Export all (ZIP)
              </ActionButton>
            </>
          )
        }
      >
        <div className="delivery-filters docs__filters">
          <label className="field-label" htmlFor="documents-order">
            Order
          </label>
          <select
            id="documents-order"
            className="field"
            value={order}
            onChange={(event) => {
              setOrder(event.target.value as DocumentOrder);
              setOffset(0);
            }}
          >
            {ORDERS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
          <label className="docs__toggle" htmlFor="documents-archived">
            <input
              id="documents-archived"
              type="checkbox"
              checked={includeArchived}
              onChange={(event) => {
                setIncludeArchived(event.target.checked);
                setOffset(0);
              }}
            />
            Include archived
          </label>
          {typeof documents.data?.total === "number" ? (
            <p className="support">{countLabel(documents.data.total, "document")}</p>
          ) : null}
        </div>

        {/* A concealed read is not an empty project: a 401/403/404 is answered
            eagerly, the records are buried and `data` is withheld, so the empty
            line would claim this project has no documents when the server only
            refused to say (§1.2, §12.3). */}
        {documents.denied ? (
          <p className="support">These documents are not available.</p>
        ) : (
        <ScreenState
          state={documents}
          empty="No documents on this project."
          /* The §11 table read back as the answer to a *read* — see
             `documentReadMessage`. The write vocabulary here is what reported
             "it is not known whether this change was saved" to somebody whose
             list simply did not arrive (W6-I4). */
          describe={documentReadMessage}
          ready={(list: DocumentList) =>
            list.items.length === 0 ? (
              <p className="support">No documents on this project.</p>
            ) : (
              <div className="table-wrap">
                <table className="docs__table">
                  <caption className="sr-only">Documents on this project, with their latest revision</caption>
                  <thead>
                    <tr>
                      <th scope="col">Document</th>
                      <th scope="col">Latest</th>
                      <th scope="col">History</th>
                      <th scope="col">Decision</th>
                      <th scope="col" className="docs__wide">Updated</th>
                      <th scope="col" className="docs__wide">Added by</th>
                      <th scope="col">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.items.map((document) => (
                      <DocumentRow
                        key={document.id}
                        document={document}
                        readOnly={readOnly}
                        settled={settled(document.id)}
                        archivePending={archive.pending}
                        downloadingSubject={attachment.pendingSubject}
                        onDownloadLatest={() =>
                          void attachment.start(`revision:${document.latest_revision.id}`)
                        }
                        onExport={() => void attachment.start(`export:document:${document.id}`)}
                        onArchive={(archived) => {
                          setActing(document.id);
                          void archive.submit({ document, archived });
                        }}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
            )
          }
        />
        )}

        {/* The list has moved under this screen because of a write of its own.
            Same wait, same three exits, as an edit draft's — see
            `useSupersededWait`. */}
        <DraftWaiting waiting={wait.waiting} stalled={wait.stalled} onRetry={() => documents.refetch()} />

        <Pagination
          label="Documents"
          offset={offset}
          limit={PAGE}
          total={documents.data?.total}
          onOffsetChange={setOffset}
          busy={documents.isLoading}
        />

        {/* One notice per write path, each with its own held retry: a retry is
            the same request once more, so the callback cannot be the other
            write's. The documents vocabulary is §11's, not W5's.

            `identity` is the half of the reset above that this screen cannot
            reach: the held sentence and the callback behind its Try again are
            the notice's own state, and this tab is the same mounted component
            on every project. */}
        {/* Archive serves every row through one hook, and a hook holds one
            `error`: archiving document 3, failing, and then archiving document 7
            replaced 3's sentence with a request about another document — and
            when 7 succeeded the panel went quiet over a change that never
            landed. One entry per document instead, each naming its own row and
            re-sending its own request. */}
        <WriteNoticeList
          outcomes={archive.outstanding}
          pending={archive.pending}
          readOnly={readOnly}
          describe={documentMessage}
        />
        <WriteNotice
          error={attachment.error}
          onRetry={attachment.canRetry ? attachment.retry : undefined}
          pending={attachment.pending}
          /* Read-only is per *subject*, not per screen: a single-revision
             download is the one action the compact shell keeps (§5.8, D10), so
             its notice keeps its retry there, while an export's — which this
             shell draws no control for — leaves the DOM with every other write
             control. A blanket `false` here kept an export's Try again
             focusable at 860 px for as long as its own retry was in flight,
             which is the one window the message's `canRetry` cannot speak for. */
          readOnly={attachment.retryBlocked}
          identity={String(projectId)}
          /* A download and an export are **reads** (`useAttachment`): nothing on
             the server moves, so this notice may not speak about a change
             either — and what it could not get is the file, not the records. */
          describe={(error) => documentReadMessage(error, DOWNLOAD_FAILURE_MESSAGE)}
        />
        {/* A refusal can withdraw the action it refused, which closes the dialog
            that was carrying its explanation. The sentence stays, on the panel
            the dialog was opened from — and only while the dialog is not
            actually on screen (`createOpen`), or it would be said twice.

            Drawn from `outstanding` rather than from `error`, so it **names**
            what did not land: a bare `WriteNotice` renders no subject line, so
            this panel reported a failed create as one sentence floating over a
            table of documents the create had nothing to do with. The create's
            own target is the collection (`Project 41`, see `targetName`), which
            is what the archive list beside it has always said. */}
        <WriteNoticeList
          outcomes={createOpen ? [] : create.outstanding}
          pending={create.pending}
          readOnly={readOnly}
          describe={documentMessage}
        />

        {readOnly ? (
          <p className="support docs__readonly">
            Upload, approve, reject, restore, archive and export are not available on a small screen. Open the
            project on a wider screen to make changes.
          </p>
        ) : null}
      </Panel>

      <UploadDialog
        open={createOpen}
        /* The collection this create creates into — see `DialogRecordProps`. */
        identity={String(projectId)}
        mode="create"
        limits={limits}
        pending={create.pending}
        error={create.error}
        onRetry={create.canRetry ? create.retry : undefined}
        readOnly={readOnly}
        /* Cancel and Escape close the dialog; they do not answer the create.
           This used to `create.reset()` first, which dropped the outstanding
           outcome with the error — so a create that failed and was then
           cancelled said nothing anywhere, while the same create closed by a
           withdrawn `document.create` reported on the panel notice above. §11's
           "the document was busy" is an *unknown* outcome: the document may
           exist, and the bytes were already sent. */
        onClose={() => setCreating(false)}
        onSubmit={(body) => void create.submit(body)}
      />
    </section>
  );
}

/**
 * One row. Split out so the table body stays readable, and because every control
 * on it answers a different `ActionState`.
 */
function DocumentRow({
  document,
  readOnly,
  settled,
  archivePending,
  downloadingSubject,
  onDownloadLatest,
  onExport,
  onArchive,
}: {
  document: DocumentRead;
  readOnly: boolean;
  /** This row's own last write has landed and the list has caught up with it. */
  settled: boolean;
  archivePending: boolean;
  downloadingSubject: string | null;
  onDownloadLatest: () => void;
  onExport: () => void;
  onArchive: (archived: boolean) => void;
}) {
  const archived = document.archived_at !== null;
  const latest = document.latest_revision;
  return (
    <tr className={archived ? "docs__row docs__row--archived" : "docs__row"}>
      <td>
        <span className="docs__title">
          <Link to={String(document.id)}>{document.title}</Link>
          <StoredFile revision={latest} compact />
        </span>
      </td>
      <td className="num">{latestRevisionText(document)}</td>
      <td className="num">{historyText(document)}</td>
      <td>
        <span className="d-chips">
          <DecisionChip decision={document.latest_decision} revisionNo={document.latest_revision_no} />
          <ArchivedChip archivedAt={document.archived_at} />
        </span>
      </td>
      <td className="num docs__wide">{formatTimestamp(document.updated_at)}</td>
      <td className="docs__wide">{document.created_by.display_name}</td>
      <td>
        <div className="d-actions docs__rowactions">
          <ActionButton
            action={latest.allowed_actions?.["revision.download"]}
            className="action action--quiet"
            pending={downloadingSubject === `revision:${latest.id}`}
            onClick={onDownloadLatest}
          >
            Download r{latest.revision_no}
          </ActionButton>
          {readOnly ? null : (
            <>
              <ActionButton
                action={document.allowed_actions?.["document.export"]}
                className="action action--quiet"
                pending={downloadingSubject === `export:document:${document.id}`}
                onClick={onExport}
              >
                Export
              </ActionButton>
              {settled ? (
                <ActionButton
                  action={document.allowed_actions?.[archived ? "document.unarchive" : "document.archive"]}
                  className="action action--quiet"
                  pending={archivePending}
                  onClick={() => onArchive(archived)}
                >
                  {archived ? "Unarchive" : "Archive"}
                </ActionButton>
              ) : null}
            </>
          )}
        </div>
      </td>
    </tr>
  );
}

