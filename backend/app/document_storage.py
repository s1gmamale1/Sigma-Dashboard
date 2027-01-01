"""W6 delivery documents: validation, storage and export serialization.

The seam Leonardo's router calls (plan §4.4). Like :mod:`backend.app.icons`,
this module touches no network, raises no HTTP, reads no socket and never
commits: the route owns authorization, the streamed byte cap, ``If-Match``, the
project write lock, idempotency and the audit row.

Four rules shape everything below.

1. **Order is the security property.** An unsupported declared type is settled
   before the cap, the cap before any content is looked at, and content before
   anything is re-encoded (§5.4 steps 5, 8). Nothing expensive runs on bytes a
   cheap check already refuses.
2. **No payload text ever reaches the caller.** :class:`DocumentRejected`
   carries a contract code, a fixed message and an **allowlisted** detail dict
   that names *the limit that was breached* — never a decoder message, never a
   filename, never a measurement of the payload (§11). Every raise that wraps
   another exception uses ``from None``, so no chained traceback smuggles
   decoder text out.
3. **Uninspectable means refused.** The PDF gate (§4.2) is a bounded heuristic,
   not a parser: it refuses obvious active content, refuses anything it cannot
   see into, and rewrites not one byte. Cost is bounded by construction —
   20 MiB in, 50 MiB inflated, no object graph, no recursion.
4. **Text is byte-exact.** No CRLF→LF, no BOM strip, no trailing-newline fix,
   anywhere (§4.1). ``sha256`` and ``size_bytes`` are over the bytes as
   uploaded, so a client that hashes what it sent gets the digest the API
   publishes.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import IO, Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import icons

# --------------------------------------------------------------------------- #
# Families, limits and stored types (§4.1, §11).
# --------------------------------------------------------------------------- #

#: The six types a client may declare on the `file` part. The route answers 415
#: `DOCUMENT_TYPE_UNSUPPORTED` for anything outside this set; this module
#: re-checks it as the backstop for every other caller.
DECLARED_MEDIA_TYPES: frozenset[str] = frozenset(
    {
        "text/plain",
        "text/markdown",
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
    }
)

#: Upload cap per **declared** type. The route enforces the same number on the
#: streamed bytes before the part is complete; this is the one value that
#: becomes `details.max_bytes` (§11).
MAX_INPUT_BYTES: dict[str, int] = {
    "text/plain": 1_048_576,
    "text/markdown": 1_048_576,
    "application/pdf": 20_971_520,
    "image/png": 10_485_760,
    "image/jpeg": 10_485_760,
    "image/webp": 10_485_760,
}

#: Cap on the bytes actually stored, after any re-encode. A 10 MiB photographic
#: JPEG can grow as a PNG, which is the case this bound exists for.
MAX_STORED_BYTES = 20_971_520

#: Six declared types, four stored ones: every image family stores as PNG,
#: because `icons.normalize_icon` re-encodes from raw pixel data unconditionally.
STORED_MEDIA_TYPES: frozenset[str] = frozenset(
    {"text/plain", "text/markdown", "application/pdf", "image/png"}
)

#: The frozen extension mapping of §4.4 step 5 — one rule, no family
#: exceptions. The stored name never contradicts the **stored** type.
EXTENSIONS: dict[str, str] = {
    "image/png": ".png",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
}

#: An upload of zero bytes is refused; this is the `min_bytes` detail.
MIN_INPUT_BYTES = 1

#: `original_filename` and each ZIP member's final path component, in **bytes**
#: of UTF-8, not characters (§11).
MAX_FILENAME_BYTES = 255
MAX_MEMBER_NAME_BYTES = 255

#: The two hard bounds on the PDF scan (§4.2 step 3). Both travel in
#: `PDF_UNINSPECTABLE`'s details, always together.
PDF_MAX_INFLATED_BYTES = 52_428_800
PDF_MAX_INFLATE_RATIO = 100

_TEXT_MEDIA_TYPES = frozenset({"text/plain", "text/markdown"})
_IMAGE_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})

# --------------------------------------------------------------------------- #
# Refusals (§11).
# --------------------------------------------------------------------------- #

#: The 11 `DOCUMENT_REJECTED` reasons of §11, which are 422 at the route.
REJECTION_REASONS: frozenset[str] = frozenset(
    {
        "EMPTY_FILE",
        "TYPE_MISMATCH",
        "TEXT_NOT_UTF8",
        "TEXT_CONTAINS_NUL",
        "IMAGE_DECODE_FAILED",
        "IMAGE_TOO_MANY_PIXELS",
        "IMAGE_ANIMATED",
        "PDF_MALFORMED",
        "PDF_ACTIVE_CONTENT",
        "PDF_ENCRYPTED",
        "PDF_UNINSPECTABLE",
    }
)

#: The three outcomes that are **not** 422 and therefore have no
#: `details.reason`. `DocumentRejected` is the only exception mechanism in this
#: module, so these are raised under the §11 `error.code` itself and the route
#: maps the code straight to its status: 415, 413 and 413.
NON_REJECTION_CODES: frozenset[str] = frozenset(
    {"DOCUMENT_TYPE_UNSUPPORTED", "DOCUMENT_TOO_LARGE", "DOCUMENT_REENCODE_TOO_LARGE"}
)

#: The complete allowlist of `details` keys (§4.4). Anything else — decoder
#: text, a filename, a measurement of the payload — is not a limit and has no
#: business in a response body.
DETAIL_KEYS: frozenset[str] = frozenset(
    {
        "max_bytes",
        "max_pixels",
        "max_side",
        "max_frames",
        "min_bytes",
        "max_inflated_bytes",
        "max_inflate_ratio",
        "found",
    }
)

#: One fixed message per code, for the same reason `icons._MESSAGES` is fixed:
#: a message assembled from an exception, a filename or a dimension is an
#: information channel out of the validator.
_MESSAGES: dict[str, str] = {
    "DOCUMENT_TYPE_UNSUPPORTED": "That file type cannot be uploaded as a document.",
    "DOCUMENT_TOO_LARGE": "The upload is larger than the limit for its type.",
    "DOCUMENT_REENCODE_TOO_LARGE": "The image is too large to store once re-encoded.",
    "EMPTY_FILE": "The upload is empty.",
    "TYPE_MISMATCH": "The file's contents do not match the type it was uploaded as.",
    "TEXT_NOT_UTF8": "The text file is not valid UTF-8.",
    "TEXT_CONTAINS_NUL": "The text file contains a NUL byte.",
    "IMAGE_DECODE_FAILED": "The image could not be read as a valid image.",
    "IMAGE_TOO_MANY_PIXELS": "The image is too large in pixel dimensions.",
    "IMAGE_ANIMATED": "The image must be a single still frame, not an animation.",
    "PDF_MALFORMED": "The PDF is malformed.",
    "PDF_ACTIVE_CONTENT": "The PDF contains active content.",
    "PDF_ENCRYPTED": "The PDF is encrypted and cannot be inspected.",
    "PDF_UNINSPECTABLE": "The PDF could not be fully inspected, so it was refused.",
}

#: Fallback for a code this module does not know, so a future caller cannot turn
#: a typo into a `KeyError` traceback (the `icons` precedent).
_FALLBACK_MESSAGE = "The upload was refused."


class DocumentRejected(Exception):
    """An upload was refused. The **only** exception this module raises for a
    rejected payload — validation, caps and the unsupported-type backstop alike.

    `code` is the §11 `details.reason` for the 11 reasons of
    :data:`REJECTION_REASONS`, and the §11 `error.code` itself for the three
    non-422 outcomes of :data:`NON_REJECTION_CODES`. `details` carries only
    :data:`DETAIL_KEYS`, and only the limit that was breached.

    A non-allowlisted key is a bug in *this* module, not a refusal, so it raises
    ``ValueError`` out of the constructor rather than publishing the key: on a
    platform route that surfaces as the middleware's 500, which is the right
    answer for "the validator tried to leak something".
    """

    def __init__(self, code: str, **details: int | str) -> None:
        unknown = sorted(set(details) - DETAIL_KEYS)
        if unknown:
            raise ValueError(
                "DocumentRejected details may only carry the allowlisted keys;"
                f" refusing {', '.join(unknown)}"
            )
        self.code = code
        self.details: dict[str, int | str] = dict(details)
        super().__init__(_MESSAGES.get(code, _FALLBACK_MESSAGE))


class DocumentContentMissing(RuntimeError):
    """A revision row exists but its contents row does not (§3.3).

    Deliberately neither an HTTP exception nor a :class:`DocumentRejected`: it
    is a system fault, not a refusal, so it must reach the platform middleware
    and become a **500 `INTERNAL_ERROR`**. A 404 here would hide a corrupted
    aggregate behind "not found"; a `DocumentRejected` would blame the caller
    for a row they never touched. Carries the revision id only — an id the
    caller already named, never any content.
    """


@dataclass(frozen=True)
class StoredDocument:
    """What the route writes: the bytes, the **stored** type, and the final name.

    `content_type` is the stored type, so an uploaded JPEG or WebP reads back
    `image/png`; `filename` is the final sanitized name of §4.4, with the
    extension set from `content_type`. `sha256` and `size_bytes` are over
    `data` — the stored bytes, after any re-encode.
    """

    data: bytes
    content_type: str
    size_bytes: int
    sha256: str
    filename: str


# --------------------------------------------------------------------------- #
# Declared type and raw filename (§4.4, §5.4 step 6).
# --------------------------------------------------------------------------- #


def normalize_media_type(declared: str) -> str:
    """Lower-case, parameters stripped: ``Text/Plain; charset=utf-8`` → ``text/plain``.

    Returns the normalized string **even when it names no supported type** —
    the route decides membership against :data:`DECLARED_MEDIA_TYPES` and needs
    the normalized value for the idempotency fingerprint either way (§5.4
    step 6), including for a request it is about to refuse with a 415.
    """
    return declared.split(";", 1)[0].strip().lower()


def normalize_filename(raw: str) -> str:
    """NFC + trim, and nothing else — the fingerprint input of §5.4 step 6.

    Deliberately *not* the sanitizer: the fingerprint has to be computable
    before validation knows the stored type, and two uploads whose raw names
    differ must not collide under one idempotency key.
    """
    return unicodedata.normalize("NFC", raw).strip()


# --------------------------------------------------------------------------- #
# Filename sanitization (§4.4 steps 1-7).
# --------------------------------------------------------------------------- #

#: Punctuation Windows refuses in a filename. `/`, `\` and `..` are handled by
#: step 1, and `CR`/`LF`/`"` are removed here as well as by step 2's control
#: strip, which is what lets §5.7 treat any surviving control byte as a 500.
_WINDOWS_RESERVED_CHARS = '<>:"|?*'

#: Device names Windows resolves before it looks at the filesystem, so
#: `CON.pdf` is a device, not a file — and so are `CON.notes.txt` and `CON .txt`,
#: because the name it resolves is the part before the **first** dot with
#: trailing spaces ignored. Prefixed rather than rejected.
_WINDOWS_DEVICE_STEMS: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{digit}" for digit in range(1, 10)}
    | {f"LPT{digit}" for digit in range(1, 10)}
)

#: Unicode categories dropped wholesale in step 2. `Cc` is exactly C0, DEL and
#: C1; `Cs` is the lone surrogates a `surrogateescape`-decoded multipart header
#: can carry, which would raise on `.encode("utf-8")` and make the stored name
#: not valid UTF-8 at all.
_DROPPED_CATEGORIES = frozenset({"Cc", "Cs"})

_WHITESPACE_RUN = re.compile(r"\s+")
_PATH_SEPARATORS = re.compile(r"[/\\]")

#: Step 7's fallback stem, used when sanitization leaves nothing at all.
_FALLBACK_STEM = "document"

#: A collision loop that has tried this many suffixes is a bug, not a name
#: clash; the bound keeps `archive_member_name` from spinning.
_MAX_COLLISION_SUFFIXES = 10_000

#: Characters that mean one thing to a person reading a **ZIP member path** and
#: another to `str.split("/")`, mapped to what they imitate (§8, W6-M4). Applied
#: by :func:`archive_member_name` alone — see its docstring for why the stored
#: upload name is deliberately left out of this.
#:
#: Two classes, and the mapping says which is which. A bidi control is deleted
#: (``None``): it is not a separator and nobody names a file with one, but it can
#: reverse how the rest of the name is displayed, so `evil<RLO>txt.exe` shows in
#: a listing as `evil.exe` read backwards. A separator lookalike is replaced by
#: the real separator it imitates, which is stronger than dropping it: the
#: replacement happens *before* §4.4 step 1 splits, so `a／..／b.txt` is a path
#: with a final segment of `b.txt` exactly as `a/../b.txt` already was, rather
#: than a single name with `..` sitting in the middle of it.
_SPOOFED_SEPARATORS: dict[int, str | None] = {
    0x202A: None,  # LEFT-TO-RIGHT EMBEDDING
    0x202B: None,  # RIGHT-TO-LEFT EMBEDDING
    0x202C: None,  # POP DIRECTIONAL FORMATTING
    0x202D: None,  # LEFT-TO-RIGHT OVERRIDE
    0x202E: None,  # RIGHT-TO-LEFT OVERRIDE
    0x2066: None,  # LEFT-TO-RIGHT ISOLATE
    0x2067: None,  # RIGHT-TO-LEFT ISOLATE
    0x2068: None,  # FIRST STRONG ISOLATE
    0x2069: None,  # POP DIRECTIONAL ISOLATE
    0x200E: None,  # LEFT-TO-RIGHT MARK
    0x200F: None,  # RIGHT-TO-LEFT MARK
    0x061C: None,  # ARABIC LETTER MARK
    0x1735: "/",  # PHILIPPINE SINGLE PUNCTUATION
    0x2044: "/",  # FRACTION SLASH
    0x2215: "/",  # DIVISION SLASH
    0x27CB: "/",  # MATHEMATICAL RISING DIAGONAL
    0x29F8: "/",  # BIG SOLIDUS
    0xFF0F: "/",  # FULLWIDTH SOLIDUS
    0x1F67C: "/",  # VERY HEAVY SOLIDUS
    0x27CD: "\\",  # MATHEMATICAL FALLING DIAGONAL
    0x29F5: "\\",  # REVERSE SOLIDUS OPERATOR
    0x29F9: "\\",  # BIG REVERSE SOLIDUS
    0xFE68: "\\",  # SMALL REVERSE SOLIDUS
    0xFF3C: "\\",  # FULLWIDTH REVERSE SOLIDUS
    0x1F67D: "\\",  # VERY HEAVY REVERSE SOLIDUS
}


def _split_extension(name: str) -> tuple[str, str]:
    """``("notes", ".exe")`` — the **last** dot-segment is the extension.

    A leading dot is not an extension (`.gitignore` is a stem), which is why the
    index must be strictly positive. Steps 1-3 have already stripped leading
    dots by the time this runs on a sanitized name.
    """
    index = name.rfind(".")
    if index <= 0:
        return name, ""
    return name[:index], name[index:]


def _names_a_device(name: str) -> bool:
    """True when Windows would resolve `name` to a character device.

    The device is the part before the **first** dot — `CON.notes.txt` is `CON`,
    not `CON.notes` — and trailing spaces are ignored, so `CON .txt` is one too.
    Neither is what :func:`_split_extension` answers, which is why this is its
    own rule: that function finds the *extension*, and these two questions have
    different answers on the same name.
    """
    return name.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_DEVICE_STEMS


def _deviced_stem(stem: str, extension: str, limit_bytes: int) -> str:
    """`stem` with a `_` in front when `stem + extension` still names a device.

    Run on the **final** stem, after truncation and after the trailing space and
    dot strip, because both of those can turn an innocent name back into a
    device (`CON .txt` loses its space and becomes `CON.txt`). The byte cap is
    preserved by re-truncating against the room the `_` leaves, and `_` cannot
    begin a device name, so one pass is enough.
    """
    if not _names_a_device(stem + extension):
        return stem
    room = limit_bytes - len(extension.encode("utf-8")) - 1
    return "_" + _truncate_text(stem, max(room, 0)).rstrip(" .")


def _truncate_text(text: str, limit_bytes: int) -> str:
    """`text` cut to at most `limit_bytes` of UTF-8, never splitting a codepoint.

    ``errors="ignore"`` on the decode is what drops a half-written codepoint:
    the cut is made on the encoded bytes, because the limit is a byte limit.
    """
    if limit_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= limit_bytes:
        return text
    return encoded[:limit_bytes].decode("utf-8", "ignore")


def _sanitize_name(raw: str) -> str:
    """§4.4 steps 1-4, shared by the stored name and by ZIP member names (§8).

    Shared unchanged: the member name's extra pre-pass over separator lookalikes
    and bidi controls is :func:`archive_member_name`'s own, applied to the raw
    name before this runs, so both callers still get the same four steps.
    """
    # (1) The final path segment only: every `/`, `\` and `..` segment is gone,
    #     so `../../etc/passwd` is `passwd` and nothing here is ever a path.
    segments = [
        segment
        for segment in _PATH_SEPARATORS.split(raw)
        if segment not in ("", ".", "..")
    ]
    name = segments[-1] if segments else ""
    # (2) C0/C1 controls, lone surrogates and the Windows-reserved punctuation.
    name = "".join(
        character
        for character in name
        if unicodedata.category(character) not in _DROPPED_CATEGORIES
        and character not in _WINDOWS_RESERVED_CHARS
    )
    # (3) NFC, internal whitespace runs collapsed to one space, leading and
    #     trailing whitespace and dots stripped. Every whitespace character is
    #     a plain space after the collapse, hence the two-character strip set.
    name = _WHITESPACE_RUN.sub(" ", unicodedata.normalize("NFC", name)).strip(" .")
    # (4) A reserved device stem is prefixed, not rejected: `CON.pdf` → `_CON.pdf`.
    if _names_a_device(name):
        name = "_" + name
    return name


def _stored_filename(raw: str, stored_type: str) -> str:
    """The final stored name: §4.4 steps 1-7 against the **stored** media type.

    Steps 5-7 are here. The extension is *always* the stored type's — appended
    when absent, replaced when different, lower-cased when it already matches —
    so `report` → `report.txt`, `photo.JPG` → `photo.png` and `notes.exe` on a
    PDF → `notes.pdf`, and the stored name can never contradict the stored type.
    """
    extension = EXTENSIONS[stored_type]
    name = _sanitize_name(normalize_filename(raw))
    stem, current = _split_extension(name)
    if not current:
        stem = name
    # (6) 255 **bytes** of UTF-8 including the extension, whole codepoints only.
    #     Re-stripping afterwards keeps step 3's "no trailing space or dot"
    #     invariant true of the output, which a cut can otherwise reintroduce.
    stem = _truncate_text(stem, MAX_FILENAME_BYTES - len(extension.encode("utf-8")))
    stem = stem.rstrip(" .")
    # (7) Nothing survived: a name is still required by three contracts.
    if not stem:
        stem = _FALLBACK_STEM
    # (4, again) Step 4 ran on the name as uploaded; this is the name as stored,
    # and the two can differ by exactly the bytes that make a device name.
    return _deviced_stem(stem, extension, MAX_FILENAME_BYTES) + extension


# --------------------------------------------------------------------------- #
# Magic sniffing and the declared-vs-actual check (§11 `TYPE_MISMATCH`).
# --------------------------------------------------------------------------- #

#: The four families whose signature this module recognises, as
#: ``(family, ((offset, prefix), ...))``. `%PDF-` rather than a version prefix so
#: that a PDF of *any* version declared as text or as an image is still a
#: *mismatch* rather than a decode failure; the version check belongs to the PDF
#: validator, which accepts 1.0 through 2.0.
_MAGIC_FAMILIES: tuple[tuple[str, tuple[tuple[int, bytes], ...]], ...] = (
    ("pdf", ((0, b"%PDF-"),)),
    ("png", ((0, b"\x89PNG\r\n\x1a\n"),)),
    ("jpeg", ((0, b"\xff\xd8\xff"),)),
    ("webp", ((0, b"RIFF"), (8, b"WEBP"))),
)

#: The family a declared type commits to. Text commits to **none**: any
#: recognised signature under `text/plain` is a mismatch, which is how a
#: PDF-sniffing payload declared as text is refused.
_DECLARED_FAMILIES: dict[str, str | None] = {
    "text/plain": None,
    "text/markdown": None,
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpeg",
    "image/webp": "webp",
}


def _sniff_family(raw: bytes) -> str | None:
    """The known family `raw` begins with, or None for no recognisable signature."""
    for family, parts in _MAGIC_FAMILIES:
        if all(raw[offset : offset + len(prefix)] == prefix for offset, prefix in parts):
            return family
    return None


# --------------------------------------------------------------------------- #
# PDF — a bounded decoding scan, fail closed (§4.2).
# --------------------------------------------------------------------------- #

#: The header versions the ruling accepts at offset 0: PDF 1.0 through 2.0, i.e.
#: `%PDF-1.<digit>` and `%PDF-2.0`. Every other version — `%PDF-0.9`, `%PDF-2.1`,
#: `%PDF-3.0` — and anything malformed stays `PDF_MALFORMED`.
_PDF_HEADER = re.compile(rb"%PDF-(?:1\.[0-9]|2\.0)")

#: `%%EOF` must appear in this many trailing bytes. A classic `trailer` keyword
#: is deliberately **not** demanded: an xref-stream PDF — the kind that holds
#: `/ObjStm` at all — has none, so requiring one would refuse every modern file.
_PDF_EOF_WINDOW = 1024

_PDF_WHITESPACE = b"\x00\t\n\x0c\r "

#: Characters that end a name or keyword token. PDF's own delimiter set plus
#: whitespace; everything else is a "regular character".
_PDF_NON_REGULAR = frozenset(_PDF_WHITESPACE + b"()<>[]{}/%")

#: One name token: `/` followed by regular characters. Compiled rather than
#: hand-walked because a 20 MiB file of a million tiny objects carries millions
#: of names, and a per-character Python loop over those is the only thing in
#: this scan that would not be linear *in practice* as well as in theory.
_PDF_NAME = re.compile(rb"/([^\x00\t\n\x0c\r ()<>\[\]{}/%]*)")

#: The forbidden token classes of §4.2 step 6 — matched as **whole tokens**, so
#: `/JavaScripts` and `/AAPL` are not matches.
_PDF_ACTIVE_NAMES: frozenset[bytes] = frozenset(
    {
        b"JavaScript",
        b"JS",
        b"Launch",
        b"EmbeddedFile",
        b"OpenAction",
        b"AA",
        b"RichMedia",
        b"XFA",
        b"SubmitForm",
        b"ImportData",
    }
)

_PDF_ENCRYPT_NAME = b"Encrypt"

#: The two filter names this gate will inflate. `/Fl` is the inline-image
#: abbreviation rather than a legal stream filter, but accepting it only ever
#: means inspecting *more*, which is the safe direction to be wrong in.
_PDF_FLATE_NAMES: frozenset[bytes] = frozenset({b"FlateDecode", b"Fl"})

#: The four image codecs a stream may carry **uninflated** — and only beside
#: `/Subtype /Image`, see :func:`_filter_kind`. They are the one exception to
#: "an undecoded stream is refused", and they earn it because none of them is a
#: container: a DCT, JPX, CCITT or JBIG2 body decodes to samples, never to an
#: object graph, so there is no `/JS` a reader could find in one that this gate
#: would have had to inflate to see. The inline-image abbreviations of two of
#: them (`/DCT`, `/CCF`) are deliberately absent: an inline image is not a
#: stream, so as a stream `/Filter` they are a name no producer writes, and the
#: safe reading of a name nobody writes is to refuse it.
_PDF_IMAGE_CODEC_NAMES: frozenset[bytes] = frozenset(
    {b"DCTDecode", b"JPXDecode", b"CCITTFaxDecode", b"JBIG2Decode"}
)

#: Names whose every appearance in the raw file has to be accounted for by a
#: dictionary this scan actually classified (§4.2 step 5, the accounting below).
_PDF_WATCHED_NAMES: frozenset[bytes] = _PDF_FLATE_NAMES | {b"ObjStm"}

#: Names worth decoding at all. Every other token is settled by one set lookup,
#: which is what keeps the scan cheap on a file of a million names.
_PDF_INTERESTING: frozenset[bytes] = (
    _PDF_ACTIVE_NAMES | {_PDF_ENCRYPT_NAME} | _PDF_WATCHED_NAMES
)

_HEX_DIGITS = frozenset(b"0123456789abcdefABCDEF")

#: How much of a chunk boundary a name may straddle. The longest forbidden class
#: is `EmbeddedFile`, 36 bytes once every character is `#xx`-escaped; 64 leaves
#: room and keeps the carry a constant.
_PDF_NAME_CARRY = 64

#: Inflate output handed to the scanner at a time. Peak memory for the whole
#: scan is the input plus this, not the 50 MiB budget.
_PDF_INFLATE_CHUNK = 65_536

#: Compressed input handed to zlib at a time. Small on purpose: the per-stream
#: ratio allowance counts the input zlib is holding, so a slice is the most that
#: padding after the deflate data can ever add to it.
_PDF_INPUT_SLICE = 65_536

#: How far back from a `stream` keyword the matching dictionary is looked for,
#: and how much of it is tokenized. A dictionary larger than this is not one
#: this heuristic will reason about — and, since it cannot reason about it, one
#: it refuses rather than skips.
_PDF_MAX_DICT_BYTES = 65_536

#: How many tokens one indirect object's dictionary tree may hold before this
#: gate stops reading it. Reset per top-level object, so a file of thousands of
#: tiny objects never exhausts it; a single dictionary that does is refused.
_PDF_MAX_DICT_ITEMS = 4096

#: One run of PDF "regular characters" — a number, a keyword such as `R` or
#: `obj`, anything that is not a delimiter.
_PDF_REGULAR_RUN = re.compile(rb"[^\x00\t\n\x0c\r ()<>\[\]{}/%]+")

#: Where a literal string can end or nest, and where a comment can end. Both are
#: searched with `re` rather than walked byte by byte so that a megabyte-long
#: string costs one scan in C instead of a million Python iterations.
_PDF_STRING_EVENT = re.compile(rb"[\\()]")
_PDF_EOL = re.compile(rb"[\r\n]")

#: The first byte that ends a name or keyword token, used to walk off the end of
#: a name that straddled an inflate chunk boundary.
_PDF_DELIMITER = re.compile(rb"[\x00\t\n\x0c\r ()<>\[\]{}/%]")

_PDF_WHITESPACE_SET = frozenset(_PDF_WHITESPACE)
_PDF_INTEGER = re.compile(rb"[0-9]+")

#: Stand-ins for dictionary items whose *content* this gate never needs, only
#: their presence as one item: a string of either kind and an indirect reference
#: (`5 0 R`, three tokens that are one object). A NUL can never appear in a real
#: token — it is PDF whitespace — so neither can collide with one.
_PDF_STRING_ITEM = b"\x00string"
_PDF_INDIRECT_ITEM = b"\x00indirect"

#: The `null` keyword, as :func:`_lex_stream_dict` lexes it — one regular-character
#: run, with no leading `/`. A name is kept with its slash, so the keyword `null`
#: and the name `/null` are distinct items and can never be confused.
_PDF_NULL: Final = b"null"


class _PdfDict(tuple):  # type: ignore[type-arg]
    """One nested dictionary's items, in order.

    A `tuple` rather than a `list` so :func:`_dict_entries` cannot mistake it
    for an array. Its content is kept — rather than reduced to a stand-in, as it
    once was — because `/DecodeParms` is a nested dictionary this gate has to
    read before it will inflate the stream in front of it.
    """

    __slots__ = ()


def _pdf_uninspectable() -> DocumentRejected:
    """The one `PDF_UNINSPECTABLE` refusal, always carrying **both** bounds.

    §11 says "details carries max_inflated_bytes and max_inflate_ratio", with no
    per-cause variation, so a caller never has to work out which bound a given
    file tripped — the answer is "one of these two".
    """
    return DocumentRejected(
        "PDF_UNINSPECTABLE",
        max_inflated_bytes=PDF_MAX_INFLATED_BYTES,
        max_inflate_ratio=PDF_MAX_INFLATE_RATIO,
    )


def _decode_pdf_name(token: bytes) -> bytes:
    """A name token's bytes with every **well-formed** `#xx` escape decoded.

    §4.2 step 2: a PDF name may hex-escape any character, so `/J#61vaScript`
    *is* `/JavaScript` and must be compared decoded. A `#` that is not followed
    by two hex digits is not an escape at all — it stays the literal bytes it is,
    and well-formed escapes elsewhere in the same token still decode.

    Deliberately not a refusal. Every metadata-writing producer puts an XMP
    namespace URI ending in `#` into a stream, and a decoded name can only ever
    be *shorter* than its token, so a `#` left literal cannot hide a watched name
    either — it can only fail to be one.
    """
    if b"#" not in token:
        return token
    out = bytearray()
    index = 0
    length = len(token)
    while index < length:
        byte = token[index]
        if byte == 0x23:  # '#'
            pair = token[index + 1 : index + 3]
            if len(pair) == 2 and pair[0] in _HEX_DIGITS and pair[1] in _HEX_DIGITS:
                out.append(int(pair, 16))
                index += 3
                continue
        out.append(byte)
        index += 1
    return bytes(out)


@dataclass
class _NameFindings:
    """What a name scan saw. Verdicts are ordered by the caller, not by arrival.

    `watched` is the offset of every :data:`_PDF_WATCHED_NAMES` token, collected
    only for the scan over the **raw** file — offsets into an inflated stream
    would mean nothing — and used by the accounting of :func:`_scan_pdf`.
    """

    encrypted: bool = False
    # `active_name`, not `active`: `test_w5_last_admin` collects every write to
    # an attribute called `active` under `backend/app` as a possible account
    # demotion, and this one has nothing to do with accounts.
    active_name: bytes | None = None
    watched: list[int] | None = None


def _record_name(token: bytes, found: _NameFindings, offset: int = -1) -> None:
    """Decode one name token and fold it into `found`.

    A token at least :data:`_PDF_NAME_CARRY` bytes long is dropped undecoded:
    decoding shrinks a name by at most 3:1, so 64 bytes cannot become any of the
    classes below — the longest is `EmbeddedFile` at 12 — and this is what makes
    the contiguous scan see exactly what the chunked one does, where such a name
    is walked off rather than buffered.
    """
    if token in _PDF_INTERESTING:
        decoded = token
    elif b"#" in token and len(token) < _PDF_NAME_CARRY:
        decoded = _decode_pdf_name(token)
    else:
        return
    if decoded in _PDF_WATCHED_NAMES:
        if found.watched is not None:
            found.watched.append(offset)
        return
    if decoded == _PDF_ENCRYPT_NAME:
        found.encrypted = True
    elif decoded in _PDF_ACTIVE_NAMES and found.active_name is None:
        found.active_name = decoded


def _scan_names(data: bytes, found: _NameFindings) -> None:
    """Fold every name token in `data` into `found`.

    Returns early on `/Encrypt`: it is refused first (§4.2 step 6), so nothing
    found after it can change the answer.
    """
    for match in _PDF_NAME.finditer(data):
        _record_name(match.group(1), found, match.start())
        if found.encrypted:
            return


class _ChunkNameScanner:
    """:func:`_scan_names` over a stream arriving in chunks.

    A name straddling a chunk boundary is carried forward rather than split in
    two, which is what makes the inflate incremental without weakening the
    match. Two states, because a boundary can fall anywhere:

    * **carrying** — the chunk ended inside a name short enough to still be one
      of the classes this gate looks for, so the whole partial token waits for
      the next chunk. :data:`_PDF_NAME_CARRY` is 64 and the longest forbidden
      class is `EmbeddedFile`, 37 bytes once every character is `#xx`-escaped,
      so nothing interesting can outgrow the carry.
    * **inside an over-long name** — the partial token is already longer than
      any class could decode from, so its *content* no longer matters, however
      its escapes are written. Its **end** still does: the bytes after the
      boundary belong to that same name and must not be read as a fresh token,
      which is how an earlier version let a split name hand a `/Launch` to the
      next pass as if the name had ended. So the name is walked off to its first
      delimiter and nothing of it is buffered — the state across a boundary stays
      one flag, whatever the name's length.
    """

    def __init__(self, found: _NameFindings) -> None:
        self._found = found
        self._carry = b""
        self._long = False

    def feed(self, chunk: bytes) -> None:
        if self._long:
            delimiter = _PDF_DELIMITER.search(chunk)
            if delimiter is None:
                return
            self._long = False
            chunk = chunk[delimiter.start() :]
        data = self._carry + chunk
        self._carry = b""
        end = len(data)
        for match in _PDF_NAME.finditer(data):
            if match.end() == end:
                if end - match.start() <= _PDF_NAME_CARRY:
                    self._carry = data[match.start() :]
                else:
                    self._long = True
                return
            _record_name(match.group(1), self._found)

    def finish(self) -> None:
        self._long = False
        carry, self._carry = self._carry, b""
        for match in _PDF_NAME.finditer(carry):
            _record_name(match.group(1), self._found)


def _is_pdf_token(data: bytes, start: int, length: int) -> bool:
    """True when `data[start:start+length]` stands alone as a keyword token.

    This is what keeps `endstream` from being read as `stream`.
    """
    before = data[start - 1 : start] if start else b""
    after = data[start + length : start + length + 1]
    return (not before or before[0] in _PDF_NON_REGULAR) and (
        not after or after[0] in _PDF_NON_REGULAR
    )


def _locate_stream_body(data: bytes, keyword_end: int) -> tuple[bytes | None, int]:
    """``(body, resume_offset)`` for the stream whose keyword ends at `keyword_end`.

    The body runs from after the keyword's end-of-line to the next `endstream`
    keyword, less the one end-of-line the spec puts in front of `endstream` and
    does not count as stream data. `/Length` is deliberately not consulted: it
    is routinely an indirect reference, and resolving one is the object graph
    §4.2 refuses to build. ``None`` means the body could not be located at all,
    which the caller turns into a refusal.

    Spaces and tabs between the keyword and its end-of-line are skipped, because
    common readers accept them: treating them as the first bytes of the body
    would answer `PDF_UNINSPECTABLE` for a file every other reader opens. They
    are skipped **only** when an end-of-line really does follow, so a stream
    whose body begins immediately after the keyword still starts where it starts.
    """
    start = keyword_end
    probe = start
    while data[probe : probe + 1] in (b" ", b"\t"):
        probe += 1
    if data[probe : probe + 2] == b"\r\n":
        start = probe + 2
    elif data[probe : probe + 1] in (b"\n", b"\r"):
        start = probe + 1
    end = data.find(b"endstream", start)
    if end < 0:
        return None, len(data)
    body_end = end
    if data[body_end - 2 : body_end] == b"\r\n":
        body_end -= 2
    elif data[body_end - 1 : body_end] in (b"\n", b"\r"):
        body_end -= 1
    return data[start : max(body_end, start)], end + len(b"endstream")


def _skip_literal_string(data: bytes, index: int, stop: int) -> int | None:
    """The offset just past the literal string whose `(` precedes `index`.

    PDF literal strings nest their parentheses and escape with `\\`, so neither
    `bytes.find` nor a non-greedy regex can find the end of one. ``None`` means
    the string does not end before `stop`, which is how a region whose floor
    landed *inside* a string announces itself instead of being misread.
    """
    depth = 1
    position = index
    while position < stop:
        match = _PDF_STRING_EVENT.search(data, position, stop)
        if match is None:
            return None
        position = match.end()
        byte = match.group()
        if byte == b"\\":
            position += 1
        elif byte == b"(":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return position
    return None


def _skip_comment(data: bytes, index: int, stop: int) -> int:
    """The offset just past the comment starting at `index` (`%` to end of line)."""
    match = _PDF_EOL.search(data, index, stop)
    return stop if match is None else match.end()


def _lex_stream_dict(data: bytes, floor: int, stop: int) -> tuple[int, list[Any]] | None:
    """``(start, items)`` for the dictionary that closes exactly at ``stop - 2``.

    A forward, non-recursive tokenizer over ``data[floor:stop]`` that knows the
    four things a backwards `<<`/`>>` walk cannot: literal strings (nested and
    escaped), hex strings, comments, and the difference between a dictionary and
    an array. `items` is the **top level** of that dictionary in order, with
    every nested dictionary, array, string and comment reduced to one item, so
    the alternation of :func:`_dict_entries` reads real keys and real values.

    ``None`` is "this gate does not know what it is looking at" and is always a
    refusal, never a skip: an unbalanced `>>`, a string or comment that does not
    end, a stray delimiter, a token budget reached, or a dictionary that does
    not end exactly where the `stream` keyword says it does. The floor can land
    mid-token — it is the end of the previous body or a fixed window back — and
    every way that goes wrong lands here.
    """
    stack: list[tuple[bool, list[Any]]] = []
    closed: tuple[int, list[Any], int] | None = None
    start = -1
    used = 0
    index = floor
    while index < stop:
        byte = data[index]
        if byte in _PDF_WHITESPACE_SET:
            index += 1
            continue
        if byte == 0x25:  # '%' — a comment runs to the end of its line
            index = _skip_comment(data, index, stop)
            continue
        if byte == 0x3C and data[index + 1 : index + 2] == b"<":  # '<<'
            if not stack:
                start, used = index, 0
            stack.append((True, []))
            index += 2
        elif byte == 0x5B:  # '['
            if not stack:
                used = 0
            stack.append((False, []))
            index += 1
        elif byte == 0x3E:  # '>'
            if data[index + 1 : index + 2] != b">" or not stack or not stack[-1][0]:
                return None
            _, items = stack.pop()
            index += 2
            if not stack:
                closed, used = (start, items, index), 0
                continue
            stack[-1][1].append(_PdfDict(items))
        elif byte == 0x5D:  # ']'
            if not stack or stack[-1][0]:
                return None
            _, items = stack.pop()
            index += 1
            if not stack:
                used = 0
                continue
            stack[-1][1].append(items)
        elif byte == 0x28:  # '(' — a literal string
            end = _skip_literal_string(data, index + 1, stop)
            if end is None:
                return None
            index = end
            if stack:
                stack[-1][1].append(_PDF_STRING_ITEM)
        elif byte == 0x3C:  # '<' — a hex string
            end = data.find(b">", index + 1, stop)
            if end < 0:
                return None
            index = end + 1
            if stack:
                stack[-1][1].append(_PDF_STRING_ITEM)
        elif byte == 0x2F:  # '/' — a name
            name = _PDF_NAME.match(data, index, stop)
            if name is None:  # unreachable: the regex accepts an empty name
                return None
            index = name.end()
            if stack:
                stack[-1][1].append(name.group())
        else:
            run = _PDF_REGULAR_RUN.match(data, index, stop)
            if run is None:  # ')', '{' or '}': the region is not what it seems
                return None
            index = run.end()
            if stack:
                stack[-1][1].append(run.group())
        used += 1
        if used > _PDF_MAX_DICT_ITEMS:
            return None
    if stack or closed is None:
        return None
    start, items, end = closed
    if end != stop:
        return None
    return start, items


def _dict_entries(items: list[Any]) -> dict[bytes, Any] | None:
    """One dictionary's `{decoded key: value}`, or None when it is ambiguous.

    PDF dictionaries alternate key and value, so this counts rather than
    searches: a `/Filter` sitting in *value* position belongs to the key before
    it and is not this dictionary's filter. An indirect reference is three
    tokens that are one value, which is the one place the alternation needs to
    know about the object grammar.

    ``None`` — an odd number of items, a non-name in key position or a
    **duplicate key** — is a refusal. A duplicate key has no defined value, and
    "the first one wins" is exactly the reading a hidden second `/Type` relies
    on. A key carrying a `#` that does not decode is *not* a refusal: it is a
    literal key, so it is simply not `/Type` or `/Filter`, and a watched name
    hiding behind one is still caught by the accounting in
    :func:`_scan_pdf_streams` — `/Filt#zzer /FlateDecode` leaves a watched name
    this dictionary cannot account for.
    """
    entries: dict[bytes, Any] = {}
    index = 0
    count = len(items)
    while index < count:
        key = items[index]
        if not isinstance(key, bytes) or not key.startswith(b"/"):
            return None
        name = _decode_pdf_name(key[1:])
        index += 1
        if index >= count:
            return None
        value = items[index]
        if (
            isinstance(value, bytes)
            and _PDF_INTEGER.fullmatch(value)
            and index + 2 < count
            and isinstance(items[index + 1], bytes)
            and _PDF_INTEGER.fullmatch(items[index + 1])
            and items[index + 2] == b"R"
        ):
            value, index = _PDF_INDIRECT_ITEM, index + 3
        else:
            index += 1
        if name in entries:
            return None
        entries[name] = value
    return entries


def _only_whitespace_and_comments(gap: bytes) -> bool:
    """True when `gap` holds nothing but whitespace and whole comments.

    What may legally sit between a dictionary's `>>` and its `stream` keyword. A
    comment there is ordinary PDF syntax, so it is accepted rather than treated
    as "something else is in the way".
    """
    index = 0
    length = len(gap)
    while index < length:
        byte = gap[index]
        if byte in _PDF_WHITESPACE_SET:
            index += 1
        elif byte == 0x25:  # '%'
            end = _PDF_EOL.search(gap, index)
            if end is None:  # the comment would swallow the keyword itself
                return False
            index = end.end()
        else:
            return False
    return True


def _dict_close_before(data: bytes, keyword_start: int, floor: int) -> int | None:
    """The `>>` this `stream` keyword follows, or None if it follows none.

    This is the whole genuineness rule, and it is deliberately the simplest one
    that cannot mistake a real stream for a fake: **a stream keyword is genuine
    when a `>>` sits in front of it with nothing but whitespace and comments
    between.** A stream's dictionary always closes immediately before its
    keyword, and `rfind` returns the *last* `>>` before it, so a well-formed
    stream can never be judged fake — only the other way round, which fails
    closed. The word `stream` in a literal string or a page's text has no `>>`
    in front of it and is skipped as one word (never as a body), so a genuine
    stream after it is still inspected.
    """
    close = data.rfind(b">>", floor, keyword_start)
    if close < 0:
        return None
    if not _only_whitespace_and_comments(data[close + 2 : keyword_start]):
        return None
    return close


def _direct_name(value: Any) -> bytes | None:
    """The decoded name `value` is, or None when it is anything else.

    An indirect reference, a number, a string, a dictionary and an array all
    answer None: this gate reads a name only where the name is written down.
    """
    if isinstance(value, bytes) and value.startswith(b"/"):
        return _decode_pdf_name(value[1:])
    return None


#: The four cases of :func:`_filter_kind`. `_FILTER_NONE` is a stream whose
#: `/Filter` applies nothing — absent, `null` or an empty array — and whose raw
#: body the file-wide name scan has therefore already read; `_FILTER_REFUSE` is
#: every filter this gate does not carry out.
_FILTER_NONE: Final = "none"
_FILTER_FLATE: Final = "flate"
_FILTER_IMAGE: Final = "image"
_FILTER_REFUSE: Final = "refuse"


def _filter_kind(entries: dict[bytes, Any]) -> str:
    """Which of §4.2 step 5's four cases this stream dictionary's `/Filter` is.

    **The allowlist, stated positively.** Step 5 says a filter this gate cannot
    decode is `PDF_UNINSPECTABLE`, so the question a stream has to answer is not
    "is this Flate?" but "is this a name I am willing to claim something about?",
    and everything outside the two sets below answers no:

    * `/FlateDecode` and `/Fl` are inflated and scanned, which is the only
      decoding this module does;
    * an image codec of :data:`_PDF_IMAGE_CODEC_NAMES` is accepted **without**
      inflation, and only when the same dictionary carries `/Subtype /Image` as
      its own direct entry. `/Subtype` is the deciding key rather than `/Type`
      because that is the one producers always write on an image XObject — the
      committed Pillow fixtures write `/Type /XObject` too, and LibreOffice's
      inline shapes are reached the same way — while `/Type` is the key an
      `/ObjStm` uses to say it is a container. An image codec on anything that
      is not an image is a transformation this gate performs no part of, so it
      is refused like any other;
    * no `/Filter` at all is not a decoding question: those bytes are in this
      file and :func:`_scan_names` has already read them. **`/Filter null` and
      `/Filter []` say the same thing** and are read the same way: ISO 32000-1
      §7.3.7 makes an entry whose value is the null object equivalent to an
      absent entry, and a filter array applies its elements in order, so an
      empty one applies none. A one-element array holding `null` is that same
      array written long. Nothing is decoded in any of those cases, so there is
      nothing this gate failed to carry out — the raw body behind them is the
      same already-scanned body an unencoded stream has. Two or more elements
      stay a chain whatever they hold, and `null` is a *keyword*, so the name
      `/null` is refused here like any other name no filter registry holds;
    * and everything else — `/ASCIIHexDecode`, `/ASCII85Decode`, `/LZWDecode`,
      `/RunLengthDecode`, `/Crypt`, the inline abbreviations, a name no filter
      registry has ever held — is refused. A hex-encoded `/JS` action is exactly
      what that closes: a reader decodes it, this gate does not, so calling the
      stream inspected would be a claim about bytes nothing here looked at.

    Names are compared **decoded**, so `/ASCII#48exDecode` is `/ASCIIHexDecode`
    on the refusing side and `/DCTD#65code` is `/DCTDecode` on the accepting one.
    A one-element array is read as the bare name it is written for, exactly as
    Flate has always read one; two elements are a chain, i.e. two
    transformations this gate carries out neither of. An indirect `/Filter`
    (`5 0 R`) is not a name written down at all, so it is refused here rather
    than resolved. `/DecodeParms` is not consulted: parameters are only read
    where the filter is one this gate actually carries out, which is what keeps
    a parameter set from dressing up a refused filter as an accepted one. `/F`
    refuses an image codec for the same reason it refuses Flate — an external
    body is not in this file, so the raw bytes the acceptance rests on are not
    here to have been scanned.
    """
    if b"Filter" not in entries:
        return _FILTER_NONE
    value = entries[b"Filter"]
    if isinstance(value, list):
        if not value:  # `/Filter []` — an array that applies no filter at all
            return _FILTER_NONE
        value = value[0] if len(value) == 1 else None
    if value == _PDF_NULL:
        return _FILTER_NONE
    name = _direct_name(value)
    if name in _PDF_FLATE_NAMES:
        return _FILTER_FLATE
    if (
        name in _PDF_IMAGE_CODEC_NAMES
        and _direct_name(entries.get(b"Subtype")) == b"Image"
        and b"F" not in entries
    ):
        return _FILTER_IMAGE
    return _FILTER_REFUSE


def _is_object_stream(entries: dict[bytes, Any]) -> bool:
    """True when the dictionary declares `/Type /ObjStm` as its own top-level entry."""
    return _direct_name(entries.get(b"Type")) == b"ObjStm"


def _watched_names_in(items: list[Any]) -> int:
    """How many :data:`_PDF_WATCHED_NAMES` tokens this dictionary tree holds.

    Keys, values, arrays and nested dictionaries alike, counted iteratively so a
    200-deep dictionary costs no stack. The caller compares the count against
    the one or two places it actually read a watched name from, which is what
    turns "I did not recognise that filter" into a refusal.
    """
    count = 0
    stack: list[Any] = [items]
    while stack:
        item = stack.pop()
        if isinstance(item, (list, tuple)):
            stack.extend(item)
        elif _direct_name(item) in _PDF_WATCHED_NAMES:
            count += 1
    return count


#: `/Predictor` values this gate recognises: 2 is the TIFF predictor, 10-15 the
#: PNG ones. Any other value is a parameter set it will not vouch for.
_PDF_PREDICTORS: frozenset[int] = frozenset({2, 10, 11, 12, 13, 14, 15})

#: Every entry a predictor's `/DecodeParms` may carry, with the range a real
#: producer stays inside. An unknown key, a non-integer, an indirect value or a
#: value outside its range all mean the same thing here: not a parameter set
#: this gate can read, so not a stream it can claim to have inspected.
_PDF_PREDICTOR_PARAMS: dict[bytes, tuple[int, int]] = {
    b"Predictor": (1, 15),
    b"Colors": (1, 32),
    b"BitsPerComponent": (1, 16),
    b"Columns": (1, 1 << 16),
    b"EarlyChange": (0, 1),
}


#: How many digits a numeric token may carry before this gate stops reading it.
#: Every bound in :data:`_PDF_PREDICTOR_PARAMS` fits in five digits, so ten is
#: already far past anything a producer writes.
_PDF_MAX_INTEGER_DIGITS = 10


def _pdf_integer(value: Any) -> int | None:
    """The integer this token writes, or None when it is not one to read.

    Every `int()` over file input in this module goes through here, because
    `int()` is not total over digit strings: past CPython's own
    `sys.int_info.str_digits_check_threshold` (4 300 by default) it raises
    `ValueError`, and that limit counts the *token's* digits, so a value of five
    padded with 5 000 zeros raises as readily as a 5 000-digit number. A token
    this module will not convert is a token it cannot vouch for, which is the
    caller's refusal rather than an exception out of the gate.

    Leading zeros are stripped before the bound is applied, so the bound is on
    the number and not on however the file chose to pad it.
    """
    if not isinstance(value, bytes) or not _PDF_INTEGER.fullmatch(value):
        return None
    digits = value.lstrip(b"0") or b"0"
    if len(digits) > _PDF_MAX_INTEGER_DIGITS:
        return None
    return int(digits)


def _predictor_params_sane(nested: dict[bytes, Any]) -> bool:
    """True when every `/DecodeParms` entry is a known direct integer in range."""
    for key, value in nested.items():
        bounds = _PDF_PREDICTOR_PARAMS.get(key)
        if bounds is None:
            return False
        number = _pdf_integer(value)
        if number is None or not bounds[0] <= number <= bounds[1]:
            return False
    return True


def _flate_stream_is_inspectable(entries: dict[bytes, Any]) -> bool:
    """True when inflating this Flate stream really does yield its bytes.

    §4.2 is a heuristic over object streams, not a filter implementation: this
    gate inflates, it does not undo a predictor, and an inflated predictor
    stream is not the producer's bytes. A predictor is therefore tolerated only
    where every modern producer writes one — a cross-reference stream or an
    image XObject, both of which say so in their own dictionary and whose
    inflated bytes are still scanned — and refused everywhere else, `/ObjStm`
    first among them. `/F` is refused outright: an external body is not in this
    file, so there is nothing here to inflate.
    """
    if b"F" in entries:
        return False
    parms = entries.get(b"DecodeParms")
    if isinstance(parms, list):  # a one-element parameter array beside the filter
        parms = parms[0] if len(parms) == 1 else b""
    if parms is None or parms == b"null":
        return True
    if not isinstance(parms, _PdfDict):
        return False
    nested = _dict_entries(list(parms))
    if nested is None:
        return False
    predictor = nested.get(b"Predictor")
    if predictor is None or predictor == b"1":
        return True
    # The exemption below is about streams whose *inflated* bytes are still
    # scanned; an `/ObjStm`'s inflated bytes are the object graph the scan has
    # to read, so a predictor it will not undo is refused here, before anything
    # else the dictionary claims is looked at. Otherwise a stream that declares
    # both `/Type /ObjStm` and `/Subtype /Image` buys the exemption outright.
    if _is_object_stream(entries):
        return False
    number = _pdf_integer(predictor)
    if number is None or number not in _PDF_PREDICTORS or not _predictor_params_sane(nested):
        return False
    return (
        _direct_name(entries.get(b"Type")) == b"XRef"
        or _direct_name(entries.get(b"Subtype")) == b"Image"
    )


def _inflate_and_scan(body: bytes, found: _NameFindings, total: int) -> int:
    """Inflate one FlateDecode stream under both bounds, scanning as it goes.

    Returns the running total of inflated bytes for the file. Every way this can
    fail — a zlib error, a truncated stream, the per-file 50 MiB budget, a ratio
    strictly over 100:1 — is `PDF_UNINSPECTABLE`, because "parsed as much as we
    could" is exactly what §4.2 refuses to do.

    Two details the bounds live or die by.

    * **The budget is inclusive.** `max_length` is one byte *past* the room left,
      so a stream whose last byte is the 52 428 800th produces it, reaches `eof`
      and is accepted, while the next byte takes the total over the bound and is
      refused. Clamping to the room instead refuses a file that is exactly at the
      budget, because zlib may need one more call to see its own end-of-stream.
    * **The ratio's denominator is what zlib consumed**, which is the body less
      `unused_data` — never `len(body)`. Bytes after the end of the deflate data
      are not compression, and counting them would let any bomb buy its way under
      the cap by padding its own body.
    * **Both bounds bind during the loop, not after it.** Each call asks for no
      more than the room left under the smaller of the two, so a bomb stops at
      its allowance instead of inflating in full and being refused afterwards.
      The allowance is 100:1 on what zlib has consumed *plus* the input it is
      holding, since that input may legitimately be consumed in this very call —
      and the input is handed over one slice at a time, so trailing padding can
      only ever buy one slice's worth of allowance rather than the whole body's.
      Over all of them sits ``100 x len(body)``, which no amount of padding moves.
    """
    scanner = _ChunkNameScanner(found)
    decompressor = zlib.decompressobj()
    remaining = body  # not yet handed to zlib
    pending = b""  # handed over, not yet consumed
    ceiling = PDF_MAX_INFLATE_RATIO * len(body)
    consumed = 0
    produced = 0
    try:
        while not decompressor.eof and (pending or remaining):
            if not pending:
                pending, remaining = remaining[:_PDF_INPUT_SLICE], remaining[_PDF_INPUT_SLICE:]
            # One byte past the room left, so an overage is visible here rather
            # than silently clamped into a short read.
            room = min(
                PDF_MAX_INFLATED_BYTES - total,
                PDF_MAX_INFLATE_RATIO * (consumed + len(pending)) - produced,
                ceiling - produced,
            )
            if room < 0:
                raise _pdf_uninspectable()
            handed = len(pending)
            chunk = decompressor.decompress(pending, min(_PDF_INFLATE_CHUNK, room + 1))
            pending = decompressor.unconsumed_tail
            consumed += handed - len(pending)
            produced += len(chunk)
            total += len(chunk)
            if total > PDF_MAX_INFLATED_BYTES or produced > ceiling:
                raise _pdf_uninspectable()
            scanner.feed(chunk)
    except zlib.error:
        # `from None`: zlib's message quotes stream internals.
        raise _pdf_uninspectable() from None
    if not decompressor.eof:
        raise _pdf_uninspectable()
    consumed -= len(decompressor.unused_data)
    # Strictly greater: exactly 100:1 is inside the bound.
    if consumed <= 0 or produced > PDF_MAX_INFLATE_RATIO * consumed:
        raise _pdf_uninspectable()
    scanner.finish()
    return total


def _classify_stream_dict(
    data: bytes, floor: int, close: int
) -> tuple[int, list[Any], dict[bytes, Any]] | None:
    """``(dict_start, items, entries)`` for the dictionary closing at `close`."""
    lexed = _lex_stream_dict(data, floor, close + 2)
    if lexed is None:
        return None
    start, items = lexed
    entries = _dict_entries(items)
    if entries is None:
        return None
    return start, items, entries


def _scan_pdf_streams(data: bytes, found: _NameFindings) -> list[tuple[int, int]]:
    """§4.2 steps 3-5: classify every stream, inflate every Flate one, scan it.

    Returns the ``[start, end)`` byte ranges this scan accounted for — each one
    a classified dictionary and the body behind it — which :func:`_scan_pdf`
    checks the file's Flate and `/ObjStm` names against.

    Linear and iterative: each `stream` keyword is found with `bytes.find`, the
    region tokenized for its dictionary begins where the previous body ended, so
    those regions are disjoint, each body is skipped in one jump, and nothing is
    recursed into or held. Two refusals, both step 5:

    * a **genuine** stream (one a `>>` closes a dictionary in front of) whose
      dictionary this gate cannot read — too far away, unbalanced, over the token
      budget, ambiguous — is `PDF_UNINSPECTABLE`. It used to be skipped, which
      made "I could not see into it" indistinguishable from "there was nothing
      to see";
    * an `/ObjStm` it cannot inflate — no filter, another filter, a chain, an
      indirect reference — is `PDF_UNINSPECTABLE` as before;
    * and so is **any** stream whose decoding this gate cannot carry out in
      full: a filter outside the allowlist of :func:`_filter_kind`, one it would
      have to chain or resolve, a predictor it would have to undo, a body that
      is not in this file. Inflating part of a transformation is "parsed as much
      as we could" by another name, so such a stream is refused rather than
      counted as inspected. The filter allowlist is *not* the watched-name
      accounting: accounting answers "is there a Flate or `/ObjStm` name here I
      never read?", which says nothing about a stream whose one filter is a name
      this gate does not inflate in the first place. That stream used to be
      counted as accounted for and accepted uninspected (W6-I1), and the
      allowlist is what refuses it.

    A keyword no reader would honour is skipped as **one word**, never as a body:
    jumping to the `endstream` of a stream that was never there would carry the
    scan over a genuine stream and leave it uninspected.
    """
    total = 0
    position = 0
    floor = 0
    accounted: list[tuple[int, int]] = []
    while True:
        keyword = data.find(b"stream", position)
        if keyword < 0:
            return accounted
        keyword_end = keyword + len(b"stream")
        if not _is_pdf_token(data, keyword, len(b"stream")):
            position = keyword_end
            continue
        window = max(floor, keyword - _PDF_MAX_DICT_BYTES)
        close = _dict_close_before(data, keyword, window)
        if close is None:
            position = keyword_end
            continue
        classified = _classify_stream_dict(data, window, close)
        if classified is None:
            raise _pdf_uninspectable()
        start, items, entries = classified
        body, position = _locate_stream_body(data, keyword_end)
        if body is None:
            raise _pdf_uninspectable()
        kind = _filter_kind(entries)
        flate = kind == _FILTER_FLATE
        objstm = _is_object_stream(entries)
        # A watched name anywhere but the one or two entries just read — a filter
        # chain, a nested or indirect element, a second `/ObjStm` further in — is
        # a stream this gate cannot be sure it inflated, so step 5 refuses it.
        if _watched_names_in(items) != int(flate) + int(objstm):
            raise _pdf_uninspectable()
        # The allowlist, including an indirect `/Filter`, which is a name this
        # gate cannot read rather than one it can refuse on its merits.
        if kind == _FILTER_REFUSE:
            raise _pdf_uninspectable()
        # Checked after the allowlist, so an `/ObjStm` that claims an image codec
        # beside `/Subtype /Image` is still refused for being an uninflatable
        # container rather than waved through as an image.
        if objstm and not flate:
            raise _pdf_uninspectable()
        if flate:
            if not _flate_stream_is_inspectable(entries):
                raise _pdf_uninspectable()
            total = _inflate_and_scan(body, found, total)
        accounted.append((start, position))
        floor = position


def _unaccounted(offsets: list[int], accounted: list[tuple[int, int]]) -> bool:
    """True when any watched name lies outside every range the scan inspected.

    Both sequences are ascending and the ranges are disjoint, so this is one
    merge rather than a search per offset.
    """
    index = 0
    for offset in offsets:
        while index < len(accounted) and accounted[index][1] <= offset:
            index += 1
        if index >= len(accounted) or offset < accounted[index][0]:
            return True
    return False


def _scan_pdf(raw: bytes) -> None:
    """The §4.2 gate. Returns for an acceptable PDF, raises otherwise.

    Verdict order is §4.2's own, with `/Encrypt` hoisted to the front because
    step 6 says it is refused first — an encrypted file cannot be inspected at
    all, so nothing found afterwards is trustworthy: structure (step 1), then
    `/Encrypt`, then the bounded inflate and everything it cannot see into
    (steps 3-5), then active content (step 6). Step 5 before step 6 is what makes
    a stream this gate could not decode answer `PDF_UNINSPECTABLE` even in a file
    that also carries a forbidden token in plain sight: "I could not look" is the
    honest verdict, and naming a token found elsewhere would dress it up as a
    finding about the stream.

    **The accounting is the backstop on step 5.** Every `/ObjStm`, `/FlateDecode`
    and `/Fl` in the raw file has to fall inside a dictionary this scan actually
    classified, or the body behind it. One that does not means a Flate stream or
    an object stream the gate never inspected — an `/ObjStm` named through
    `/Type 5 0 R`, a `/Filter` named through an indirect reference, a dictionary
    whose keyword this scan judged fake — and the answer to "there is something
    here I did not inspect" is the same refusal as everywhere else in §4.2. The
    price is a false positive on a benign file that writes one of those names
    outside a stream dictionary, which is the trade §4.2 already makes.
    """
    if not _PDF_HEADER.match(raw):
        raise DocumentRejected("PDF_MALFORMED")
    if b"%%EOF" not in raw[-_PDF_EOF_WINDOW:]:
        raise DocumentRejected("PDF_MALFORMED")

    found = _NameFindings(watched=[])
    _scan_names(raw, found)
    if found.encrypted:
        raise DocumentRejected("PDF_ENCRYPTED")

    decoded = _NameFindings()
    accounted = _scan_pdf_streams(raw, decoded)
    if found.watched and _unaccounted(found.watched, accounted):
        raise _pdf_uninspectable()
    if decoded.encrypted:
        raise DocumentRejected("PDF_ENCRYPTED")

    active = found.active_name or decoded.active_name
    if active is not None:
        # The key class only — never the object, the offset or the surrounding
        # bytes. Every member of `_PDF_ACTIVE_NAMES` is ASCII by construction.
        raise DocumentRejected("PDF_ACTIVE_CONTENT", found=active.decode("ascii"))


# --------------------------------------------------------------------------- #
# Text and images.
# --------------------------------------------------------------------------- #


def _validate_text(raw: bytes) -> None:
    """Strict UTF-8, no NUL — and not one byte changed (§4.1).

    No BOM-sniff fallback, no BOM strip, no line-ending normalization of any
    kind: a BOM, a CRLF, a lone CR and a missing trailing newline are all bytes
    the uploader meant to keep. Decoding is asked first because "is this text at
    all" has to be settled before "what is in the text".
    """
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        # `from None`: the decoder's message quotes the offending bytes.
        raise DocumentRejected("TEXT_NOT_UTF8") from None
    if b"\x00" in raw:
        raise DocumentRejected("TEXT_CONTAINS_NUL")


def _image_rejection(code: str, cap: int) -> DocumentRejected:
    """One `IconRejected` code, mapped to this module's contract (§4.3)."""
    if code == "ICON_TOO_LARGE":  # Unreachable: the cap is checked first.
        return DocumentRejected("DOCUMENT_TOO_LARGE", max_bytes=cap)
    if code == "ICON_OUTPUT_TOO_LARGE":
        return DocumentRejected("DOCUMENT_REENCODE_TOO_LARGE", max_bytes=MAX_STORED_BYTES)
    if code == "ICON_EMPTY":  # Unreachable: empty is checked first.
        return DocumentRejected("EMPTY_FILE", min_bytes=MIN_INPUT_BYTES)
    if code == "ICON_DIMENSIONS_EXCEEDED":
        return DocumentRejected(
            "IMAGE_TOO_MANY_PIXELS",
            max_side=icons.MAX_SOURCE_SIDE,
            max_pixels=icons.MAX_SOURCE_PIXELS,
        )
    if code == "ICON_ANIMATED":
        return DocumentRejected("IMAGE_ANIMATED", max_frames=1)
    # ICON_UNSUPPORTED_FORMAT and ICON_INVALID_IMAGE alike: the declared type
    # already chose the validator, so "not the format it claims" is a decode
    # failure here, not a mismatch.
    return DocumentRejected("IMAGE_DECODE_FAILED")


