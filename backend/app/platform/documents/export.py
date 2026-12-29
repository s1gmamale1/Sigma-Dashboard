"""Export assembly (§8): the manifest is Leonardo's, the ZIP bytes are Donatello's.

The split is frozen. **This module builds the manifest data** — every id, path, digest
and approval resolved from the export's own read snapshot, in §8's field order — and
`document_storage.build_export_zip` serializes it: member order, `manifest.json` as
UTF-8 with `ensure_ascii=False`, `SHA256SUMS`, stored-vs-deflated per member, all
written into a caller-supplied spool. It decides nothing about *what* is in the
manifest, and returns exactly `(bytes_written, manifest_sha256)`.

`member_path` and the manifest's `path` are the same string **by construction**: one
producer, so they cannot drift.

**Size enforcement is two-stage, and the second stage is the guarantee.** The preflight
assumes zero compression gain, which the serializer's STORED-on-expansion rule makes
true rather than optimistic — DEFLATE can *expand* incompressible input, so "no gain" is
only an upper bound because a member that would expand is written STORED instead. Then
the assembled spool's own length is checked **before any header is sent**.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import IO, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import document_storage as storage
from ...models import (
    DeliveryDocument,
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
)
from ...schemas import utc_aware
from . import limits
from .headers import archive_slug

#: `manifest.json`'s own version. Bumped only by a breaking change to its shape.
SCHEMA_VERSION = 1

#: Where content members live inside the archive (§8).
_MEMBER_ROOT = "revisions"

#: One `SHA256SUMS` line is `<64 hex><two spaces><path><newline>`.
_CHECKSUM_LINE_FIXED = limits.CHECKSUM_LINE_FIXED_BYTES


class _LazyEntry:
    """One export member with the §4.4 `ExportEntry` shape and `data` read on access.

    `build_export_zip` walks `entries` twice and touches `.data` exactly once per entry:
    the first pass reads only `member_path` and `sha256` for `SHA256SUMS`, the second
    writes the bytes one entry at a time. Resolving the bytes in a property is what
    makes "read lazily per entry and never all at once" true — materializing 500 MiB of
    `ExportEntry.data` up front is precisely what the spool exists to avoid.
    """

    __slots__ = (
        "_db",
        "_revision_id",
        "content_type",
        "document_id",
        "member_path",
        "revision_no",
        "sha256",
        "size_bytes",
    )

    def __init__(
        self,
        db: Session,
        *,
        revision_id: int,
        document_id: int,
        revision_no: int,
        member_path: str,
        content_type: str,
        size_bytes: int,
        sha256: str,
    ) -> None:
        self._db = db
        self._revision_id = revision_id
        self.document_id = document_id
        self.revision_no = revision_no
        self.member_path = member_path
        self.content_type = content_type
        self.size_bytes = size_bytes
        self.sha256 = sha256

    @property
    def data(self) -> bytes:
        """The stored bytes. Raises `DocumentContentMissing` — a 500 — on a gap (§3.3)."""
        payload, _content_type, _sha256 = storage.read_revision_content(self._db, self._revision_id)
        return payload


@dataclass(frozen=True)
class ExportPlan:
    """Everything an export needs after its snapshot read, before any byte is written."""

    manifest: dict[str, Any]
    entries: Sequence[Any]
    document_count: int
    revision_count: int
    stored_bytes: int
    filename: str


def _stamp(value: datetime | None) -> str | None:
    return None if value is None else utc_aware(value).isoformat()


def _approval_manifest(approval: DeliveryDocumentApproval | None) -> dict[str, Any] | None:
    """`{id, decision, actor_user_id, note, created_at}` or null — never a list.

    **User ids only**: no usernames, display names or emails anywhere in a bundle. A
    reader who needs names joins against the API they already have authority on.
    """
    if approval is None:
        return None
    return {
        "id": approval.id,
        "decision": approval.decision,
        "actor_user_id": approval.actor_user_id,
        "note": approval.note,
        "created_at": _stamp(approval.created_at),
    }


def _select_documents(
    db: Session, project_id: int, document_id: int | None
) -> list[DeliveryDocument]:
    """The documents this export covers, in a total order ending in `id`.

    Archived documents are **included**: archiving hides a document from the default
    list, it does not withhold it from the people who may read it (§9). A
    `document_id` is scoped by `project_id` as well, so a document from another project
    is simply not selected and the route answers the generic 404 (§3.6).
    """
    conditions = [DeliveryDocument.project_id == project_id]
    if document_id is not None:
        conditions.append(DeliveryDocument.id == document_id)
    return list(
        db.scalars(
            select(DeliveryDocument).where(*conditions).order_by(DeliveryDocument.id)
        ).all()
    )


def plan_export(
    db: Session,
    *,
    project,
    document_id: int | None,
    exporter_user_id: int,
    exported_at: datetime,
) -> ExportPlan:
    """Read the snapshot and assemble the manifest. Raises the §8 refusals.

    Order is the contract: `EXPORT_EMPTY` before `EXPORT_TOO_LARGE` (nothing selected is
    not a size problem), the count ceilings before the byte ceiling, and the whole
    preflight before one byte is assembled.
    """
    documents = _select_documents(db, project.id, document_id)
    if not documents:
        raise limits.export_empty()
    if len(documents) > limits.EXPORT_MAX_DOCUMENTS:
        raise limits.export_too_large()

    revisions = list(
        db.scalars(
            select(DeliveryDocumentRevision)
            .where(DeliveryDocumentRevision.document_id.in_([d.id for d in documents]))
            .order_by(
                DeliveryDocumentRevision.document_id, DeliveryDocumentRevision.revision_no
            )
        ).all()
    )
    if not revisions:
        raise limits.export_empty()
    if len(revisions) > limits.EXPORT_MAX_REVISIONS:
        raise limits.export_too_large()
    approvals = {
        row.revision_id: row
        for row in db.scalars(
            select(DeliveryDocumentApproval).where(
                DeliveryDocumentApproval.revision_id.in_([r.id for r in revisions])
            )
        ).all()
    }

    by_document: dict[int, list[DeliveryDocumentRevision]] = {}
    for revision in revisions:
        by_document.setdefault(revision.document_id, []).append(revision)

    entries: list[_LazyEntry] = []
    manifest_documents: list[dict[str, Any]] = []
    stored_bytes = 0
    checksum_bytes = _CHECKSUM_LINE_FIXED + len(storage.MANIFEST_MEMBER.encode("utf-8"))
    # Charged from the **actual** encoded path length, twice per member, because a ZIP
    # writes the path into the local header and again into the central directory; the
    # flat 256 bytes this replaced understated a permitted 255-byte name (M2).
    zip_overhead = limits.zip_member_overhead(len(storage.MANIFEST_MEMBER.encode("utf-8")))
    zip_overhead += limits.zip_member_overhead(len(storage.CHECKSUMS_MEMBER.encode("utf-8")))
    for document in documents:
        rows = by_document.get(document.id, [])
        taken: set[str] = set()
        manifest_revisions: list[dict[str, Any]] = []
        for revision in rows:
            member_name = storage.archive_member_name(
                revision.original_filename, revision.revision_no, taken=taken
            )
            member_path = f"{_MEMBER_ROOT}/{document.id}/{member_name}"
            path_bytes = len(member_path.encode("utf-8"))
            stored_bytes += revision.size_bytes
            checksum_bytes += _CHECKSUM_LINE_FIXED + path_bytes
            zip_overhead += limits.zip_member_overhead(path_bytes)
            entries.append(
                _LazyEntry(
                    db,
                    revision_id=revision.id,
                    document_id=document.id,
                    revision_no=revision.revision_no,
                    member_path=member_path,
                    content_type=revision.content_type,
                    size_bytes=revision.size_bytes,
                    sha256=revision.sha256,
                )
            )
            manifest_revisions.append(
                {
                    "id": revision.id,
                    "document_id": revision.document_id,
                    "revision_no": revision.revision_no,
                    "sha256": revision.sha256,
                    "size_bytes": revision.size_bytes,
                    "content_type": revision.content_type,
                    "original_filename": revision.original_filename,
                    "note": revision.note,
                    "created_by_user_id": revision.created_by_user_id,
                    "created_at": _stamp(revision.created_at),
                    "restored_from_revision_id": revision.restored_from_revision_id,
                    "path": member_path,
                    "approval": _approval_manifest(approvals.get(revision.id)),
                }
            )
        manifest_documents.append(
            {
                "id": document.id,
                "title": document.title,
                "created_by_user_id": document.created_by_user_id,
                "created_at": _stamp(document.created_at),
                "updated_at": _stamp(document.updated_at),
                "archived_at": _stamp(document.archived_at),
                "version": document.version,
                "latest_revision_no": max(row.revision_no for row in rows),
                "revisions": manifest_revisions,
            }
        )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": _stamp(exported_at),
        "exporter_user_id": exporter_user_id,
        "project": {"id": project.id, "slug": project.slug},
        "documents": manifest_documents,
    }

    # The preflight, in two halves that are deliberately not interchangeable.
    #
    # **The published bound first** (§5.2, I6). `limits.export_size_bound` is the *same*
    # function `allowed_actions` calls, over the same three numbers, so the capability and
    # this refusal cannot disagree: there is no longer a band in which a read publishes
    # `eligible: true` and the very next request answers 413.
    if (
        limits.export_size_bound(
            document_count=len(documents),
            revision_count=len(entries),
            stored_bytes=stored_bytes,
        )
        > limits.EXPORT_MAX_BYTES
    ):
        raise limits.export_too_large()
    # **Then the measured manifest**, on the **encoded** bytes and never on a character
    # count: a benign 2000-byte Unicode note can reach ~6 bytes of JSON per source byte,
    # which is why an "approximately 2 MiB of metadata" estimate was wrong. The bound
    # above charges every text column at its §11 ceiling, so this check can only fire if
    # that bound is not an upper bound after all — it is the measurement that keeps the
    # bound honest rather than a second, looser rule.
    metadata_bytes = len(storage.serialize_manifest(manifest)) + checksum_bytes
    if stored_bytes + metadata_bytes + zip_overhead > limits.EXPORT_MAX_BYTES:
        raise limits.export_too_large()

    return ExportPlan(
        manifest=manifest,
        entries=entries,
        document_count=len(documents),
        revision_count=len(entries),
        stored_bytes=stored_bytes,
        filename=archive_filename(
            project.slug, document_id=document_id, exported_at=exported_at
        ),
    )


def archive_filename(slug: str, *, document_id: int | None, exported_at: datetime) -> str:
    """`sigma-<slug>-documents-<YYYYMMDDTHHMMSSZ>.zip`, assembled from constants and ids.

    Never from a document title and never from a stored filename, so **no
    user-controlled byte reaches an archive name at all** — the slug goes through §4.4
    steps 1-2 even though every slug the API issues already matches
    `^[a-z0-9][a-z0-9-]{1,79}$`.
    """
    stamp = utc_aware(exported_at).strftime("%Y%m%dT%H%M%SZ")
    safe = archive_slug(slug)
    if document_id is None:
        return f"sigma-{safe}-documents-{stamp}.zip"
    return f"sigma-{safe}-document-{document_id}-{stamp}.zip"


def write_archive(plan: ExportPlan, spool: IO[bytes]) -> tuple[int, str]:
    """Serialize into `spool`, then enforce the ceiling on what was actually written.

    The second stage is the guarantee: the preflight is an upper bound built from
    column values, and this is the archive's own length. Over the ceiling → 413 and
    **nothing is sent**, which is only possible because the whole body was assembled
    before any header (§7 step 3).
    """
    bytes_written, manifest_sha256 = storage.build_export_zip(
        plan.entries, plan.manifest, spool=spool
    )
    if bytes_written > limits.EXPORT_MAX_BYTES:
        raise limits.export_too_large()
    return bytes_written, manifest_sha256


__all__ = [
    "SCHEMA_VERSION",
    "ExportPlan",
    "archive_filename",
    "plan_export",
    "write_archive",
]
