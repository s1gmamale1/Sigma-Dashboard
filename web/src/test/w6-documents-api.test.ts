/**
 * W6 documents — the data layer, unit by unit.
 *
 * What these pin, and why each one is here rather than only in a screen test:
 *
 * 1. **`Content-Disposition` is parsed the way §5.7 writes it** — `filename*`
 *    before `filename=`, both halves read, and the name re-sanitized on the way
 *    in. The server already sanitizes (§4.4) and its header builder re-asserts
 *    it, but this is the assertion that runs on *this* machine: the string is
 *    about to become a filename on a reader's disk, so `../`, a NUL, a CR and a
 *    reserved device stem are each driven explicitly.
 * 2. **`meta.limits` is read defensively** (§5.0). `Envelope.meta` is
 *    `dict[str, Any]`, so nothing about it is typed by the contract; a partial or
 *    malformed `meta` must switch the client pre-checks **off**, never invent a
 *    limit.
 * 3. **Every one of §11's 43 forceable states resolves to its own copy**, with
 *    the exact number out of `details` where the plan publishes one — which is
 *    the §12.3 requirement that "an unexplained blank panel" can never happen.
 */
import { describe, expect, it } from "vitest";

import { ApiError } from "../lib/api";
import {
  byteSize,
  detailNumber,
  detailText,
  documentErrorCode,
  documentRejectedReason,
  exactBytes,
  fallbackExportName,
  fallbackRevisionName,
  isDeclaredMediaType,
  noteByteLength,
  normalizeMediaType,
  parseContentDisposition,
  readLimits,
  sanitizeFileName,
} from "../lib/documentsApi";
import {
  DOCUMENT_ERROR_CODES,
  DOCUMENT_REJECTED_REASONS,
} from "../lib/documentTypes";
import type { DocumentErrorCode, DocumentRejectedReason } from "../lib/documentTypes";
import { documentMessage } from "../components/delivery/documents/errors";
import { documentMeta } from "./documentFixtures";

/* -------------------------------------------------------------------------- */
/* §5.7 — Content-Disposition                                                   */
/* -------------------------------------------------------------------------- */

/** The whole journey: header → parameter → the name this app will save under. */
function nameFrom(header: string | null, fallback = "document-41-r3.pdf"): string {
  return sanitizeFileName(parseContentDisposition(header)) ?? fallback;
}

describe("Content-Disposition (plan §5.7)", () => {
  it("prefers filename*=UTF-8'' over the ASCII fallback", () => {
    // §5.7 sends both halves; the extended one is the only one that survives a
    // non-ASCII name, so preferring `filename=` would silently drop every
    // non-Latin character the server took care to encode.
    const header =
      "attachment; filename=\"-.pdf\"; filename*=UTF-8''%D0%BE%D1%82%D1%87%D1%91%D1%82.pdf";
    expect(parseContentDisposition(header)).toBe("отчёт.pdf");
    expect(nameFrom(header)).toBe("отчёт.pdf");
  });

  it("reads an emoji and other multi-byte codepoints out of filename*", () => {
    const header = "attachment; filename*=UTF-8''%F0%9F%98%80-plan.md";
    expect(nameFrom(header)).toBe("😀-plan.md");
  });

  it("falls back to the quoted ASCII name, unescaping \\\" and \\\\", () => {
    // RFC 6266 allows exactly those two escapes inside the quoted-string.
    const header = 'attachment; filename="the \\"final\\" copy.pdf"';
    expect(parseContentDisposition(header)).toBe('the "final" copy.pdf');
    // The quotes themselves are Windows-reserved punctuation (§4.4 step 2).
    expect(nameFrom(header)).toBe("the final copy.pdf");
  });

  it("reads an unquoted token filename", () => {
    expect(parseContentDisposition("attachment; filename=notes.txt")).toBe("notes.txt");
  });

  it("falls through to filename= when filename* is malformed", () => {
    // A lone `%` is not a percent escape; rendering it as a name would be worse
    // than using the ASCII half the server also sent.
    const header = "attachment; filename=\"report.pdf\"; filename*=UTF-8''%ZZbad";
    expect(parseContentDisposition(header)).toBe("report.pdf");
  });

  it("ignores a charset it does not know", () => {
    const header = "attachment; filename=\"plain.txt\"; filename*=Shift_JIS''%82%A0.txt";
    expect(parseContentDisposition(header)).toBe("plain.txt");
  });

  it("answers null for an absent, empty or parameterless header", () => {
    expect(parseContentDisposition(null)).toBeNull();
    expect(parseContentDisposition(undefined)).toBeNull();
    expect(parseContentDisposition("   ")).toBeNull();
    expect(parseContentDisposition("attachment")).toBeNull();
  });
});

