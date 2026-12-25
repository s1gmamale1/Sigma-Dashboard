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

from sqlalchemy import select, update
from sqlalchemy.orm import Session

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


def lookup_session(db: Session, raw_session: str | None) -> AuthSession | None:
    """Return the live (not revoked, not expired) session for a cookie value."""
    if not raw_session:
        return None
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(raw_session)))
    if row is None or row.revoked_at is not None:
        return None
    if _aware(row.expires_at) <= utc_now():
        return None
    return row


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
    row.last_used_at = utc_now()
    db.commit()
