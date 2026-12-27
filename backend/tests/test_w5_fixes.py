"""W5 phase-1 QA carry-forward I-2: the credential rechecked under the write lock.

The hole: a delivery write authenticates in a FastAPI dependency and then authorizes
again under its locks, but that second pass re-resolved the *account* and never the
**credential**. On every other route the gap is microseconds; on `PUT /icon` the
uploader controls it, because the body is read after authorization — so an admin could
reset the uploader's password and revoke their sessions and the upload would still
commit (`VERDICT.draft.md` I-2, reproduced over a real chunked socket).

What is pinned here:

- `authorize_attempt` — the one function every delivery write and every replay exit
  already goes through — re-resolves the credential from live rows. A revoked session,
  a retired password revision and an expired bearer are the auth dependency's own 401;
  `must_change_password` is its own 403 `PASSWORD_CHANGE_REQUIRED`.
- `lock_credential` closes the remaining window between that recheck and the commit,
  because a `logout` writes only `auth_sessions` and positions 1-3 of the lock order do
  not hold it back on PostgreSQL. It is taken **last**, after the child rows, so the one
  application-wide lock order is unchanged.
- `PUT /icon` has a bounded total read deadline and holds no database transaction while
  the body arrives.

Runs on SQLite and PostgreSQL 17 through the existing `db_engine` fixture. Synthetic
data only; every image is generated in code.
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import timedelta

import pytest
from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, update

from backend.app import icons
from backend.app.auth import (
    AUTH_STATE_HEADER,
    PASSWORD_CHANGE_REQUIRED,
    RequestCredential,
    recheck_credential,
    request_credential,
)
from backend.app.db import utc_now
from backend.app.models import AuthSession, DeliveryProject, DeliveryProjectIcon, User
from backend.app.platform.delivery import concurrency, icon_routes
from backend.app.platform.sessions import CSRF_HEADER, hash_token
from backend.tests.conftest import cookie_login
from backend.tests.test_w5_icon_routes import ICON_PNG, icon_path
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    data_of,
    env as env,
    envelope,
    headers,
    make_project,
    user_id,
)

#: Plainly not a credential: nothing ever verifies it, it only has to *differ* from the
#: hash the request authenticated against, which is what a reset does.
ROTATED_HASH = "synthetic-rotated-password-hash"


# --------------------------------------------------------------------------- #
# Drivers.
# --------------------------------------------------------------------------- #


def hold_body_mid_stream(monkeypatch, body: bytes, effect):
    """Deliver `body` in two chunks, running `effect` between them.

    The QA reproduction held a real chunked socket open; patching `Request.stream` puts
    the pause in exactly the same place — after authorization, before the write — with
    no live server and no sleeping. `effect` runs in the threadpool because it is
    ordinary blocking database work, the same way the route runs its own.
    """

    def stream(self):
        async def chunks():
            yield body[: len(body) // 2]
            await run_in_threadpool(effect)
            yield body[len(body) // 2 :]

        return chunks()

    monkeypatch.setattr(Request, "stream", stream)


def revoke_sessions(db, uid: int):
    """What `logout` and every reset do: stamp `revoked_at`, never delete the row."""

    def effect():
        db.execute(
            update(AuthSession)
            .where(AuthSession.user_id == uid, AuthSession.revoked_at.is_(None))
            .values(revoked_at=utc_now())
        )
        db.commit()

    return effect


def reset_password(db, uid: int):
    """An admin `reset-password`: new hash, the change gate, and every session revoked."""

    def effect():
        db.execute(
            update(User).where(User.id == uid).values(
                password_hash=ROTATED_HASH, must_change_password=True
            )
        )
        db.execute(
            update(AuthSession)
            .where(AuthSession.user_id == uid, AuthSession.revoked_at.is_(None))
            .values(revoked_at=utc_now())
        )
        db.commit()

    return effect


def gate_only(db, uid: int):
    """`must_change_password` alone, so the 403 is reachable without the 401 preceding it."""

    def effect():
        db.execute(update(User).where(User.id == uid).values(must_change_password=True))
        db.commit()

    return effect


def icon_count(db, project_id: int) -> int:
    db.expire_all()
    return len(
        db.scalars(
            select(DeliveryProjectIcon.project_id).where(
                DeliveryProjectIcon.project_id == project_id
            )
        ).all()
    )


def project_version(db, project_id: int) -> int:
    db.expire_all()
    return db.scalar(select(DeliveryProject.version).where(DeliveryProject.id == project_id))


def cookie_headers(client, username: str, *, key=None, if_match=None) -> dict[str, str]:
    sent = {CSRF_HEADER: cookie_login(client, username)}
    if key is not None:
        sent["Idempotency-Key"] = key
    if if_match is not None:
        sent["If-Match"] = f'"{if_match}"'
    return sent


# --------------------------------------------------------------------------- #
# 1. An icon upload held open across a revocation or a reset.
# --------------------------------------------------------------------------- #


def test_an_icon_upload_held_open_across_a_password_reset_is_refused(env, monkeypatch):
    """The reported defect, bearer half: the reset retires the password revision the
    token was issued against, so the upload is the dependency's own 401."""
    client, db, settings = env
    project = make_project(client, settings, slug="reset-mid-upload")
    hold_body_mid_stream(monkeypatch, ICON_PNG, reset_password(db, user_id(db, "admin")))

    response = client.put(
        icon_path(project["id"]),
        content=ICON_PNG,
        headers={
            **headers(settings, "admin", key="hold-1", if_match=project["version"]),
            "Content-Type": "image/png",
        },
    )

    envelope(response, 401)
    assert response.json()["error"]["message"] == "Invalid token"
    assert icon_count(db, project["id"]) == 0
    assert project_version(db, project["id"]) == project["version"]


