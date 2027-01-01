"""The published document schemas (§5.1) — frozen field names, types and nullability.

Everything subclasses `PlatformModel`, so an unknown field is a 422 and every datetime
leaves the API carrying an explicit UTC offset on SQLite as well as on PostgreSQL.

Two shapes are deliberate and are what the contract tests pin:

* **Read models are subclasses of write models** with `allowed_actions` added
  (`ProjectSummary(ProjectOut)` is the precedent), so a write response never owes the
  capability map and the two can never disagree about the other fields.
* **Every capability model is one pydantic model per object**, with every key a
  *required* property and `extra="forbid"`, rather than `dict[str, ActionState]`. A
  string-keyed dict types the values but leaves arbitrary keys valid, so a renamed or
  removed key would not be a compile error in `web/`. The dotted names stay the wire
  format: each field carries the dotted alias and FastAPI serializes by alias.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from ...schemas import PlatformModel
from ..delivery.schemas import ActionState, CapabilityModel, UserRef
from . import limits


def _capability(alias: str) -> Any:
    """A required capability field published under its dotted wire name.

    The same one-liner `delivery/schemas.py` uses; repeated rather than imported
    because it is a private detail of how that module spells its capabilities, and a
    cross-package import of a private name is a dependency nobody declared.
    """
    return Field(alias=alias, serialization_alias=alias)



DocumentDecision = Literal["approved", "rejected"]
#: `"none"` is not a stored value — it is what the *latest* revision publishes when it
#: carries no decision, so a client has one three-valued field instead of a nullable one.
LatestDecision = Literal["none", "approved", "rejected"]
#: The stored content types (§4.1): six declared families, four stored ones.
StoredContentType = Literal["text/plain", "text/markdown", "application/pdf", "image/png"]
DocumentOrder = Literal["-updated_at", "title", "created_at"]


def _note_within_byte_limit(value: str) -> str:
    """`note` is capped in **bytes** of UTF-8, not characters (§11).

    A 2000-character note of non-ASCII text is up to four times that many bytes, and the
    column, the manifest and the export preflight all measure bytes.
    """
    if len(value.encode("utf-8")) > limits.MAX_NOTE_BYTES:
        raise ValueError(f"must be at most {limits.MAX_NOTE_BYTES} bytes of UTF-8")
    return value


# --------------------------------------------------------------------------- #
# Capabilities (§5.2). Every key is always present, whatever the caller's authority.
# --------------------------------------------------------------------------- #


class CollectionActions(CapabilityModel):
    """The documents collection's own capabilities, in a typed `data` field and never
    in `meta`: `Envelope.meta` is an unrestricted `dict[str, Any]` that generates as
    `[key: string]: unknown`, so anything placed there gets no field-level typing."""

    #: The bytes are the body, so no read can say whether they would be accepted.
    document_create: ActionState = _capability("document.create")
    documents_export: ActionState = _capability("documents.export")


class DocumentActions(CapabilityModel):
    #: Partly decidable: `eligible: false` with the write's own code when the document
    #: refuses an upload whatever the body is (archived, or at the revision cap), else
    #: `null` — the bytes decide the rest.
    document_upload_revision: ActionState = _capability("document.upload_revision")
    document_archive: ActionState = _capability("document.archive")
    document_unarchive: ActionState = _capability("document.unarchive")
    document_export: ActionState = _capability("document.export")


class RevisionActions(CapabilityModel):
    revision_download: ActionState = _capability("revision.download")
    revision_approve: ActionState = _capability("revision.approve")
    revision_reject: ActionState = _capability("revision.reject")
    revision_restore: ActionState = _capability("revision.restore")


# --------------------------------------------------------------------------- #
# Responses (§5.1). Nothing is omitted when empty: an undecided revision carries
# `"approval": null`, an empty note carries `""`.
# --------------------------------------------------------------------------- #


class ApprovalOut(PlatformModel):
    """One decision, about one revision. Nothing here is nullable."""

    id: int
    revision_id: int
    decision: DocumentDecision
    actor: UserRef
    note: str
    created_at: datetime


class RevisionOut(PlatformModel):
    id: int
    document_id: int
    revision_no: int
    #: The **stored** type: an uploaded JPEG or WebP reads back `image/png` (§4.1).
    content_type: StoredContentType
    size_bytes: int
    #: Of the stored bytes, after any re-encode: 64 lowercase hex characters.
    sha256: str
    #: The final stored name (§4.4), never the caller's raw one.
    original_filename: str
    note: str
    #: Null unless this revision was produced by a restore (§5.6).
    restored_from_revision_id: int | None
    #: `revision_no == max(revision_no)` — derived, never stored (§3.5).
    is_latest: bool
    created_by: UserRef
    created_at: datetime
    #: Null when the revision carries no decision.
    approval: ApprovalOut | None


class RevisionRead(RevisionOut):
    allowed_actions: RevisionActions


class DocumentOut(PlatformModel):
    id: int
    project_id: int
    title: str
    #: Null = active. A value is the soft archive flag of §9.
    archived_at: datetime | None
    #: The `ETag`/`If-Match` token, bumped by every write to the aggregate.
    version: int
    latest_revision_no: int
    revision_count: int
    #: On list items **and** detail, so there is one document shape.
    approvals_total: int
    latest_decision: LatestDecision
    created_by: UserRef
    created_at: datetime
    updated_at: datetime
    #: Never null — a document always has at least one revision.
    latest_revision: RevisionOut


class DocumentRead(DocumentOut):
    latest_revision: RevisionRead
    allowed_actions: DocumentActions


class DocumentList(PlatformModel):
    items: list[DocumentRead]
    total: int
    allowed_actions: CollectionActions


class RevisionList(PlatformModel):
    items: list[RevisionRead]
    total: int


class DocumentWritten(PlatformModel):
    """`POST /documents`, `PUT …/revisions` and `POST …/restore`."""

    document: DocumentRead
    revision: RevisionRead


class DecisionWritten(PlatformModel):
    """`POST …/decision`."""

    document: DocumentRead
    approval: ApprovalOut


class DocumentState(PlatformModel):
    """`POST …/archive` and `…/unarchive`."""

    document: DocumentRead


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #


class UploadFields(PlatformModel):
    """The `title` and `note` text parts of a multipart upload (§5.4).

    Validated through a model rather than by hand so the refusal is pydantic's own
    `VALIDATION_ERROR` with `details.errors`, exactly like a JSON body's — the route
    converts the `ValidationError` into FastAPI's `RequestValidationError`, which the
    app's one handler renders into the envelope.
    """

    #: Absent on `PUT …/revisions`, which takes no title (§5.3).
    title: str | None = Field(default=None, min_length=1, max_length=limits.MAX_TITLE_LENGTH)
    note: str = ""

    _check_note = field_validator("note")(_note_within_byte_limit)

    @field_validator("title")
    @classmethod
    def _title_is_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value


class DecisionCreate(PlatformModel):
    decision: DocumentDecision
    note: str = ""

    _check_note = field_validator("note")(_note_within_byte_limit)

    @model_validator(mode="after")
    def _rejection_explains_itself(self):
        """A rejection without a reason is not a decision anybody can act on.

        API-level on purpose: the column stays `NOT NULL DEFAULT ''`, because only this
        layer knows the decision and the note arrived in the same request (§3.5).
        """
        if self.decision == "rejected" and not self.note.strip():
            raise ValueError("a rejected revision requires a note")
        return self


class RestoreCreate(PlatformModel):
    note: str = ""

    _check_note = field_validator("note")(_note_within_byte_limit)


__all__ = [
    "ApprovalOut",
    "CollectionActions",
    "DecisionCreate",
    "DecisionWritten",
    "DocumentActions",
    "DocumentDecision",
    "DocumentList",
    "DocumentOrder",
    "DocumentOut",
    "DocumentRead",
    "DocumentState",
    "DocumentWritten",
    "LatestDecision",
    "RestoreCreate",
    "RevisionActions",
    "RevisionList",
    "RevisionOut",
    "RevisionRead",
    "StoredContentType",
    "UploadFields",
]
