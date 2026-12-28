"""Project icon HTTP routes (plan §7.3-§7.5).

The seam with Donatello's lane is one invariant: **the route owns the byte cap,
`icons.py` owns what the bytes mean.** Nothing here inspects image bytes, and nothing
in `icons.py` reads a socket, commits or raises HTTP.

Two orderings matter on `PUT`, and they are not the same ordering (§7.4):

1. **Authorization strictly before any byte is read.** Authentication and CSRF run in
   the `write_user` dependency, object authority runs in `_require_icon_authority`, and
   only then is the request body consumed. The route declares **no body parameter**, so
   FastAPI never parses or buffers it, and the one platform middleware touches response
   headers only.
2. **The idempotency receipt strictly before the `If-Match` check.** A successful `PUT`
   bumps the project version, so an identical retry necessarily holds a stale
   validator; checking the version first would answer 412 to a request that already
   succeeded and the client could never recover its response. `run_write` resolves the
   receipt before `perform` runs, and `perform` is where `parse_if_match` lives. The
   body has to be read before that gate because **the body is the fingerprint**: this
   route has no JSON to hash.

The body read is `async`, so the handler is too; every blocking step — the PNG decode
and the whole write transaction — is handed to the threadpool, the same place FastAPI
runs the lane's other (sync) routes.
"""

from __future__ import annotations

import asyncio
import hashlib

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ... import icons
from ...auth import credential_unauthorized, request_credential
from ...db import get_db
from ...icons import IconRejected
from ...models import DeliveryProject, DeliveryProjectIcon, User
from ..ids import BoundedIdRoute
from .concurrency import (
    ETAG_HEADER,
    WriteContext,
    audit,
    etag,
    not_found,
    parse_if_match,
    project_authority,
    project_authority_only,
    require_current_version,
    require_readable_project,
    run_write,
    versioned_update,
)
from .errors import DeliveryError
from .routes import read_user, write_envelope, write_user
from .schemas import DeletedOut, DeliveryErrorEnvelope, IconOut, IconUploaded, ProjectOut

router = APIRouter(
    prefix="/api/v1/platform/projects", tags=["Delivery"], route_class=BoundedIdRoute
)

#: The route's own cap, deliberately the same number `icons.py` enforces as its
#: backstop. This one is about the *request*; that one is about any caller's bytes.
MAX_ICON_BYTES = icons.MAX_INPUT_BYTES

#: Digits a `Content-Length` may have before it is refused unread. Nineteen covers every
#: plausible length; beyond it `int()` on untrusted text is both pointless and, past
#: CPython's 4300-digit conversion limit, a `ValueError` in the middle of a route.
_MAX_LENGTH_DIGITS = 19

#: Total seconds the *whole* body read may take, from the first chunk to the last.
#: The byte cap bounds how much a client can send; without this, a client that sends
#: one byte at a time stays under the cap and holds the request open indefinitely —
#: which is what turned the authorization window into something the uploader controls.
#: A per-chunk timeout would not bound it: an attacker simply sends a byte more often.
#: Read at call time, so a test can shorten it instead of waiting.
ICON_READ_DEADLINE_SECONDS = 15.0

#: Which HTTP status each of Donatello's codes surfaces as (§7.5). `ICON_TOO_LARGE` is
#: the one 413: the refusal is about the request's size, not its content.
_ICON_STATUS: dict[str, int] = {
    "ICON_EMPTY": 422,
    "ICON_TOO_LARGE": 413,
    "ICON_UNSUPPORTED_FORMAT": 422,
    "ICON_INVALID_IMAGE": 422,
    "ICON_DIMENSIONS_EXCEEDED": 422,
    "ICON_ANIMATED": 422,
    # The one 408: the request never finished arriving, so there is nothing to judge.
    "ICON_UPLOAD_TIMEOUT": 408,
}

