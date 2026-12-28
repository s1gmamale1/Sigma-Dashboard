"""Cookie-only browser login (ADR 0003), alongside the legacy bearer login.

`POST /api/v1/auth/login` is unchanged and still returns a JWT for the legacy app
on :8001. These endpoints never put a token in the response body.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import ratelimit
from ..auth import check_password, get_current_user, hash_password, request_credential
from ..config import Settings, get_settings
from ..db import get_db
from ..models import User
from ..permissions import areas_for_role, permissions_for
from ..routes import apply_password_change, ok
from ..schemas import ChangePasswordRequest, Envelope, LoginRequest, ensure_utc
from .ids import BoundedIdRoute
from .sessions import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    claim_login,
    issue_session,
    lookup_session,
    revoke_session,
)

router = APIRouter(prefix="/api/v1/platform/auth", tags=["Platform auth"], route_class=BoundedIdRoute)

# Fixed-cost stand-in hash for logins with an unknown username (timing equalisation).
_DUMMY_HASH = hash_password("sigma-timing-equaliser")


def _ok(payload):
    """`ok`, with any datetime in these handwritten payloads carrying its UTC offset.

    None of the auth payloads carries one today; routing them through the same helper as
    `read_routes` is what keeps that true if one is ever added, since the platform
    timestamp test walks these responses too.
    """
    return ok(ensure_utc(payload))


def _user_payload(user: User) -> dict:
    return {
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "permissions": permissions_for(user.role),
        "areas": areas_for_role(user.role),
        "must_change_password": user.must_change_password,
    }


def _set_cookie(response: Response, name: str, value: str, settings: Settings, *, httponly: bool) -> None:
    response.set_cookie(
        name,
        value,
        max_age=settings.session_minutes * 60,
        path="/",
        secure=settings.session_cookie_secure,
        httponly=httponly,
        samesite=settings.session_cookie_samesite,
    )


def _clear_cookies(response: Response, settings: Settings) -> None:
    for name, httponly in ((SESSION_COOKIE, True), (CSRF_COOKIE, False)):
        response.delete_cookie(
            name,
            path="/",
            secure=settings.session_cookie_secure,
            httponly=httponly,
            samesite=settings.session_cookie_samesite,
        )


@router.post("/login", response_model=Envelope)
def session_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Envelope:
    """Sign in and start a server-side session carried by an HttpOnly cookie."""
    client_key = request.client.host if request.client else "unknown"
    # Reserve the slot *before* bcrypt, so concurrent attempts share one budget. A
    # reservation only holds other attempts back until this one settles; only a settled
    # failure spends budget, so concurrent valid logins never lock an account out.
    rate_token = ratelimit.reserve(client_key)
    if rate_token is None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts — try again in a minute",
        )
    try:
        user = db.scalar(select(User).where(User.username == payload.username))
        # Snapshot the hash bcrypt is about to verify; claim_login re-asserts it is still live.
        expected_hash = user.password_hash if user else _DUMMY_HASH
        # Always pay for exactly one bcrypt check so unknown and disabled usernames take
        # as long as a wrong password and the response time doesn't reveal which accounts exist.
        password_ok = check_password(payload.password, expected_hash)
        if user is None or not user.active or not password_ok:
            ratelimit.fail(client_key, rate_token)  # this attempt *is* a failed login
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
        try:
            claim_login(db, user, expected_hash)
        except HTTPException:
            # Lost the race to a password change or deactivation: also a failed login.
            ratelimit.fail(client_key, rate_token)
            raise
        # Read the response fields while the instance is still loaded: issue_session commits,
        # which expires every attribute on it.
        user_payload = _user_payload(user)
        raw_session, raw_csrf, _ = issue_session(db, user, settings)
    finally:
        # Settling is idempotent per token, so this is the refund on the happy path and a
        # no-op after either `fail()` above. Its real job is the unexpected exception: a
        # reservation that never settles would park every later login in reserve()'s wait.
        ratelimit.release(client_key, rate_token)
    _set_cookie(response, SESSION_COOKIE, raw_session, settings, httponly=True)
    _set_cookie(response, CSRF_COOKIE, raw_csrf, settings, httponly=False)
    return _ok({**user_payload, "csrf_token": raw_csrf})


@router.post("/change-password", response_model=Envelope)
def session_change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    user: User = Depends(get_current_user),
) -> Envelope:
    """Rotate your own password from the cookie session (temp-password screen included).

    Depends on `get_current_user`, not `require_view`: this is the one write that must stay
    reachable while `must_change_password` is set, which is exactly the state a temp
    password puts an account in. The cookie session plus `X-CSRF-Token` is the only way in
    (CSRF is enforced inside `get_current_user`); a bearer-authenticated caller is refused
    here and uses the legacy `/api/v1/auth/change-password`, so this route can never be
    driven by a token that the password write is about to invalidate anyway. Shares
    `apply_password_change` with that legacy route, so the two cannot drift. On success
    every session is revoked — this one included — so the cookies are cleared and the
    caller signs in again.
    """
    if not getattr(request.state, "session_cookie_auth", False):
        # Set by `_user_from_session_cookie` only, and only after CSRF passed.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Session cookie required",
        )
    client_key = request.client.host if request.client else "unknown"
    # Failed attempts spend the same per-client budget as failed logins, so this gate cannot
    # be used to grind a current password. A success costs nothing (release refunds it).
    rate_token = ratelimit.reserve(client_key)
    if rate_token is None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts — try again in a minute",
        )
    try:
        try:
            # The cookie session this request authenticated with, rechecked and locked
            # inside the shared helper so this route and the legacy one cannot drift on
            # the guard either.
            apply_password_change(
                db, user, payload, credential=request_credential(request)
            )
        except HTTPException as exc:
            # Only a wrong current password spends budget. Every 401 this helper can
            # raise is a *recheck* refusal — the session was revoked or expired, the
            # account was retired, or the compare-and-swap lost to an admin reset — and
            # charging those let a concurrent reset/logout storm spend a shared per-IP
            # login budget on somebody who typed nothing wrong, locking every account
            # behind one NAT or proxy address out of signing in. The guessing gate this
            # limiter exists for is the 400 alone: a 401 cannot be produced by trying
            # passwords, because `get_current_user` has already accepted the credential
            # ahead of `reserve()`.
            if exc.status_code == status.HTTP_400_BAD_REQUEST:
                ratelimit.fail(client_key, rate_token)  # a wrong current password
            raise
    finally:
        # Idempotent per token: the refund on success, a no-op after fail(). Its real job is
        # the unexpected exception — an unsettled reservation parks every later attempt.
        ratelimit.release(client_key, rate_token)
    _clear_cookies(response, settings)
    return _ok({"password_changed": True})


@router.get("/session", response_model=Envelope)
def current_session(user: User = Depends(get_current_user)) -> Envelope:
    """The signed-in user for the current session (or bearer, as on `/auth/me`)."""
    return _ok(_user_payload(user))


@router.post("/logout", response_model=Envelope)
def session_logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _: User = Depends(get_current_user),
) -> Envelope:
    """Revoke the current session server-side and clear the cookies.

    Cookie-authenticated calls must carry `X-CSRF-Token` (enforced in
    `get_current_user`). A bearer-authenticated caller does not revoke the cookie
    session that may ride along; the cookies are still cleared.
    """
    row = lookup_session(db, request.cookies.get(SESSION_COOKIE))
    # Revoke based on how this request was actually authenticated (set by
    # get_current_user), not on the raw headers.
    if row is not None and getattr(request.state, "session_cookie_auth", False):
        revoke_session(db, row)
    _clear_cookies(response, settings)
    return _ok({"logged_out": True})
