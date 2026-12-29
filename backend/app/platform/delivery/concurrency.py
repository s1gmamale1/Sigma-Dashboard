"""The delivery write transaction: locks, idempotency, versions, audit, authority.

Three primitives only (§3): the **project write lock**, a **conditional UPDATE on
`version`**, and **unique constraints**. No `SELECT ... FOR UPDATE` in any write
path — SQLite does not have it and both engines are required.

Lock order, application-wide and never reversed (§3.0.1):
`users` (ascending id) → `delivery_projects` (ascending id) → child delivery rows
→ `auth_sessions`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from ...auth import (
    RequestCredential,
    credential_unauthorized,
    recheck_credential,
    request_credential,
)
from ...db import utc_now
from ...permissions import can_access_area
from ...models import AuditLog, AuthSession, DeliveryProject, DeliveryProjectMember, IdempotencyRecord, User
from ...schemas import Envelope
from .errors import DeliveryError

#: Lock contention survives this many *whole-transaction* attempts before 503.
MAX_WRITE_ATTEMPTS = 3
#: `Idempotency-Key` column is String(200); a longer key is a protocol error, not a hash input.
MAX_IDEMPOTENCY_KEY_LENGTH = 200
#: `version` columns are 32-bit Integers on both engines; beyond this an `If-Match`
#: cannot name a row that exists, and the value must not reach a driver bind.
MAX_VERSION = 2**31 - 1
MAX_VERSION_DIGITS = len(str(MAX_VERSION))

#: The single platform area every delivery route gates on (§4.1).
DELIVERY_AREA = "projects"

ETAG_HEADER = "ETag"
IF_MATCH_HEADER = "If-Match"
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
IDEMPOTENCY_REPLAYED_HEADER = "Idempotency-Replayed"

# A declared constraint firing is a *bug* — a missing service-layer check (§3.5) —
# but it must fail safely as the matching conflict rather than as a 500.
# Every delivery UNIQUE a concurrent write can lose a race on is mapped. The service
# layer pre-checks all of them (§3.5), so reaching one means two writers passed the
# same pre-check — the losing insert must still be the matching 409, never a 500.
#
# **Both engines name the violation differently.** PostgreSQL quotes the constraint
# name ("uq_delivery_repo_link_provider_repo"); SQLite names the *columns*
# ("UNIQUE constraint failed: delivery_repo_links.provider, ..."). Matching only the
# constraint name would mean the mapping silently does nothing on SQLite, so each
# entry carries the fragments for both. Multi-column entries come first: a
# single-column fragment can be a substring of a wider message.
_INTEGRITY_CONFLICTS: tuple[tuple[tuple[str, ...], int, str, str], ...] = (
    (
        (
            "uq_delivery_member_project_user",
            "delivery_project_members.project_id, delivery_project_members.user_id",
        ),
        409,
        "ALREADY_MEMBER",
        "That user is already a member of this project.",
    ),
    (
        (
            "uq_delivery_milestone_project_title",
            "delivery_milestones.project_id, delivery_milestones.title",
        ),
        409,
        "MILESTONE_TITLE_TAKEN",
        "That milestone title is already used in this project.",
    ),
    (
        # The project lock serializes writes *within* a project, so two projects
        # reserving the same repo are not serialized by it at all: this mapping is
        # the only thing standing between that race and a 500.
        (
            "uq_delivery_repo_link_provider_repo",
            "delivery_repo_links.provider, delivery_repo_links.provider_repo_id",
        ),
        409,
        "REPO_ALREADY_LINKED",
        "That repository is already reserved by another project.",
    ),
    (
        (
            "uq_delivery_baseline_project_sequence",
            "delivery_scope_baselines.project_id, delivery_scope_baselines.sequence",
        ),
        409,
        "BASELINE_UNCHANGED",
        "Another baseline for this project committed first; re-read and retry.",
    ),
    (
        # W6 §10. The next `revision_no` is `MAX(revision_no) + 1`, read under the
        # project lock, so two writers inside one project cannot fork the sequence —
        # this mapping is the backstop for the case the lock does not cover (a bug, a
        # future unlocked path), and it must be the matching 409 rather than a 500.
        (
            "uq_delivery_document_revision_number",
            "delivery_document_revisions.document_id, delivery_document_revisions.revision_no",
        ),
        409,
        "REVISION_SEQUENCE_CONFLICT",
        "Another revision landed first; re-read and retry.",
    ),
    (
        # W6 §10: one decision per revision. The service layer pre-checks it, so
        # reaching here means two deciders passed the same pre-check.
        (
            "uq_delivery_document_approval_revision",
            "delivery_document_approvals.revision_id",
        ),
        409,
        "REVISION_ALREADY_DECIDED",
        "That revision already carries a decision.",
    ),
    (
        ("uq_delivery_project_slug", "delivery_projects.slug"),
        409,
        "SLUG_TAKEN",
        "That project slug is already taken.",
    ),
    (
        ("uq_delivery_repo_link_project", "delivery_repo_links.project_id"),
        409,
        "PROJECT_ALREADY_LINKED",
        "This project already has a repository link.",
    ),
)

#: A conflict that may really mean "a concurrent duplicate already did this". A 400 or
#: 428 is a malformed request and a 503 is contention; neither is somebody else's win.
_REPLAYABLE_AFTER_CONFLICT = frozenset({409, 412})

#: UNIQUEs above, by name, so a test can assert the mapping covers the schema.
MAPPED_UNIQUE_CONSTRAINTS = frozenset(
    fragment for fragments, *_ in _INTEGRITY_CONFLICTS for fragment in fragments
)

# PostgreSQL deadlock / serialization failure. SQLite reports contention through
# OperationalError text instead ("database is locked" / "database table is locked").
_PG_CONTENTION_SQLSTATES = ("40001", "40P01", "55P03")
_SQLITE_CONTENTION_TEXT = ("database is locked", "database table is locked", "database is busy")


def not_found() -> HTTPException:
    """The one indistinguishable refusal: denied area, authority `none`, or gone."""
    return HTTPException(status_code=404, detail="Not found")


# --------------------------------------------------------------------------- #
# Header parsing (§5.1)
# --------------------------------------------------------------------------- #


def parse_if_match(request: Request) -> int:
    """The exact integer version a write is conditioned on.

    Missing → 428. `*`, a weak validator or anything that is not an integer → 400:
    "any existing version" is deliberately not a thing this API accepts, because
    it would turn a lost update into a silent success.
    """
    raw = request.headers.get(IF_MATCH_HEADER)
    if raw is None or not raw.strip():
        raise DeliveryError(
            428, "IF_MATCH_REQUIRED", "This write requires an If-Match header carrying the version you read."
        )
    candidate = raw.strip()
    if candidate.startswith('"') and candidate.endswith('"') and len(candidate) >= 2:
        candidate = candidate[1:-1]
    # `str.isdigit()` is true for superscripts and other Unicode digits that `int()`
    # then refuses — `If-Match: "\u00b2"` reached the driver as a ValueError and a 500.
    if not (candidate.isascii() and candidate.isdigit()):
        raise DeliveryError(
            400, "IF_MATCH_INVALID", "If-Match must be a quoted integer version, not a wildcard or a list."
        )
    # `version` is a 32-bit Integer column. An arbitrarily long digit string would
    # otherwise reach the driver as a bind parameter and fail there as a 500; it can
    # never match any row, so it is a malformed validator, not a stale one.
    if len(candidate) > MAX_VERSION_DIGITS or int(candidate) > MAX_VERSION:
        raise DeliveryError(
            400,
            "IF_MATCH_INVALID",
            "If-Match carries a version that cannot exist.",
            {"max_version": MAX_VERSION},
        )
    return int(candidate)


def etag(version: int) -> str:
    return f'"{version}"'


def _idempotency_key(request: Request, *, required: bool) -> str | None:
    raw = request.headers.get(IDEMPOTENCY_KEY_HEADER)
    if raw is None or not raw.strip():
        if required:
            raise DeliveryError(
                400, "IDEMPOTENCY_KEY_REQUIRED", "This create requires a non-blank Idempotency-Key header."
            )
        return None
    key = raw.strip()
    if len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise DeliveryError(
            400,
            "IDEMPOTENCY_KEY_INVALID",
            f"Idempotency-Key must be at most {MAX_IDEMPOTENCY_KEY_LENGTH} characters.",
            {"max_length": MAX_IDEMPOTENCY_KEY_LENGTH},
        )
    return key


def idempotency_key(request: Request, *, required: bool) -> str | None:
    """The public spelling of the header parse above.

    `run_write` resolves the key for itself, so no route needed this until W6: a
    document upload has to resolve its **receipt before it validates the bytes** (§5.4
    steps 7-8), which means calling `authorized_replay` directly, which means holding
    the key. Exposing the existing parse is strictly better than a route re-deriving
    the 400s for a missing or over-long key.
    """
    return _idempotency_key(request, required=required)


def route_template(request: Request) -> str:
    """The matched route *template*, never the concrete path (which carries row ids)."""
    path = getattr(request.scope.get("route"), "path", None)
    return path if isinstance(path, str) else request.url.path


def _canonical_body(body: Any) -> Any:
    """A pydantic body as *what the client sent*, not as the model's filled-in shape."""
    if body is None:
        return None
    if isinstance(body, BaseModel):
        return body.model_dump(mode="json", exclude_unset=True)
    return jsonable_encoder(body)