#: `details` names **the limit that was breached**, read from `icons.py`'s constants —
#: never decoder output, and never a measurement of the payload (§7.5). A client can
#: therefore say what to fix without holding a copy of the rules, and without ever
#: deciding acceptability itself, which is the gap the original correction was about.
_ICON_DETAILS: dict[str, dict] = {
    "ICON_EMPTY": {"min_bytes": 1},
    "ICON_TOO_LARGE": {"max_bytes": MAX_ICON_BYTES},
    "ICON_UNSUPPORTED_FORMAT": {"allowed_formats": sorted(icons.ALLOWED_FORMATS)},
    # Nothing was breached: the bytes are simply not a readable image.
    "ICON_INVALID_IMAGE": {},
    "ICON_DIMENSIONS_EXCEEDED": {
        "max_side": icons.MAX_SOURCE_SIDE,
        "max_pixels": icons.MAX_SOURCE_PIXELS,
    },
    "ICON_ANIMATED": {"max_frames": 1},
    # Built at the raise site instead, from the deadline actually in force.
    "ICON_UPLOAD_TIMEOUT": {},
}

ICON_RESPONSES: dict[int | str, dict] = {
    408: {
        "model": DeliveryErrorEnvelope,
        "description": "`ICON_UPLOAD_TIMEOUT` — the body did not finish arriving within the read deadline.",
    },
    413: {
        "model": DeliveryErrorEnvelope,
        "description": "`ICON_TOO_LARGE` — the body exceeded the 2 MiB cap.",
    },
}

#: The raw image body of `PUT /icon`, declared **for the document only**.
#:
#: A FastAPI body parameter (`bytes`, `Body(...)`, `UploadFile`) would make the framework
#: read and buffer the upload before any dependency runs, which is exactly the ordering
#: §7.4 forbids — authorization has to come first. `openapi_extra` is merged into the
#: generated operation and never reaches the request pipeline, so the contract gains the
#: body while the handler keeps declaring none.
#:
#: The three media types are `icons.ALLOWED_FORMATS`; the *response* is always PNG,
#: because the pipeline re-encodes. `openapi-typescript` renders a `format: binary`
#: string as `string`, so the typed client reads only which of these keys are present
#: (`BinaryMediaType` in `contracts/typescript/client.ts`).
ICON_REQUEST_BODY: dict = {
    "requestBody": {
        "required": True,
        "description": (
            "The raw image bytes — **not** `multipart/form-data` and not JSON. "
            f"At most {MAX_ICON_BYTES} bytes; the server decodes, validates and "
            "re-encodes to PNG."
        ),
        "content": {
            media_type: {"schema": {"type": "string", "format": "binary"}}
            for media_type in ("image/png", "image/jpeg", "image/webp")
        },
    }
}


def icon_error(code: str, message: str) -> DeliveryError:
    """One `IconRejected` code as the route's stable, coded refusal."""
    return DeliveryError(_ICON_STATUS.get(code, 422), code, message, dict(_ICON_DETAILS.get(code, {})))


def _icon_out(row: DeliveryProjectIcon) -> IconOut:
    return IconOut(
        version=row.version,
        width=row.width,
        height=row.height,
        byte_size=row.byte_size,
        content_type=row.content_type,
        sha256=row.sha256,
        updated_at=row.updated_at,
    )


def _require_icon_authority(db: Session, user: User, project_id: int) -> int:
    """Step 3: object authority, **before** the body is read. Returns the actor's id.

    Advisory in the same sense every pre-lock read is: `run_write` re-resolves the same
    authority under the locks before anything is stored. Its job here is that an
    unauthorized caller — including a project `member` — gets the generic 404 without a
    single byte of their upload being consumed.

    It ends by **ending its own transaction**. The body read that follows can last up to
    `ICON_READ_DEADLINE_SECONDS`, and holding a transaction across it would pin a
    PostgreSQL snapshot (and, on SQLite, a shared read lock the write then has to
    upgrade) for as long as the client cares to dawdle. The actor's id is returned
    because reading it off an expired ORM instance afterwards would be a fresh `SELECT`
    at best and `ObjectDeletedError` at worst.
    """
    project = db.get(DeliveryProject, project_id)
    if project is None:
        raise not_found()
    if project_authority(db, user, project) not in ("admin", "manager"):
        raise not_found()
    actor_id = user.id
    db.rollback()
    return actor_id