def test_an_icon_upload_held_open_across_a_logout_is_refused(env, monkeypatch):
    """The cookie half, and the one the lock order is really about: a logout writes
    `auth_sessions` and nothing else."""
    client, db, settings = env
    project = make_project(client, settings, slug="logout-mid-upload")
    sent = cookie_headers(client, "admin", key="hold-2", if_match=project["version"])
    hold_body_mid_stream(monkeypatch, ICON_PNG, revoke_sessions(db, user_id(db, "admin")))

    response = client.put(
        icon_path(project["id"]), content=ICON_PNG, headers={**sent, "Content-Type": "image/png"}
    )

    envelope(response, 401)
    assert response.json()["error"]["message"] == "Invalid session"
    assert icon_count(db, project["id"]) == 0
    assert project_version(db, project["id"]) == project["version"]


@pytest.mark.parametrize("transport", ["bearer", "cookie"])
def test_an_icon_upload_held_open_across_the_password_gate_is_the_same_403(
    env, monkeypatch, transport
):
    """`must_change_password` on its own — no revocation, no new hash — so the gate is
    the only thing refusing, and it is byte-identical to the dependency's 403."""
    client, db, settings = env
    project = make_project(client, settings, slug=f"gate-{transport}")
    if transport == "cookie":
        sent = cookie_headers(client, "admin", key="hold-3", if_match=project["version"])
    else:
        sent = headers(settings, "admin", key="hold-3", if_match=project["version"])
    hold_body_mid_stream(monkeypatch, ICON_PNG, gate_only(db, user_id(db, "admin")))

    response = client.put(
        icon_path(project["id"]), content=ICON_PNG, headers={**sent, "Content-Type": "image/png"}
    )

    body = envelope(response, 403)
    assert body["error"]["message"].startswith(PASSWORD_CHANGE_REQUIRED)
    assert response.headers[AUTH_STATE_HEADER] == "password-change-required"
    assert icon_count(db, project["id"]) == 0
    assert project_version(db, project["id"]) == project["version"]