def _reencode_image(raw: bytes, cap: int) -> bytes:
    """The icon pipeline with document limits: 10 MiB in, no downscale, 20 MiB out.

    Every image family stores as PNG and every byte of the input's metadata is
    gone by construction, because `normalize_icon` rebuilds the image from raw
    pixel data rather than stripping a list of chunks.
    """
    try:
        normalized = icons.normalize_icon(
            raw,
            max_input_bytes=cap,
            target_side=None,
            max_output_bytes=MAX_STORED_BYTES,
        )
    except icons.IconRejected as rejection:
        # `from None`: `IconRejected` carries no payload text, but chaining it
        # would print the icon contract's own wording under a document code.
        raise _image_rejection(rejection.code, cap) from None
    return normalized.data


# --------------------------------------------------------------------------- #
# The entry point (§4.4, §5.4 steps 5 and 8).
# --------------------------------------------------------------------------- #


def validate_upload(raw: bytes, declared_type: str, filename: str) -> StoredDocument:
    """Validate `raw` as `declared_type` and return what to store, or raise.

    The order is §5.4's: an unsupported declared type, then the cap for the
    declared type, then the content. The declared type chooses the validator and
    the cap; the bytes are then held to it, and bytes carrying the signature of a
    *different* known family are `TYPE_MISMATCH` rather than being revalidated
    as what they really are.
    """
    media_type = normalize_media_type(declared_type)
    if media_type not in DECLARED_MEDIA_TYPES:
        raise DocumentRejected("DOCUMENT_TYPE_UNSUPPORTED")
    cap = MAX_INPUT_BYTES[media_type]
    data = bytes(raw)
    if len(data) > cap:
        raise DocumentRejected("DOCUMENT_TOO_LARGE", max_bytes=cap)
    if not data:
        raise DocumentRejected("EMPTY_FILE", min_bytes=MIN_INPUT_BYTES)

    # The declared type chose the validator; bytes that are demonstrably another
    # known family disagree with it. An image declared as another image family
    # counts: the alternative is to silently honour the magic over the
    # declaration, which would make the declared type decorative.
    sniffed = _sniff_family(data)
    if sniffed is not None and sniffed != _DECLARED_FAMILIES[media_type]:
        raise DocumentRejected("TYPE_MISMATCH")

    if media_type in _TEXT_MEDIA_TYPES:
        _validate_text(data)
        stored_type, stored = media_type, data
    elif media_type == "application/pdf":
        _scan_pdf(data)
        stored_type, stored = media_type, data
    else:
        assert media_type in _IMAGE_MEDIA_TYPES  # the six types leave no fourth family
        stored_type, stored = "image/png", _reencode_image(data, cap)

    # Backstop. Unreachable today: text and PDF caps are already at or under
    # this number and the re-encode is bounded by `max_output_bytes`.
    if len(stored) > MAX_STORED_BYTES:
        raise DocumentRejected("DOCUMENT_REENCODE_TOO_LARGE", max_bytes=MAX_STORED_BYTES)

    return StoredDocument(
        data=stored,
        content_type=stored_type,
        size_bytes=len(stored),
        sha256=hashlib.sha256(stored).hexdigest(),
        filename=_stored_filename(filename, stored_type),
    )