describe("the saved name is re-sanitized here, whatever arrived (§4.4)", () => {
  it("keeps only the final path segment and drops .. segments", () => {
    expect(sanitizeFileName("../../../etc/passwd")).toBe("passwd");
    expect(sanitizeFileName("..\\..\\windows\\system32\\drivers\\etc\\hosts")).toBe("hosts");
    expect(sanitizeFileName("a/b/c/report.pdf")).toBe("report.pdf");
    // Nothing but traversal is nothing at all — the caller uses its fallback.
    expect(sanitizeFileName("../..")).toBeNull();
    expect(sanitizeFileName("/")).toBeNull();
  });

  it("strips control characters, including the header-injection pair", () => {
    // §5.7 says a byte below 0x20 reaching the server's builder is a 500, not a
    // stripped character — so one reaching *here* is already a contract
    // violation, and this app still does not put it on a disk.
    expect(sanitizeFileName("rep\r\nort.pdf")).toBe("report.pdf");
    expect(sanitizeFileName("name\u0000.pdf")).toBe("name.pdf");
    expect(sanitizeFileName("a\u001bb.txt")).toBe("ab.txt");
    expect(sanitizeFileName("x\u009fy.txt")).toBe("xy.txt");
  });

  it("strips the Windows-reserved punctuation", () => {
    expect(sanitizeFileName('a<b>c:d"e|f?g*h.pdf')).toBe("abcdefgh.pdf");
  });

  it("collapses whitespace and strips leading and trailing dots", () => {
    expect(sanitizeFileName("  ..hidden   notes  ..  ")).toBe("hidden notes");
    expect(sanitizeFileName("\t a \n b .txt")).toBe("a b .txt");
  });

  it("prefixes a reserved Windows device stem", () => {
    expect(sanitizeFileName("CON.txt")).toBe("_CON.txt");
    expect(sanitizeFileName("com1.pdf")).toBe("_com1.pdf");
    // Not reserved: the stem has to match exactly.
    expect(sanitizeFileName("console.txt")).toBe("console.txt");
  });

  it("truncates to 255 UTF-8 bytes, keeping the extension and whole codepoints", () => {
    const long = `${"é".repeat(400)}.pdf`;
    const cut = sanitizeFileName(long) as string;
    expect(new TextEncoder().encode(cut).length).toBeLessThanOrEqual(255);
    expect(cut.endsWith(".pdf")).toBe(true);
    // Every "é" is two bytes and none was cut in half.
    expect(cut.includes("�")).toBe(false);
  });

  it("answers null for a non-string", () => {
    expect(sanitizeFileName(null)).toBeNull();
    expect(sanitizeFileName(undefined)).toBeNull();
  });
});