def _upload_timeout(deadline: float) -> DeliveryError:
    """408 with the deadline that was breached — never how long this client took."""
    return DeliveryError(
        _ICON_STATUS["ICON_UPLOAD_TIMEOUT"],
        "ICON_UPLOAD_TIMEOUT",
        "The icon upload did not finish within the allowed time.",
        {"max_seconds": deadline},
    )


async def _read_bounded_body(request: Request, *, deadline_seconds: float | None = None) -> bytes:
    """Step 4: the raw body, with a hard cap on bytes **and** on total elapsed time.

    A `Content-Length` over the cap is refused immediately, but its absence or its
    dishonesty changes nothing — the running total is the enforcement, so a chunked body
    that understates itself is cut off at the first chunk that crosses the line.

    The deadline bounds the *whole* read, not each chunk: a client dripping one byte at
    a time never trips the cap and never stalls, so only a total deadline bounds it. On
    expiry the collector is cancelled, nothing is stored (no write transaction has even
    started) and the refusal is `408 ICON_UPLOAD_TIMEOUT`.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        candidate = declared.strip()
        if candidate.isascii() and candidate.isdigit() and (
            len(candidate) > _MAX_LENGTH_DIGITS or int(candidate) > MAX_ICON_BYTES
        ):
            raise icon_error("ICON_TOO_LARGE", "The icon upload is larger than the 2 MiB limit.")

    async def collect() -> bytes:
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_ICON_BYTES:
                raise icon_error("ICON_TOO_LARGE", "The icon upload is larger than the 2 MiB limit.")
            chunks.append(chunk)
        return b"".join(chunks)

    deadline = ICON_READ_DEADLINE_SECONDS if deadline_seconds is None else deadline_seconds
    try:
        return await asyncio.wait_for(collect(), timeout=deadline)
    except (TimeoutError, asyncio.TimeoutError) as exc:  # noqa: UP041 - aliased on 3.11+
        raise _upload_timeout(deadline) from exc


def _store_icon_write(request: Request, db: Session, actor_id: int, project_id: int, raw: bytes):
    """Steps 5-7, inside the W4 write transaction: receipt, then version, then store.

    Takes the actor's **id**, not the `User` the dependency resolved: the transaction
    that loaded it was ended before the body was read, and `run_write` re-resolves the
    account — and now the credential it authenticated with — from live rows anyway.
    """
    actor = db.get(User, actor_id)
    if actor is None:
        # Deleted while the body was in flight. The credential cannot outlive its
        # account, so this is the auth dependency's own refusal, not a 404.
        raise credential_unauthorized(request_credential(request))

    def perform(ctx: WriteContext) -> tuple[int, IconUploaded]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        require_current_version(ctx.project, expected)
        try:
            normalized = icons.normalize_icon(raw)
        except IconRejected as exc:
            # The code is the API and the message is `icons.py`'s fixed string: no
            # decoder text, no filename, no measurement of the payload.
            raise icon_error(exc.code, str(exc)) from None
        row = icons.store_icon(ctx.db, ctx.project.id, normalized, ctx.actor.id)
        icon = _icon_out(row)
        # The project's own `version` is bumped by the same conditional update, so the
        # client's `If-Match` genuinely applies to this write and a retry of it is
        # stale — which is what stops a stale replace from overwriting a newer icon.
        project = versioned_update(ctx.db, DeliveryProject, ctx.project.id, expected, {}, now=ctx.now)
        if project is None:  # pragma: no cover - no guard predicate on the project row
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.icon.uploaded",
            f"delivery_project_icon:{project.id}",
            {
                "icon_version": icon.version,
                "sha256": icon.sha256,
                "byte_size": icon.byte_size,
                "version_before": expected,
                "version_after": project.version,
            },
            project_id=project.id,
        )
        return 200, IconUploaded(icon=icon, project=ProjectOut.model_validate(project))

    return run_write(
        request=request,
        db=db,
        actor=actor,
        perform=perform,
        project_id=project_id,
        idempotency="required",
        # **The body is the fingerprint.** There is no JSON here, so the digest of the
        # bounded bytes stands in for one: the same key with different image bytes is
        # `409 IDEMPOTENCY_KEY_REUSED`, and the same key with the same bytes replays.
        body={"body_sha256": hashlib.sha256(raw).hexdigest()},
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.put(
    "/{project_id}/icon",
    summary="Upload or replace the project icon",
    responses={**write_envelope(IconUploaded), **ICON_RESPONSES},
    # Document-only: the handler still declares no body parameter, so FastAPI never
    # parses or buffers the upload before authorization.
    openapi_extra=ICON_REQUEST_BODY,
)
async def put_project_icon(
    request: Request,
    project_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """Raw image bytes, not `multipart/form-data`.

    One icon per project, so upload and replace are the same route and no icon id
    appears in any path. `Idempotency-Key` is **required** and `If-Match` carries the
    *project* version; the receipt is resolved before that version is checked (§7.4).
    """
    # Steps 1-2 (authenticate, CSRF) ran in `write_user`. Step 3 is this call, and it
    # has to complete before `request.stream()` is touched. It also ends the read
    # transaction, so no database transaction is open while the body arrives.
    actor_id = await run_in_threadpool(_require_icon_authority, db, user, project_id)
    raw = await _read_bounded_body(request)
    return await run_in_threadpool(_store_icon_write, request, db, actor_id, project_id, raw)


@router.delete(
    "/{project_id}/icon",
    summary="Remove the project icon",
    responses=write_envelope(DeletedOut),
)
def delete_project_icon(
    request: Request,
    project_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """`If-Match` on the project; `Idempotency-Key` optional.

    A keyless retry carrying the original validator is **412** — the first delete bumped
    the project version, and that guard is what stops the retry removing a *replacement*
    icon. A client that wants its retry to return 200 sends a key and gets the stored
    receipt replayed under the unchanged W4 rule.
    """

    def perform(ctx: WriteContext) -> tuple[int, DeletedOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        require_current_version(ctx.project, expected)
        if icons.load_icon(ctx.db, ctx.project.id) is None:
            # Checked *after* the version, and it raises before any update: a project
            # with no icon is the generic 404 and its version is not bumped, matching
            # every other delete on this lane.
            raise not_found()
        icons.delete_icon(ctx.db, ctx.project.id)
        project = versioned_update(ctx.db, DeliveryProject, ctx.project.id, expected, {}, now=ctx.now)
        if project is None:  # pragma: no cover - no guard predicate on the project row
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.icon.deleted",
            f"delivery_project_icon:{project.id}",
            {"version_before": expected, "version_after": project.version},
            project_id=project.id,
        )
        return 200, DeletedOut(deleted=True)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="optional",
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.get(
    "/{project_id}/icon",
    summary="Serve the project icon",
    response_class=Response,
    responses={
        200: {
            "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}},
            "description": "The stored PNG. Carries `ETag` = the project version.",
        },
        # Deliberately **no** model: this 404 is the generic refusal, whose `error.code` is
        # `HTTP_ERROR` — not a member of `DeliveryErrorCode`, so declaring the coded
        # envelope here would publish a schema the real response fails to validate against.
        404: {"description": "No access **or** no icon — one indistinguishable response."},
    },
)
def read_project_icon(
    project_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Response:
    """Authorized on every request: no signed URL, no token in a query string, no public
    path. Authority `none` and "this project has no icon" are the **same** generic 404,
    byte for byte, so the response discloses neither.

    `nosniff` because the bytes are user-supplied in origin even though the pipeline
    re-encoded them; `no-store` because every platform response is uncacheable; `ETag`
    is the **project** version, which both icon writes bump.
    """
    project, _authority = require_readable_project(db, user, project_id)
    row = icons.load_icon(db, project.id)
    if row is None:
        raise not_found()
    return Response(
        content=row.data,
        media_type=row.content_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            ETAG_HEADER: etag(project.version),
        },
    )
