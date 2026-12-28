"""Server-side browser sessions (ADR 0003).

The cookie carries an opaque random id; only its SHA-256 is stored in
`auth_sessions`, so reading the table does not yield a usable cookie. Sessions are
revocable (logout sets `revoked_at`), expire absolutely, and every request reloads
the user so a disabled account is refused immediately.

The CSRF token is a synchronizer token bound to the session (its hash is stored in
`csrf_hash`). It is also mirrored in a readable `sigma_csrf` cookie so the SPA can
recover it after a reload.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from ..config import Settings
from ..db import utc_now
from ..models import AuthSession, User

SESSION_COOKIE = "sigma_session"
CSRF_COOKIE = "sigma_csrf"
CSRF_HEADER = "X-CSRF-Token"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _aware(value: datetime) -> datetime:
    # SQLite returns naive datetimes; they are stored as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def claim_login(db: Session, user: User, expected_hash: str) -> None:
    """Confirm atomically that the credential just verified is still the live one.

    A bcrypt check costs ~300ms. A password change or admin reset that commits inside
    that window also revokes the account's sessions (`revoke_user_sessions`), but the
    in-flight login resumes afterwards holding a `User` loaded *before* the write — so
    without this guard it issues a brand-new session against the password that was
    just retired.

    The conditional UPDATE re-reads `password_hash` and `active` from the database
    instead of from the identity map, and it takes the write lock on `users.id` in the
    same transaction that `issue_session()` then commits. `change_password` and
    `reset_user_password` update that same row and revoke in one transaction, so both
    orderings serialize on the row lock — on PostgreSQL and on SQLite — and whichever
    login lost the race sees `rowcount == 0`.

    Doubles as the deactivate/delete check: `active = true` and the row's existence are
    re-asserted at the same instant. Raises 401 and rolls back when the row moved, so
    the caller issues no session, sets no cookies, and keeps its rate-limit slot spent.
    """
    result = db.execute(
        update(User)
        .where(User.id == user.id, User.password_hash == expected_hash, User.active.is_(True))
        .values(last_login_at=utc_now())
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")


def issue_session(db: Session, user: User, settings: Settings) -> tuple[str, str, AuthSession]:
    """Create a session row; returns (raw session id, raw CSRF token, row)."""
    raw_session = secrets.token_urlsafe(32)
    raw_csrf = secrets.token_urlsafe(32)
    now = utc_now()
    row = AuthSession(
        token_hash=hash_token(raw_session),
        csrf_hash=hash_token(raw_csrf),
        user_id=user.id,
        created_at=now,
        expires_at=now + timedelta(minutes=settings.session_minutes),
        last_used_at=now,
    )
    db.add(row)
    db.commit()
    return raw_session, raw_csrf, row


def lookup_session_by_hash(db: Session, token_hash: str | None) -> AuthSession | None:
    """The live (not revoked, not expired) session for an *already hashed* cookie value.

    Split out of `lookup_session` so a long-running write can re-resolve the session it
    authenticated with without ever holding the raw cookie again — `RequestCredential`
    keeps only this hash, which is what the table stores anyway.

    `populate_existing=True` is the load-bearing part: `SessionLocal` runs with
    `expire_on_commit=False`, so the auth dependency's copy of this row is still in the
    identity map and a plain re-`SELECT` would hand back its **pre-revocation**
    `revoked_at`. The recheck exists precisely to see a revocation that committed after
    that first read.
    """
    if not token_hash:
        return None
    row = db.scalar(
        select(AuthSession)
        .where(AuthSession.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )
    if row is None or row.revoked_at is not None:
        return None
    if _aware(row.expires_at) <= utc_now():
        return None
    return row


def lookup_session(db: Session, raw_session: str | None) -> AuthSession | None:
    """Return the live (not revoked, not expired) session for a cookie value."""
    if not raw_session:
        return None
    return lookup_session_by_hash(db, hash_token(raw_session))


def csrf_matches(row: AuthSession, presented: str | None) -> bool:
    if not presented:
        return False
    return secrets.compare_digest(hash_token(presented), row.csrf_hash)


def revoke_session(db: Session, row: AuthSession) -> None:
    row.revoked_at = utc_now()
    db.commit()


def revoke_user_sessions(db: Session, user_id: int) -> int:
    """Revoke every live session of a user; returns how many rows were revoked.

    Stamps `revoked_at` like logout does, so the audit trail keeps the rows. Does
    **not** commit: callers run it inside their own transaction (a password change
    and the revocation of the sessions it invalidates must land together).
    """
    result = db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=utc_now())
    )
    return result.rowcount or 0


def touch_session(db: Session, row: AuthSession) -> None:
    """Stamp `last_used_at`; answer 401 if the session row vanished under us.

    This runs on **every** cookie-authenticated request, between `lookup_session` and
    the route body. `delete_user` removes the account's `auth_sessions` rows in the same
    transaction as the account itself, so a request whose own account is deleted in that
    window flushes an `UPDATE` matching 0 rows, which the ORM reports as
    `StaleDataError` — and with no handler for it that escaped as a **500**: a bare
    `Internal Server Error` with no `{data, meta, error}` envelope at all on the legacy
    `/api/v1` routes, and a 500 *in* the envelope under the platform prefix, which has its
    own handler (the W5 QA gate measured 9 of 20 rounds on file-backed SQLite). The row
    being gone is exactly the
    condition `lookup_session` answers with `Invalid session`, so this answers the same
    way, one instant later.

    Only that one condition is converted: any other database error is left to propagate,
    because a write that failed for another reason is not a refusal.
    """
    row.last_used_at = utc_now()
    try:
        db.commit()
    except StaleDataError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session"
        ) from None