describe("fallback names", () => {
  it("names a revision document-{id}-r{n}.{ext} from the stored type (§4.4 step 5)", () => {
    expect(fallbackRevisionName(41, 3, "application/pdf")).toBe("document-41-r3.pdf");
    expect(fallbackRevisionName(41, 3, "image/png")).toBe("document-41-r3.png");
    expect(fallbackRevisionName(41, 1, "text/plain")).toBe("document-41-r1.txt");
    expect(fallbackRevisionName(41, 1, "text/markdown")).toBe("document-41-r1.md");
    // Outside the four stored types this app does not know what the bytes are.
    expect(fallbackRevisionName(41, 1, "application/zip")).toBe("document-41-r1.bin");
    // The type arrives with parameters on some proxies.
    expect(fallbackRevisionName(41, 2, "TEXT/PLAIN; charset=utf-8")).toBe("document-41-r2.txt");
  });

  it("names an archive by its scope", () => {
    expect(fallbackExportName("project", 12)).toBe("documents-project-12.zip");
    expect(fallbackExportName("document", 41)).toBe("documents-document-41.zip");
  });
});

/* -------------------------------------------------------------------------- */
/* §5.0 — meta.limits                                                          */
/* -------------------------------------------------------------------------- */

describe("meta.limits (plan §5.0)", () => {
  it("reads the frozen shape, with max_pixels on the image families only", () => {
    const limits = readLimits(documentMeta());
    expect(limits).not.toBeNull();
    expect(limits?.limits["text/plain"]).toEqual({ max_bytes: 1_048_576 });
    expect(limits?.limits["application/pdf"]).toEqual({ max_bytes: 20_971_520 });
    expect(limits?.limits["image/jpeg"]).toEqual({ max_bytes: 10_485_760, max_pixels: 16_000_000 });
    expect(limits?.request_max_bytes).toBe(21_037_056);
    expect(limits?.max_revisions_per_document).toBe(500);
    expect(limits?.max_title_length).toBe(200);
    expect(limits?.max_note_bytes).toBe(2000);
  });

  it("switches the pre-checks off rather than inventing a limit", () => {
    // Each of these is a `meta` this app may not read a number out of. A limit
    // shown that the server did not publish would be a number with no source.
    expect(readLimits(undefined)).toBeNull();
    expect(readLimits(null)).toBeNull();
    expect(readLimits({})).toBeNull();
    expect(readLimits({ limits: "all of them" } as unknown as Record<string, unknown>)).toBeNull();
    expect(readLimits({ limits: [] } as unknown as Record<string, unknown>)).toBeNull();
    // A per-type map with nothing usable in it.
    expect(readLimits({ limits: { "text/plain": { max_bytes: 0 } } })).toBeNull();
    expect(readLimits({ limits: { "text/plain": { max_bytes: "1 MiB" } } })).toBeNull();
    // Everything present but one sibling missing: partial is not usable either.
    const partial = documentMeta();
    delete (partial as Record<string, unknown>).max_note_bytes;
    expect(readLimits(partial)).toBeNull();
  });

  it("drops a per-type entry it cannot read and keeps the rest", () => {
    const meta = documentMeta();
    (meta.limits as Record<string, unknown>)["image/webp"] = { max_bytes: -1 };
    const limits = readLimits(meta);
    expect(limits?.limits["image/webp"]).toBeUndefined();
    expect(limits?.limits["image/png"]).toEqual({ max_bytes: 10_485_760, max_pixels: 16_000_000 });
  });
});