def test_an_icon_upload_held_open_with_the_credential_intact_still_commits(env, monkeypatch):
    """The control. Without it the four tests above could be passing because the split
    stream broke the upload rather than because the credential was rechecked."""
    client, db, settings = env
    project = make_project(client, settings, slug="held-but-valid")
    hold_body_mid_stream(monkeypatch, ICON_PNG, lambda: None)

    response = client.put(
        icon_path(project["id"]),
        content=ICON_PNG,
        headers={
            **headers(settings, "admin", key="hold-ok", if_match=project["version"]),
            "Content-Type": "image/png",
        },
    )

    assert data_of(response, 200)["icon"]["version"] == 1
    assert icon_count(db, project["id"]) == 1
    assert project_version(db, project["id"]) == project["version"] + 1


# --------------------------------------------------------------------------- #
# 2. Every replay exit, not just the effect.
# --------------------------------------------------------------------------- #


def test_a_replay_after_revocation_is_refused(env, monkeypatch):
    """A stored receipt is a response: an actor whose session died in the window must
    not receive one. `authorize_attempt` runs ahead of `_read_receipt`, so this is the
    same recheck guarding the early exit."""
    client, db, settings = env
    project = make_project(client, settings, slug="replay-revoked")
    sent = cookie_headers(client, "admin", key="replay-1", if_match=project["version"])
    first = data_of(
        client.put(
            icon_path(project["id"]),
            content=ICON_PNG,
            headers={**sent, "Content-Type": "image/png"},
        ),
        200,
    )
    assert first["icon"]["version"] == 1

    hold_body_mid_stream(monkeypatch, ICON_PNG, revoke_sessions(db, user_id(db, "admin")))
    replay = client.put(
        icon_path(project["id"]), content=ICON_PNG, headers={**sent, "Content-Type": "image/png"}
    )

    envelope(replay, 401)
    assert "Idempotency-Replayed" not in replay.headers
    assert icon_count(db, project["id"]) == 1


def test_the_same_replay_with_a_live_session_still_returns_its_receipt(env, monkeypatch):
    """The other half: the replay exit still works, so the test above is proving the
    recheck and not a broken retry."""
    client, db, settings = env
    project = make_project(client, settings, slug="replay-live")
    sent = cookie_headers(client, "admin", key="replay-2", if_match=project["version"])
    first = data_of(
        client.put(
            icon_path(project["id"]),
            content=ICON_PNG,
            headers={**sent, "Content-Type": "image/png"},
        ),
        200,
    )

    hold_body_mid_stream(monkeypatch, ICON_PNG, lambda: None)
    replay = client.put(
        icon_path(project["id"]), content=ICON_PNG, headers={**sent, "Content-Type": "image/png"}
    )

    assert replay.headers["Idempotency-Replayed"] == "true"
    assert data_of(replay, 200) == first
    assert icon_count(db, project["id"]) == 1


# --------------------------------------------------------------------------- #
# 3. The W4 window: revoked between the dependency and the lock.
# --------------------------------------------------------------------------- #


def test_a_w4_write_revoked_between_the_dependency_and_the_lock_is_refused(env, monkeypatch):
    """`PATCH /projects/{id}` is the contrast case the QA receipt used. The window is
    microseconds wide in production and is the same code path the icon upload widens, so
    it is closed in `authorize_attempt` rather than per route."""
    client, db, settings = env
    project = make_project(client, settings, slug="w4-window")
    sent = cookie_headers(client, "admin", if_match=project["version"])
    revoke = revoke_sessions(db, user_id(db, "admin"))
    real_lock = concurrency.lock_users

    def revoke_then_lock(session, user_ids, *, mode="share"):
        # After `_attempt_write`'s rollback and before position 1: nothing is open here,
        # which is exactly the state a concurrent logout would commit into.
        revoke()
        return real_lock(session, user_ids, mode=mode)

    monkeypatch.setattr(concurrency, "lock_users", revoke_then_lock)
    response = client.patch(f"{PREFIX}/{project['id']}", json={"name": "Renamed"}, headers=sent)
    monkeypatch.undo()

    envelope(response, 401)
    assert response.json()["error"]["message"] == "Invalid session"
    db.expire_all()
    assert db.get(DeliveryProject, project["id"]).name == project["name"]


