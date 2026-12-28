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

import { ApiError } from "../../../lib/api";
import { deliveryApi, projectReadKeys, useDeliveryWrite } from "../../../lib/deliveryApi";
import type { DeletedOut, IconDetail, IconUploaded } from "../../../lib/deliveryApi";
import { ActionButton } from "../shared";
import { WriteNotice } from "./parts";

/** The same prefix `lib/deliveryApi` calls every delivery route under. */
const BASE = "/api/v1/platform";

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
        const response = await fetch(`${BASE}/projects/${projectId}/icon`, {
          credentials: "include",
          signal: controller.signal,
        });
        if (!response.ok) return;
        const blob = await response.blob();
        if (revoked) return;
        url = URL.createObjectURL(blob);
        setObjectUrl(url);
      } catch {
        // A refused or unreachable icon is simply no icon: the monogram shows.
      }
    })();
    return () => {
      revoked = true;
      controller.abort();
      if (url) URL.revokeObjectURL(url);
      setObjectUrl(null);
    };
  }, [projectId, stamp]);

  const upload = useDeliveryWrite<File, IconUploaded>({
    run: (file, ctx) =>
      deliveryApi.putIcon(projectId, file, file.type, {
        ifMatch: projectVersion,
        idempotencyKey: ctx.idempotencyKey,
      }),
    invalidate: () => projectReadKeys(projectId),
  });

  const remove = useDeliveryWrite<void, DeletedOut>({
    run: (_vars, ctx) =>
      deliveryApi.deleteIcon(projectId, { ifMatch: projectVersion, idempotencyKey: ctx.idempotencyKey }),
    invalidate: () => projectReadKeys(projectId),
  });

  const onPick = (file: File | null) => {
    setHint(null);
    if (!file) return;
    if (file.size > SIZE_HINT_BYTES) {
      setHint("That image is over 2 MB. Use a smaller one.");
      if (inputRef.current) inputRef.current.value = "";
      return;
    }
    void upload.submit(file);
  };

  const label = icon ? "Replace the project icon" : "Add a project icon";
  const error = upload.error ?? remove.error;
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
  const canUpload = uploadAction?.authorized === true;
  const canRemove = icon !== null && icon.allowed_actions?.["icon.delete"] !== undefined;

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
      {readOnly || !(canUpload || canRemove) ? null : (
        <>
          <button
            type="button"
            className="action action--quiet delivery-icon__toggle"
            aria-expanded={open}
            onClick={() => setOpen((was) => !was)}
          >
            Icon…
          </button>
          {open ? (
            <div className="delivery-icon__controls">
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
                  onClick={() => void remove.submit(undefined)}
                >
                  Remove icon
                </ActionButton>
              ) : null}
              {hint ? <p className="support" role="status">{hint}</p> : null}
              <WriteNotice
                error={error instanceof ApiError ? error : null}
                onRetry={upload.error ? upload.retry : remove.retry}
                pending={upload.pending || remove.pending}
              />
            </div>
          ) : null}
        </>
      )}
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
