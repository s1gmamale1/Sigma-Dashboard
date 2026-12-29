"""Every exact number and every coded refusal the documents surface can produce (§11).

One module so the route, the streaming parser, the capability map and the published
`meta.limits` all read the *same* constant: a second copy of `21037056` is a second
answer. Nothing here imports a route or a session, so the parser can raise the route's
refusals without importing the route.

`details` always names **the limit that was breached**, never a measurement of the
payload — the same discipline `icon_routes._ICON_DETAILS` applies, for the same reason:
a client must be able to say what to fix without holding a copy of the rules, and
without the response becoming a channel for what was sent.
"""

from __future__ import annotations

from ... import document_storage as storage
from ... import icons
from ..delivery.errors import DeliveryError

# --------------------------------------------------------------------------- #
# Sizes and counts (§11). The per-declared-type caps live in `document_storage`
# (`MAX_INPUT_BYTES`); the route enforces the same numbers on streamed bytes.
# --------------------------------------------------------------------------- #

#: The outer request-envelope ceiling: the largest per-type cap (20 MiB) plus 64 KiB of
#: multipart framing slack. Distinct from `DOCUMENT_TOO_LARGE` because it is about the
#: *request*, not about the part the request is judged by.
REQUEST_MAX_BYTES = 21_037_056

#: Total seconds the whole body read may take, first chunk to last. The byte cap bounds
#: how much a client may send; without a total deadline a client dripping one byte at a
#: time stays under every cap and holds the request — and its authorization window —
#: open indefinitely. A per-chunk timeout would not bound it. Read at call time so a
#: test can shorten it instead of waiting.
UPLOAD_READ_DEADLINE_SECONDS = 30.0

#: `title` is 1-200 *characters* (`String(200)`); `note` is <= 2000 **bytes** of UTF-8.
MAX_TITLE_LENGTH = 200
MAX_NOTE_BYTES = 2_000

#: A hard ceiling on a streamed text part, so the parser's buffers are bounded before
#: any model runs. It is deliberately above both limits above: the §11 refusals for an
#: over-long `title` or `note` are pydantic's `VALIDATION_ERROR`, and a part that blows
#: past even this is a malformed envelope rather than a too-long field.
MAX_TEXT_PART_BYTES = 8_192

#: Bytes of part *headers* the parser will buffer before calling the envelope malformed.
MAX_PART_HEADER_BYTES = 8_192

#: Revisions per document (§11). The 501st is refused.
MAX_REVISIONS_PER_DOCUMENT = 500

#: The export ceiling (§11, D11). All three are checked by the snapshot preflight and
#: the byte one again by the final spool check, which is the actual guarantee (§8).
EXPORT_MAX_DOCUMENTS = 500
EXPORT_MAX_REVISIONS = 500
EXPORT_MAX_BYTES = 524_288_000

#: Attempts an audited read's own short write transaction gets before the read is
#: refused 503 and **nothing is sent** (§7 steps 4-5).
AUDIT_WRITE_ATTEMPTS = 3

#: Pagination, as every other delivery list declares it.
DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 100

#: Digits a `Content-Length` may have before it is refused unread — the icon route's
#: reasoning: beyond it `int()` on untrusted text is pointless and, past CPython's
#: 4300-digit conversion limit, a `ValueError` in the middle of a route.
MAX_LENGTH_DIGITS = 19

#: Per-member ZIP overhead the export preflight charges: a local file header (30 bytes
#: + the name) plus a central-directory entry (46 bytes + the name), rounded up with
#: slack for the data descriptor and any Zip64 extra field. Deliberately generous: the
#: preflight is an upper bound, and the spool check is the guarantee.
ZIP_MEMBER_OVERHEAD_BYTES = 256

#: What `meta.limits` publishes on the two reads that carry it (§5.0). Keys are the
#: **six declared** types, not the four stored ones — a client validates what it is
#: about to send — and every number is read from `document_storage`, so the published
#: limit and the enforced one cannot drift.
def published_limits() -> dict:
    """The frozen `meta.limits` payload of §5.0, rebuilt from the enforced constants."""
    per_type: dict[str, dict[str, int]] = {}
    for media_type in sorted(storage.DECLARED_MEDIA_TYPES):
        entry = {"max_bytes": storage.MAX_INPUT_BYTES[media_type]}
        if media_type.startswith("image/"):
            entry["max_pixels"] = icons.MAX_SOURCE_PIXELS
        per_type[media_type] = entry
    return {
        "limits": per_type,
        "request_max_bytes": REQUEST_MAX_BYTES,
        "max_revisions_per_document": MAX_REVISIONS_PER_DOCUMENT,
        "max_title_length": MAX_TITLE_LENGTH,
        "max_note_bytes": MAX_NOTE_BYTES,
    }


