"""Document endpoints: immutable revisions, approvals, restore, download and export (§5).

Reads take no locks and carry `ETag` on every single-object read. Writes run through the
Built `run_write` (`platform/delivery/concurrency.py`), which owns the lock order, the
credential recheck, the idempotency receipt, the bounded retry and the commit — a
handler body here only decides and mutates.

Three orderings matter, and they are not the same ordering:

1. **Authorization strictly before any byte is read** (§5.4 steps 1-2). The two upload
   handlers are `async` with **no body parameter** — a FastAPI body parameter would make
   the framework read and buffer the whole upload before any dependency runs — and
   `_require_document_write_authority` ends its own transaction before `request.stream()`
   is touched, so nothing is held while the body arrives.
2. **The idempotency receipt strictly before the `If-Match` check, and strictly before
   validation** (§5.4 steps 7-8). A successful upload bumps `version`, so an identical
   retry necessarily holds a stale validator and a version-first order would answer 412
   to a request that already succeeded. Resolving the receipt before `validate_upload`
   is what makes a retry cost no second PDF scan and no second decode.
3. **An audited read records a successfully prepared response** (§7): snapshot, fresh
   authorization, assemble the whole body, audit in its own short transaction, and only
   then send — 503 and nothing sent if the audit write fails.

Append-only is a database property (§3.4), not a convention here: this module issues no
`UPDATE` and no `DELETE` against revisions, contents or approvals — no PATCH route, no
DELETE route, no admin override — so the triggers are a backstop for a bug rather than
the design.

**Route declaration order is load-bearing.** `GET /{project_id}/documents/export` is
declared before `GET /{project_id}/documents/{document_id}`: Starlette matches in
registration order, so the other way round the literal `export` segment would be parsed
as a `document_id` and answered 422 instead of serving the project export.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from typing import TypeVar

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, insert, literal, select
from sqlalchemy.orm import Session

from ... import document_storage as storage
from ...auth import credential_unauthorized, request_credential, require_view
from ...db import get_db, utc_now
from ...models import (
    DeliveryDocument,
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
    DeliveryDocumentRevisionContent,
    DeliveryProject,
    User,
)
from ...routes import ok
from ...schemas import Envelope
from ..delivery import authority as delivery_authz
from ...permissions import can_access_area
from ..delivery.concurrency import (
    DELIVERY_AREA,
    ETAG_HEADER,
    WriteContext,
    audit,
    authorized_replay,
    etag,
    idempotency_key,
    not_found,
    parse_if_match,
    project_authority,
    project_authority_only,
    request_fingerprint,
    require_readable_project,
    run_write,
    versioned_update,
)
from ..delivery.routes import (
    QUERY_VALIDATION_RESPONSE,
    read_user,
    write_envelope,
    write_user,
)
from ..ids import MAX_PLATFORM_OFFSET, BoundedIdRoute
from . import audited
from . import authority as authz
from . import export as export_mod
from . import limits, reads
from .headers import content_disposition
from .multipart import UploadParts
from .schemas import (
    DecisionCreate,
    DecisionWritten,
    DocumentList,
    DocumentOrder,
    DocumentRead,
    DocumentState,
    DocumentWritten,
    RestoreCreate,
    RevisionList,
    RevisionRead,
    UploadFields,
)
from .upload import read_bounded_body, read_upload

router = APIRouter(
    prefix="/api/v1/platform/projects", tags=["Delivery"], route_class=BoundedIdRoute
)

#: `ETag` on a `{document, …}` body comes from `document.version`, which `_data_version`
#: cannot find on its own — it reads a top-level `version` or a nested `project.version`
#: only. One keyword argument, threaded through the runner and its replay path (§5.2).
_VERSION_KEY = "document"

#: Every document write is a project-manager write (§6).
_WRITE_AUTHORITY = ("admin", "manager")

#: What a download can actually answer with, which is **not** the four stored types:
#: text is always served `text/plain`, never `text/markdown` (§5.7), so declaring the
#: stored set would publish a response media type the route never emits.
SERVED_MEDIA_TYPES = ("application/pdf", "image/png", "text/plain")

#: Declared on the binary routes in place of a coded envelope: this 404 is the generic
#: refusal, whose `error.code` is `HTTP_ERROR` — not a member of `DeliveryErrorCode`, so
#: declaring the coded envelope here would publish a schema the real response fails.
_GENERIC_404 = {
    404: {"description": "No access **or** no such object — one indistinguishable response."}
}


def _multipart_body(*, with_title: bool) -> dict:
    """The multipart body, declared **for the document only** (§5.4).

    `openapi_extra` is merged into the generated operation and never reaches the request
    pipeline, so the contract gains the body while the handler keeps declaring none —
    which is what keeps "authorize before any byte is read" true rather than aspirational.
    """
    properties: dict[str, dict] = {
        "file": {
            "type": "string",
            "format": "binary",
            "description": (
                "The document bytes. The part's own `Content-Type` must be one of "
                f"{sorted(storage.DECLARED_MEDIA_TYPES)} and decides which size cap applies."
            ),
        },
        "note": {
            "type": "string",
            "description": f"At most {limits.MAX_NOTE_BYTES} bytes of UTF-8.",
        },
    }
    required = ["file"]
    if with_title:
        properties["title"] = {"type": "string", "maxLength": limits.MAX_TITLE_LENGTH}
        required.append("title")
    return {
        "requestBody": {
            "required": True,
            "description": (
                "`multipart/form-data` with exactly one `file` part. A second `file` part, "
                "a repeated text part or any field outside the ones below is 422 "
                "`MULTIPART_INVALID`."
            ),
            "content": {
                "multipart/form-data": {
                    "schema": {"type": "object", "properties": properties, "required": required}
                }
            },
        }
    }


UPLOAD_REQUEST_BODY = _multipart_body(with_title=True)
REVISION_REQUEST_BODY = _multipart_body(with_title=False)

_BodyModel = TypeVar("_BodyModel", bound=BaseModel)


def _json_body_schema(model: type[BaseModel], description: str) -> dict:
    """A JSON body declared **for the document only**, exactly as the uploads are (§3.6).

    The two body-carrying writes stopped declaring a FastAPI body parameter in round 3:
    FastAPI reads and JSON-parses a declared body *before* it solves dependencies and
    validates it inside the same pass that resolves them, so no dependency, however
    ordered, can put containment ahead of a 422 — only declaring no body can. The schema
    is inlined rather than `$ref`-ed because FastAPI collects `components.schemas` from
    declared body and response fields alone, and a dangling reference would not type-check
    on the client side. `model_json_schema()` is the same schema the component carried.
    """
    schema = model.model_json_schema()
    assert "$defs" not in schema, model  # neither body model nests another
    schema.pop("title", None)
    return {
        "requestBody": {
            "required": True,
            "description": description,
            "content": {"application/json": {"schema": schema}},
        }
    }


def _json_invalid(position: int, reason: str) -> RequestValidationError:
    """The one refusal for "these bytes are not a JSON document", at `position`."""
    return RequestValidationError(
        [
            {
                "type": "json_invalid",
                "loc": ("body", position),
                "msg": "JSON decode error",
                "input": {},
                "ctx": {"error": reason},
            }
        ]
    )


def _json_body(model: type[_BodyModel], raw: bytes) -> _BodyModel:
    """Validate the raw body **after** containment, with FastAPI's own refusals.

    Each branch reproduces what FastAPI would have answered for a declared body: a missing
    body is `missing` at `("body",)`, unparseable bytes are `json_invalid` at the decoder's
    own position, and a schema failure is pydantic's own error list with `loc` prefixed by
    `body` — the same conversion `_validated_fields` already does for the multipart text
    parts, and the only error class `main.validation_exception_handler` renders into the
    envelope's `details.errors`.

    `json.loads` **decodes the bytes itself**, sniffing the encoding from the first ones (a
    UTF-16/32 BOM wins over UTF-8), so bytes that are invalid in the encoding they declare
    that way raise `UnicodeDecodeError` *before* the decoder runs — neither a
    `JSONDecodeError` nor a `RequestValidationError`, so it escaped this function and
    became `INTERNAL_ERROR`, a 500 driven entirely by caller-supplied bytes (round-3 minor
    finding). It is the same class of fault as unparseable JSON and gets the identical
    refusal, which is also how the sibling parser in this lane already answers the same
    question for a multipart text part (`multipart.py:352-357`, 422 `MULTIPART_INVALID`).
    """
    if not raw.strip():
        raise RequestValidationError(
            [{"type": "missing", "loc": ("body",), "msg": "Field required", "input": None}]
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _json_invalid(exc.pos, exc.msg) from None
    except UnicodeDecodeError as exc:
        raise _json_invalid(exc.start, exc.reason) from None
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise RequestValidationError(
            [{**error, "loc": ("body", *error.get("loc", ()))} for error in exc.errors()]
        ) from None


async def _read_json_body(request: Request) -> bytes:
    """The body of a decision or a restore, read under the 64 KiB memory guard (gate I2).

    `await request.body()` buffers whatever the client chose to send before anything is
    measured — a 256 MiB body raised RSS by 783 MB. This reads through the same streamed
    bound the uploads use, so the memory a request can cost is fixed by
    `MAX_JSON_BODY_BYTES` rather than by its sender, and over that bound the refusal is
    byte for byte the one the model answers for an over-long `note`.

    The guard is **not** the lane's note limit: §11's 2000 bytes of UTF-8 is still decided
    by `DecisionCreate`/`RestoreCreate` on the *parsed* body, unchanged. 64 KiB is well
    clear of the worst legal encoding of a maximal body, because `json.loads` decodes the
    bytes itself and a client may legitimately send UTF-16 or UTF-32 — and insignificant
    whitespace — none of which a UTF-8 byte count would have allowed for.

    Called **after** `_require_document_write_authority`, never before: containment and
    object authority decide first, so an unauthorized caller's oversized body still gets
    the generic 404 with no byte of it read (§3.6).
    """
    return await read_bounded_body(
        request, max_bytes=limits.MAX_JSON_BODY_BYTES, refuse=limits.json_body_too_long
    )


DECISION_REQUEST_BODY = _json_body_schema(
    DecisionCreate,
    "The decision and its note. A `rejected` revision requires a non-blank `note`.",
)
RESTORE_REQUEST_BODY = _json_body_schema(
    RestoreCreate, "An optional note describing why the revision is being restored."
)


# --------------------------------------------------------------------------- #
# Loading, with containment (§3.6)
# --------------------------------------------------------------------------- #


def _load_document(db: Session, project_id: int, document_id: int) -> DeliveryDocument:
    """`WHERE id = :document_id AND project_id = :project_id`, never by `id` alone.

    A document id from another project is the generic 404, decided **after** the
    project's own authorization, so the refusal is only ever about existence.
    """
    document = db.scalar(
        select(DeliveryDocument)
        .where(DeliveryDocument.id == document_id, DeliveryDocument.project_id == project_id)
        .execution_options(populate_existing=True)
    )
    if document is None:
        raise not_found()
    return document


def _load_revision(db: Session, document_id: int, revision_id: int) -> DeliveryDocumentRevision:
    """`WHERE id = :revision_id AND document_id = :document_id` (§3.6).

    A revision id is only meaningful inside its document. With no current-revision
    pointer there is no composite FK and no containment UNIQUE, so this predicate — on
    download, revision detail, decision, restore and export — *is* the enforcement, and
    it behaves identically on both engines because it is a service-layer check.
    """
    revision = db.scalar(
        select(DeliveryDocumentRevision)
        .where(
            DeliveryDocumentRevision.id == revision_id,
            DeliveryDocumentRevision.document_id == document_id,
        )
        .execution_options(populate_existing=True)
    )
    if revision is None:
        raise not_found()
    return revision


def _revision_count(db: Session, document_id: int) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(DeliveryDocumentRevision)
            .where(DeliveryDocumentRevision.document_id == document_id)
        )
        or 0
    )


def _latest_revision_no(db: Session, document_id: int) -> int:
    return (
        db.scalar(
            select(func.max(DeliveryDocumentRevision.revision_no)).where(
                DeliveryDocumentRevision.document_id == document_id
            )
        )
        or 0
    )


def _facts(db: Session, document: DeliveryDocument) -> authz.DocumentFacts:
    """The document's state, read **after** the locks on a write — a precondition read
    before them is worthless. Two cheap aggregates over one index."""
    return authz.DocumentFacts(
        archived=document.archived_at is not None,
        latest_revision_no=_latest_revision_no(db, document.id),
        revision_count=_revision_count(db, document.id),
    )


_REFUSALS = {
    "DOCUMENT_ARCHIVED": limits.document_archived,
    "DOCUMENT_NOT_ARCHIVED": limits.document_not_archived,
    "DOCUMENT_REVISION_LIMIT_REACHED": limits.revision_limit_reached,
    "REVISION_NOT_LATEST": limits.revision_not_latest,
    "REVISION_ALREADY_DECIDED": limits.revision_already_decided,
    "REVISION_ALREADY_LATEST": limits.revision_already_latest,
    "SELF_APPROVAL_FORBIDDEN": limits.self_approval_forbidden,
}


def _refuse(code: str | None) -> None:
    """Turn an `eligible_*` verdict into the write's own refusal, or do nothing.

    The read-time capability map and the write raise from **the same predicate**, which
    is the only thing keeping the published `reason` equal to the code the write returns
    (test row 10). A code with no entry here is a bug in this table, not a refusal, so
    the `KeyError` surfaces as the middleware's 500 rather than as a wrong 409.
    """
    if code is None:
        return
    raise _REFUSALS[code]()


def _human_session(request: Request) -> bool:
    """Did this request authenticate with a cookie session (§5.5)?

    Read on every documents route, not only on the decision route, because the published
    `revision.approve` / `revision.reject` capabilities are gated on it too — a bearer
    caller is refused 403 before any object is looked up, so advertising those actions to
    one would publish a capability the write can never honour (I7).
    """
    return request_credential(request).kind == "session"


def _document_read(
    db: Session, document: DeliveryDocument, *, actor, authority: str, human_session: bool
) -> DocumentRead:
    """The write's response body: the whole document, capabilities included (§5.0).

    Built from the same assembler the reads use, so a write and the following read can
    never disagree about a field. One caveat the client must know: this body *is* the
    stored receipt, built before the commit, so a **replayed** response carries
    capabilities as of the original write — `Idempotency-Replayed: true` is the signal to
    refetch when that matters.
    """
    db.flush()
    return reads.load_documents(
        db, [document], actor=actor, authority=authority, human_session=human_session
    )[0]


# --------------------------------------------------------------------------- #
# Reads (§5.0, §5.3)
# --------------------------------------------------------------------------- #

_ORDERS = {
    "-updated_at": (DeliveryDocument.updated_at.desc(), DeliveryDocument.id.desc()),
    "title": (DeliveryDocument.title.asc(), DeliveryDocument.id.asc()),
    "created_at": (DeliveryDocument.created_at.asc(), DeliveryDocument.id.asc()),
}


@router.get(
    "/{project_id}/documents",
    response_model=Envelope[DocumentList],
    summary="List project documents",
    responses=QUERY_VALIDATION_RESPONSE,
)
def list_documents(
    request: Request,
    project_id: int,
    include_archived: bool = Query(default=False),
    order: DocumentOrder = Query(default="-updated_at"),
    limit: int = Query(default=limits.DEFAULT_PAGE_LIMIT, ge=1, le=limits.MAX_PAGE_LIMIT),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """Archived documents are hidden by default and never withheld (§9).

    `meta.limits` travels on this read and on the detail read, and nowhere else: a write
    body *is* its stored idempotency receipt, so threading limits through the runner
    would freeze a replay's limits at write time for no gain.
    """
    project, authority = require_readable_project(db, user, project_id)
    conditions = [DeliveryDocument.project_id == project.id]
    if not include_archived:
        conditions.append(DeliveryDocument.archived_at.is_(None))
    total = db.scalar(select(func.count()).select_from(DeliveryDocument).where(*conditions)) or 0
    rows = db.scalars(
        select(DeliveryDocument)
        .where(*conditions)
        .order_by(*_ORDERS[order])
        .limit(limit)
        .offset(offset)
    ).all()
    actor = delivery_authz.actor_of(user)
    export_facts = reads.project_export_facts(db, project.id)
    items = reads.load_documents(
        db,
        list(rows),
        actor=actor,
        authority=authority,
        human_session=_human_session(request),
    )
    return ok(
        DocumentList(
            items=items,
            total=total,
            allowed_actions=reads.collection_actions(actor, authority, export_facts),
        ),
        limits.published_limits(),
    )


# --------------------------------------------------------------------------- #
# Export (§8) — an audited read. Declared before `/documents/{document_id}`.
# --------------------------------------------------------------------------- #

#: How much of an archive `SpooledTemporaryFile` keeps in memory before spilling to disk.
EXPORT_SPOOL_MEMORY_BYTES = 8 * 1024 * 1024

#: How much of the spool is read into memory at a time while streaming. The point of the
#: whole arrangement is that this, and not the bundle size, is the resident cost.
EXPORT_STREAM_CHUNK_BYTES = 64 * 1024


def _stream_spool(spool, chunk_size: int | None = None):
    """Yield the prepared archive in bounded chunks and close the spool exactly once.

    `finally` rather than a background task: it runs whether the response completed, the
    client disconnected mid-stream (Starlette closes the generator) or the generator was
    never iterated at all (it is closed on collection), so there is no path that leaks
    the temporary file.

    The chunk size is resolved at call time, not captured as a default, so a test can
    shrink it and watch a small bundle arrive in several pieces instead of having to
    build a 500 MiB one.
    """
    chunk_size = EXPORT_STREAM_CHUNK_BYTES if chunk_size is None else chunk_size
    try:
        while True:
            chunk = spool.read(chunk_size)
            if not chunk:
                return
            yield chunk
    finally:
        spool.close()


_EXPORT_RESPONSES: dict[int | str, dict] = {
    200: {
        "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        "description": (
            "The bundle: `manifest.json`, `SHA256SUMS` and one member per revision. "
            "`X-Sigma-Manifest-SHA256` carries the manifest's own digest, because "
            "verifying it against a line inside the file it would have to trust proves "
            "nothing on its own."
        ),
    },
    409: {"description": "`EXPORT_EMPTY` — nothing was selected to export."},
    413: {
        "description": (
            "`EXPORT_TOO_LARGE` — the snapshot preflight or the assembled spool exceeded "
            "the ceiling. Nothing is sent."
        )
    },
    **_GENERIC_404,
    503: {"description": "`WRITE_CONFLICT_RETRY` — the export could not be audited."},
}


def _run_export(
    request: Request, db: Session, user: User, project_id: int, document_id: int | None
) -> Response:
    """One export, whichever route asked for it — the two differ only in their scope.

    Export is authorized **per project** and re-authorized inside its own snapshot from
    fresh rows; there is no cross-project export route. The spool's own length is checked
    before any header is sent, and the audit row is written after the bundle exists and
    before it is streamed, so the row always names a response that was really prepared.
    """
    credential = request_credential(request)
    actor_id = user.id
    audited.begin_snapshot(db)
    actor, project, _authority = audited.authorize_fresh(
        db, credential=credential, actor_id=actor_id, project_id=project_id
    )
    if document_id is not None:
        # Containment first, so a document from another project is the generic 404 and
        # never an empty export (§3.6).
        _load_document(db, project.id, document_id)
    plan = export_mod.plan_export(
        db,
        project=project,
        document_id=document_id,
        exporter_user_id=actor.id,
        exported_at=utc_now(),
    )
    # `SpooledTemporaryFile` keeps a small bundle in memory and spills a large one to
    # disk; a 500 MiB `bytes` object is exactly what it exists to avoid — which is why the
    # spool is **streamed** rather than `read()` in one call (I4). The old
    # `payload = spool.read()` defeated the whole mechanism: it materialized the entire
    # archive, up to the 500 MiB ceiling, in one `bytes` object the moment before the
    # response was built.
    # Deliberately not a `with`: ownership passes to `_stream_spool`, whose `finally`
    # closes it after the body has been sent. A context manager here would close the
    # archive before the first byte left the process.
    spool = tempfile.SpooledTemporaryFile(  # noqa: SIM115 - closed by `_stream_spool`
        max_size=EXPORT_SPOOL_MEMORY_BYTES
    )
    try:
        bytes_written, manifest_sha256 = export_mod.write_archive(plan, spool)
        spool.seek(0)
        resource = (
            f"delivery_document:{document_id}"
            if document_id is not None
            else f"delivery_project:{project.id}"
        )
        # §7 step 3: every header exists before step 4 commits the audit row, so a
        # `Content-Disposition` that cannot be built leaves no row behind (I3).
        headers = {
            "Content-Disposition": content_disposition(plan.filename),
            "X-Content-Type-Options": "nosniff",
            "X-Sigma-Manifest-SHA256": manifest_sha256,
            "Content-Length": str(bytes_written),
        }
        audited.record_read(
            db,
            actor,
            action="delivery.document.exported",
            resource=resource,
            detail={
                "document_count": plan.document_count,
                "revision_count": plan.revision_count,
                "manifest_sha256": manifest_sha256,
                "bytes": bytes_written,
            },
            project_id=project.id,
        )
    except BaseException:
        # Nothing was sent, so nothing owns the spool yet: close it here or the temporary
        # file outlives the request. Past this point the iterator's `finally` owns it.
        spool.close()
        raise
    return StreamingResponse(
        _stream_spool(spool),
        media_type="application/zip",
        headers=headers,
    )



@router.get(
    "/{project_id}/documents/export",
    summary="Export every document in a project",
    response_class=Response,
    responses=_EXPORT_RESPONSES,
)
def export_project_documents(
    request: Request,
    project_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Response:
    """Every document the project carries, **archived ones included** (§9): hiding
    evidence from the people who may see it is the opposite of custody."""
    return _run_export(request, db, user, project_id, None)


@router.get(
    "/{project_id}/documents/{document_id}",
    response_model=Envelope[DocumentRead],
    summary="Read one document",
)
def read_document(
    request: Request,
    project_id: int,
    document_id: int,
    response: Response,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """`ETag` is the document's `version` — the token every write's `If-Match` carries."""
    project, authority = require_readable_project(db, user, project_id)
    document = _load_document(db, project.id, document_id)
    actor = delivery_authz.actor_of(user)
    read = reads.load_documents(
        db,
        [document],
        actor=actor,
        authority=authority,
        human_session=_human_session(request),
    )[0]
    response.headers[ETAG_HEADER] = etag(document.version)
    return ok(read, limits.published_limits())


@router.get(
    "/{project_id}/documents/{document_id}/export",
    summary="Export one document",
    response_class=Response,
    responses=_EXPORT_RESPONSES,
)
def export_document(
    request: Request,
    project_id: int,
    document_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Response:
    """One document and all of its revisions, in the same bundle format (§8)."""
    return _run_export(request, db, user, project_id, document_id)


@router.get(
    "/{project_id}/documents/{document_id}/revisions",
    response_model=Envelope[RevisionList],
    summary="List a document's revisions",
    responses=QUERY_VALIDATION_RESPONSE,
)
def list_revisions(
    request: Request,
    project_id: int,
    document_id: int,
    limit: int = Query(default=limits.DEFAULT_PAGE_LIMIT, ge=1, le=limits.MAX_PAGE_LIMIT),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """Newest first, paginated — **metadata only**, never content (§5.3).

    The separate contents table is what makes that structural rather than a promise
    about which columns this particular query happens to select.
    """
    project, authority = require_readable_project(db, user, project_id)
    document = _load_document(db, project.id, document_id)
    total = _revision_count(db, document.id)
    rows = db.scalars(
        select(DeliveryDocumentRevision)
        .where(DeliveryDocumentRevision.document_id == document.id)
        .order_by(DeliveryDocumentRevision.revision_no.desc(), DeliveryDocumentRevision.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = reads.load_revisions(
        db,
        list(rows),
        actor=delivery_authz.actor_of(user),
        authority=authority,
        document=_facts(db, document),
        human_session=_human_session(request),
    )
    return ok(RevisionList(items=items, total=total))


@router.get(
    "/{project_id}/documents/{document_id}/revisions/{revision_id}",
    response_model=Envelope[RevisionRead],
    summary="Read one revision",
)
def read_revision(
    request: Request,
    project_id: int,
    document_id: int,
    revision_id: int,
    response: Response,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """`ETag` is the **document's** `version`: a revision row never changes, and the
    validator a client echoes back always names the aggregate it is about to write."""
    project, authority = require_readable_project(db, user, project_id)
    document = _load_document(db, project.id, document_id)
    revision = _load_revision(db, document.id, revision_id)
    item = reads.load_revisions(
        db,
        [revision],
        actor=delivery_authz.actor_of(user),
        authority=authority,
        document=_facts(db, document),
        human_session=_human_session(request),
    )[0]
    response.headers[ETAG_HEADER] = etag(document.version)
    return ok(item)


# --------------------------------------------------------------------------- #
# Download (§5.7) — an audited read
# --------------------------------------------------------------------------- #


@router.get(
    "/{project_id}/documents/{document_id}/revisions/{revision_id}/content",
    summary="Download one revision's stored bytes",
    response_class=Response,
    responses={
        200: {
            "content": {
                media_type: {"schema": {"type": "string", "format": "binary"}}
                for media_type in SERVED_MEDIA_TYPES
            },
            "description": (
                "The stored bytes, always as an attachment. `ETag` is the document's "
                "version; a PDF additionally carries `Content-Security-Policy: sandbox`."
            ),
        },
        **_GENERIC_404,
        503: {"description": "`WRITE_CONFLICT_RETRY` — the download could not be audited."},
    },
)
def download_revision(
    request: Request,
    project_id: int,
    document_id: int,
    revision_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Response:
    """Authorized on every request: no signed URL, no token in a query string, no public
    path — exactly as `GET /{project_id}/icon` already is.

    **Text is always served `text/plain` as an attachment**, never `text/markdown` and
    never inline: an inline render of stored bytes from the app's own origin is a content
    channel into the session. A PDF adds `Content-Security-Policy: sandbox`, because §4.2
    validates PDFs rather than sanitizing them. A missing contents row raises
    `DocumentContentMissing` and becomes a **500** — a 404 there would hide a corrupted
    aggregate behind "not found".
    """
    credential = request_credential(request)
    actor_id = user.id
    audited.begin_snapshot(db)
    actor, project, _authority = audited.authorize_fresh(
        db, credential=credential, actor_id=actor_id, project_id=project_id
    )
    document = _load_document(db, project.id, document_id)
    revision = _load_revision(db, document.id, revision_id)
    payload, content_type, sha256 = storage.read_revision_content(db, revision.id)
    # Captured before the audit transaction ends the snapshot: these are the values the
    # prepared response carries, and the audit row has to describe that response.
    document_version = document.version
    filename = revision.original_filename
    revision_resource = f"delivery_document_revision:{revision.id}"
    detail = {
        "document_id": document.id,
        "revision_no": revision.revision_no,
        "sha256": sha256,
        "bytes": len(payload),
    }

    # §7 step 3 in full: the **whole response object exists** before step 4 writes the
    # audit row. `content_disposition` is not a formatting detail — it re-asserts §4.4 on
    # a stored name and raises `UnsanitizedFilename`, a 500, when that assertion fails
    # (I3). Building it after the commit meant a header-preparation failure left a
    # committed "downloaded" row describing bytes nobody ever received; the audit trail
    # may only ever name a response that was really prepared.
    headers = {
        "Content-Disposition": content_disposition(filename),
        "X-Content-Type-Options": "nosniff",
        ETAG_HEADER: etag(document_version),
    }
    if content_type == "application/pdf":
        headers["Content-Security-Policy"] = "sandbox"
    served_type = "text/plain" if content_type.startswith("text/") else content_type
    prepared = Response(content=payload, media_type=served_type, headers=headers)

    audited.record_read(
        db,
        actor,
        action="delivery.document.downloaded",
        resource=revision_resource,
        detail=detail,
        project_id=project.id,
    )
    return prepared


# --------------------------------------------------------------------------- #
# Uploads (§5.4)
# --------------------------------------------------------------------------- #


def _require_document_write_authority(
    db: Session,
    user: User,
    project_id: int,
    document_id: int | None = None,
    revision_id: int | None = None,
) -> int:
    """Step 2: object authority **and containment**, before the body. Returns the actor's id.

    Advisory in the same sense every pre-lock read is — `run_write` re-resolves the same
    authority *and* reloads the document under the locks before anything is stored. Its
    job here is that an unauthorized caller, including a project `member`, and a caller
    naming a document that does not exist or belongs to another project both get the
    generic 404 without a single byte of their upload being consumed.

    **Containment is resolved here, not after the body** (§3.6, I8). `PUT …/revisions`
    used to authorize the project only, read and validate up to 20 MiB, and discover the
    missing or cross-project document afterwards — so a stranger probing document ids
    could be told apart by *which* refusal came back and at what cost, and the one answer
    §1.2 promises for "no access or no such object" was not the one they got.

    Round 3 made it **every** document write's first act, not just the two uploads': it now
    also resolves the revision id when the route names one, and the four JSON writes call
    it before they parse a body and before `run_write` — which resolves the idempotency
    header at `concurrency.py:960`, i.e. ahead of anything a route's `perform` can check.
    A missing or cross-project document is therefore the generic 404 whatever the request
    carried: an invalid body, a blank or over-long `Idempotency-Key`, a stale `If-Match`
    or none at all. `perform` keeps its own containment reads, which are the race-safe
    ones; this pair is advisory in exactly the sense every pre-lock read is.

    It ends by **ending its own transaction**: the body read that follows can last up to
    `UPLOAD_READ_DEADLINE_SECONDS`, and holding a transaction across it would pin a
    PostgreSQL snapshot — and, on SQLite, a shared read lock the write then has to
    upgrade — for as long as the client cares to dawdle. The actor's id is returned
    because reading it off an expired ORM instance afterwards would be a fresh `SELECT`
    at best and `ObjectDeletedError` at worst.
    """
    project = db.get(DeliveryProject, project_id)
    if project is None:
        raise not_found()
    if project_authority(db, user, project) not in _WRITE_AUTHORITY:
        raise not_found()
    if document_id is not None:
        document = _load_document(db, project.id, document_id)
        if revision_id is not None:
            _load_revision(db, document.id, revision_id)
    actor_id = user.id
    db.rollback()
    return actor_id


def _validated_fields(parts: UploadParts, *, require_title: bool) -> UploadFields:
    """`title` and `note` through a model, so the refusal is pydantic's own 422.

    Converted into FastAPI's `RequestValidationError` rather than raised as a
    `ValidationError`, because only the former reaches `main.validation_exception_handler`
    and renders into the envelope with `details.errors`; a bare pydantic error escaping a
    handler would be the middleware's 500. `loc` is prefixed with `body`, exactly as
    FastAPI prefixes a JSON body's.
    """
    try:
        fields = UploadFields(title=parts.title, note=parts.note or "")
    except ValidationError as exc:
        raise RequestValidationError(
            [{**error, "loc": ("body", *error.get("loc", ()))} for error in exc.errors()]
        ) from None
    if require_title and fields.title is None:
        raise limits.multipart_invalid(
            [limits.multipart_field_error("title", "Field required", "missing")]
        )
    return fields


def _fingerprint_body(parts: UploadParts, fields: UploadFields) -> dict:
    """The idempotency fingerprint's `body`, exactly §5.4's five keys.

    Computed **before validation**, so a rejected upload cannot poison a key and a replay
    resolves without re-validating. The media type is the normalized **declared** one
    (identical UTF-8 bytes may legitimately be `text/plain` or `text/markdown`; without
    it the second request would replay the first) and the filename the normalized **raw**
    one — not the final stored name, which exists only after validation. `title` and
    `note` are in the body because for this route they *are* the request body, so a retry
    under the same key with a different title is refused rather than replayed.
    """
    return {
        "title": (fields.title or "").strip(),
        "note": fields.note.strip(),
        "media_type": parts.media_type,
        "filename": storage.normalize_filename(parts.raw_filename),
        "file_sha256": hashlib.sha256(parts.file_bytes).hexdigest(),
    }


def _replay_or_none(
    request: Request, db: Session, actor_id: int, project_id: int, body: dict
) -> Response | None:
    """Step 7: authorization, then the receipt lookup — the Built `authorized_replay`.

    A hit returns the saved response with `Idempotency-Replayed: true` and the request
    ends there, **with no validation at all**. `run_write` then repeats the same cheap
    lookup and, critically, repeats it *inside* the write transaction after the locks,
    which is what makes two genuinely concurrent duplicates replay instead of
    double-applying; neither recheck is removed by this one.
    """
    key = idempotency_key(request, required=True)
    assert key is not None  # `required=True` raises rather than returning None
    fingerprint = request_fingerprint(request, body)
    replay = authorized_replay(
        db,
        actor_id,
        credential=request_credential(request),
        project_id=project_id,
        require_authority=_WRITE_AUTHORITY,
        area_write=True,
        route_authorize=project_authority_only,
        key=key,
        fingerprint=fingerprint,
        version_key=_VERSION_KEY,
    )
    # The lookup opened a read transaction; the validation that follows a miss can be a
    # 20 MiB PDF scan, and holding a snapshot (or a SQLite shared lock) across it is the
    # thing `_require_document_write_authority` already refused to do once.
    db.rollback()
    return replay


def _validate(parts: UploadParts) -> storage.StoredDocument:
    """Step 8, on a receipt miss only: the one PDF scan / decode / re-encode."""
    try:
        return storage.validate_upload(parts.file_bytes, parts.media_type, parts.raw_filename)
    except storage.DocumentRejected as exc:
        raise limits.storage_rejection(exc) from None


def _actor_or_401(request: Request, db: Session, actor_id: int) -> User:
    """The account, re-read after the body arrived.

    Deleted while the body was in flight is the auth dependency's own refusal, not a
    404: a credential cannot outlive its account.
    """
    actor = db.get(User, actor_id)
    if actor is None:
        raise credential_unauthorized(request_credential(request))
    return actor


def _insert_revision(
    ctx: WriteContext,
    document: DeliveryDocument,
    *,
    revision_no: int,
    content_type: str,
    size_bytes: int,
    sha256: str,
    filename: str,
    note: str,
    restored_from_revision_id: int | None = None,
) -> DeliveryDocumentRevision:
    """One append-only revision row. The contents row is the caller's next statement."""
    revision = DeliveryDocumentRevision(
        document_id=document.id,
        revision_no=revision_no,
        content_type=content_type,
        size_bytes=size_bytes,
        sha256=sha256,
        original_filename=filename,
        note=note,
        restored_from_revision_id=restored_from_revision_id,
        created_by_user_id=ctx.actor.id,
        created_at=ctx.now,
    )
    ctx.db.add(revision)
    ctx.db.flush()
    return revision