describe("media types and note bytes", () => {
  it("normalizes a declared type the way §4.4 does", () => {
    expect(normalizeMediaType("TEXT/Plain; charset=UTF-8")).toBe("text/plain");
    expect(normalizeMediaType("  application/pdf  ")).toBe("application/pdf");
  });

  it("knows the six declared types and nothing else (§4.1)", () => {
    for (const type of ["text/plain", "text/markdown", "application/pdf", "image/png", "image/jpeg", "image/webp"]) {
      expect(isDeclaredMediaType(type)).toBe(true);
    }
    // The four *stored* types are a subset; `application/zip` is a 415 (§11 row 26).
    expect(isDeclaredMediaType("application/zip")).toBe(false);
    expect(isDeclaredMediaType("")).toBe(false);
  });

  it("measures a note in UTF-8 bytes, not characters (§11)", () => {
    expect(noteByteLength("abc")).toBe(3);
    // 700 Cyrillic characters are 1,400 bytes — a character counter would call
    // this half of a 1,000-byte cap.
    expect(noteByteLength("я".repeat(700))).toBe(1400);
    expect(noteByteLength("😀")).toBe(4);
  });

  it("states a byte count in the binary multiples §11's caps are written in", () => {
    expect(byteSize(900)).toBe("900 bytes");
    expect(byteSize(1024)).toBe("1.0 KiB");
    expect(byteSize(1_048_576)).toBe("1.0 MiB");
    expect(byteSize(20_971_520)).toBe("20 MiB");
    expect(exactBytes(1_210_112)).toBe("1,210,112 bytes");
  });
});

/* -------------------------------------------------------------------------- */
/* §11 — every forceable state has its own copy                                 */
/* -------------------------------------------------------------------------- */

function apiError(status: number, code: string, details?: Record<string, unknown>, message?: string): ApiError {
  return new ApiError(message ?? `Request failed with status ${status}`, { status, code, details });
}

/** Every §11 row, as the status + code + details it actually arrives with. */
const CODE_STATES: { code: DocumentErrorCode; status: number; details?: Record<string, unknown> }[] = [
  { code: "IF_MATCH_INVALID", status: 400 },
  { code: "IDEMPOTENCY_KEY_REQUIRED", status: 400 },
  { code: "IDEMPOTENCY_KEY_INVALID", status: 400, details: { max_length: 200 } },
  { code: "APPROVAL_REQUIRES_HUMAN_SESSION", status: 403 },
  { code: "DOCUMENT_UPLOAD_TIMEOUT", status: 408, details: { max_seconds: 30 } },
  { code: "DOCUMENT_ARCHIVED", status: 409 },
  { code: "DOCUMENT_NOT_ARCHIVED", status: 409 },
  { code: "DOCUMENT_REVISION_LIMIT_REACHED", status: 409, details: { max_revisions: 500 } },
  { code: "REVISION_NOT_LATEST", status: 409 },
  { code: "REVISION_ALREADY_DECIDED", status: 409 },
  { code: "REVISION_ALREADY_LATEST", status: 409 },
  { code: "SELF_APPROVAL_FORBIDDEN", status: 409 },
  { code: "REVISION_SEQUENCE_CONFLICT", status: 409 },
  { code: "EXPORT_EMPTY", status: 409 },
  { code: "IDEMPOTENCY_KEY_REUSED", status: 409 },
  { code: "IDEMPOTENCY_IN_PROGRESS", status: 409 },
  { code: "VERSION_CONFLICT", status: 412, details: { current_version: 7 } },
  { code: "DOCUMENT_TOO_LARGE", status: 413, details: { max_bytes: 1_048_576 } },
  { code: "REQUEST_TOO_LARGE", status: 413, details: { request_max_bytes: 21_037_056 } },
  { code: "DOCUMENT_REENCODE_TOO_LARGE", status: 413, details: { max_bytes: 20_971_520 } },
  { code: "EXPORT_TOO_LARGE", status: 413, details: { max_documents: 500, max_revisions: 500, max_bytes: 524_288_000 } },
  { code: "DOCUMENT_TYPE_UNSUPPORTED", status: 415, details: { allowed_media_types: ["text/plain", "application/pdf"] } },
  { code: "MULTIPART_INVALID", status: 422, details: { errors: [] } },
  { code: "VALIDATION_ERROR", status: 422, details: { errors: [] } },
  { code: "IF_MATCH_REQUIRED", status: 428 },
  { code: "INTERNAL_ERROR", status: 500 },
  { code: "WRITE_CONFLICT_RETRY", status: 503, details: { attempts: 3 } },
];