def test_a_revocation_landing_after_the_recheck_cannot_commit_the_write(env, monkeypatch):
    """`lock_credential`'s own guard, driven at the one instant it owns: between the
    recheck and the commit.

    The revocation is executed on the write's *own* session, because an in-memory SQLite
    database shares a single connection and a second one could not contend with it at
    all. That makes this a test of the conditional `UPDATE ... WHERE revoked_at IS NULL`
    predicate; on PostgreSQL the same predicate is also what blocks a real concurrent
    logout, since the row lock it takes is held until this transaction commits.
    """
    client, db, settings = env
    project = make_project(client, settings, slug="window-before-commit")
    sent = cookie_headers(client, "admin", key="win-1", if_match=project["version"])
    uid = user_id(db, "admin")
    real_lock = concurrency.lock_credential

    def revoke_then_lock(session, credential):
        session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == uid, AuthSession.revoked_at.is_(None))
            .values(revoked_at=utc_now())
        )
        return real_lock(session, credential)

    monkeypatch.setattr(concurrency, "lock_credential", revoke_then_lock)
    response = client.put(
        icon_path(project["id"]), content=ICON_PNG, headers={**sent, "Content-Type": "image/png"}
    )
    monkeypatch.undo()

    envelope(response, 401)
    assert icon_count(db, project["id"]) == 0
    assert project_version(db, project["id"]) == project["version"]


# --------------------------------------------------------------------------- #
# 4. The bounded read deadline.
# --------------------------------------------------------------------------- #


def _stalled_request() -> Request:
    """A real `Request` whose body never finishes arriving."""

    async def receive():
        await asyncio.sleep(30)
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(
        {"type": "http", "method": "PUT", "path": "/x", "query_string": b"", "headers": []},
        receive,
    )


def test_the_read_deadline_refuses_a_body_that_never_finishes():
    """The deadline is injectable, so this costs 50 ms rather than 15 s."""
    with pytest.raises(Exception) as caught:
        asyncio.run(icon_routes._read_bounded_body(_stalled_request(), deadline_seconds=0.05))
    error = caught.value
    assert error.status_code == 408
    assert error.code == "ICON_UPLOAD_TIMEOUT"
    assert error.details == {"max_seconds": 0.05}


def test_the_default_deadline_is_fifteen_seconds_and_is_read_at_call_time():
    assert icon_routes.ICON_READ_DEADLINE_SECONDS == 15.0
    signature = inspect.signature(icon_routes._read_bounded_body)
    assert signature.parameters["deadline_seconds"].default is None


def test_a_stalled_icon_upload_is_a_408_that_stores_nothing(env, monkeypatch):
    """End to end through the route, with the deadline shortened."""
    client, db, settings = env
    project = make_project(client, settings, slug="stalled-upload")
    monkeypatch.setattr(icon_routes, "ICON_READ_DEADLINE_SECONDS", 0.05)

    def stream(self):
        async def chunks():
            yield ICON_PNG[:8]
            await asyncio.sleep(30)
            yield ICON_PNG[8:]

        return chunks()

    monkeypatch.setattr(Request, "stream", stream)
    response = client.put(
        icon_path(project["id"]),
        content=ICON_PNG,
        headers={
            **headers(settings, "admin", key="stall-1", if_match=project["version"]),
            "Content-Type": "image/png",
        },
    )
    monkeypatch.undo()

    body = envelope(response, 408, code="ICON_UPLOAD_TIMEOUT")
    assert body["error"]["details"] == {"max_seconds": 0.05}
    assert icon_count(db, project["id"]) == 0
    assert project_version(db, project["id"]) == project["version"]