# --------------------------------------------------------------------------- #
# Refusals (§11). Each is a factory, so the code, the status, the message and the
# `details` keys live together and a route cannot assemble half of one.
# --------------------------------------------------------------------------- #

#: Added to every refusal raised while the request body is still arriving (§5.4c): the
#: route stops reading, so the unread remainder must never be read as the next request
#: on that connection.
CLOSE_CONNECTION = {"Connection": "close"}

#: Which HTTP status each `DocumentRejected` code surfaces as. The 11 content reasons
#: of `storage.REJECTION_REASONS` are all 422 `DOCUMENT_REJECTED`; the three codes of
#: `storage.NON_REJECTION_CODES` are the refusal itself.
_STORAGE_STATUS: dict[str, int] = {
    "DOCUMENT_TYPE_UNSUPPORTED": 415,
    "DOCUMENT_TOO_LARGE": 413,
    "DOCUMENT_REENCODE_TOO_LARGE": 413,
}


def request_too_large() -> DeliveryError:
    """413 on the request *envelope* — a declared length over the ceiling, or the
    running total reaching it with no earlier limit observed (§5.4 step 3)."""
    return DeliveryError(
        413,
        "REQUEST_TOO_LARGE",
        "The upload request is larger than the allowed total.",
        {"request_max_bytes": REQUEST_MAX_BYTES},
        headers=dict(CLOSE_CONNECTION),
    )


def document_too_large(max_bytes: int) -> DeliveryError:
    """413 on the `file` part, against the cap for **its declared type** (§5.4 step 5)."""
    return DeliveryError(
        413,
        "DOCUMENT_TOO_LARGE",
        "The upload is larger than the limit for its type.",
        {"max_bytes": max_bytes},
        headers=dict(CLOSE_CONNECTION),
    )


def type_unsupported() -> DeliveryError:
    """415, decided at the `file` part's own headers, before one byte of its body."""
    return DeliveryError(
        415,
        "DOCUMENT_TYPE_UNSUPPORTED",
        "That file type cannot be uploaded as a document.",
        {"allowed_media_types": sorted(storage.DECLARED_MEDIA_TYPES)},
        headers=dict(CLOSE_CONNECTION),
    )


def multipart_invalid(errors: list[dict]) -> DeliveryError:
    """422 with one `{loc, msg, type}` per offending field, under `details.errors`.

    The same nesting `main.validation_exception_handler` uses, so a client parses one
    shape whether the refusal came from pydantic or from the boundary scanner.
    """
    return DeliveryError(
        422,
        "MULTIPART_INVALID",
        "The multipart upload could not be read.",
        {"errors": errors},
        headers=dict(CLOSE_CONNECTION),
    )


def multipart_field_error(field: str, message: str, kind: str) -> dict:
    """One `details.errors` entry. `loc` is the part name, never its contents."""
    return {"loc": ["body", field], "msg": message, "type": kind}


def upload_timeout(deadline: float) -> DeliveryError:
    """408 with the deadline that was breached — never how long this client took."""
    return DeliveryError(
        408,
        "DOCUMENT_UPLOAD_TIMEOUT",
        "The document upload did not finish within the allowed time.",
        {"max_seconds": deadline},
        headers=dict(CLOSE_CONNECTION),
    )


def storage_rejection(exc: storage.DocumentRejected) -> DeliveryError:
    """One `DocumentRejected` as the route's stable, coded refusal (§11 rows 23-27).

    A content reason becomes **422 `DOCUMENT_REJECTED`** carrying `details.reason` plus
    that reason's own allowlisted keys; the three non-422 codes become themselves. An
    unknown code is treated as a content rejection rather than trusted into a status
    the route never declared — `icon_routes.py` takes the same precaution.
    """
    status_code = _STORAGE_STATUS.get(exc.code)
    if status_code is None:
        return DeliveryError(
            422,
            "DOCUMENT_REJECTED",
            str(exc),
            {"reason": exc.code, **exc.details},
        )
    code = exc.code
    assert code in ("DOCUMENT_TYPE_UNSUPPORTED", "DOCUMENT_TOO_LARGE", "DOCUMENT_REENCODE_TOO_LARGE")
    details = dict(exc.details)
    if code == "DOCUMENT_TYPE_UNSUPPORTED":
        details = {"allowed_media_types": sorted(storage.DECLARED_MEDIA_TYPES)}
    return DeliveryError(status_code, code, str(exc), details)