@router.post(
    "/{project_id}/documents",
    status_code=201,
    summary="Create a document from an uploaded file",
    responses=write_envelope(DocumentWritten, 201),
    openapi_extra=UPLOAD_REQUEST_BODY,
)
async def create_document(
    request: Request,
    project_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """`Idempotency-Key` **required**, no `If-Match`: a create has no prior version to
    compare and the project lock is the whole serialization (§1.4, §10).

    The document, its first revision, that revision's content, the audit row and the
    receipt all land in one transaction, so the receipt cannot exist without the
    document or the document without the receipt.
    """
    # Steps 1-2 (authenticate, CSRF, area) ran in `write_user`; object authority is the
    # call below, and it has to complete before `request.stream()` is touched.
    actor_id = await run_in_threadpool(_require_document_write_authority, db, user, project_id)
    parts = await read_upload(request, allow_title=True)
    fields = _validated_fields(parts, require_title=True)
    body = _fingerprint_body(parts, fields)
    replay = await run_in_threadpool(_replay_or_none, request, db, actor_id, project_id, body)
    if replay is not None:
        return replay
    stored = await run_in_threadpool(_validate, parts)
    return await run_in_threadpool(
        _store_document, request, db, actor_id, project_id, fields, body, stored
    )


def _store_document(
    request: Request,
    db: Session,
    actor_id: int,
    project_id: int,
    fields: UploadFields,
    body: dict,
    stored: storage.StoredDocument,
):
    actor = _actor_or_401(request, db, actor_id)

    def perform(ctx: WriteContext) -> tuple[int, DocumentWritten]:
        assert ctx.project is not None
        document = DeliveryDocument(
            project_id=ctx.project.id,
            title=(fields.title or "").strip(),
            created_by_user_id=ctx.actor.id,
            version=1,
        )
        ctx.db.add(document)
        ctx.db.flush()
        revision = _insert_revision(
            ctx,
            document,
            revision_no=1,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            filename=stored.filename,
            note=fields.note.strip(),
        )
        ctx.db.add(
            DeliveryDocumentRevisionContent(revision_id=revision.id, data=stored.data)
        )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.document.created",
            f"delivery_document:{document.id}",
            {
                "title": document.title,
                "revision_id": revision.id,
                "revision_no": revision.revision_no,
                "sha256": revision.sha256,
                "size_bytes": revision.size_bytes,
                "content_type": revision.content_type,
            },
            project_id=ctx.project.id,
        )
        read = _document_read(
            ctx.db,
            document,
            actor=delivery_authz.actor_of(ctx.actor),
            authority=ctx.authority,
            human_session=_human_session(request),
        )
        return 201, DocumentWritten(document=read, revision=read.latest_revision)

    return run_write(
        request=request,
        db=db,
        actor=actor,
        perform=perform,
        project_id=project_id,
        idempotency="required",
        body=body,
        route_authorize=project_authority_only,
        version_key=_VERSION_KEY,
    )


