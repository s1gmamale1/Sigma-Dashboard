/**
 * The project icon — `GET`, `PUT` and `DELETE /projects/{id}/icon`.
 *
 * The bytes are authorized on every request: no signed URL, no token in a query
 * string, no public path. So the image is fetched like every other read, with
 * the session cookie (`credentials: "include"`), turned into an object URL and
 * **revoked** when it is replaced or the panel goes — an un-revoked blob URL
 * holds the decoded image for the life of the document.
 *
 * The upload is raw bytes with their own media type, not `multipart/form-data`:
 * `If-Match` carries the **project** version (both icon writes bump it) and
 * `Idempotency-Key` is required. The server decides what is acceptable; the
 * 2 MiB check here is only a hint so an obviously-too-large file is named before
 * the upload rather than after it.
 */
import { useEffect, useRef, useState } from "react";

import {
  deliveryApi,
  deliveryKeys,
  guardKeys,
  projectReadKeys,
  useDeliveryRefusal,
  useDeliveryWrite,
} from "../../../lib/deliveryApi";
import type { DeletedOut, IconDetail, IconUploaded } from "../../../lib/deliveryApi";
import { ActionButton, isActionLive, rowLabel, useClearWhenWithdrawn, useReseedWhenRecordChanges } from "../shared";
import { WriteNoticeList } from "./parts";

/** The client-side hint. The server's own cap is what actually decides. */
const SIZE_HINT_BYTES = 2 * 1024 * 1024;

const ACCEPTED = "image/png,image/jpeg,image/webp";

export interface IconPanelProps {
  projectId: number;
  projectName: string;
  icon: IconDetail | null;
  /** The project row's version — what both icon writes are guarded on. */
  projectVersion: number | null;
  uploadAction: import("../../../lib/deliveryApi").ActionState | undefined;
  readOnly: boolean;
}