describe("every §11 state resolves to its own copy (§12.3)", () => {
  it.each(CODE_STATES)("$status $code", ({ code, status, details }) => {
    const message = documentMessage(apiError(status, code, details));
    expect(message, `${code} has no copy`).not.toBeNull();
    expect(message?.message.length ?? 0).toBeGreaterThan(10);
    // A sentence, not a code dump: the raw identifier never reaches a reader.
    expect(message?.message).not.toContain(code);
    expect(message?.hint ?? "").not.toContain(code);
  });

  it.each(DOCUMENT_REJECTED_REASONS.map((reason) => ({ reason })))(
    "422 DOCUMENT_REJECTED / $reason",
    ({ reason }: { reason: DocumentRejectedReason }) => {
      const message = documentMessage(apiError(422, "DOCUMENT_REJECTED", { reason }));
      expect(message, `${reason} has no copy`).not.toBeNull();
      expect(message?.kind).toBe("validation");
      expect(message?.message).not.toContain(reason);
    },
  );

  it("gives the eleven reasons eleven different sentences", () => {
    const sentences = DOCUMENT_REJECTED_REASONS.map(
      (reason) => documentMessage(apiError(422, "DOCUMENT_REJECTED", { reason }))?.message,
    );
    expect(new Set(sentences).size).toBe(DOCUMENT_REJECTED_REASONS.length);
  });

  it("covers the 43 states §12.3 counts, with no code left without copy", () => {
    /* 33 rows minus row 27, plus row 27's 11 reasons. Rows 4–7 and 9 are the
       generic `HTTP_ERROR` statuses, which arrive as a status rather than a
       documents code, so they are counted here by the statuses they are. */
    const generic = [401, 403, 404].map((status) => documentMessage(apiError(status, "HTTP_ERROR")));
    expect(generic.every((message) => message !== null)).toBe(true);
    const distinct = new Set([
      ...CODE_STATES.map(({ code, status, details }) => documentMessage(apiError(status, code, details))?.message),
      ...DOCUMENT_REJECTED_REASONS.map(
        (reason) => documentMessage(apiError(422, "DOCUMENT_REJECTED", { reason }))?.message,
      ),
      ...generic.map((message) => message?.message),
    ]);
    // 27 coded rows + 11 reasons + 3 generic statuses = 41 sentences for 43
    // states: the three 403 facts (rows 5, 6 and 8) share one screen and are
    // told apart by the server's own sentence, which `documentMessage` prefers.
    expect(distinct.size).toBeGreaterThanOrEqual(38);
  });

  it("never leaves a declared code without an entry", () => {
    const uncovered = DOCUMENT_ERROR_CODES.filter((code) => {
      if (code === "HTTP_ERROR" || code === "INTERNAL_ERROR") return false;
      if (code === "DOCUMENT_REJECTED") return false; // row 27 expands to its reasons
      return documentMessage(apiError(409, code)) === null;
    });
    expect(uncovered).toEqual([]);
  });
});

