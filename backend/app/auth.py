import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
import bcrypt
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette._utils import get_route_path

from .config import Settings, get_settings
from .db import get_db
from .models import User
from .permissions import can_write
from .platform.sessions import (
    CSRF_HEADER,
    SESSION_COOKIE,
    UNSAFE_METHODS,
    csrf_matches,
    hash_token,
    lookup_session,
    lookup_session_by_hash,
    touch_session,
)

bearer_scheme = HTTPBearer(auto_error=False, description="User JWT from POST /api/v1/auth/login")
VIPER_HEADER = "X-Viper-Token"
viper_scheme = APIKeyHeader(
    name=VIPER_HEADER,
    auto_error=False,
    description="Shared secret for the Viper ingest agent (SIGMA_VIPER_TOKEN).",
)
MAX_BCRYPT_PASSWORD_BYTES = 72

# Distinct marker so the frontend can tell "you must rotate your temp password" apart
# from an ordinary 403. Carried in the error detail since the envelope code is generic,
# and mirrored in a response header so an interceptor can route to the change-password
# screen without parsing the body (main.py exposes it for cross-origin readers).
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"
AUTH_STATE_HEADER = "X-Sigma-Auth-State"
AUTH_STATE_PASSWORD_CHANGE = "password-change-required"


#: Where `get_current_user` leaves the resolved credential for the rest of the request.
CREDENTIAL_STATE_ATTRIBUTE = "auth_credential"


@dataclass(frozen=True)
class RequestCredential:
    """What a request actually authenticated with, captured at the auth dependency.

    A dependency decides authentication *once*, before a route runs. That is fine for a
    request that is over in milliseconds and wrong for one the client can hold open — an
    icon `PUT` streams its body after the dependency returned — so the credential itself
    has to be re-resolvable from live rows later, under the write's own locks.

    **Nothing here is a usable secret.** The cookie is kept only as the SHA-256 that
    `auth_sessions` already stores, and the account's password revision only as a SHA-256
    of its bcrypt hash, which is a comparison key and not a credential.
    """

    #: `"session"` for the cookie, `"bearer"` for a JWT — whichever this request used.
    kind: Literal["session", "bearer"]
    user_id: int
    #: SHA-256 of the account's live `password_hash` at authentication time. A password
    #: change or an admin reset moves it, which is what retires every token issued before.
    password_hash_digest: str
    #: Cookie sessions only: SHA-256 of the session id, the `auth_sessions` key.
    session_token_hash: str | None = None
    #: Bearer tokens only: the `exp` claim, so expiry is re-checked and not assumed.
    expires_at: datetime | None = None


def _record_credential(request: Request | None, credential: RequestCredential) -> None:
    """Direct calls pass no `Request`; through FastAPI there is always one."""
    if request is not None:
        setattr(request.state, CREDENTIAL_STATE_ATTRIBUTE, credential)


def request_credential(request: Request) -> RequestCredential:
    """The credential this request authenticated with. **Fails closed.**

    A request that reached a write without a recorded credential cannot have its
    authentication re-checked at all, so it is refused with the same 401 a missing
    credential gets rather than being taken on trust.
    """
    credential = getattr(request.state, CREDENTIAL_STATE_ATTRIBUTE, None)
    if not isinstance(credential, RequestCredential):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    return credential


def credential_unauthorized(credential: RequestCredential | None) -> HTTPException:
    """The 401 the auth dependency itself would have returned for this credential kind."""
    detail = "Invalid session" if credential is not None and credential.kind == "session" else "Invalid token"
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def credential_password_unmoved(credential: RequestCredential, password_hash: str) -> bool:
    """Is `password_hash` still the revision `credential` authenticated against?

    The one comparison `recheck_credential` makes on the password column, lifted out so a
    caller that has already read the row — `apply_password_change` reads it under
    `FOR UPDATE` before bcrypt — can ask the same question against the hash it holds
    instead of re-reading the account.
    """
    return secrets.compare_digest(
        hash_token(password_hash).encode("ascii"),
        credential.password_hash_digest.encode("ascii"),
    )