@router.put(
    "/{project_id}/documents/{document_id}/revisions",
    summary="Upload a new revision of a document",
    responses=write_envelope(DocumentWritten),
    openapi_extra=REVISION_REQUEST_BODY,
)
async def upload_revision(
    request: Request,
    project_id: int,
    document_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """`If-Match` **and** `Idempotency-Key` required. The receipt is resolved before the
    version is checked, because a successful upload bumps `version` and an identical
    retry therefore always holds a stale validator (§5.4).

    No `title` part: renaming a document is not a revision, and a `title` here is an
    unknown field rather than a silently ignored one.
    """
    actor_id = await run_in_threadpool(
        _require_document_write_authority, db, user, project_id, document_id
    )
    parts = await read_upload(request, allow_title=False)
    fields = _validated_fields(parts, require_title=False)
    body = _fingerprint_body(parts, fields)
    replay = await run_in_threadpool(_replay_or_none, request, db, actor_id, project_id, body)
    if replay is not None:
        return replay
    stored = await run_in_threadpool(_validate, parts)
    return await run_in_threadpool(
        _store_revision, request, db, actor_id, project_id, document_id, fields, body, stored
    )


def _store_revision(
    request: Request,
    db: Session,
    actor_id: int,
    project_id: int,
    document_id: int,
    fields: UploadFields,
    body: dict,
    stored: storage.StoredDocument,
):
    actor = _actor_or_401(request, db, actor_id)

    def perform(ctx: WriteContext) -> tuple[int, DocumentWritten]:
        assert ctx.project is not None
        # **Containment first, then the precondition** (§3.6, I8). A document that does
        # not exist, or belongs to another project, is the generic 404 — never a 428 or a
        # 412 that would confirm it exists to a caller who may not see it. The reload is
        # also the recheck: the pre-body lookup ran outside the locks.
        document = _load_document(ctx.db, ctx.project.id, document_id)
        expected = parse_if_match(request)
        facts = _facts(ctx.db, document)
        # The CAS is the first *write* statement inside `perform`, after authorization
        # and after replay, and the only statement that reads `If-Match` (§10). The
        # `SELECT`s above exist to resolve containment, which decides 404 before 412.
        document = versioned_update(
            ctx.db, DeliveryDocument, document.id, expected, {}, now=ctx.now
        )
        if document is None:  # pragma: no cover - no guard predicate on the document row
            raise not_found()
        # A stale version beats every business refusal, so these come after the CAS.
        _refuse(authz.eligible_upload_revision(facts))
        revision = _insert_revision(
            ctx,
            document,
            # Read **after** the CAS, under the same locks, so the sequence cannot fork;
            # `uq_delivery_document_revision_number` is the backstop, not the guard.
            revision_no=_latest_revision_no(ctx.db, document.id) + 1,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            filename=stored.filename,
            note=fields.note.strip(),
        )
        ctx.db.add(DeliveryDocumentRevisionContent(revision_id=revision.id, data=stored.data))
        audit(
            ctx.db,
            ctx.actor,
            "delivery.document.revision_added",
            f"delivery_document_revision:{revision.id}",
            {
                "document_id": document.id,
                "revision_no": revision.revision_no,
                "sha256": revision.sha256,
                "size_bytes": revision.size_bytes,
                "content_type": revision.content_type,
                "version_before": expected,
                "version_after": document.version,
            },
            project_id=ctx.project.id,
        )
        read = _document_read(
            ctx.db,
            document,
            actor=delivery_authz.actor_of(ctx.actor),
            authority=ctx.authority,
            human_session=_human_session(request),
        )
        return 200, DocumentWritten(document=read, revision=read.latest_revision)

    return run_write(
        request=request,
        db=db,
        actor=actor,
        perform=perform,
        project_id=project_id,
        idempotency="required",
        body=body,
        route_authorize=project_authority_only,
        version_key=_VERSION_KEY,
    )


# --------------------------------------------------------------------------- #
# Decision (§5.5) — human sessions only
# --------------------------------------------------------------------------- #


def human_session_user(request: Request, user: User = Depends(require_view)) -> User:
    """403 `APPROVAL_REQUIRES_HUMAN_SESSION` for anything but a cookie session.

    Enforced by a named dependency rather than inferred: `require_area` resolves through
    `require_view` → `get_current_user`, which accepts a user bearer JWT as readily as a
    cookie, so "no Viper token" is **not** "human session".

    **Credential kind is authentication, not authority** (§6), so it is checked *first
    and uniformly*: this depends on `require_view` — authentication and the
    password-change gate, but **not** the area gate — and then checks the kind, and only
    then re-applies the area's write authority itself. The order matters in both
    directions. A `viewer` holding a bearer token would otherwise be refused 404 by the
    area gate while a `manager` holding one got 403, which makes the refusal depend on
    the caller's role; and running it before any object is looked up is what keeps a
    bearer-holding project manager and a bearer-holding stranger indistinguishable. The
    403 itself discloses nothing — that this route needs a session is published contract.
    """
    if request_credential(request).kind != "session":
        raise limits.approval_requires_human_session()
    if not can_access_area(user.role, DELIVERY_AREA, write=True):
        raise not_found()
    return user


def _require_human_session(ctx: WriteContext, request: Request) -> None:
    """The replay half, at no extra cost.

    `authorize_attempt` calls the route's `route_authorize` on every write attempt **and
    every replay exit**, so capturing the credential in a closure is what stops a
    cookie-session receipt from being replayed by a bearer token.
    """
    del ctx
    if request_credential(request).kind != "session":
        raise limits.approval_requires_human_session()


@router.post(
    "/{project_id}/documents/{document_id}/revisions/{revision_id}/decision",
    summary="Approve or reject one revision",
    responses=write_envelope(DecisionWritten),
    openapi_extra=DECISION_REQUEST_BODY,
)
async def decide_revision(
    request: Request,
    project_id: int,
    document_id: int,
    revision_id: int,
    user: User = Depends(human_session_user),
    db: Session = Depends(get_db),
):
    """A decision is about a **revision**, never "the document", and it is not reversible
    — a reversal is a new revision (§3.5, D2).

    Refusals in §5.2 precedence: `DOCUMENT_ARCHIVED` → `REVISION_NOT_LATEST` →
    `REVISION_ALREADY_DECIDED` → `SELF_APPROVAL_FORBIDDEN`, the last of which does not
    apply to a Global Admin (D5's `[Proposed]` default).

    The body is declared for the document and parsed by hand so that **containment comes
    first** (§3.6): the credential kind, then project authority, then both ids, then the
    body's 422 and the runner's idempotency 400/428.
    """
    actor_id = await run_in_threadpool(
        _require_document_write_authority, db, user, project_id, document_id, revision_id
    )
    raw = await _read_json_body(request)
    return await run_in_threadpool(
        _decide, request, db, actor_id, project_id, document_id, revision_id, raw
    )


def _decide(
    request: Request,
    db: Session,
    actor_id: int,
    project_id: int,
    document_id: int,
    revision_id: int,
    raw: bytes,
):
    payload = _json_body(DecisionCreate, raw)
    user = _actor_or_401(request, db, actor_id)

    def perform(ctx: WriteContext) -> tuple[int, DecisionWritten]:
        assert ctx.project is not None
        # Containment for both ids before `If-Match` is even parsed (§3.6, I8).
        document = _load_document(ctx.db, ctx.project.id, document_id)
        revision = _load_revision(ctx.db, document.id, revision_id)
        expected = parse_if_match(request)
        facts = _facts(ctx.db, document)
        existing = ctx.db.scalar(
            select(DeliveryDocumentApproval.id).where(
                DeliveryDocumentApproval.revision_id == revision.id
            )
        )
        document = versioned_update(
            ctx.db, DeliveryDocument, document.id, expected, {}, now=ctx.now
        )
        if document is None:  # pragma: no cover - no guard predicate on the document row
            raise not_found()
        _refuse(
            authz.eligible_revision_decision(
                delivery_authz.actor_of(ctx.actor),
                facts,
                authz.RevisionFacts(
                    revision_no=revision.revision_no,
                    created_by_user_id=revision.created_by_user_id,
                    decided=existing is not None,
                ),
            )
        )
        approval = DeliveryDocumentApproval(
            revision_id=revision.id,
            decision=payload.decision,
            actor_user_id=ctx.actor.id,
            note=payload.note.strip(),
            created_at=ctx.now,
        )
        ctx.db.add(approval)
        ctx.db.flush()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.document.decision",
            f"delivery_document_revision:{revision.id}",
            {
                "document_id": document.id,
                "decision": approval.decision,
                "revision_no": revision.revision_no,
                "version_before": expected,
                "version_after": document.version,
            },
            project_id=ctx.project.id,
        )
        read = _document_read(
            ctx.db,
            document,
            actor=delivery_authz.actor_of(ctx.actor),
            authority=ctx.authority,
            human_session=_human_session(request),
        )
        decided = read.latest_revision.approval
        assert decided is not None  # the row above is this document's latest revision
        return 200, DecisionWritten(document=read, approval=decided)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="required",
        body=payload,
        route_authorize=lambda ctx: _require_human_session(ctx, request),
        version_key=_VERSION_KEY,
    )


