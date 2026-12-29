/**
 * The W6 documents data layer: the routes of plan §5.3, the reads behind the
 * Documents tab, and the two binary paths (§5.7 download, §8 export).
 *
 * Everything structural is the W5 delivery layer's, reused rather than rebuilt:
 * `call` for the envelope, the `If-Match`/`Idempotency-Key` headers and the
 * bounded deadline; `useDeliveryQuery` for the cache key, the visitor scope and
 * the concealment; `useDeliveryWrite` for the one write path, its per-intent
 * key, its version floor and its 412/428 handling. What is new here is only what
 * documents actually add — multipart bodies, `meta.limits`, and bytes with a
 * `Content-Disposition` to read.
 *
 * Types come from `./documentTypes`, a **local** mirror of plan §5.1 marked for
 * replacement by generated contract types; see that file's header.
 */
import { useMemo } from "react";

import { ApiError, AUTH_STATE_HEADER_NAME, parseError } from "./api";
import type { ApiMeta } from "./types";
import {
  DELIVERY_TIMEOUT_MS,
  call,
  deliveryKeys,
  useDeliveryQuery,
} from "./deliveryApi";
import type { DeliveryResponse, WriteHeaders } from "./deliveryApi";
import {
  DECLARED_MEDIA_TYPES,
  DOCUMENT_ERROR_CODES,
  DOCUMENT_REJECTED_REASONS,
} from "./documentTypes";
import type {
  DeclaredMediaType,
  DocumentErrorCode,
  DocumentLimits,
  DocumentList,
  DocumentListParams,
  DocumentOnly,
  DocumentRead,
  DocumentRejectedReason,
  DocumentWithApproval,
  DocumentWithRevision,
  MediaTypeLimit,
  RevisionList,
  RevisionRead,
} from "./documentTypes";

const BASE = "/api/v1/platform";

/* -------------------------------------------------------------------------- */
/* Runtime shape guards                                                        */
/* -------------------------------------------------------------------------- */

/**
 * Container checks only, exactly as the W5 reads do them: the contract's types
 * cover the fields, and a field-by-field parser here would be the stale copy
 * `documentTypes` is written to be deleted instead of. What is checked is what
 * a screen indexes into before it can show anything.
 */
function expectObject(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return malformed();
  return value as Record<string, unknown>;
}

function malformed(): never {
  throw new ApiError("The server sent a documents response this app could not read.", {
    status: 200,
    code: "malformed_response",
  });
}

function expectList(value: unknown): void {
  const row = expectObject(value);
  if (!Array.isArray(row.items)) malformed();
  if (typeof row.total !== "number" || !Number.isInteger(row.total) || row.total < 0) malformed();
}

function expectRecord(value: unknown, idField: string): void {
  const row = expectObject(value);
  if (typeof row[idField] !== "number") malformed();
}

/** A write body is `{document, …}`; the screen reads the document out of it. */
function expectDocumentEnvelope(value: unknown): void {
  const row = expectObject(value);
  expectRecord(row.document, "id");
}