# --------------------------------------------------------------------------- #
# Reading content back (§3.3, §5.7).
# --------------------------------------------------------------------------- #


def read_revision_content(session: Session, revision_id: int) -> tuple[bytes, str, str]:
    """``(data, content_type, sha256)`` for one revision, or raise.

    A plain column SELECT joining revisions to contents — no ORM identity map,
    no relationship load, nothing that would pull the bytes into a session that
    then holds them. Called **only after authorization**, and the one function
    in this module that touches the contents table.

    Containment (§3.6) is the caller's: this takes a bare `revision_id`, so the
    route must already have established that the revision belongs to the
    document in the path. A missing row raises :class:`DocumentContentMissing`,
    which is a 500 by design.

    The ORM classes are imported lazily so that nothing at import time depends
    on the document tables existing — `document_storage` is usable, and
    testable, before the migration lands.
    """
    from . import models

    row = session.execute(
        select(
            models.DeliveryDocumentRevisionContent.data,
            models.DeliveryDocumentRevision.content_type,
            models.DeliveryDocumentRevision.sha256,
        )
        .join(
            models.DeliveryDocumentRevision,
            models.DeliveryDocumentRevision.id
            == models.DeliveryDocumentRevisionContent.revision_id,
        )
        .where(models.DeliveryDocumentRevision.id == revision_id)
    ).one_or_none()
    if row is None:
        raise DocumentContentMissing(
            f"revision {revision_id} has no contents row; the aggregate is incomplete"
        )
    data, content_type, sha256 = row
    return bytes(data), content_type, sha256