export function IconPanel({ projectId, projectName, icon, projectVersion, uploadAction, readOnly }: IconPanelProps) {
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [hint, setHint] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  /**
   * The hint is about a file picked for *this* project's icon.
   *
   * One workspace shell serves every `/projects/:projectId`, so a walk to an
   * already-cached sibling re-renders this panel rather than remounting it:
   * "That image is over 2 MB" stayed under the new project's header, said about
   * a file nobody offered it. There is no held draft to carry here — the upload
   * goes out on the pick itself — so the hint is the whole of what this panel
   * knows about a project it has left. The file input's own chosen-file name is
   * a DOM value and cannot be cleared from a render-phase re-seed; it is
   * rewritten by the next pick, and either refusal above already empties it.
   * See `useReseedWhenRecordChanges`.
   */
  useReseedWhenRecordChanges(projectId, () => setHint(null));

  // The refusal handling every delivery call shares, through a ref so the read
  // effect below does not re-run on each render of this panel.
  const refusal = useDeliveryRefusal();
  const refusalRef = useRef(refusal);
  refusalRef.current = refusal;

  // Re-fetched whenever the icon's own version changes — a replacement has new
  // bytes behind the same URL, and the browser may not re-ask for them.
  const stamp = icon ? `${icon.version}:${icon.sha256}` : null;
  useEffect(() => {
    if (stamp === null) {
      setObjectUrl(null);
      return;
    }
    // jsdom (and any hardened embed) has no object URLs; the monogram stands in
    // rather than a broken image element.
    if (typeof URL.createObjectURL !== "function") return;
    let revoked = false;
    let url: string | null = null;
    const controller = new AbortController();
    void (async () => {
      try {
        // The shared bounded read: the same 15-second deadline over the
        // response *and* its body as every other delivery call, so a stalled
        // proxy cannot leave this request pending until the panel unmounts.
        const blob = await deliveryApi.iconBytes(projectId, controller.signal);
        if (revoked) return;
        url = URL.createObjectURL(blob);
        setObjectUrl(url);
      } catch (error) {
        if (revoked) return;
        // Classified by its key, like every other delivery read. The icon's
        // bytes are an **auxiliary** read — this route answers one
        // indistinguishable 404 for "no access *or* no icon"
        // (`icon_routes.read_project_icon`) while the project header beside this
        // panel has already been read successfully — so a 403/404 buries the
        // icon's own family and nothing else, which is no cache entry at all:
        // nothing is stored under `deliveryKeys.icon`, the bytes become an
        // object URL. Concealing the project over a deleted icon would hide a
        // record the server is still serving.
        //
        // A 401, or the 403 that means this account owes a password change, is
        // about the session and not about this image, and the handler's session
        // branches are not scoped by the read: they bury the delivery cache and
        // ask who is signed in, exactly as a refused cached read does. This
        // panel used to pick those two statuses out by hand — the per-screen
        // exception the central classification was written to replace.
        refusalRef.current(error, projectId, { read: deliveryKeys.icon(projectId) });
        // Whatever it was — refused bytes, a timeout, an unreachable API — this
        // panel shows no icon either way: the monogram stands in.
      }
    })();
    return () => {
      revoked = true;
      controller.abort();
      if (url) URL.revokeObjectURL(url);
      setObjectUrl(null);
    };
  }, [projectId, stamp]);

  /**
   * The record both writes are about: this project, named as the header names
   * it.
   *
   * One mounted panel serves every project — a walk to an already-cached
   * sibling re-renders it rather than remounting it — so this is what closes the
   * generation the previous project's notice and retry belonged to.
   */
  const identity = {
    key: guardKeys.project(projectId),
    /* The whole target, not only the project: a notice reading "Academy
       Platform" is true of every press this panel — and of every press the
       Members table and the board make — so it tells the person nothing about
       the one that failed. What these two writes are about is this project's
       icon, and unlike a member or a milestone there is only ever one of it, so
       the name is fixed rather than resolved from the variables. */
    label: rowLabel(projectName, "project icon"),
  };

  const upload = useDeliveryWrite<File, IconUploaded>({
    run: (file, ctx) =>
      deliveryApi.putIcon(projectId, file, file.type, {
        ifMatch: projectVersion,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    identity,
    // Both props are the live record as the header re-reads it each render.
    authority: () => uploadAction,
    // The icon routes are guarded on the **project's** version, not the icon's.
    guards: () => guardKeys.project(projectId),
    blocked: readOnly,
  });

  const remove = useDeliveryWrite<void, DeletedOut>({
    run: (_vars, ctx) =>
      deliveryApi.deleteIcon(projectId, { ifMatch: projectVersion, idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(projectId),
    projectId,
    identity,
    authority: () => icon?.allowed_actions?.["icon.delete"],
    guards: () => guardKeys.project(projectId),
    blocked: readOnly,
  });

  /**
   * Both writes' outstanding outcomes, each under its own name.
   *
   * Never derived from which write is *carrying* an error: pressing Try again
   * clears that error, so one render later the derived answer was the other
   * write's retry — or, with no icon yet, `undefined`, which deleted the button
   * the keyboard was on and dropped focus to `<body>` mid-upload. With an icon
   * present it was worse than a lost focus: the upload's Try again became the
   * icon's delete.
   *
   * Both operations name the *same* object — the icon routes are guarded on the
   * project's version — so the entry key carries the operation as well as the
   * target: a delete that succeeded is not an answer to an upload that failed,
   * and collapsing the two is how the panel came to go quiet over an upload
   * whose retry failed after a successful remove. See `OutstandingWrite`.
   */
  const outcomes = [...upload.outstanding, ...remove.outstanding].sort((a, b) => a.at - b.at);

  const onPick = (file: File | null) => {
    setHint(null);
    if (!file) return;
    // The control is rendered from the live action; the handler refuses on the
    // same fact, so a pick that raced a refetch uploads nothing.
    if (!isActionLive(uploadAction) || readOnly) return;
    if (file.size > SIZE_HINT_BYTES) {
      setHint("That image is over 2 MB. Use a smaller one.");
      if (inputRef.current) inputRef.current.value = "";
      return;
    }
    void upload.submit(file);
  };

  const label = icon ? "Replace the project icon" : "Add a project icon";
  /* An `<img>` whose bytes 404, decode-fail or are refused draws the browser's
     broken-image glyph, which is worse than no icon at all. `onError` puts the
     initials back, keyed on the URL that failed so a replacement gets a fresh
     try rather than inheriting the previous failure. */
  const [broken, setBroken] = useState<string | null>(null);
  const showImage = objectUrl !== null && broken !== objectUrl;
  /* The controls are a disclosure, not a permanent column: a raw file input and
     a stacked "Remove icon" button under the project's name is chrome standing
     where the header should be reading the project's identity. */
  const [open, setOpen] = useState(false);
  /* `isActionLive`, not `authorized === true`: this disclosure stays open across
     a refetch, so an `eligible: false` the server has already decided would
     otherwise leave a picker that uploads into a refusal. The file input cannot
     carry a reason the way `ActionButton` does, so it fails closed instead. */
  const canUpload = isActionLive(uploadAction);
  const canRemove = icon !== null && isActionLive(icon.allowed_actions?.["icon.delete"]);
  /** Are the icon's write controls offered at all on this shell, by this read? */
  const controlsOffered = !readOnly && (canUpload || canRemove);
  /** Is the disclosure actually showing them? The expression it is drawn with. */
  const controlsOpen = open && controlsOffered;
  /**
   * And the disclosure closes with the controls it discloses.
   *
   * `controlsOpen` hides them on a withdrawal — the *render* only. `open` stayed
   * `true`, so the next read to answer with `icon.upload` back reopened the
   * picker on its own, under a trigger nobody pressed. The notice row below is
   * not inside the disclosure (it stays for as long as an outcome does), so
   * closing loses no failed upload. See `useClearWhenWithdrawn`.
   */
  useClearWhenWithdrawn(!open || controlsOffered, () => setOpen(false));

  return (
    <div className="delivery-icon">
      <div className="delivery-icon__frame" data-has-image={showImage ? "true" : undefined}>
        {showImage ? (
          // Decorative: the project name is the heading right beside it, so an
          // alt text would be read twice.
          <img
            className="delivery-icon__image"
            src={objectUrl ?? undefined}
            alt=""
            width={icon?.width}
            height={icon?.height}
            onError={() => setBroken(objectUrl)}
          />
        ) : (
          <span className="delivery-icon__monogram" aria-hidden="true">
            {initials(projectName)}
          </span>
        )}
      </div>
      {controlsOffered ? (
        <button
          type="button"
          className="action action--quiet delivery-icon__toggle"
          aria-expanded={open}
          onClick={() => setOpen((was) => !was)}
        >
          Project icon
        </button>
      ) : null}
      {/* The disclosure's row — and, whenever a press is still waiting on an
          answer, the row that answer is read in. The notice used to live only
          inside the open disclosure, which is hidden by things that are not the
          person reading it: the compact shell, and a refetch that withdraws
          both icon actions — the fact a failed upload's own refetch is the one
          most likely to bring back. Fail an upload, press Try again, let the
          503's refetch take `icon.upload`, and the second failure was filed and
          drawn nowhere. The row stays for as long as an outcome does; the
          controls inside it still follow the disclosure. */}
      {controlsOpen || outcomes.length > 0 ? (
        <div className="delivery-icon__controls">
          {controlsOpen ? (
            <>
              {canUpload ? (
                <>
                  {/* The file input itself stays — it is the accessible control
                      the browser's picker is bound to, and it keeps its id — but
                      it is drawn by its own label, so no "Choose File" chrome
                      and no 350px-wide input land in the header column. */}
                  <input
                    ref={inputRef}
                    id={`project-${projectId}-icon`}
                    className="delivery-icon__file"
                    type="file"
                    accept={ACCEPTED}
                    readOnly={upload.pending}
                    onChange={(event) => onPick(event.target.files?.[0] ?? null)}
                  />
                  <label className="action action--quiet delivery-icon__pick" htmlFor={`project-${projectId}-icon`}>
                    {label}
                  </label>
                </>
              ) : null}
              {icon ? (
                <ActionButton
                  action={icon.allowed_actions?.["icon.delete"]}
                  pending={remove.pending}
                  className="action action--quiet"
                  /* The button is drawn from the live action; the handler
                     refuses on the same fact, so a press that raced a refetch
                     deletes nothing. */
                  onClick={() => {
                    if (!canRemove || readOnly) return;
                    void remove.submit(undefined);
                  }}
                >
                  Remove icon
                </ActionButton>
              ) : null}
              {hint ? <p className="support" role="status">{hint}</p> : null}
            </>
          ) : null}
          {/* Each outcome keeps its own sentence and its own retry. The
              message used to come from `upload.error ?? remove.error` while
              the retry came from the write that was started, so the two
              disagreed: a failed upload followed by a failed delete showed
              the upload's sentence over the delete's Try again. A retry is a
              write: `readOnly` keeps the sentence and drops the control, and
              each entry's own live authority does the same. */}
          <WriteNoticeList
            outcomes={outcomes}
            pending={upload.pending || remove.pending}
            readOnly={readOnly}
          />
        </div>
      ) : null}
    </div>
  );
}

/**
 * Up to two initials from the project's name.
 *
 * Split on whitespace, so "Academy Platform" is AP and "Parent Portal" is PP; a
 * one-word name keeps one letter rather than two from the same word, which
 * would read as an abbreviation the project does not have.
 */
function initials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  const first = [...words[0]][0];
  if (words.length === 1) return first.toUpperCase();
  return `${first}${[...words[words.length - 1]][0]}`.toUpperCase();
}