# --------------------------------------------------------------------------- #
# Restore (§5.6)
# --------------------------------------------------------------------------- #


class RestoreContentsMissing(RuntimeError):
    """A restore's `INSERT … SELECT` copied no contents row (§3.3, I2).

    Deliberately not a coded refusal and not a 404: the source revision row exists and
    was contained, so a missing contents row is a corrupted aggregate this API cannot
    produce — the same judgement `DocumentContentMissing` already makes on download.
    It reaches the platform middleware and becomes **500 `INTERNAL_ERROR`**, and because
    it is raised inside `perform` the runner rolls back the revision, the audit row and
    the idempotency receipt with it. Carries no bytes and no identifiers.
    """


@router.post(
    "/{project_id}/documents/{document_id}/revisions/{revision_id}/restore",
    status_code=201,
    summary="Restore a revision as a new revision",
    responses=write_envelope(DocumentWritten, 201),
    openapi_extra=RESTORE_REQUEST_BODY,
)
async def restore_revision(
    request: Request,
    project_id: int,
    document_id: int,
    revision_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """A **new** revision whose stored bytes, type, size, digest and filename are copied
    from the named one, with `restored_from_revision_id` set.

    **No bytes are re-uploaded or re-validated**: they already passed §4.1 and are
    append-only, so the copy is a single `INSERT … SELECT` into the contents table.
    History is untouched — the restored-from revision stays where it was and keeps its
    approval.

    Containment first, then the body, for the reason `decide_revision` states (§3.6).
    """
    actor_id = await run_in_threadpool(
        _require_document_write_authority, db, user, project_id, document_id, revision_id
    )
    raw = await _read_json_body(request)
    return await run_in_threadpool(
        _restore, request, db, actor_id, project_id, document_id, revision_id, raw
    )


def _restore(
    request: Request,
    db: Session,
    actor_id: int,
    project_id: int,
    document_id: int,
    revision_id: int,
    raw: bytes,
):
    payload = _json_body(RestoreCreate, raw)
    user = _actor_or_401(request, db, actor_id)

    def perform(ctx: WriteContext) -> tuple[int, DocumentWritten]:
        assert ctx.project is not None
        # Containment for both ids before `If-Match` is even parsed (§3.6, I8).
        document = _load_document(ctx.db, ctx.project.id, document_id)
        source = _load_revision(ctx.db, document.id, revision_id)
        expected = parse_if_match(request)
        facts = _facts(ctx.db, document)
        document = versioned_update(
            ctx.db, DeliveryDocument, document.id, expected, {}, now=ctx.now
        )
        if document is None:  # pragma: no cover - no guard predicate on the document row
            raise not_found()
        _refuse(
            authz.eligible_revision_restore(
                facts,
                authz.RevisionFacts(
                    revision_no=source.revision_no,
                    created_by_user_id=source.created_by_user_id,
                    decided=False,
                ),
            )
        )
        revision = _insert_revision(
            ctx,
            document,
            revision_no=_latest_revision_no(ctx.db, document.id) + 1,
            content_type=source.content_type,
            size_bytes=source.size_bytes,
            sha256=source.sha256,
            filename=source.original_filename,
            note=payload.note.strip(),
            restored_from_revision_id=source.id,
        )
        # The bytes never leave the database: no read into Python, no second copy in
        # memory, and nothing that could differ from what `sha256` already names.
        ctx.db.execute(
            insert(DeliveryDocumentRevisionContent).from_select(
                ["revision_id", "data"],
                select(literal(revision.id), DeliveryDocumentRevisionContent.data).where(
                    DeliveryDocumentRevisionContent.revision_id == source.id
                ),
            )
        )
        # **`INSERT … SELECT` copies however many rows the `SELECT` found, including
        # none** (I2). With the source contents row missing, the old code committed a
        # revision row whose `sha256` named bytes that did not exist and answered 201, and
        # the gap only surfaced on the next download as a 500. One row or nothing: the
        # `RuntimeError` reaches the platform middleware as 500 `INTERNAL_ERROR` and
        # `run_write` rolls the whole attempt back, so no revision, no audit row and no
        # receipt survive it.
        #
        # Counted rather than read off `CursorResult.rowcount`, which is **not portable
        # here**: psycopg reports `-1` for this statement through the ORM session, so a
        # `rowcount != 1` check refused every healthy restore on PostgreSQL while passing
        # on SQLite. This is a primary-key lookup on the row just written.
        copied = ctx.db.scalar(
            select(func.count())
            .select_from(DeliveryDocumentRevisionContent)
            .where(DeliveryDocumentRevisionContent.revision_id == revision.id)
        )
        if copied != 1:
            raise RestoreContentsMissing(
                "restore copied no contents row; the source revision's bytes are missing"
            )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.document.restored",
            f"delivery_document_revision:{revision.id}",
            {
                "document_id": document.id,
                "restored_from_revision_id": source.id,
                "revision_no": revision.revision_no,
            },
            project_id=ctx.project.id,
        )
        read = _document_read(
            ctx.db,
            document,
            actor=delivery_authz.actor_of(ctx.actor),
            authority=ctx.authority,
            human_session=_human_session(request),
        )
        return 201, DocumentWritten(document=read, revision=read.latest_revision)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="required",
        body=payload,
        route_authorize=project_authority_only,
        version_key=_VERSION_KEY,
    )