# --------------------------------------------------------------------------- #
# Export serialization (§8).
# --------------------------------------------------------------------------- #

MANIFEST_MEMBER = "manifest.json"
CHECKSUMS_MEMBER = "SHA256SUMS"

#: Every member carries the same fixed timestamp — the ZIP epoch — so two
#: exports of the same snapshot are byte-identical. A real clock here would make
#: the archive's digest depend on when it was built.
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)

#: Fixed deflate level for both the probe below and the member actually written,
#: so "did DEFLATE help?" is answered about the bytes that get stored.
_ZIP_COMPRESSLEVEL = 9

#: Unix, 0644. Fixed for the same reason as the timestamp.
_ZIP_CREATE_SYSTEM = 3
_ZIP_EXTERNAL_ATTR = 0o644 << 16

#: Already-compressed media: never worth deflating, and deflating it is how a
#: 500 MiB export becomes a 500 MiB export plus CPU.
_STORED_CONTENT_TYPES = frozenset({"image/png", "application/pdf"})


@dataclass(frozen=True)
class ExportEntry:
    """One revision in an export, exactly the seven fields of §4.4.

    `member_path` is the full `revisions/<document_id>/<name>`, already through
    :func:`archive_member_name`, and is the same string as the manifest's
    `path` by construction — one producer, so they cannot drift. `data` is read
    **once**, at the moment its member is written, so a caller may supply a
    sequence of lazy records rather than every byte of the export at once.
    """

    document_id: int
    revision_no: int
    member_path: str
    content_type: str
    size_bytes: int
    sha256: str
    data: bytes