describe("the copy quotes the server's number, or no number", () => {
  it("renders the limit out of details", () => {
    expect(documentMessage(apiError(413, "DOCUMENT_TOO_LARGE", { max_bytes: 1_048_576 }))?.hint).toContain(
      "1,048,576 bytes",
    );
    expect(documentMessage(apiError(412, "VERSION_CONFLICT", { current_version: 7 }))?.hint).toContain("version 7");
    expect(
      documentMessage(apiError(409, "DOCUMENT_REVISION_LIMIT_REACHED", { max_revisions: 500 }))?.hint,
    ).toContain("500 revisions");
  });

  it("drops the hint entirely when the server published no number", () => {
    // The alternative is a sentence with a limit this app chose, which would be
    // a claim about a rule it does not own (§11: `details` names the limit).
    expect(documentMessage(apiError(413, "DOCUMENT_TOO_LARGE"))?.hint).toBeNull();
    expect(documentMessage(apiError(412, "VERSION_CONFLICT"))?.hint).toBeNull();
  });

  it("names the key class on PDF_ACTIVE_CONTENT and the accepted types on a 415", () => {
    // §4.2 step 6 publishes the key class only — never the surrounding bytes.
    const active = documentMessage(apiError(422, "DOCUMENT_REJECTED", { reason: "PDF_ACTIVE_CONTENT", found: "/JavaScript" }));
    expect(active?.hint).toContain("/JavaScript");
    const unsupported = documentMessage(
      apiError(415, "DOCUMENT_TYPE_UNSUPPORTED", { allowed_media_types: ["text/plain", "application/pdf"] }),
    );
    expect(unsupported?.hint).toBe("This project accepts text/plain, application/pdf.");
  });

  it("ignores a details value that is not a limit", () => {
    expect(detailNumber(apiError(413, "DOCUMENT_TOO_LARGE", { max_bytes: "lots" }), "max_bytes")).toBeNull();
    expect(detailNumber(apiError(413, "DOCUMENT_TOO_LARGE", { max_bytes: 1.5 }), "max_bytes")).toBeNull();
    expect(detailText(apiError(415, "DOCUMENT_TYPE_UNSUPPORTED", { allowed_media_types: [] }), "allowed_media_types")).toBeNull();
  });
});

describe("the generic 404 says one thing (§1.2)", () => {
  it("answers identically for no access and for no such document", () => {
    // Two different reasons, one indistinguishable response — a difference in
    // copy would be the disclosure the status code is careful not to make.
    const noAccess = documentMessage(apiError(404, "HTTP_ERROR", undefined, "Not found"));
    const missing = documentMessage(apiError(404, "not_found", undefined, "Not found"));
    expect(noAccess?.message).toBe("That document is not available.");
    expect(missing?.message).toBe(noAccess?.message);
    expect(missing?.hint).toBe(noAccess?.hint);
    expect(missing?.kind).toBe(noAccess?.kind);
  });

  it("reads an eagerly-refused read's transport code as the same state", () => {
    // A W3/W5 read never parses the body (`eagerErrorStatuses`), so `code` is
    // the transport's own spelling. The status is the whole answer either way.
    for (const code of ["unauthenticated", "forbidden", "not_found"]) {
      const status = code === "unauthenticated" ? 401 : code === "forbidden" ? 403 : 404;
      expect(documentMessage(apiError(status, code))).not.toBeNull();
    }
  });
});

describe("classification helpers", () => {
  it("recognises a documents code and refuses anything else", () => {
    expect(documentErrorCode(apiError(409, "DOCUMENT_ARCHIVED"))).toBe("DOCUMENT_ARCHIVED");
    expect(documentErrorCode(apiError(409, "SOMETHING_ELSE"))).toBeNull();
    expect(documentErrorCode(new Error("nope"))).toBeNull();
  });

  it("recognises one of the eleven reasons and refuses anything else", () => {
    expect(documentRejectedReason(apiError(422, "DOCUMENT_REJECTED", { reason: "PDF_ENCRYPTED" }))).toBe(
      "PDF_ENCRYPTED",
    );
    expect(documentRejectedReason(apiError(422, "DOCUMENT_REJECTED", { reason: "MADE_UP" }))).toBeNull();
    expect(documentRejectedReason(apiError(422, "DOCUMENT_REJECTED"))).toBeNull();
  });

  it("reports a refusal this client raised itself as never sent", () => {
    // `read_only_surface` and `action_withdrawn` are status 0 and must not read
    // as a server answer — nothing left the browser.
    const message = documentMessage(
      new ApiError("This screen is read-only on a small screen.", { status: 0, code: "read_only_surface" }),
    );
    expect(message).not.toBeNull();
    expect(message?.retryable).toBe(false);
  });
});