def test_no_transaction_is_open_while_the_icon_body_is_read(env, monkeypatch):
    """A 15-second read must not pin a PostgreSQL snapshot or a SQLite read lock."""
    client, db, settings = env
    project = make_project(client, settings, slug="no-open-transaction")
    observed: list[bool] = []

    hold_body_mid_stream(monkeypatch, ICON_PNG, lambda: observed.append(db.in_transaction()))
    response = client.put(
        icon_path(project["id"]),
        content=ICON_PNG,
        headers={
            **headers(settings, "admin", key="open-tx", if_match=project["version"]),
            "Content-Type": "image/png",
        },
    )

    assert data_of(response, 200)["icon"]["version"] == 1
    assert observed == [False], "a transaction was held open across the body read"


# --------------------------------------------------------------------------- #
# 5. The recheck's own cases, and the structure that makes it unskippable.
# --------------------------------------------------------------------------- #


def test_an_expired_bearer_claim_is_rechecked_rather_than_assumed(env):
    """`jwt.decode` refused an expired token at the dependency; a write that outlives
    its `exp` has to refuse too, which only the captured claim can tell it."""
    client, db, settings = env
    user = db.scalar(select(User).where(User.username == "admin"))
    credential = RequestCredential(
        kind="bearer",
        user_id=user.id,
        password_hash_digest=hash_token(user.password_hash),
        expires_at=utc_now() - timedelta(seconds=1),
    )
    with pytest.raises(Exception) as caught:
        recheck_credential(db, credential)
    assert caught.value.status_code == 401
    assert caught.value.detail == "Invalid token"


def test_a_credential_that_was_never_recorded_fails_closed(env):
    """A write whose authentication cannot be re-resolved is refused, not trusted."""
    request = Request(
        {"type": "http", "method": "PUT", "path": "/x", "query_string": b"", "headers": [], "state": {}},
        None,
    )
    with pytest.raises(Exception) as caught:
        request_credential(request)
    assert caught.value.status_code == 401


def test_a_missing_account_stays_the_generic_404_the_lane_promises(env):
    """The recheck must not convert an absent account into a 401: a delivery write
    answers existence with the one indistinguishable refusal (§4.2)."""
    client, db, settings = env
    credential = RequestCredential(
        kind="bearer", user_id=10**6, password_hash_digest=hash_token("anything")
    )
    recheck_credential(db, credential)  # returns; the caller's 404 owns this case


def test_the_credential_is_a_required_argument_everywhere():
    """Structural, for the same reason `route_authorize` is: this guard has to hold at
    the write *and* at four replay exits, and an optional argument reopened that hole
    twice. `run_write` resolves it from the request, so no route can pass the wrong one."""
    for function in (concurrency.authorize_attempt, concurrency.authorized_replay):
        parameter = inspect.signature(function).parameters["credential"]
        assert parameter.default is inspect.Parameter.empty, function.__name__
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, function.__name__

    assert "recheck_credential(db, credential)" in inspect.getsource(concurrency.authorize_attempt)
    assert "request_credential(request)" in inspect.getsource(concurrency.run_write)


def test_the_credential_lock_is_taken_last_and_before_the_commit():
    """Lock order (§3.0.1) is `users -> projects -> children -> auth_sessions`, and
    `perform` is where the child rows are taken — so the credential lock belongs after
    it. Taking it earlier would be the reverse of `delete_user`'s order and a deadlock."""
    source = inspect.getsource(concurrency._attempt_write)
    assert source.index("perform(WriteContext(") < source.index("lock_credential(db, credential)")
    assert source.index("lock_credential(db, credential)") < source.index("db.commit()")


