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

  return (
    <div className="delivery-icon">
      <div className="delivery-icon__frame">
        {objectUrl ? (
          // Decorative: the project name is the heading right beside it, so an
          // alt text would be read twice.
          <img className="delivery-icon__image" src={objectUrl} alt="" width={icon?.width} height={icon?.height} />
        ) : (
          <span className="delivery-icon__monogram" aria-hidden="true">
            {projectName.trim().slice(0, 1).toUpperCase()}
          </span>
        )}
      </div>
      {readOnly ? null : (
        <div className="delivery-icon__controls">
          {uploadAction?.authorized ? (
            <>
              <label className="field-label" htmlFor={`project-${projectId}-icon`}>{label}</label>
              <input
                ref={inputRef}
                id={`project-${projectId}-icon`}
                className="field"
                type="file"
                accept={ACCEPTED}
                readOnly={upload.pending}
                onChange={(event) => onPick(event.target.files?.[0] ?? null)}
              />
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
      )}
    </div>
  );
}