function query(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    if (typeof value !== "string" && typeof value !== "number" && typeof value !== "boolean") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

/* -------------------------------------------------------------------------- */
/* §5.0 — `meta.limits`                                                        */
/* -------------------------------------------------------------------------- */

function positiveInteger(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value > 0 ? value : null;
}

/**
 * `meta.limits` and its siblings, read defensively.
 *
 * `Envelope.meta` is `dict[str, Any]` (plan §5.0 says so and names the cost),
 * so nothing about this is typed by the contract and nothing here may assume it.
 * A `meta` that is absent, partial or the wrong shape returns `null`, which
 * switches the client pre-checks **off** rather than inventing a limit — the
 * server is the authority and refuses with the exact number in `details`
 * either way (§11). A limit this app showed that the server did not publish
 * would be a number with no source, which is the one thing these screens
 * never do.
 */
export function readLimits(meta: ApiMeta | undefined | null): DocumentLimits | null {
  if (!meta || typeof meta !== "object") return null;
  const raw = (meta as Record<string, unknown>).limits;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const perType = raw as Record<string, unknown>;
  const limits: Partial<Record<DeclaredMediaType, MediaTypeLimit>> = {};
  for (const type of DECLARED_MEDIA_TYPES) {
    const entry = perType[type];
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    const maxBytes = positiveInteger((entry as Record<string, unknown>).max_bytes);
    if (maxBytes === null) continue;
    const maxPixels = positiveInteger((entry as Record<string, unknown>).max_pixels);
    limits[type] = maxPixels === null ? { max_bytes: maxBytes } : { max_bytes: maxBytes, max_pixels: maxPixels };
  }
  if (Object.keys(limits).length === 0) return null;
  const row = meta as Record<string, unknown>;
  const requestMax = positiveInteger(row.request_max_bytes);
  const maxRevisions = positiveInteger(row.max_revisions_per_document);
  const maxTitle = positiveInteger(row.max_title_length);
  const maxNote = positiveInteger(row.max_note_bytes);
  if (requestMax === null || maxRevisions === null || maxTitle === null || maxNote === null) return null;
  return {
    limits,
    request_max_bytes: requestMax,
    max_revisions_per_document: maxRevisions,
    max_title_length: maxTitle,
    max_note_bytes: maxNote,
  };
}

/** `normalize_media_type` (§4.4), client side: lower-case, parameters stripped. */
export function normalizeMediaType(declared: string): string {
  return declared.split(";")[0].trim().toLowerCase();
}

/** Is this one of the six declared types the API accepts (§4.1)? */
export function isDeclaredMediaType(value: string): value is DeclaredMediaType {
  return (DECLARED_MEDIA_TYPES as readonly string[]).includes(value);
}

/** `note` is capped in **bytes** of UTF-8, not characters (§11). */
export function noteByteLength(note: string): number {
  return new TextEncoder().encode(note).length;
}

/* -------------------------------------------------------------------------- */
/* Error classification — the W6 codes (§11)                                   */
/* -------------------------------------------------------------------------- */

const W6_CODES = new Set<string>(DOCUMENT_ERROR_CODES);
const W6_REASONS = new Set<string>(DOCUMENT_REJECTED_REASONS);

/** The stable `error.code` a documents refusal carries, or null. */
export function documentErrorCode(error: unknown): DocumentErrorCode | null {
  if (!(error instanceof ApiError)) return null;
  return W6_CODES.has(error.code) ? (error.code as DocumentErrorCode) : null;
}

/** `error.details.reason` on a 422 `DOCUMENT_REJECTED` — one of the 11 (§11). */
export function documentRejectedReason(error: unknown): DocumentRejectedReason | null {
  if (!(error instanceof ApiError)) return null;
  const reason = error.details?.reason;
  return typeof reason === "string" && W6_REASONS.has(reason)
    ? (reason as DocumentRejectedReason)
    : null;
}

/**
 * One allowlisted integer out of `error.details` — the limit that was breached.
 *
 * §11 is explicit that `details` names the limit and never a measurement of the
 * payload, so a screen may quote it. Anything that is not a non-negative
 * integer reads as absent: the copy then states the rule without a number
 * rather than printing whatever arrived.
 */
export function detailNumber(error: unknown, key: string): number | null {
  if (!(error instanceof ApiError)) return null;
  const value = error.details?.[key];
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
}

/** `details.found` on `PDF_ACTIVE_CONTENT` / `details.allowed_media_types` on a 415. */
export function detailText(error: unknown, key: string): string | null {
  if (!(error instanceof ApiError)) return null;
  const value = error.details?.[key];
  if (typeof value === "string" && value.trim() !== "") return value.trim();
  if (Array.isArray(value)) {
    const parts = value.filter((part): part is string => typeof part === "string");
    return parts.length > 0 ? parts.join(", ") : null;
  }
  return null;
}

/* -------------------------------------------------------------------------- */
/* Byte sizes, stated with their unit                                          */
/* -------------------------------------------------------------------------- */

/**
 * A byte count, rendered with its exact number kept.
 *
 * `size_bytes` is a field, so the exact figure is always available and is what
 * the tooltip and the record show; the rounded form exists only to make a list
 * scannable. Binary multiples, because every cap in §11 is one (1 MiB =
 * 1048576), and calling that "1 MB" would misname the limit the server enforces.
 */
export function byteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} bytes`;
  const units = ["KiB", "MiB", "GiB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

/** The exact count, grouped — what sits beside the rounded form. */
export function exactBytes(bytes: number): string {
  return `${bytes.toLocaleString("en-US")} bytes`;
}

/* -------------------------------------------------------------------------- */
/* §5.7 / §8 — `Content-Disposition`                                           */
/* -------------------------------------------------------------------------- */

/**
 * The stored extension per **stored** media type (§4.4 step 5, frozen mapping).
 *
 * Used only to build the fallback name below. A revision whose stored type is
 * outside the four gets `.bin`, which is honest: this app does not know what
 * the bytes are.
 */
const STORED_EXTENSION: Record<string, string> = {
  "image/png": "png",
  "application/pdf": "pdf",
  "text/plain": "txt",
  "text/markdown": "md",
};

/** The Windows device stems §4.4 step 4 prefixes with `_`. */
const RESERVED_STEMS = new Set([
  "CON", "PRN", "AUX", "NUL",
  "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
  "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
]);

/** Controls (C0 and C1) and the Windows-reserved punctuation, in one class. */
// eslint-disable-next-line no-control-regex
const UNSAFE_NAME_CHARS = /[\u0000-\u001f\u007f-\u009f<>:"|?*]/g;

/**
 * One `filename` parameter out of a `Content-Disposition`, **`filename*` first**.
 *
 * §5.7 specifies both halves — `filename*=UTF-8''<pct-encoded>` and an ASCII
 * `filename="…"` fallback with `"` and `\` backslash-escaped — so both are read,
 * in that order: the extended form is the one that survives a non-ASCII name,
 * and preferring the ASCII fallback would silently drop every non-Latin
 * character the server took care to encode.
 *
 * Returns the *raw* parameter value. It is not a name yet: `sanitizeFileName`
 * below is what turns it into one.
 */