def recheck_credential(
    db: Session, credential: RequestCredential, *, gate_password: bool = True
) -> None:
    """Re-resolve `credential` from live rows; raise the dependency's own 401/403.

    Cookie sessions: the row must still exist, be unrevoked and unexpired — the three
    conditions `lookup_session` applied, applied again *now*. Bearer tokens: the `exp`
    claim must still be in the future. Both kinds additionally require the account's
    password revision to be the one they authenticated against, which is what an admin
    reset and a self-change retire (both also revoke every session, in the same
    transaction, so the two checks agree).

    What it deliberately does **not** decide: whether the account exists and is
    `active`. A delivery write answers both with the generic 404 (§4.2) and this must
    not turn that into a 401. `must_change_password` *is* decided here, because the
    dependency's 403 runs ahead of every area and object check and a reset that lands
    mid-request has to be refused the same way.

    `gate_password=False` drops only that last check, for the one route whose whole job
    is to clear the flag: `/auth/change-password` is reachable *because* the account
    must change its password (`get_current_user` deliberately does not gate it), so
    rechecking the same credential at the commit boundary must not refuse it. Every
    other check still applies there.
    """
    user = db.get(User, credential.user_id, populate_existing=True)
    if user is None:
        # The caller's existence check owns this one, and answers it with the 404.
        return
    if not credential_password_unmoved(credential, user.password_hash):
        raise credential_unauthorized(credential)
    if credential.kind == "session":
        if lookup_session_by_hash(db, credential.session_token_hash) is None:
            raise credential_unauthorized(credential)
    else:
        expires_at = credential.expires_at
        if expires_at is None or expires_at <= datetime.now(timezone.utc):
            raise credential_unauthorized(credential)
    if gate_password:
        _gate_password(user)


def hash_password(password: str) -> str:
    """bcrypt-hash a password (12 rounds). Raises ValueError if it exceeds bcrypt's 72-byte limit."""
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > MAX_BCRYPT_PASSWORD_BYTES:
        raise ValueError("Password is too long for bcrypt; use 72 UTF-8 bytes or fewer.")
    return bcrypt.hashpw(password_bytes, bcrypt.gensalt(rounds=12)).decode("utf-8")


def check_password(password: str, password_hash: str) -> bool:
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > MAX_BCRYPT_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(password_bytes, password_hash.encode("utf-8"))
    except ValueError:
        return False


def _password_fingerprint(settings: Settings, password_hash: str) -> str:
    """Bind bearer tokens to a password revision without exposing the stored hash."""
    return hmac.new(
        settings.jwt_secret.encode("utf-8"), password_hash.encode("utf-8"), hashlib.sha256,
    ).hexdigest()[:16]