def serialize_manifest(manifest: dict[str, Any]) -> bytes:
    """The exact `manifest.json` bytes: UTF-8, `ensure_ascii=False`, key order kept.

    Exposed because §8's preflight has to measure *these* bytes — "`len()` of the
    encoded manifest.json bytes, never a character count" — and a second
    serializer would be a second answer.
    """
    return json.dumps(manifest, ensure_ascii=False).encode("utf-8")


def checksums_line(digest: str, path: str) -> str:
    """One `sha256sum`-compatible line: ``<hex>  <path>\\n``, two spaces."""
    return f"{digest}  {path}\n"


def _deflated_size(data: bytes) -> int:
    """How many bytes raw DEFLATE would spend on `data`.

    DEFLATE can *expand* incompressible input, and §8's preflight is only an
    upper bound because a member that would expand is written STORED instead —
    so the serializer has to actually ask rather than assume.
    """
    compressor = zlib.compressobj(_ZIP_COMPRESSLEVEL, zlib.DEFLATED, -15)
    return len(compressor.compress(data)) + len(compressor.flush())


def _write_member(archive: zipfile.ZipFile, path: str, data: bytes, *, stored: bool) -> None:
    """Add one member, STORED unless DEFLATE actually shrinks it."""
    info = zipfile.ZipInfo(path, date_time=_ZIP_TIMESTAMP)
    info.create_system = _ZIP_CREATE_SYSTEM
    info.external_attr = _ZIP_EXTERNAL_ATTR
    info.compress_type = zipfile.ZIP_STORED
    if not stored and _deflated_size(data) < len(data):
        info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, data, compresslevel=_ZIP_COMPRESSLEVEL)