export function parseContentDisposition(header: string | null | undefined): string | null {
  if (typeof header !== "string" || header.trim() === "") return null;
  const extended = /;\s*filename\*\s*=\s*([^;]+)/i.exec(header);
  if (extended) {
    const decoded = decodeExtendedValue(extended[1].trim());
    if (decoded !== null) return decoded;
  }
  // `filename="…"`, with the two escapes RFC 6266 allows inside the quotes.
  const quoted = /;\s*filename\s*=\s*"((?:[^"\\]|\\.)*)"/i.exec(header);
  if (quoted) return quoted[1].replace(/\\(.)/g, "$1");
  const token = /;\s*filename\s*=\s*([^;,"\s]+)/i.exec(header);
  return token ? token[1] : null;
}

/**
 * RFC 5987/8187 `ext-value`: `charset "'" [language] "'" value-chars`.
 *
 * Only `UTF-8` and `ISO-8859-1` are defined; anything else — or a malformed
 * escape — returns null so the caller falls through to the ASCII `filename=`
 * rather than rendering percent signs as a name.
 */
function decodeExtendedValue(raw: string): string | null {
  const unquoted = raw.replace(/^"|"$/g, "");
  const parts = unquoted.split("'");
  if (parts.length < 3) return null;
  const charset = parts[0].trim().toLowerCase();
  const value = parts.slice(2).join("'");
  try {
    if (charset === "utf-8" || charset === "utf8") return decodeURIComponent(value);
    if (charset === "iso-8859-1") {
      return value.replace(/%([0-9a-f]{2})/gi, (_all, hex: string) =>
        String.fromCharCode(Number.parseInt(hex, 16)),
      );
    }
  } catch {
    // A malformed percent escape is not a filename.
    return null;
  }
  return null;
}

/** Truncate to `max` UTF-8 bytes without splitting a codepoint. */
function truncateToBytes(value: string, max: number): string {
  const encoder = new TextEncoder();
  if (encoder.encode(value).length <= max) return value;
  let out = "";
  let used = 0;
  // Iterating the string yields whole codepoints, so a surrogate pair is never
  // cut in half; a combining mark may be dropped, which is a shorter name
  // rather than an invalid one.
  for (const char of value) {
    const size = encoder.encode(char).length;
    if (used + size > max) break;
    out += char;
    used += size;
  }
  return out;
}

/**
 * The stored name, re-asserted on the way in.
 *
 * `validate_upload` already did this server-side (§4.4 steps 1–6) and the header
 * builder re-asserts it (§5.7: a control byte reaching it is a 500, not a
 * stripped character). This is the third assertion, and it is here because this
 * is the only one that runs on *this* machine: the string is about to become a
 * filename on the reader's disk, and a `../` or a NUL in it is the one failure
 * whose consequences are outside the browser. Nothing is trusted because
 * something upstream promised it.
 *
 * In §4.4's order: final path segment only (dropping `/`, `\` and any `..`
 * segment), controls and the Windows-reserved punctuation out, NFC, internal
 * whitespace collapsed, leading/trailing whitespace **and dots** stripped, a
 * reserved device stem prefixed with `_`, and 255 UTF-8 bytes with the
 * extension preserved. Nothing survives → `null`, and the caller uses the
 * fallback.
 */
export function sanitizeFileName(raw: string | null | undefined): string | null {
  if (typeof raw !== "string") return null;
  // (1) the final path segment, with `.` and `..` segments dropped outright.
  const segments = raw.split(/[/\\]+/).filter((part) => part !== "" && part !== "." && part !== "..");
  let name = segments.length > 0 ? segments[segments.length - 1] : "";
  // (2) controls and the Windows-reserved punctuation.
  name = name.replace(UNSAFE_NAME_CHARS, "");
  // (3) NFC, whitespace runs collapsed, edges trimmed of whitespace and dots.
  name = name.normalize("NFC").replace(/\s+/g, " ");
  name = name.replace(/^[\s.]+/, "").replace(/[\s.]+$/, "");
  if (name === "") return null;
  // (4) a reserved device stem, with or without an extension.
  const dot = name.lastIndexOf(".");
  const stem = dot > 0 ? name.slice(0, dot) : name;
  const extension = dot > 0 ? name.slice(dot) : "";
  if (RESERVED_STEMS.has(stem.toUpperCase())) name = `_${name}`;
  // (5) 255 UTF-8 bytes, extension preserved, never splitting a codepoint.
  const encoder = new TextEncoder();
  if (encoder.encode(name).length > 255) {
    const extensionBytes = encoder.encode(extension).length;
    const head = truncateToBytes(dot > 0 ? name.slice(0, name.length - extension.length) : name, Math.max(1, 255 - extensionBytes));
    name = `${head}${extension}`;
    if (encoder.encode(name).length > 255) name = truncateToBytes(name, 255);
  }
  name = name.replace(/^[\s.]+/, "").replace(/[\s.]+$/, "");
  return name === "" ? null : name;
}

/** `document-{id}-r{n}.{ext}` — the name when the header gave us nothing usable. */
export function fallbackRevisionName(documentId: number, revisionNo: number, storedType: string): string {
  const extension = STORED_EXTENSION[normalizeMediaType(storedType)] ?? "bin";
  return `document-${documentId}-r${revisionNo}.${extension}`;
}

/** The archive's name when its own `Content-Disposition` gave us nothing. */
export function fallbackExportName(scope: "project" | "document", id: number): string {
  return scope === "project" ? `documents-project-${id}.zip` : `documents-document-${id}.zip`;
}

/* -------------------------------------------------------------------------- */
/* Binary reads: download and export                                           */
/* -------------------------------------------------------------------------- */

/**
 * How long a documents download or export may take in total.
 *
 * Deliberately not `DELIVERY_TIMEOUT_MS`. §11 bounds the *upload* body read at
 * 30 s and names no deadline for a download or an export, while §8's ceiling
 * allows an archive of 500 MiB — which 15 s would abort on any ordinary
 * connection, turning a working export into a self-inflicted timeout. Two
 * minutes is this client's own bound and nothing else: it exists so a hung
 * proxy cannot leave a button pending for good, and it is raised as a neutral
 * 408 exactly as the delivery deadline is. See DEVIATIONS.
 */
export const DOCUMENT_BINARY_TIMEOUT_MS = 120_000;

export interface Attachment {
  blob: Blob;
  /** The sanitized name, or the caller's fallback when nothing survived. */
  filename: string;
}

/**
 * One authorized binary read, with the name the server put on it.
 *
 * Written out rather than routed through `apiFetch`, for the same reason the
 * icon's bytes are: that module's success path is the `{data, meta, error}`
 * envelope and a ZIP is not one. Everything that matters is identical —
 * `credentials: "include"` (ADR 0003: the session cookie **is** the credential;
 * there is no signed URL, no token in a query string and no Authorization
 * header anywhere in this app), one deadline over the response *and* the body,
 * and a refusal raised as an `ApiError` carrying its status and
 * `X-Sigma-Auth-State` so it reaches the same concealment every other call's
 * does.
 */
/**
 * A refused binary read, as the same `ApiError` every other call raises.
 *
 * The success path is bytes, but a refusal is the ordinary `{data, meta, error}`
 * envelope — and for these two routes the envelope is the only place the state
 * is named: `EXPORT_EMPTY` (409) and `EXPORT_TOO_LARGE` (413) exist on no other
 * response, and §12.3 requires each of them to have its own screen. So the body
 * is read and parsed by `parseError`, the same function `apiFetch` uses, rather
 * than being cancelled and replaced with a status-shaped guess.
 *
 * A body that is not JSON, or no body at all, still has to answer something: the
 * status is then the whole fact and `parseError` says so by itself.
 */
async function refusal(response: Response): Promise<ApiError> {
  const authState = response.headers?.get?.(AUTH_STATE_HEADER_NAME.toLowerCase()) ?? undefined;
  const type = (response.headers?.get?.("content-type") ?? "").split(";")[0].trim().toLowerCase();
  let payload: unknown;
  if (type === "application/json" || type.endsWith("+json")) {
    try {
      payload = await response.json();
    } catch {
      payload = undefined;
    }
  } else {
    try {
      void Promise.resolve(response.body?.cancel?.()).catch(() => {});
    } catch {
      /* Nothing to release. */
    }
  }
  return parseError(response.status, payload, undefined, authState);
}

async function fetchAttachment(path: string, fallback: string, signal?: AbortSignal): Promise<Attachment> {
  const controller = new AbortController();
  const forwardAbort = () => controller.abort(signal?.reason);
  signal?.throwIfAborted();
  signal?.addEventListener("abort", forwardAbort, { once: true });
  let expired = false;
  const deadline = setTimeout(() => {
    expired = true;
    controller.abort();
  }, DOCUMENT_BINARY_TIMEOUT_MS);
  try {
    const response = await fetch(`${BASE}${path}`, {
      method: "GET",
      headers: { Accept: "*/*" },
      credentials: "include",
      signal: controller.signal,
    });
    if (!response.ok) throw await refusal(response);
    const header = response.headers?.get?.("content-disposition") ?? null;
    const filename = sanitizeFileName(parseContentDisposition(header)) ?? fallback;
    return { blob: await response.blob(), filename };
  } catch (error) {
    if (expired && !signal?.aborted) {
      throw new ApiError("The download took too long to answer.", {
        status: 408,
        code: "delivery_timeout",
        rawDetail: path,
      });
    }
    if (error instanceof ApiError) throw error;
    throw new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" });
  } finally {
    clearTimeout(deadline);
    signal?.removeEventListener("abort", forwardAbort);
  }
}

/**
 * Hand a blob to the browser's own save flow.
 *
 * An object URL and one synthetic click on a detached anchor — the only way a
 * fetched body becomes a file without navigating away from the app, which would
 * drop the session's in-memory state. The URL is revoked on the next task so
 * the blob is not held for the life of the document; the anchor is removed in
 * the same breath.
 */
export function saveBlob(blob: Blob, filename: string): void {
  if (typeof document === "undefined" || typeof URL.createObjectURL !== "function") return;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/* -------------------------------------------------------------------------- */
/* Every documents operation (§5.3)                                            */
/* -------------------------------------------------------------------------- */

/** The multipart body of §5.4: exactly one `file` part, plus `title` and `note`. */
export interface UploadBody {
  file: File;
  /** Create only, 1–200 characters. Omitted on a new revision. */
  title?: string;
  note: string;
}

function uploadForm({ file, title, note }: UploadBody): FormData {
  const form = new FormData();
  if (title !== undefined) form.set("title", title);
  form.set("note", note);
  /* Last, and named exactly `file`: §5.4 step 4 reads part headers in arrival
     order, and the per-type cap is chosen from the `file` part's own
     `Content-Type` before its body is consumed — so the small text parts going
     first is what lets the server refuse a bad type after a few hundred bytes
     instead of after 20 MiB. The third argument is the raw name; §4.4 sanitizes
     it server-side. */
  form.set("file", file, file.name);
  return form;
}

export const documentsApi = {
  /* reads */
  documents: (projectId: number, params: DocumentListParams = {}, signal?: AbortSignal) =>
    call<DocumentList>(`/projects/${projectId}/documents${query(params)}`, { signal, shape: expectList }),
  document: (projectId: number, documentId: number, signal?: AbortSignal) =>
    call<DocumentRead>(`/projects/${projectId}/documents/${documentId}`, {
      signal,
      shape: (data) => expectRecord(data, "id"),
    }),
  revisions: (
    projectId: number,
    documentId: number,
    params: { limit?: number; offset?: number } = {},
    signal?: AbortSignal,
  ) =>
    call<RevisionList>(`/projects/${projectId}/documents/${documentId}/revisions${query(params)}`, {
      signal,
      shape: expectList,
    }),

  /* writes — §5.3. The header split is the contract's, not a guess: a create
     takes `Idempotency-Key` as **required** and no `If-Match` (§1.4), every
     update takes both as required, and archive/unarchive take `If-Match` as
     required with the key optional (§5.3, test row 14). */
  createDocument: (projectId: number, body: UploadBody, ctx: WriteHeaders) =>
    call<DocumentWithRevision>(`/projects/${projectId}/documents`, {
      method: "POST",
      form: uploadForm(body),
      ...ctx,
      ifMatch: null,
      shape: expectDocumentEnvelope,
    }),
  uploadRevision: (projectId: number, documentId: number, body: UploadBody, ctx: WriteHeaders) =>
    call<DocumentWithRevision>(`/projects/${projectId}/documents/${documentId}/revisions`, {
      method: "PUT",
      form: uploadForm(body),
      ...ctx,
      shape: expectDocumentEnvelope,
    }),
  decide: (
    projectId: number,
    documentId: number,
    revisionId: number,
    body: { decision: "approved" | "rejected"; note: string },
    ctx: WriteHeaders,
  ) =>
    call<DocumentWithApproval>(
      `/projects/${projectId}/documents/${documentId}/revisions/${revisionId}/decision`,
      { method: "POST", json: body, ...ctx, shape: expectDocumentEnvelope },
    ),
  restore: (
    projectId: number,
    documentId: number,
    revisionId: number,
    body: { note: string },
    ctx: WriteHeaders,
  ) =>
    call<DocumentWithRevision>(
      `/projects/${projectId}/documents/${documentId}/revisions/${revisionId}/restore`,
      { method: "POST", json: body, ...ctx, shape: expectDocumentEnvelope },
    ),
  archive: (projectId: number, documentId: number, ctx: WriteHeaders) =>
    call<DocumentOnly>(`/projects/${projectId}/documents/${documentId}/archive`, {
      method: "POST",
      ...ctx,
      shape: expectDocumentEnvelope,
    }),
  unarchive: (projectId: number, documentId: number, ctx: WriteHeaders) =>
    call<DocumentOnly>(`/projects/${projectId}/documents/${documentId}/unarchive`, {
      method: "POST",
      ...ctx,
      shape: expectDocumentEnvelope,
    }),

  /* binaries — §5.7 and §8 */
  revisionContent: (projectId: number, documentId: number, revision: RevisionRead, signal?: AbortSignal) =>
    fetchAttachment(
      `/projects/${projectId}/documents/${documentId}/revisions/${revision.id}/content`,
      fallbackRevisionName(revision.document_id, revision.revision_no, revision.content_type),
      signal,
    ),
  exportDocument: (projectId: number, documentId: number, signal?: AbortSignal) =>
    fetchAttachment(
      `/projects/${projectId}/documents/${documentId}/export`,
      fallbackExportName("document", documentId),
      signal,
    ),
  exportProject: (projectId: number, signal?: AbortSignal) =>
    fetchAttachment(
      `/projects/${projectId}/documents/export`,
      fallbackExportName("project", projectId),
      signal,
    ),
};

/* -------------------------------------------------------------------------- */
/* Reads                                                                       */
/* -------------------------------------------------------------------------- */

export function useProjectDocuments(projectId: number | null, params: DocumentListParams = {}) {
  const key = useMemo(
    () => deliveryKeys.documents(projectId ?? -1, params as Record<string, unknown>),
    [projectId, params],
  );
  return useDeliveryQuery<DocumentList>(
    key,
    (signal) => documentsApi.documents(projectId as number, params, signal),
    projectId !== null,
  );
}

export function useProjectDocument(projectId: number | null, documentId: number | null) {
  return useDeliveryQuery<DocumentRead>(
    deliveryKeys.document(projectId ?? -1, documentId ?? -1),
    (signal) => documentsApi.document(projectId as number, documentId as number, signal),
    projectId !== null && documentId !== null,
  );
}

export function useDocumentRevisions(
  projectId: number | null,
  documentId: number | null,
  params: { limit?: number; offset?: number } = {},
) {
  const key = useMemo(
    () => deliveryKeys.revisions(projectId ?? -1, documentId ?? -1, params as Record<string, unknown>),
    [projectId, documentId, params],
  );
  return useDeliveryQuery<RevisionList>(
    key,
    (signal) => documentsApi.revisions(projectId as number, documentId as number, params, signal),
    projectId !== null && documentId !== null,
  );
}

/** Re-exported so a screen reads one module. */
export { DELIVERY_TIMEOUT_MS };
export type { DeliveryResponse };