def request_fingerprint(request: Request, body: Any) -> str:
    """SHA-256 over canonicalized (method, route template, path params, sorted body).

    Sorted keys and separators without spaces make "the same body" mean the same
    thing regardless of how the client serialized it; the route template and path
    params keep one key from replaying across two different objects.

    **Field presence is part of the body.** A `PATCH` model fills every unsent field
    with `None`, so dumping the whole model makes `{"description": "x"}` and
    `{"description": "x", "assignee_user_id": null}` hash identically — and the second
    request would replay the first instead of being refused as a changed body.
    `exclude_unset=True` keeps "omitted" and "explicitly null" distinct.
    """
    payload = {
        "method": request.method.upper(),
        "route": route_template(request),
        "path_params": {str(k): str(v) for k, v in sorted(request.scope.get("path_params", {}).items())},
        "body": _canonical_body(body),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Authorization (§4.2)
# --------------------------------------------------------------------------- #


def project_authority(db: Session, user: User, project: DeliveryProject) -> str:
    """`"admin" | "manager" | "member" | "none"` for this actor on this project.

    Project authority comes from the *assignment*, never from the account tier:
    a `manager` account holding `kind='member'` has member authority, and a
    `viewer` holding a stale `kind='manager'` row has member authority too — the
    live `users.role` is re-read here, which is what makes that stale row a
    data-hygiene issue rather than a security hole (§2.2).
    """
    if user.role == "admin":
        return "admin"
    kind = db.scalar(
        select(DeliveryProjectMember.kind).where(
            DeliveryProjectMember.project_id == project.id,
            DeliveryProjectMember.user_id == user.id,
        )
    )
    if kind is None:
        return "none"
    if kind == "manager" and user.role in ("admin", "manager"):
        return "manager"
    return "member"


def visible_project_ids(db: Session, user: User) -> set[int] | None:
    """Project ids this actor may see, or None for "every project" (Global Admin)."""
    if user.role == "admin":
        return None
    rows = db.scalars(
        select(DeliveryProjectMember.project_id).where(DeliveryProjectMember.user_id == user.id)
    ).all()
    return set(rows)


def require_readable_project(db: Session, user: User, project_id: int) -> tuple[DeliveryProject, str]:
    """A project the actor may read, or the generic 404. Reads take no locks."""
    project = db.get(DeliveryProject, project_id)
    if project is None:
        raise not_found()
    authority = project_authority(db, user, project)
    if authority == "none":
        raise not_found()
    return project, authority


# --------------------------------------------------------------------------- #
# Audit (§2.9)
# --------------------------------------------------------------------------- #


def audit(
    db: Session,
    actor: User,
    action: str,
    resource: str,
    detail: dict | None = None,
    *,
    project_id: int | None = None,
) -> None:
    """Append one audit row **in the caller's transaction** — never its own.

    `actor` keeps carrying the username string exactly as the legacy writer does;
    `actor_user_id` and `project_id` are the W4 additions that make "every event
    for this project" an indexed query.
    """
    db.add(
        AuditLog(
            actor=actor.username,
            action=action,
            resource=resource,
            detail_json=json.dumps(detail or {}, sort_keys=True, default=str),
            created_at=utc_now(),
            actor_user_id=actor.id,
            project_id=project_id,
        )
    )


# --------------------------------------------------------------------------- #
# Locks (§3.0, §3.0.1)
# --------------------------------------------------------------------------- #


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind.dialect.name == "postgresql"


def lock_users(db: Session, user_ids: Sequence[int], *, mode: str = "share") -> None:
    """Position 1 of the lock order: the actor's row and every referenced row.

    PostgreSQL takes **`FOR SHARE`**, not `FOR UPDATE`: delivery needs the account to
    keep existing *with its current role and active flag* for the duration, not
    exclusive ownership of it. `FOR SHARE` blocks a concurrent role change, an
    `active` flip and a delete, while still letting two concurrent delivery writes by
    the same actor proceed — which `FOR UPDATE` would needlessly serialize.
    (`with_for_update(key_share=True)` is *not* the same thing: SQLAlchemy compiles it
    to `FOR NO KEY UPDATE`, an exclusive mode that serializes same-actor writes and
    does not express "the row may be read but not changed".)

    `mode="update"` takes `FOR UPDATE` instead, for `delete_user`: that path really
    does take exclusive ownership of the row it is about to remove.

    SQLite has no row locks, so position 1 is satisfied by making a **no-op write
    the first statement of the transaction** — it takes the engine-wide write lock
    up front instead of at first flush, which is strictly stronger. The
    self-assignment keeps `TimestampMixin.onupdate` from bumping `updated_at`.
    """
    ids = sorted({int(user_id) for user_id in user_ids})
    if not ids:
        return
    if _is_postgres(db):
        statement = select(User.id).where(User.id.in_(ids)).order_by(User.id)
        # Ascending `id` is the lock order (§3.0.1); `ORDER BY` inside the locking
        # SELECT is what actually makes the server take them in that order.
        statement = (
            statement.with_for_update()
            if mode == "update"
            else statement.with_for_update(read=True)
        )
        db.execute(statement).all()
        return
    db.execute(
        update(User)
        .where(User.id.in_(ids))
        .values(updated_at=User.__table__.c.updated_at)
        .execution_options(synchronize_session=False)
    )


def lock_project(db: Session, project_id: int, *, missing_ok: bool = False) -> bool:
    """Position 2: serialize every write inside a project behind one row write.

    `write_seq` is internal — never in a response, a request or OpenAPI. It is a
    lock, not a concurrency token; `version` stays the client-facing one. The
    explicit `updated_at = updated_at` matters: without it every lock acquisition
    would bump a client-visible timestamp without changing `version`, so a project
    would look edited because somebody renamed a task in it.
    """
    result = db.execute(
        update(DeliveryProject)
        .where(DeliveryProject.id == project_id)
        .values(
            write_seq=DeliveryProject.__table__.c.write_seq + 1,
            updated_at=DeliveryProject.__table__.c.updated_at,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        # The project does not exist, or was deleted mid-flight. Same answer either way —
        # except for `delete_user`, which locks a *set* of projects and treats one that
        # vanished as a changed set to retry, not as a 404 on the account it is deleting.
        if missing_ok:
            return False
        raise not_found()
    return True


def lock_credential(db: Session, credential: RequestCredential) -> None:
    """Position 4 — the **last** lock, taken immediately before the commit.

    `authorize_attempt` re-reads the credential under the project lock, but a read is
    not a lock: on PostgreSQL a `POST /platform/auth/logout` writes only
    `auth_sessions`, so nothing in positions 1-3 holds it back and it can commit in the
    window between that recheck and this transaction's commit — the write would then
    land on a session that no longer exists. A conditional no-op `UPDATE` on the row
    closes it with the module's own primitives (§3): a logout that already committed
    leaves `revoked_at` set, so this matches 0 rows and the write is refused; one that
    has *not* committed blocks on this row-exclusive lock until we do, and then applies.
    The self-assignment keeps `last_used_at` from moving, exactly as `lock_project`
    keeps `updated_at` from moving.

    **Taken last, after the child rows**, which is what keeps the one application-wide
    lock order (§3.0.1) intact: `delete_user` walks users → projects → children →
    `auth_sessions`, so taking `auth_sessions` before the children would be the reverse
    order of a live path and a genuine deadlock. Nothing takes `auth_sessions` and then
    a user or project row — `logout` writes that table alone — so the last position
    cannot be half of a cycle.

    A bearer token has no row to lock, and a *lock* is indeed all it does not need: the
    actor's `users` row is already held `FOR SHARE` (PostgreSQL) or behind the engine
    write lock (SQLite) from position 1, so neither `change_password` nor
    `reset_user_password` can commit inside this transaction's window. **But expiry is
    not a write, and no lock can hold a clock back** — so the `exp` claim is re-read
    here, for exactly the reason the session row is: `perform` does real work between
    `authorize_attempt` and this point (`PUT /icon` hands a PNG decode to the
    threadpool), and a token that was live at the recheck can be expired by the time the
    transaction is ready to commit. A review probe delayed icon normalization past a
    valid token's expiry and got a stored icon and a 200 while the same token 401-ed on
    the next request. Both kinds therefore re-read expiry at this boundary; only the
    session kind also needs the lock.

    Split into `take_credential_lock` + `check_credential_expiry` because the admin
    lane needs them apart: a write that revokes the actor's *own* sessions has to take
    the lock before applying that effect (or its own revocation would refuse it) and
    still re-read the clock at the commit boundary. A delivery write owns neither
    effect, so for it the two are one step and this function is unchanged.
    """
    take_credential_lock(db, credential)
    check_credential_expiry(db, credential)


def take_credential_lock(db: Session, credential: RequestCredential) -> None:
    """The lock half of position 4: block a concurrent logout until this commit.

    Cookie sessions only — a bearer token has no row to lock, and does not need one
    (see `lock_credential`). A logout that already committed leaves `revoked_at` set,
    so the conditional `UPDATE` matches 0 rows and the write is refused; one that has
    not committed blocks on this row-exclusive lock until we commit, and then applies.
    """
    if credential.kind != "session" or not credential.session_token_hash:
        return
    result = db.execute(
        update(AuthSession)
        .where(
            AuthSession.token_hash == credential.session_token_hash,
            AuthSession.revoked_at.is_(None),
        )
        .values(last_used_at=AuthSession.__table__.c.last_used_at)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        raise credential_unauthorized(credential)


def check_credential_expiry(db: Session, credential: RequestCredential) -> None:
    """The clock half of position 4, for **both** credential kinds.

    A row lock protects against other writers, never against a clock: expiry cannot be
    expressed as a predicate another writer loses on, so it is read back here instead —
    in Python, because SQLite stores these naive and PostgreSQL stores them aware. Call
    it immediately before the commit, after every slow step.
    """
    if credential.kind != "session" or not credential.session_token_hash:
        if credential.expires_at is None or credential.expires_at <= utc_now():
            raise credential_unauthorized(credential)
        return
    row = db.scalar(
        select(AuthSession)
        .where(AuthSession.token_hash == credential.session_token_hash)
        .execution_options(populate_existing=True)
    )
    if row is None or _expired(row.expires_at):
        raise credential_unauthorized(credential)


def _expired(expires_at: datetime) -> bool:
    """SQLite hands back naive datetimes; they are stored as UTC."""
    aware = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=timezone.utc)
    return aware <= utc_now()


# --------------------------------------------------------------------------- #
# Conditional version update (§3.1)
# --------------------------------------------------------------------------- #


def versioned_update(
    db: Session,
    model: Any,
    row_id: int,
    expected_version: int,
    values: dict,
    *,
    extra_where: Sequence = (),
    now: datetime | None = None,
) -> Any | None:
    """`UPDATE ... WHERE id = ? AND version = ?` plus any guard predicates.

    Returns the committed-shape row on success. Returns **None** when the row is
    present at the expected version but a guard predicate failed — the caller owns
    that classification, because only it knows which 409 the guard means. 404 and
    412 are classified here, since they mean the same thing on every route.
    """
    result = db.execute(
        update(model)
        .where(model.id == row_id, model.version == expected_version, *extra_where)
        .values(
            **values,
            version=model.__table__.c.version + 1,
            updated_at=now or utc_now(),
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        row = db.get(model, row_id, populate_existing=True)
        if row is None:
            raise not_found()
        if row.version != expected_version:
            raise version_conflict(row.version)
        return None
    return db.get(model, row_id, populate_existing=True)


def versioned_delete(
    db: Session,
    model: Any,
    row_id: int,
    expected_version: int,
    *,
    extra_where: Sequence = (),
) -> bool:
    """`DELETE ... WHERE id = ? AND version = ?`, classified exactly like §3.1.

    Returns True on success and False when the row is present at the expected
    version but a guard predicate failed; 404 and 412 are raised here.
    """
    result = db.execute(
        delete(model)
        .where(model.id == row_id, model.version == expected_version, *extra_where)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        row = db.get(model, row_id, populate_existing=True)
        if row is None:
            raise not_found()
        if row.version != expected_version:
            raise version_conflict(row.version)
        return False
    return True


def require_current_version(row: Any, expected_version: int) -> None:
    """**412 before any business check**, once the row is loaded and authorized.

    The conditional `UPDATE ... WHERE version = ?` is still the only thing that makes
    the write race-proof, and it classifies 412 for itself. But a handler that
    validates business state *before* issuing that update answers the business
    refusal first: repeating `todo -> in_progress` with the original `If-Match`
    returned 409 `INVALID_TRANSITION` — a conflict about state the caller had already
    moved past — instead of the 412 that tells it to re-read. A stale validator is not
    a state conflict, so staleness is reported first, right after authorization and
    the idempotency replay.
    """
    current = getattr(row, "version", None)
    if isinstance(current, int) and current != expected_version:
        raise version_conflict(current)


def version_conflict(current_version: int) -> DeliveryError:
    return DeliveryError(
        412,
        "VERSION_CONFLICT",
        "The object changed since you read it; re-read it and retry.",
        {"current_version": current_version},
    )


# --------------------------------------------------------------------------- #
# The write transaction runner (§3.0–§3.0.3, §3.2, §3.6)
# --------------------------------------------------------------------------- #


@dataclass
class WriteContext:
    """What a handler is handed *after* the locks are held and objects refreshed."""

    db: Session
    actor: User
    project: DeliveryProject | None
    authority: str
    now: datetime


Perform = Callable[[WriteContext], tuple[int, Any]]
#: Route-specific authorization, shared by the handler and the replay gate.
RouteAuthorize = Callable[[WriteContext], None]


def _integrity_error_to_delivery(exc: IntegrityError) -> DeliveryError | None:
    text_blob = str(getattr(exc, "orig", exc))
    for fragments, status_code, code, message in _INTEGRITY_CONFLICTS:
        if any(fragment in text_blob for fragment in fragments):
            return DeliveryError(status_code, code, message)
    return None


def sqlstate_of(exc: BaseException) -> str | None:
    """The driver's SQLSTATE, under either driver's attribute name.

    psycopg 3 exposes it as `sqlstate`; `pgcode` is psycopg2's spelling and is what
    SQLAlchemy's own `Error.pgcode` shim used to carry. Reading only one of them
    silently drops every deadlock and serialization retry on the other driver.
    """
    orig = getattr(exc, "orig", exc)
    for attribute in ("sqlstate", "pgcode"):
        value = getattr(orig, attribute, None)
        if isinstance(value, str) and value:
            return value
    return None


def is_write_contention(exc: OperationalError) -> bool:
    if sqlstate_of(exc) in _PG_CONTENTION_SQLSTATES:
        return True
    blob = str(getattr(exc, "orig", exc)).lower()
    return any(fragment in blob for fragment in _SQLITE_CONTENTION_TEXT)


def _nested_version(data: Any, key: str) -> int | None:
    """`data[key].version` under either attribute or dict access, or None."""
    nested = data.get(key) if isinstance(data, dict) else getattr(data, key, None)
    if nested is None:
        return None
    version = getattr(nested, "version", None)
    if version is None and isinstance(nested, dict):
        version = nested.get("version")
    return version if isinstance(version, int) else None


def _data_version(data: Any, version_key: str | None = None) -> int | None:
    """The `version` an `ETag` is built from — the payload's own, or its project's.

    `POST /scope/baseline` returns `{baseline, project}`: the baseline row has no
    version (it is append-only), so the ETag comes from the project row the same
    call bumped, which is also what the client's next `If-Match` must carry.

    `version_key` names a *different* nesting for a route whose aggregate root is not
    the project: W6's document writes return `{document, revision}`, and the token a
    client echoes back is `document.version`. Default `None` keeps the behaviour of
    every existing caller byte-identical; the lookup works on the live payload and on
    a parsed receipt alike, because both accesses are tried.
    """
    if version_key is not None:
        keyed = _nested_version(data, version_key)
        if keyed is not None:
            return keyed
    version = getattr(data, "version", None)
    if version is None and isinstance(data, dict):
        version = data.get("version")
    if version is None:
        version = _nested_version(data, "project")
    return version if isinstance(version, int) else None


def _json_response(status_code: int, body: dict, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=body, headers=headers)


def _read_receipt(
    db: Session, user_id: int, key: str, fingerprint: str
) -> tuple[JSONResponse, dict] | None:
    """One stored receipt → the verbatim original response, or the reuse refusal.

    Returns the response **and its parsed body**, because the one caller below has to
    authorize against the object the receipt names before handing it back.

    **Private to `authorized_replay`.** Returning a receipt without re-authorizing is
    the bug this module has now been caught on twice, so this function is never called
    directly: every receipt return goes through the one authorized path below.
    """
    record = db.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.user_id == user_id, IdempotencyRecord.key == key
        )
    )
    if record is None:
        return None
    if record.request_hash != fingerprint:
        raise DeliveryError(
            409,
            "IDEMPOTENCY_KEY_REUSED",
            "That Idempotency-Key was already used for a different request body.",
        )
    body = json.loads(record.response_body_json)
    headers = {IDEMPOTENCY_REPLAYED_HEADER: "true"}
    stored = body.get("data")
    version = _data_version(stored) if isinstance(stored, dict) else None
    if version is not None:
        headers[ETAG_HEADER] = etag(version)
    return _json_response(record.response_status, body, headers), body


def _retag_replay(replay: JSONResponse, body: dict, version_key: str) -> None:
    """The `version_key` half of a replay's `ETag` (§5.2), applied to the parsed receipt.

    **Why here and not inside `_read_receipt`.** That function has to keep *exactly one
    call site and exactly its Built four-argument call shape*: one structural gate counts
    how many times that function's name appears followed by an open parenthesis, to prove
    no receipt is ever returned unauthorized — so a sentence naming it here would itself
    break the count — and two existing regressions monkeypatch it with four-parameter
    stubs to force the
    `IntegrityError` rollback path. An extra argument broke both. The effect is identical
    — the replay carries the `ETag` the original carried — because both are read from the
    same stored body, and a receipt whose body resolves no keyed version is left exactly
    as `_read_receipt` built it.
    """
    stored = body.get("data")
    version = _data_version(stored, version_key) if isinstance(stored, dict) else None
    if version is not None:
        replay.headers[ETAG_HEADER] = etag(version)


def authorize_attempt(
    db: Session,
    actor_id: int,
    *,
    credential: RequestCredential,
    project_id: int | None,
    require_authority: Sequence[str],
    area_write: bool,
    route_authorize: "RouteAuthorize",
) -> tuple[User, DeliveryProject | None, str]:
    """The route's authorization, resolved from live rows. Generic 404 on any refusal.

    Called **after the locks on a write attempt, and again before any stored receipt
    is returned** — a replay must not be a hole in authorization. A demoted manager
    retrying yesterday's create would otherwise get its 201 back, receipt and all.

    What it re-checks: **the credential the request authenticated with is still live**,
    the account still exists and is active, its *live* `role` still satisfies the
    route's area requirement, and its object authority on this project still satisfies
    the route's. What it deliberately does **not** check: version or state
    preconditions — those belong to the effect, and a replay has no effect.

    `credential` is first and required. Authentication was decided by a dependency,
    before the locks and — on `PUT /icon` — before a body the *client* controls the
    duration of; a revoked session, an expired token or a password reset that lands in
    that window has to refuse the write, and this is the one function every delivery
    write and every replay exit already goes through. Making it a required argument is
    what stops a caller from quietly dropping the check: the same hole in
    `route_authorize` reopened twice while that argument was optional.
    """
    recheck_credential(db, credential)
    actor = db.get(User, actor_id, populate_existing=True)
    if actor is None or not actor.active:
        raise not_found()
    # The area gate ran as a dependency, before the locks; the role it read may already
    # be stale. This is the one that counts, including for project creation.
    if not can_access_area(actor.role, DELIVERY_AREA, write=area_write):
        raise not_found()

    if project_id is None:
        # Project creation has no project row to resolve authority against (§3.0.3);
        # the account tier *is* the authority, and `viewer` was refused by the area.
        return actor, None, "admin" if actor.role == "admin" else "manager"

    project = db.get(DeliveryProject, project_id, populate_existing=True)
    if project is None:
        raise not_found()
    authority = project_authority(db, actor, project)
    # An empty `require_authority` means the route decides the field set by authority
    # (the one such route is `PATCH task`), but "not a member at all" is still a 404.
    if authority == "none" or (require_authority and authority not in require_authority):
        raise not_found()
    # Route-specific authorization — task assignment, the manager-only field set — is
    # *the same function* the route's own handler calls, not a second copy of it.
    # Project authority alone does not satisfy a route that authorizes by object: a
    # replay gated only on membership is a hole, which is exactly how an unassigned
    # viewer replayed a PATCH they could no longer make. It is a required argument, so
    # a route cannot silently omit it and no replay exit can skip it.
    route_authorize(
        WriteContext(db=db, actor=actor, project=project, authority=authority, now=utc_now())
    )
    return actor, project, authority


def project_authority_only(ctx: WriteContext) -> None:
    """For routes whose authorization is fully expressed by `require_authority`.

    Named and passed explicitly rather than defaulted, so "this route adds nothing" is
    a visible decision in the route and `grep route_authorize` finds every write.
    """


def authorized_replay(
    db: Session,
    actor_id: int,
    *,
    credential: RequestCredential,
    project_id: int | None,
    require_authority: Sequence[str],
    area_write: bool,
    route_authorize: "RouteAuthorize",
    key: str,
    fingerprint: str,
    version_key: str | None = None,
) -> JSONResponse | None:
    """**The only way a stored receipt is ever returned.**

    Authorization always runs first and is never conditional: all four exits that can
    replay — the early lookup, the post-lock lookup, the business-conflict rollback and
    the `IntegrityError` rollback — call this one function, so a new exit cannot be
    added that forgets to authorize. An authorization refusal propagates as itself and
    is never converted into a replay.

    That includes the credential: a receipt is a response, and a request whose session
    was revoked or whose password was reset must not receive one. No lock is needed on
    a replay — it commits nothing — so the recheck inside `authorize_attempt` is the
    whole guard here.
    """
    actor, _, _ = authorize_attempt(
        db,
        actor_id,
        credential=credential,
        project_id=project_id,
        require_authority=require_authority,
        area_write=area_write,
        route_authorize=route_authorize,
    )
    found = _read_receipt(db, actor_id, key, fingerprint)
    if found is None:
        return None
    replay, body = found
    if version_key is not None:
        _retag_replay(replay, body, version_key)
    if project_id is None:
        # Project creation is the one write with no project row to authorize against
        # before the fact (§3.0.3), so the stored receipt is the only thing that names
        # the object the request brought into being. Re-resolve authority on *that*
        # project before handing the receipt back: a manager since removed from the
        # project they created would otherwise keep replaying its creation-time
        # snapshot (`docs/plans/w4-delivery-core.md:683-689`). A creator who is still
        # an admin or still that project's manager still replays, byte for byte.
        _require_receipt_authority(db, actor, body)
    return replay


def _require_receipt_authority(db: Session, actor: User, body: dict) -> None:
    """The actor still has authority on the project a *create* receipt created.

    Only reached for the `project_id is None` write (project creation). Nothing to
    re-check means nothing to withhold: a receipt whose body names no project id is
    returned as it always was.
    """
    data = body.get("data")
    created_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(created_id, int) or isinstance(created_id, bool):
        return
    project = db.get(DeliveryProject, created_id, populate_existing=True)
    if project is None or project_authority(db, actor, project) == "none":
        raise not_found()


def run_write(
    *,
    request: Request,
    db: Session,
    actor: User,
    perform: Perform,
    project_id: int | None = None,
    require_authority: Sequence[str] = ("admin", "manager"),
    user_ids: Sequence[int] = (),
    idempotency: str = "none",
    body: Any = None,
    area_write: bool = True,
    route_authorize: "RouteAuthorize",
    version_key: str | None = None,
) -> JSONResponse:
    """Run one delivery write as a bounded-retry, lock-ordered transaction.

    `idempotency` is `"required"` (creates), `"optional"` (updates) or `"none"`.
    `require_authority` is checked **after** the locks against refreshed objects;
    pass `()` for the one route that decides its field set by authority.
    `area_write=False` for the two routes that gate on the area's *read* authority
    because an assignee must be able to touch their own task (§4.1).

    `route_authorize` carries authorization a route adds on top of project authority
    (assignment, the manager-only field set). It must be the **same callable the
    handler itself uses to decide**, so the replay gate and the effect can never
    disagree, and it must check authorization only — never a version or a state
    precondition, because a replay legitimately holds a stale version and the effect
    it receipts has already happened.

    `version_key` names the nested object whose `version` becomes the `ETag` when the
    route's aggregate root is neither the payload itself nor the project — W6's
    document writes pass `"document"`. It is threaded to the replay path too, so the
    original and the replay publish the same validator.
    """
    actor_id = actor.id
    # Resolved from the request rather than passed per route, so the 20 call sites cannot
    # disagree and none can omit it; `request_credential` fails closed when the auth
    # dependency recorded nothing.
    credential = request_credential(request)
    referenced_ids = [int(user_id) for user_id in user_ids]
    key = None if idempotency == "none" else _idempotency_key(request, required=idempotency == "required")
    fingerprint = request_fingerprint(request, body) if key is not None else ""

    if key is not None:
        # Cheap early exit for the common retry: no lock, no effect, no audit row —
        # but authorization is re-resolved first, because a receipt is a response and
        # an unauthorized actor must not receive one.
        replay = authorized_replay(
            db,
            actor_id,
            credential=credential,
            project_id=project_id,
            require_authority=tuple(require_authority),
            area_write=area_write,
            route_authorize=route_authorize,
            key=key,
            fingerprint=fingerprint,
            version_key=version_key,
        )
        if replay is not None:
            return replay

    collided_without_receipt = False
    for attempt in range(1, MAX_WRITE_ATTEMPTS + 1):
        try:
            return _attempt_write(
                request=request,
                db=db,
                actor_id=actor_id,
                credential=credential,
                referenced_ids=referenced_ids,
                project_id=project_id,
                require_authority=tuple(require_authority),
                area_write=area_write,
                route_authorize=route_authorize,
                perform=perform,
                key=key,
                fingerprint=fingerprint,
                version_key=version_key,
            )
        except HTTPException:
            # Authorization and existence refusals. A rollback must not leave the
            # lock's uncommitted `write_seq` bump behind — and an authorization
            # failure is **never** converted into a replay.
            db.rollback()
            raise
        except DeliveryError as exc:
            db.rollback()
            # §3.2: any rollback re-checks the key. A duplicate that won the race
            # commits *after* our post-lock lookup and before our own precondition,
            # so the loser sees a genuine 409/412 for a request that has in fact
            # already succeeded. Replay the winner's stored response instead — but
            # only after authorizing, and only for a business conflict: a 400/428
            # protocol error and a 503 are not "somebody else already did this".
            if key is not None and exc.status_code in _REPLAYABLE_AFTER_CONFLICT:
                replay = authorized_replay(
                    db,
                    actor_id,
                    credential=credential,
                    project_id=project_id,
                    require_authority=tuple(require_authority),
                    area_write=area_write,
                    route_authorize=route_authorize,
                    key=key,
                    fingerprint=fingerprint,
                    version_key=version_key,
                )
                if replay is not None:
                    return replay
            raise
        except IntegrityError as exc:
            db.rollback()
            # Any rollback re-checks the key, not just an idempotency collision: a
            # concurrent duplicate often trips `uq_delivery_project_slug` or
            # `uq_delivery_member_project_user` first, and a retry of a request that
            # already succeeded must never surface as a spurious 409 (§3.2).
            if key is not None:
                # The single authorized path, route authorization included. This exit
                # is the one round 3 caught: it authorized the project but not the
                # route, so an unassigned viewer replayed a task PATCH after rollback.
                replay = authorized_replay(
                    db,
                    actor_id,
                    credential=credential,
                    project_id=project_id,
                    require_authority=tuple(require_authority),
                    area_write=area_write,
                    route_authorize=route_authorize,
                    key=key,
                    fingerprint=fingerprint,
                    version_key=version_key,
                )
                if replay is not None:
                    return replay
                if "uq_platform_idempotency_user_key" in str(getattr(exc, "orig", exc)):
                    # The winner rolled back; retry the whole handler once.
                    if collided_without_receipt:
                        raise DeliveryError(
                            409,
                            "IDEMPOTENCY_IN_PROGRESS",
                            "A request with that Idempotency-Key is still in flight; retry shortly.",
                        ) from exc
                    collided_without_receipt = True
                    continue
            mapped = _integrity_error_to_delivery(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        except OperationalError as exc:
            db.rollback()
            if not is_write_contention(exc):
                raise
            # Contention is not a conflict: nothing is wrong with the request, so it
            # is never 409/412. A retry is a *fresh* transaction from the top — the
            # idempotency lookup, the locks, the refresh, authorization and every
            # invariant re-run, because reusing a failed attempt's read defeats it.
            if attempt == MAX_WRITE_ATTEMPTS:
                raise DeliveryError(
                    503,
                    "WRITE_CONFLICT_RETRY",
                    "The project is busy with another write; retry this request.",
                    {"attempts": MAX_WRITE_ATTEMPTS},
                    headers={"Retry-After": "1"},
                ) from exc

    raise DeliveryError(  # pragma: no cover - the loop above always returns or raises
        503,
        "WRITE_CONFLICT_RETRY",
        "The project is busy with another write; retry this request.",
        {"attempts": MAX_WRITE_ATTEMPTS},
        headers={"Retry-After": "1"},
    )


def _attempt_write(
    *,
    request: Request,
    db: Session,
    actor_id: int,
    credential: RequestCredential,
    referenced_ids: Sequence[int],
    project_id: int | None,
    require_authority: tuple[str, ...],
    area_write: bool,
    route_authorize: "RouteAuthorize",
    perform: Perform,
    key: str | None,
    fingerprint: str,
    version_key: str | None = None,
) -> JSONResponse:
    # End the read transaction `get_current_user` opened. On SQLite a transaction
    # that has already read holds a shared snapshot, so the no-op write below would
    # be a *lock upgrade* — which SQLITE_BUSYs instead of queueing — and any value
    # read before it would be an obsolete snapshot anyway. Every id this function
    # needs was captured before the rollback for exactly that reason.
    db.rollback()

    lock_users(db, [actor_id, *referenced_ids])
    if project_id is not None:
        lock_project(db, project_id)

    # `expire_on_commit=False` means a repeated SELECT returns the *cached* instance,
    # so a pre-lock read would silently survive into the post-lock decision. Expire
    # everything — including the actor, whose `role` and `active` the decision needs.
    db.expire_all()
    # Authorization re-resolved while holding the locks, against refreshed rows —
    # role, `active` and membership may all have moved since the area dependency ran.
    actor, project, authority = authorize_attempt(
        db,
        actor_id,
        credential=credential,
        project_id=project_id,
        require_authority=require_authority,
        area_write=area_write,
        route_authorize=route_authorize,
    )

    if key is not None:
        # The first lookup may have missed a duplicate still in flight; by the time
        # the lock reaches us that duplicate has committed, so this is the lookup
        # that actually makes concurrent duplicates replay rather than double-apply.
        # It runs *after* authorization, for the same reason the early one does.
        replay = authorized_replay(
            db,
            actor.id,
            credential=credential,
            project_id=project_id,
            require_authority=require_authority,
            area_write=area_write,
            route_authorize=route_authorize,
            key=key,
            fingerprint=fingerprint,
            version_key=version_key,
        )
        if replay is not None:
            db.rollback()
            return replay

    now = utc_now()
    status_code, data = perform(WriteContext(db=db, actor=actor, project=project, authority=authority, now=now))

    # Position 4 of the lock order, after `perform` has taken every child row it needs:
    # the credential must still be live at the instant this transaction *commits*, not
    # merely when it was authorized above. See `lock_credential` for why it is last.
    lock_credential(db, credential)

    # The stored body must be the final body, so it is built before the commit.
    envelope = jsonable_encoder(Envelope(data=data, meta={}, error=None))
    if key is not None:
        db.add(
            IdempotencyRecord(
                user_id=actor.id,
                key=key,
                method=request.method.upper(),
                route=route_template(request),
                request_hash=fingerprint,
                response_status=status_code,
                response_body_json=json.dumps(envelope, sort_keys=True, default=str),
                created_at=now,
            )
        )
    db.commit()

    headers: dict[str, str] = {}
    version = _data_version(data, version_key)
    if version is not None:
        headers[ETAG_HEADER] = etag(version)
    return _json_response(status_code, envelope, headers or None)


def count_project_managers(db: Session, project_id: int) -> int:
    """Manager *rows*, re-read after the lock — a precondition read before it is worthless."""
    return (
        db.scalar(
            select(func.count())
            .select_from(DeliveryProjectMember)
            .where(
                DeliveryProjectMember.project_id == project_id,
                DeliveryProjectMember.kind == "manager",
            )
        )
        or 0
    )


__all__ = [
    "DELIVERY_AREA",
    "ETAG_HEADER",
    "MAPPED_UNIQUE_CONSTRAINTS",
    "MAX_VERSION",
    "RequestCredential",
    "RouteAuthorize",
    "authorize_attempt",
    "authorized_replay",
    "project_authority_only",
    "sqlstate_of",
    "IDEMPOTENCY_REPLAYED_HEADER",
    "MAX_WRITE_ATTEMPTS",
    "WriteContext",
    "audit",
    "check_credential_expiry",
    "count_project_managers",
    "etag",
    "idempotency_key",
    "is_write_contention",
    "lock_credential",
    "take_credential_lock",
    "lock_project",
    "lock_users",
    "not_found",
    "parse_if_match",
    "project_authority",
    "require_current_version",
    "require_readable_project",
    "run_write",
    "version_conflict",
    "versioned_delete",
    "versioned_update",
    "visible_project_ids",
]