def build_export_zip(
    entries: Sequence[ExportEntry],
    manifest: dict[str, Any],
    *,
    spool: IO[bytes],
) -> tuple[int, str]:
    """Serialize the export into `spool`; return ``(bytes_written, manifest_sha256)``.

    Leonardo builds the manifest data; this writes the archive. Member order is
    frozen: `manifest.json`, `SHA256SUMS`, then `entries` in the order given.
    `SHA256SUMS` lists every member **including `manifest.json`** and the only
    member it cannot list is itself, which is why the manifest's digest also
    travels in `X-Sigma-Manifest-SHA256`.

    `entries` is walked twice and `.data` is touched exactly once per entry:
    the first pass reads only `member_path` and `sha256`, which `SHA256SUMS`
    needs before any content member is written, and the second writes the bytes
    one entry at a time.

    `spool` is written to and **not** closed — it is the caller's
    `SpooledTemporaryFile`, and §8's final ceiling check reads it afterwards.
    `bytes_written` is the archive's own length, measured from where writing
    began.
    """
    manifest_bytes = serialize_manifest(manifest)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    lines = [checksums_line(manifest_sha256, MANIFEST_MEMBER)]
    lines.extend(checksums_line(entry.sha256, entry.member_path) for entry in entries)
    checksums_bytes = "".join(lines).encode("utf-8")

    start = spool.tell()
    with zipfile.ZipFile(spool, "w", allowZip64=True) as archive:
        _write_member(archive, MANIFEST_MEMBER, manifest_bytes, stored=False)
        _write_member(archive, CHECKSUMS_MEMBER, checksums_bytes, stored=False)
        for entry in entries:
            _write_member(
                archive,
                entry.member_path,
                bytes(entry.data),
                stored=entry.content_type in _STORED_CONTENT_TYPES,
            )
    spool.seek(0, io.SEEK_END)
    return spool.tell() - start, manifest_sha256


