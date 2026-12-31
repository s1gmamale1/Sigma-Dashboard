"""Two predicate families for documents, kept apart exactly as W5 keeps them.

`backend/app/platform/delivery/authority.py` explains why the split is structural and
not a convention: collapsing **authorization** into **state eligibility** would break
replay (a replay gate calls the authorization predicate, and a retried upload must not
be refused for the state it itself produced) and would lose "412 before 409".

1. ``authorize_*(actor, authority) -> bool`` — account tier, area, project authority.
   **No status, no version, ever.** Documents add nothing here: read is "authority is
   not `none`" and write is W4's `authorize_project_write` unchanged, so the two
   surfaces cannot drift.
2. ``eligible_*(facts) -> str | None`` — the exact stable `error.code` the write would
   answer with, or ``None`` when the write would get through.

Every predicate takes **preloaded facts**, never a `Session`: a write fetches them
under its locks and a read model fetches them in a batch, and neither can accidentally
issue a query from inside a capability map.

**Precedence is contract** (§5.2), so it is spelled out here once and the write calls
the same functions:

* approve / reject: ``DOCUMENT_ARCHIVED`` → ``REVISION_NOT_LATEST`` →
  ``REVISION_ALREADY_DECIDED`` → ``SELF_APPROVAL_FORBIDDEN``
* restore: ``DOCUMENT_ARCHIVED`` → ``REVISION_ALREADY_LATEST`` →
  ``DOCUMENT_REVISION_LIMIT_REACHED``
* upload_revision: ``DOCUMENT_ARCHIVED`` → ``DOCUMENT_REVISION_LIMIT_REACHED``

— the document-level refusal first, then the request that is a no-op, then the capacity
refusal, which is the only one that depends on how much history exists. `upload_revision`
has no no-op step (every upload asks for a new revision), so it is the same order with the
middle one absent.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..delivery.authority import Actor, authorize_project_write
from . import limits


@dataclass(frozen=True)
class DocumentFacts:
    """Four values the page already fetched — no query at all."""

    archived: bool
    latest_revision_no: int
    revision_count: int


@dataclass(frozen=True)
class RevisionFacts:
    """Three columns on the revision row, plus whether a decision row exists."""

    revision_no: int
    created_by_user_id: int
    decided: bool


@dataclass(frozen=True)
class ExportFacts:
    """What the export ceiling is measured against at read time.

    The three numbers one aggregate query already returns — and they are **all** the
    export's own preflight judges its byte ceiling by, because both call
    `limits.export_size_bound` over exactly these (I6). The earlier asymmetry, where this
    charged stored bytes alone while the endpoint also charged metadata and ZIP overhead,
    left a band in which a read published `eligible: true` and the very next request
    answered 413 `EXPORT_TOO_LARGE` with nothing having changed; §5.2 does not allow a
    published capability to contradict the write it describes, so the exception that used
    to be documented here is gone rather than explained.
    """

    document_count: int
    revision_count: int
    stored_bytes: int


# --------------------------------------------------------------------------- #
# Family 1: authorization.
# --------------------------------------------------------------------------- #


def authorize_document_read(authority: str) -> bool:
    """**Project members and admin** (§6): any authority but `none`.

    Wider than the W4 writes on purpose — a document is evidence the project carries,
    and a member who cannot read it cannot do the work.
    """
    return authority != "none"


def authorize_document_write(actor: Actor, authority: str) -> bool:
    """W4's project-write shape, unchanged: the area's write authority, then `admin` or
    `manager` **object** authority (`can_manage`). A `viewer` holding a stale
    `kind='manager'` row has member authority only, because the live `users.role` is
    re-read every request."""
    return authorize_project_write(actor, authority)


# --------------------------------------------------------------------------- #
# Family 2: state eligibility. Read models only; the write calls the same functions
# before its own conditional statements, which are what make it race-proof.
# --------------------------------------------------------------------------- #


def eligible_document_archive(facts: DocumentFacts) -> str | None:
    """A repeat `archive` is the same refusal every other write on it gets (§5.8).

    There is no second "already archived" code: one code, used identically here, in the
    matrix and in the write.
    """
    return "DOCUMENT_ARCHIVED" if facts.archived else None


def eligible_document_unarchive(facts: DocumentFacts) -> str | None:
    """`unarchive` is the one write **exempt** from the archived refusal — the exemption
    is stated here, in the guard itself, not left to reading order."""
    return None if facts.archived else "DOCUMENT_NOT_ARCHIVED"


def eligible_revision_decision(
    actor: Actor, document: DocumentFacts, revision: RevisionFacts
) -> str | None:
    """Approve and reject share one eligibility: the decision is about the revision.

    `SELF_APPROVAL_FORBIDDEN` is last, and it does **not** apply to a Global Admin
    (owner decision D5's `[Proposed]` default): a single-manager project would otherwise
    need somebody outside the project to approve anything.
    """
    if document.archived:
        return "DOCUMENT_ARCHIVED"
    if revision.revision_no != document.latest_revision_no:
        return "REVISION_NOT_LATEST"
    if revision.decided:
        return "REVISION_ALREADY_DECIDED"
    if revision.created_by_user_id == actor.user_id and actor.role != "admin":
        return "SELF_APPROVAL_FORBIDDEN"
    return None


def eligible_revision_restore(document: DocumentFacts, revision: RevisionFacts) -> str | None:
    """Restoring the latest revision is a no-op, so it is a conflict rather than a
    silent success; at the cap every *other* revision reports the capacity refusal."""
    if document.archived:
        return "DOCUMENT_ARCHIVED"
    if revision.revision_no == document.latest_revision_no:
        return "REVISION_ALREADY_LATEST"
    if document.revision_count >= limits.MAX_REVISIONS_PER_DOCUMENT:
        return "DOCUMENT_REVISION_LIMIT_REACHED"
    return None


def eligible_revision_download(document: DocumentFacts) -> str | None:
    """Always eligible for a caller who may read: archiving hides, it never withholds
    (§9), so an archived document's revisions still download."""
    del document
    return None


def eligible_export(facts: ExportFacts) -> str | None:
    """`EXPORT_EMPTY` before `EXPORT_TOO_LARGE`: nothing selected is not a size problem.

    Every bound is read off the `limits` module at call time, so a test that lowers a
    ceiling moves the published capability and the real write together.
    """
    if facts.document_count == 0 or facts.revision_count == 0:
        return "EXPORT_EMPTY"
    if (
        facts.document_count > limits.EXPORT_MAX_DOCUMENTS
        or facts.revision_count > limits.EXPORT_MAX_REVISIONS
        # The endpoint's own first byte check, called here with the same three numbers,
        # so the published `reason` is the code the real export returns (I6, test row 10).
        or limits.export_size_bound(
            document_count=facts.document_count,
            revision_count=facts.revision_count,
            stored_bytes=facts.stored_bytes,
        )
        > limits.EXPORT_MAX_BYTES
    ):
        return "EXPORT_TOO_LARGE"
    return None


def eligible_upload_revision(document: DocumentFacts) -> str | None:
    """Both refusals are **body-independent**, so `document.upload_revision` publishes them.

    An archived document and a document at the cap refuse every upload whatever the bytes
    are, which makes them decidable at read time — a published `eligible: null` there left a
    screen free to render an Upload control whose only possible outcome was a 409. When this
    returns `None` the key stays `eligible: null`, never `true`: the bytes are still the
    only judge of a document that has no standing refusal.

    The read and the write call this same function, so the order below is the one
    precedence both follow and a second copy of it cannot drift.
    """
    if document.archived:
        return "DOCUMENT_ARCHIVED"
    if document.revision_count >= limits.MAX_REVISIONS_PER_DOCUMENT:
        return "DOCUMENT_REVISION_LIMIT_REACHED"
    return None


__all__ = [
    "DocumentFacts",
    "ExportFacts",
    "RevisionFacts",
    "authorize_document_read",
    "authorize_document_write",
    "eligible_document_archive",
    "eligible_document_unarchive",
    "eligible_export",
    "eligible_revision_decision",
    "eligible_revision_download",
    "eligible_revision_restore",
    "eligible_upload_revision",
]