# --------------------------------------------------------------------------- #
# Archive and unarchive (§5.8)
# --------------------------------------------------------------------------- #


def _archive_write(
    request: Request, db: Session, user: User, project_id: int, document_id: int, *, archiving: bool
):
    """Both directions, because they differ only in one column and one refusal.

    **`unarchive` is explicitly exempt** from the archived-document write refusal — it is
    the only write allowed to target an archived document, or archiving would be
    irreversible — and the exemption lives in `eligible_document_unarchive`, not in
    reading order.

    Neither carries a body, but both enter `run_write` with `idempotency="optional"`,
    which still refuses an over-long `Idempotency-Key` with a 400 before `perform` runs —
    so containment is resolved here too (§3.6).
    """
    actor_id = _require_document_write_authority(db, user, project_id, document_id)
    user = _actor_or_401(request, db, actor_id)

    def perform(ctx: WriteContext) -> tuple[int, DocumentState]:
        assert ctx.project is not None
        # Containment before the precondition (§3.6, I8): row 14's 428 is for a document
        # the caller can see, and a document they cannot see answers 404 whatever headers
        # the request carried.
        document = _load_document(ctx.db, ctx.project.id, document_id)
        expected = parse_if_match(request)
        facts = _facts(ctx.db, document)
        document = versioned_update(
            ctx.db,
            DeliveryDocument,
            document.id,
            expected,
            {"archived_at": ctx.now if archiving else None},
            now=ctx.now,
        )
        if document is None:  # pragma: no cover - no guard predicate on the document row
            raise not_found()
        # After the CAS, so a stale validator is 412 rather than a 409 about state the
        # caller has already moved past. The transaction rolls back on either refusal, so
        # the bumped version and the flag never become visible.
        _refuse(
            authz.eligible_document_archive(facts)
            if archiving
            else authz.eligible_document_unarchive(facts)
        )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.document.archived" if archiving else "delivery.document.unarchived",
            f"delivery_document:{document.id}",
            {"version_before": expected, "version_after": document.version},
            project_id=ctx.project.id,
        )
        read = _document_read(
            ctx.db,
            document,
            actor=delivery_authz.actor_of(ctx.actor),
            authority=ctx.authority,
            human_session=_human_session(request),
        )
        return 200, DocumentState(document=read)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        # Optional, not required: archiving carries no payload, so a keyless retry
        # carrying the original validator is a 412 and a keyed one replays.
        idempotency="optional",
        route_authorize=project_authority_only,
        version_key=_VERSION_KEY,
    )


@router.post(
    "/{project_id}/documents/{document_id}/archive",
    summary="Archive a document",
    responses=write_envelope(DocumentState),
)
def archive_document(
    request: Request,
    project_id: int,
    document_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """`If-Match` required (428 without it, 412 when stale); `Idempotency-Key` optional.

    A **repeat `archive` is 409 `DOCUMENT_ARCHIVED`** — the same code every other write
    on an archived document gets. There is no second "already archived" code.
    """
    return _archive_write(request, db, user, project_id, document_id, archiving=True)


@router.post(
    "/{project_id}/documents/{document_id}/unarchive",
    summary="Unarchive a document",
    responses=write_envelope(DocumentState),
)
def unarchive_document(
    request: Request,
    project_id: int,
    document_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """`unarchive` on an active document is 409 `DOCUMENT_NOT_ARCHIVED`."""
    return _archive_write(request, db, user, project_id, document_id, archiving=False)