def archive_member_name(filename: str, revision_no: int, *, taken: set[str]) -> str:
    """``"<revision_no>-<name>"``, unique within `taken`, which it then joins.

    §4.4 steps 1-4 only — the extension is **kept as given**, because the stored
    name reaching here already carries the stored type's extension and an
    archive member is not a new upload. The final path component is capped at
    255 bytes *after* the prefix and any collision suffix, and the suffix goes
    before the extension (`name.pdf`, `name (2).pdf`), so a truncated name
    cannot swallow the thing that makes it unique.

    `taken` is one set per document directory; `revision_no` leads the name, so
    a collision needs two revisions whose sanitized names match after
    truncation.

    **Steps 1-4 plus one pre-pass this name needs and the stored name does not**
    (§8, W6-M4). The characters of :data:`_SPOOFED_SEPARATORS` are resolved
    first, because a member name is the one §4.4 output an extractor reads as a
    *path* — and `export.py` builds it from `original_filename`, the raw
    uploaded name, which steps 1-4 see here for the first time. The stored
    filename is deliberately not put through the same pre-pass: it is a
    published contract value (the API returns it, the manifest repeats it, §5.7
    is written against exactly the characters §4.4 can produce) and it is never
    used as a path, so widening step 2 for it would change §4.4's output for
    every name carrying one of these characters — a plan decision rather than
    the §8 fix this is. The residual it leaves is display-only: a bidi control
    can still reach a `Content-Disposition` filename, which is Leonardo's half.

    Order inside the pre-pass does not matter — the two classes are disjoint —
    but its position does: it runs before step 1 so a lookalike splits like the
    separator it imitates, and before step 6's truncation so the 255 bytes are
    spent on characters that are really going to be in the name. Nothing after
    it can reintroduce a separator or a control, because every step that follows
    only ever removes characters or prepends `_`.
    """
    base = _sanitize_name(normalize_filename(filename).translate(_SPOOFED_SEPARATORS))
    base = base or _FALLBACK_STEM
    stem, extension = _split_extension(base)
    if not extension:
        stem = base
    prefix = f"{revision_no}-"

    candidate = _compose_member(prefix, stem, "", extension)
    suffix = 1
    while candidate in taken:
        suffix += 1
        if suffix > _MAX_COLLISION_SUFFIXES:
            raise RuntimeError("archive_member_name could not find a free member name")
        candidate = _compose_member(prefix, stem, f" ({suffix})", extension)
    taken.add(candidate)
    return candidate


def _compose_member(prefix: str, stem: str, suffix: str, extension: str) -> str:
    """`prefix + stem + suffix + extension`, trimmed to 255 bytes on the stem.

    The stem is the only part that may be cut: the prefix identifies the
    revision, the suffix is what resolves a collision, and the extension is what
    makes the member openable. An extension so long that it cannot fit beside
    them is dropped rather than allowed to push the name over the cap.
    """
    fixed = len((prefix + suffix + extension).encode("utf-8"))
    if fixed > MAX_MEMBER_NAME_BYTES:
        extension = ""
        fixed = len((prefix + suffix).encode("utf-8"))
    trimmed = _truncate_text(stem, MAX_MEMBER_NAME_BYTES - fixed).rstrip(" .")
    # The same final device check the stored name gets. `<revision_no>-` leads
    # every member name, so no member can resolve to a device whatever the stem
    # trims to — which is why the `_` has to come from the sanitizer rather than
    # being left to the prefix, and why this check can only ever confirm it.
    trimmed = _deviced_stem(trimmed, extension, MAX_MEMBER_NAME_BYTES - fixed + len(extension))
    return _truncate_text(prefix + trimmed + suffix + extension, MAX_MEMBER_NAME_BYTES)