def create_access_token(
    settings: Settings, subject: str, role: str, *, password_hash: str,
) -> tuple[str, datetime]:
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_minutes)
    token = jwt.encode(
        {
            "sub": subject, "role": role, "exp": expires_at,
            "pwd_fp": _password_fingerprint(settings, password_hash),
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    return token, expires_at


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
    request: Request = None,  # type: ignore[assignment]  # injected by FastAPI; optional for direct calls
) -> User:
    """Resolve the authenticated user from the bearer JWT.

    Loads the account from the DB on every request, so password changes, role changes
    and disables take effect immediately. Does NOT enforce the temp-password gate — that lets
    `/auth/me` and `/auth/change-password` work while a password change is pending.
    """
    if credentials is None:
        # No usable bearer credentials. A present Authorization header still decides:
        # an empty, bare "Bearer" or non-Bearer value is rejected, never downgraded to the cookie.
        if request is not None and "authorization" in request.headers:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
        # No Authorization header: fall back to the server-side session cookie (ADR 0003).
        if request is not None and request.cookies.get(SESSION_COOKIE):
            return _user_from_session_cookie(request, db)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
    except JWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token") from exc
    username = payload.get("sub")
    user = db.scalar(select(User).where(User.username == username)) if username else None
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    fingerprint = payload.get("pwd_fp")
    if not isinstance(fingerprint, str) or not secrets.compare_digest(
        fingerprint.encode("utf-8"), _password_fingerprint(settings, user.password_hash).encode("ascii"),
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    if not user.active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is disabled")
    expiry = payload.get("exp")
    _record_credential(
        request,
        RequestCredential(
            kind="bearer",
            user_id=user.id,
            password_hash_digest=hash_token(user.password_hash),
            # `jwt.decode` already refused an expired token; keeping the claim is what
            # lets a write that outlives it refuse the same way rather than assume.
            expires_at=(
                datetime.fromtimestamp(expiry, timezone.utc) if isinstance(expiry, (int, float)) else None
            ),
        ),
    )
    return user


def _user_from_session_cookie(request: Request, db: Session) -> User:
    """Resolve the user from the session cookie; enforce CSRF on state-changing requests."""
    row = lookup_session(db, request.cookies.get(SESSION_COOKIE))
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    user = db.get(User, row.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    if not user.active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is disabled")
    if request.method.upper() in UNSAFE_METHODS and not csrf_matches(row, request.headers.get(CSRF_HEADER)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF token missing or invalid")
    touch_session(db, row)
    request.state.session_cookie_auth = True
    _record_credential(
        request,
        RequestCredential(
            kind="session",
            user_id=user.id,
            password_hash_digest=hash_token(user.password_hash),
            session_token_hash=row.token_hash,
        ),
    )
    return user


def _gate_password(user: User) -> None:
    if user.must_change_password:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{PASSWORD_CHANGE_REQUIRED}: set a new password before continuing",
            headers={AUTH_STATE_HEADER: AUTH_STATE_PASSWORD_CHANGE},
        )


def require_view(user: User = Depends(get_current_user)) -> User:
    """Any active user past the temp-password gate (read access to data areas)."""
    _gate_password(user)
    return user


def require_edit(user: User = Depends(get_current_user)) -> User:
    """Active, gated, and allowed to write (admin/manager — not a read-only viewer)."""
    _gate_password(user)
    if not can_write(user.role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account is read-only")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Active, gated, and an admin — for user management and other admin-only surfaces."""
    _gate_password(user)
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


def _is_viper_token(token: str | None, settings: Settings) -> bool:
    """Constant-time check that ``token`` is the shared Viper ingest secret."""
    return bool(token) and secrets.compare_digest(
        token.encode("utf-8"), settings.viper_token.encode("utf-8")
    )


def _route_path(request: Request) -> str | None:
    """The matched route's path template, immune to root_path/mount prefixes.

    FastAPI records the matched APIRoute in scope["route"] before solving
    dependencies. If it is absent, fall back to the path the router matches on
    (scope["path"] minus root_path); None means "cannot tell" and callers fail closed.
    """
    path = getattr(request.scope.get("route"), "path", None)
    if path is not None:
        return path
    if "path" not in request.scope:
        return None
    return get_route_path(request.scope)


def _viper_allowlisted(request: Request) -> bool:
    """True only on the legacy Viper ingest surfaces (ADR 0003 decisions 8-9)."""
    path = _route_path(request)
    if path is None:
        return False
    return path.startswith("/api/v1/viper/") or path == "/api/v1/attendance/import-sheet"


def _blank_viper_header(request: Request) -> bool:
    """True when X-Viper-Token is present but empty or whitespace-only.

    ``APIKeyHeader(auto_error=False)`` collapses an empty header value to None, which is
    indistinguishable from "no header at all" — so a blank header would fall through to
    the bearer token or the cookie session. Read the raw headers instead: a *presented*
    Viper credential, blank or not, must decide the request on its own.
    """
    value = request.headers.get(VIPER_HEADER)  # Headers lookups are case-insensitive
    return value is not None and not value.strip()


def _allowlisted_viper_token(
    request: Request,
    x_viper_token: str | None = Depends(viper_scheme),
) -> str | None:
    """Keep require_viper confined to the ingest surfaces (it has no user fallback)."""
    if not _viper_allowlisted(request) or _blank_viper_header(request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Viper token")
    return x_viper_token


def require_viper(
    x_viper_token: str | None = Depends(_allowlisted_viper_token),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> str:
    """Accept the shared Viper secret from X-Viper-Token or, failing that, a bearer.

    Precedence: when X-Viper-Token is present (even blank or wrong) it alone
    decides; the bearer is consulted only when the header is absent.
    """
    token = x_viper_token or (credentials.credentials if credentials else None)
    if not _is_viper_token(token, settings):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Viper token")
    return "viper"


def require_edit_or_viper(
    x_viper_token: str | None = Depends(viper_scheme),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
    request: Request = None,  # type: ignore[assignment]
) -> str:
    """Allow either the Viper ingest token OR an edit-capable user (admin/manager).

    This lets the ingest agent trigger an on-demand attendance import right after it
    writes the HR sheet (via ``X-Viper-Token`` or a bearer of the same secret), while
    still permitting admins/managers to trigger it from the dashboard with their JWT.
    """
    # Fail closed without a Request: there is no route to judge against the allowlist, so
    # no credential — Viper header, Viper bearer or user JWT — can be trusted here. Through
    # FastAPI the Request is always injected; None means a direct call, which must not be a
    # way around the allowlist.
    if request is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Viper token")
    # A present-but-blank X-Viper-Token is a failed Viper auth, never a fall-through to the
    # bearer token or the cookie session — on or off the allowlist.
    if _blank_viper_header(request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Viper token")
    # The Viper credential (header, or a bearer of the same secret) is honored only on
    # the allowlist. Off it, a *presented* Viper credential is refused, but the user
    # branches (JWT, cookie session) keep working so this dependency stays reusable.
    allowlisted = _viper_allowlisted(request)
    # Same header-or-bearer resolution as require_viper, so the ingest agent is
    # recognized identically across /viper/* and this endpoint.
    token = x_viper_token or (credentials.credentials if credentials else None)
    if _is_viper_token(token, settings):
        if allowlisted:
            return "viper"
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Viper token")
    if request.headers.get(VIPER_HEADER) is not None:
        # A presented header decides even alongside a valid user JWT or cookie.
        # Valid allowlisted Viper credentials already returned above.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Viper token")
    # Otherwise fall back to an edit-capable JWT user (require_edit raises 401/403 as needed),
    # reusing the one edit gate so this endpoint can never drift from the others.
    user = get_current_user(credentials=credentials, settings=settings, db=db, request=request)
    return require_edit(user).username