def test_the_delete_icon_write_is_covered_by_the_same_recheck(env, monkeypatch):
    """`authorize_attempt` is shared, so every delivery write inherits this — spot-checked
    on the second icon route, which reads no body at all."""
    client, db, settings = env
    project = make_project(client, settings, slug="delete-revoked")
    sent = cookie_headers(client, "admin", key="del-1", if_match=project["version"])
    uploaded = data_of(
        client.put(
            icon_path(project["id"]),
            content=ICON_PNG,
            headers={**sent, "Content-Type": "image/png"},
        ),
        200,
    )
    revoke = revoke_sessions(db, user_id(db, "admin"))
    real_lock = concurrency.lock_users

    def revoke_then_lock(session, user_ids, *, mode="share"):
        revoke()
        return real_lock(session, user_ids, mode=mode)

    monkeypatch.setattr(concurrency, "lock_users", revoke_then_lock)
    response = client.delete(
        icon_path(project["id"]),
        headers={CSRF_HEADER: sent[CSRF_HEADER], "If-Match": f'"{uploaded["project"]["version"]}"'},
    )
    monkeypatch.undo()

    envelope(response, 401)
    assert icon_count(db, project["id"]) == 1
    assert icons.load_icon(db, project["id"]) is not None


# --------------------------------------------------------------------------- #
# 6. Part 2 — out-of-range *query* ids, bounded like `/reviews` bounds its filters.
# --------------------------------------------------------------------------- #

#: Past the signed 32-bit range every platform id column uses. Handed to the driver
#: these are a cast failure (`NumericValueOutOfRange` -> `DataError` -> 500), not a
#: lookup miss — the same class the path-id guard closed, reached through a filter.
OUT_OF_RANGE_QUERY = ("2147483648", "9223372036854775808", "-2147483649")


def test_out_of_range_query_ids_are_refused_instead_of_reaching_the_driver(env):
    """`performance?person_id`, and the task list's `milestone_id` / `assignee_user_id`,
    bounded exactly as `GET /platform/reviews` bounds `project_id`, `assignee_user_id`
    and `submitted_by_user_id`.

    **422, not the generic 404**, and that asymmetry with the path-id guard is deliberate:
    a path id names the object the route is about, so saying "too large" would confirm the
    route and the object exist; a query *filter* sits on a collection the caller has
    already been authorized to read, so nothing is disclosed by saying the filter is
    malformed — and a silently empty page would hide the caller's bug.
    """
    client, db, settings = env
    project = make_project(client, settings, slug="query-bounds")
    pid = project["id"]
    checked = 0
    for raw in OUT_OF_RANGE_QUERY:
        for path in (
            f"/api/v1/platform/performance?person_id={raw}",
            f"{PREFIX}/{pid}/tasks?milestone_id={raw}",
            f"{PREFIX}/{pid}/tasks?assignee_user_id={raw}",
            f"/api/v1/platform/reviews?project_id={raw}",
            f"/api/v1/platform/reviews?assignee_user_id={raw}",
            f"/api/v1/platform/reviews?submitted_by_user_id={raw}",
        ):
            envelope(client.get(path, headers=headers(settings, "admin")), 422, code="VALIDATION_ERROR")
            checked += 1
    assert checked == len(OUT_OF_RANGE_QUERY) * 6


def test_an_in_range_but_unknown_query_id_still_reveals_nothing(env):
    """The control, and the behaviour that must not change: a filter that *could* name a
    row but does not is an empty page, never a 404 and never a 500."""
    client, db, settings = env
    project = make_project(client, settings, slug="query-unknown")
    pid = project["id"]
    for path in (
        f"{PREFIX}/{pid}/tasks?milestone_id=2147483647",
        f"{PREFIX}/{pid}/tasks?assignee_user_id=2147483647",
        "/api/v1/platform/reviews?project_id=2147483647",
    ):
        body = data_of(client.get(path, headers=headers(settings, "admin")), 200)
        assert body["items"] == [], path
    unknown = data_of(
        client.get(
            "/api/v1/platform/performance?person_id=2147483647", headers=headers(settings, "admin")
        ),
        200,
    )
    assert unknown["items"] == []