def document_archived() -> DeliveryError:
    """The one archived-document refusal, used identically by every write but
    `unarchive` — **including a repeat `archive`** (§5.8)."""
    return DeliveryError(
        409, "DOCUMENT_ARCHIVED", "This document is archived; unarchive it first."
    )


def document_not_archived() -> DeliveryError:
    return DeliveryError(409, "DOCUMENT_NOT_ARCHIVED", "This document is not archived.")


def revision_limit_reached() -> DeliveryError:
    return DeliveryError(
        409,
        "DOCUMENT_REVISION_LIMIT_REACHED",
        "This document has reached its revision limit.",
        {"max_revisions": MAX_REVISIONS_PER_DOCUMENT},
    )


def revision_not_latest() -> DeliveryError:
    return DeliveryError(
        409, "REVISION_NOT_LATEST", "A decision applies to the latest revision only."
    )


def revision_already_decided() -> DeliveryError:
    return DeliveryError(
        409, "REVISION_ALREADY_DECIDED", "That revision already carries a decision."
    )


def revision_already_latest() -> DeliveryError:
    return DeliveryError(
        409, "REVISION_ALREADY_LATEST", "That revision is already the latest one."
    )


def self_approval_forbidden() -> DeliveryError:
    return DeliveryError(
        409, "SELF_APPROVAL_FORBIDDEN", "You cannot decide a revision you uploaded."
    )


def approval_requires_human_session() -> DeliveryError:
    """403, raised by a dependency **before any object is looked up**, so a
    bearer-holding project manager and a bearer-holding stranger are indistinguishable."""
    return DeliveryError(
        403,
        "APPROVAL_REQUIRES_HUMAN_SESSION",
        "Approving or rejecting a revision requires a signed-in session.",
    )


def export_empty() -> DeliveryError:
    return DeliveryError(409, "EXPORT_EMPTY", "There is nothing to export.")


def export_too_large() -> DeliveryError:
    """413 from the snapshot preflight **or** the final spool check (§8)."""
    return DeliveryError(
        413,
        "EXPORT_TOO_LARGE",
        "That export is larger than the allowed bundle.",
        {
            "max_documents": EXPORT_MAX_DOCUMENTS,
            "max_revisions": EXPORT_MAX_REVISIONS,
            "max_bytes": EXPORT_MAX_BYTES,
        },
    )


def audit_write_failed() -> DeliveryError:
    """503 when an audited read could not record itself (§7 step 5). Nothing is sent:
    a custody trail with a silent gap is not one."""
    return DeliveryError(
        503,
        "WRITE_CONFLICT_RETRY",
        "The audit trail is busy; retry this request.",
        {"attempts": AUDIT_WRITE_ATTEMPTS},
        headers={"Retry-After": "1"},
    )


__all__ = [
    "AUDIT_WRITE_ATTEMPTS",
    "CLOSE_CONNECTION",
    "DEFAULT_PAGE_LIMIT",
    "EXPORT_MAX_BYTES",
    "EXPORT_MAX_DOCUMENTS",
    "EXPORT_MAX_REVISIONS",
    "MAX_LENGTH_DIGITS",
    "MAX_NOTE_BYTES",
    "MAX_PAGE_LIMIT",
    "MAX_PART_HEADER_BYTES",
    "MAX_REVISIONS_PER_DOCUMENT",
    "MAX_TEXT_PART_BYTES",
    "MAX_TITLE_LENGTH",
    "REQUEST_MAX_BYTES",
    "UPLOAD_READ_DEADLINE_SECONDS",
    "ZIP_MEMBER_OVERHEAD_BYTES",
    "approval_requires_human_session",
    "audit_write_failed",
    "document_archived",
    "document_not_archived",
    "document_too_large",
    "export_empty",
    "export_too_large",
    "multipart_field_error",
    "multipart_invalid",
    "published_limits",
    "request_too_large",
    "revision_already_decided",
    "revision_already_latest",
    "revision_limit_reached",
    "revision_not_latest",
    "self_approval_forbidden",
    "storage_rejection",
    "type_unsupported",
    "upload_timeout",
]
