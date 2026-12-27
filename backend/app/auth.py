import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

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
from .platform.sessions import CSRF_HEADER, SESSION_COOKIE, UNSAFE_METHODS, csrf_matches, lookup_session, touch_session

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
