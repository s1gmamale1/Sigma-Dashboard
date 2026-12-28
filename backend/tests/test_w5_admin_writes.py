"""W5 carry-forwards on the **admin user writes** — `VERDICT.md` I-A and `m-B`.

Three things are regressed here.

1. **The credential recheck (I-A).** `create_user`, `update_user`,
   `reset_user_password`, `delete_user` and `change_password` do not go through the
   delivery lane's `run_write`, so before this wave none of them had a `lock_credential`
   equivalent and all of them committed when the acting admin's own credential was
   revoked inside the handler. Each write is driven twice per engine — once on a cookie
   session that is logged out in the window, once on a bearer token whose `exp` passes
   in the window — and asserted to answer the dependency's own 401 and store nothing.
   Two further arms cover the writes that touch the actor's *own* credential: a self
   password change and a self reset must not be refused by their own effect, and
   `change-password` must still work for an account with `must_change_password` set.

2. **The PG17 deadlock.** `delete_user` took the acting admin's row `FOR UPDATE`, the
   one row mode that conflicts with the `FOR KEY SHARE` a concurrent delivery write
   takes on `users` through `delivery_projects.created_by_user_id`. The cycle in
   `auth/logs/pg.log:2038` is reproduced deterministically and asserted not to deadlock.

3. **The `offset` bound (m-B).** Every platform `offset` parameter is derived from the
   live OpenAPI document and must carry the same 32-bit ceiling.

**Window mechanics.** The revocation is committed on the request's own session at a
point where nothing is pending — `_lock_user_rows` runs straight after the handler's
opening `db.rollback()`, and `change_password`'s recheck runs before its first write —
so the commit is faithful to a concurrent logout without needing a second connection
that in-memory SQLite cannot give (`StaticPool` shares one). The bearer arm shifts only
`concurrency.utc_now`, so the auth dependency still ran on the real clock. Both engines;
synthetic data only.
"""

from __future__ import annotations

import inspect
import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update

from backend.app import routes
from backend.app.db import utc_now
from backend.app.models import AuthSession, User
from backend.app.platform.delivery import concurrency
from backend.app.platform.ids import MAX_PLATFORM_OFFSET
from backend.app.platform.sessions import CSRF_HEADER
from backend.tests._pg_helper import requires_pg
from backend.tests.conftest import COOKIE_PASSWORD, cookie_login
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    envelope,
    file_env as file_env,
    headers,
    make_project,
    user_id,
)

NEW_PASSWORD = "SyntheticW5Admin!Changed1"


# --------------------------------------------------------------------------- #
# Drivers.
# --------------------------------------------------------------------------- #


def revoke_in_window(monkeypatch, db, uid: int) -> dict:
    """Log the acting admin out from inside the handler, before its recheck.

    Wraps `_lock_user_rows`, which every one of the four admin writes calls as the
    first statement of its write transaction — and `change_password`, which has no
    such call, is driven through the recheck itself below.
    """
    seen = {"calls": 0}
    original = routes._lock_user_rows

    def hooked(session, actor_id, *, target_id=None):
        seen["calls"] += 1
        if seen["calls"] == 1:
            session.execute(
                update(AuthSession)
                .where(AuthSession.user_id == uid, AuthSession.revoked_at.is_(None))
                .values(revoked_at=utc_now())
            )
            session.commit()
        return original(session, actor_id, target_id=target_id)

    monkeypatch.setattr(routes, "_lock_user_rows", hooked)
    return seen


def revoke_at_recheck(monkeypatch, uid: int) -> dict:
    """The same window for `change_password`, whose recheck is its own first guard."""
    seen = {"calls": 0}
    original = routes._recheck_acting_credential

    def hooked(session, credential, *, require_admin_role, gate_password=True):
        seen["calls"] += 1
        if seen["calls"] == 1:
            session.execute(
                update(AuthSession)
                .where(AuthSession.user_id == uid, AuthSession.revoked_at.is_(None))
                .values(revoked_at=utc_now())
            )
            session.commit()
        return original(
            session, credential, require_admin_role=require_admin_role, gate_password=gate_password
        )

    monkeypatch.setattr(routes, "_recheck_acting_credential", hooked)
    return seen


def expire_bearer_in_window(monkeypatch) -> dict:
    """Let the acting bearer's `exp` pass between the recheck and the commit.

    `_audit` is the last call before `check_credential_expiry` in all five handlers, so
    arming there puts the clock change exactly in the gap the expiry read exists for.
    Only `concurrency.utc_now` moves: the auth dependency ran on the real clock and
    really did accept a live token.
    """
    seen = {"calls": 0}
    original = routes._audit

    def hooked(session, *args, **kwargs):
        seen["calls"] += 1
        monkeypatch.setattr(concurrency, "utc_now", lambda: utc_now() + timedelta(days=2))
        return original(session, *args, **kwargs)

    monkeypatch.setattr(routes, "_audit", hooked)
    return seen


def cookie_headers(client, username: str) -> dict[str, str]:
    return {CSRF_HEADER: cookie_login(client, username)}


def _settled(db):
    """Read the *committed* state, which is the whole claim in "stores nothing".

    The suite's `env` shares one session with the app and a refused handler leaves its
    statements open on it, so a plain re-SELECT would see a write that never committed
    (and `Session(db_engine)` autoflushes, so a pending `add()` would flush into the
    read). Rolling back first discards exactly what did not commit and keeps what did.
    """
    db.rollback()
    db.expire_all()
    return db


def password_hash_of(db, username: str) -> str:
    return _settled(db).scalar(select(User.password_hash).where(User.username == username))


def display_name_of(db, username: str) -> str:
    return _settled(db).scalar(select(User.display_name).where(User.username == username))


def user_exists(db, username: str) -> bool:
    return _settled(db).scalar(
        select(func.count(User.id)).where(User.username == username)
    ) == 1


# --------------------------------------------------------------------------- #
# The five writes, as a table. `send` returns the response; `landed` says whether
# the effect is in the database, read back after the request.
# --------------------------------------------------------------------------- #


def _writes(client, settings, db):
    target = user_id(db, "viewer2")
    target_hash = password_hash_of(db, "viewer2")
    return {
        "create_user": (
            lambda sent: client.post(
                "/api/v1/users",
                json={"username": "w5_new", "display_name": "New", "role": "viewer",
                      "temp_password": NEW_PASSWORD},
                headers=sent,
            ),
            lambda: user_exists(db, "w5_new"),
        ),
        "update_user": (
            lambda sent: client.patch(
                f"/api/v1/users/{target}", json={"display_name": "Renamed"}, headers=sent,
            ),
            lambda: display_name_of(db, "viewer2") == "Renamed",
        ),
        "reset_user_password": (
            lambda sent: client.post(
                f"/api/v1/users/{target}/reset-password",
                json={"temp_password": NEW_PASSWORD},
                headers=sent,
            ),
            lambda: password_hash_of(db, "viewer2") != target_hash,
        ),
        "delete_user": (
            lambda sent: client.delete(f"/api/v1/users/{target}", headers=sent),
            lambda: not user_exists(db, "viewer2"),
        ),
    }


WRITE_NAMES = ("create_user", "update_user", "reset_user_password", "delete_user")


# --------------------------------------------------------------------------- #
# 1. A revoked session in the window (I-A, session half).
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("write", WRITE_NAMES)
def test_an_admin_write_whose_session_is_revoked_in_the_window_is_refused(
    env, monkeypatch, write
):
    client, db, settings = env
    sent = cookie_headers(client, "admin")
    send, landed = _writes(client, settings, db)[write]
    seen = revoke_in_window(monkeypatch, db, user_id(db, "admin"))

    body = envelope(send(sent), 401)

    assert seen["calls"] == 1, "the window was never opened"
    assert body["error"]["message"] == "Invalid session"
    assert not landed(), f"{write} committed on a revoked session"


def test_change_password_whose_session_is_revoked_in_the_window_is_refused(env, monkeypatch):
    client, db, settings = env
    sent = cookie_headers(client, "admin")
    before = password_hash_of(db, "admin")
    revoke_at_recheck(monkeypatch, user_id(db, "admin"))

    body = envelope(
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            headers=sent,
        ),
        401,
    )

    assert body["error"]["message"] == "Invalid session"
    assert password_hash_of(db, "admin") == before


def test_the_platform_change_password_route_shares_the_same_guard(env, monkeypatch):
    """It calls `apply_password_change` too, so the window closes there or nowhere."""
    client, db, settings = env
    sent = cookie_headers(client, "admin")
    before = password_hash_of(db, "admin")
    revoke_at_recheck(monkeypatch, user_id(db, "admin"))

    envelope(
        client.post(
            "/api/v1/platform/auth/change-password",
            json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            headers=sent,
        ),
        401,
    )
    assert password_hash_of(db, "admin") == before


# --------------------------------------------------------------------------- #
# 2. An expired bearer token in the window (I-A, bearer half).
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("write", WRITE_NAMES)
def test_an_admin_write_whose_bearer_expires_before_the_commit_is_refused(
    env, monkeypatch, write
):
    client, db, settings = env
    send, landed = _writes(client, settings, db)[write]
    seen = expire_bearer_in_window(monkeypatch)

    body = envelope(send(headers(settings, "admin")), 401)

    assert seen["calls"] == 1, "the expiry window was never reached"
    assert body["error"]["message"] == "Invalid token"
    assert not landed(), f"{write} committed on an expired bearer token"


def test_change_password_whose_bearer_expires_before_the_commit_is_refused(env, monkeypatch):
    client, db, settings = env
    before = password_hash_of(db, "admin")
    expire_bearer_in_window(monkeypatch)

    body = envelope(
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            headers=headers(settings, "admin"),
        ),
        401,
    )
    assert body["error"]["message"] == "Invalid token"
    assert password_hash_of(db, "admin") == before


# --------------------------------------------------------------------------- #
# 3. The controls: the same writes with the credential intact still commit, and a
#    write that revokes the actor's own credential must not refuse its own effect.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("write", WRITE_NAMES)
def test_the_same_admin_write_with_a_live_credential_still_commits(env, write):
    client, db, settings = env
    send, landed = _writes(client, settings, db)[write]
    response = send(cookie_headers(client, "admin"))
    assert response.status_code in (200, 201), response.text
    assert landed(), f"{write} did not commit with a live credential"


def test_a_self_password_change_is_not_refused_by_its_own_revocation(env):
    """It revokes every session of the account — this one included — so the credential
    lock has to be taken *before* that effect or the write refuses itself."""
    client, db, settings = env
    before = password_hash_of(db, "admin")
    data = data_of(
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            headers=cookie_headers(client, "admin"),
        ),
        200,
    )
    assert data["username"] == "admin"
    assert password_hash_of(db, "admin") != before
    db.expire_all()
    live = db.scalar(
        select(func.count(AuthSession.id)).where(
            AuthSession.user_id == user_id(db, "admin"), AuthSession.revoked_at.is_(None)
        )
    )
    assert live == 0, "the session revocation is still part of the same write"


def test_an_admin_resetting_its_own_password_is_not_refused_by_its_own_effect(env):
    client, db, settings = env
    admin_id = user_id(db, "admin")
    before = password_hash_of(db, "admin")
    data_of(
        client.post(
            f"/api/v1/users/{admin_id}/reset-password",
            json={"temp_password": NEW_PASSWORD},
            headers=cookie_headers(client, "admin"),
        ),
        200,
    )
    assert password_hash_of(db, "admin") != before


def test_change_password_still_succeeds_while_must_change_password_is_set(env):
    """The one route reachable *because* the flag is set: the recheck must not gate it."""
    client, db, settings = env
    csrf = cookie_login(client, "admin")
    db.execute(update(User).where(User.username == "admin").values(must_change_password=True))
    db.commit()
    before = password_hash_of(db, "admin")

    data_of(
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            headers={CSRF_HEADER: csrf},
        ),
        200,
    )
    assert password_hash_of(db, "admin") != before
    db.expire_all()
    assert db.scalar(select(User.must_change_password).where(User.username == "admin")) is False


def test_the_other_writes_keep_the_password_change_gate(env, monkeypatch):
    """A reset of the acting admin landing in the window is the dependency's own 403,
    not a 401 and not a success."""
    client, db, settings = env
    sent = cookie_headers(client, "admin")
    original = routes._lock_user_rows

    def hooked(session, actor_id, *, target_id=None):
        session.execute(
            update(User).where(User.username == "admin").values(must_change_password=True)
        )
        session.commit()
        monkeypatch.setattr(routes, "_lock_user_rows", original)
        return original(session, actor_id, target_id=target_id)

    monkeypatch.setattr(routes, "_lock_user_rows", hooked)
    body = envelope(
        client.patch(
            f"/api/v1/users/{user_id(db, 'viewer2')}",
            json={"display_name": "Renamed"},
            headers=sent,
        ),
        403,
    )
    assert "PASSWORD_CHANGE_REQUIRED" in body["error"]["message"]
    assert display_name_of(db, "viewer2") != "Renamed"


# --------------------------------------------------------------------------- #
# 4. Structural guarantees: every write states its credential, and `delete_user`
#    rechecks on every attempt.
# --------------------------------------------------------------------------- #


def test_every_admin_user_write_recheck_runs_before_its_commit():
    """Read out of the source, so a new write cannot be added without the guard."""
    for name in ("create_user", "update_user", "reset_user_password", "_delete_user_locked",
                 "apply_password_change"):
        source = inspect.getsource(getattr(routes, name))
        assert "_recheck_acting_credential" in source, name
        assert "check_credential_expiry" in source, name
        assert source.index("check_credential_expiry") < source.index("db.commit()"), name
        assert source.index("_recheck_acting_credential") < source.index("db.commit()"), name


def test_apply_password_change_requires_its_credential():
    """Keyword-only with no default: neither route can omit it and the two cannot drift."""
    parameter = inspect.signature(routes.apply_password_change).parameters["credential"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty


def test_delete_user_rechecks_on_every_attempt(env, monkeypatch):
    """A retry re-runs the body without re-running the auth dependency."""
    client, db, settings = env
    attempts = {"n": 0}
    original = routes._recheck_acting_credential

    def counted(session, credential, *, require_admin_role, gate_password=True):
        attempts["n"] += 1
        return original(
            session, credential, require_admin_role=require_admin_role, gate_password=gate_password
        )

    monkeypatch.setattr(routes, "_recheck_acting_credential", counted)

    calls = {"n": 0}
    real_membership = routes.delivery_cleanup.membership_project_ids

    def flaky(session, uid):
        calls["n"] += 1
        # Second call of the first attempt: a membership "appeared", which is the
        # MembershipSetChanged retry. The next attempt sees the real set.
        if calls["n"] == 2:
            return (*real_membership(session, uid), 999_999)
        return real_membership(session, uid)

    monkeypatch.setattr(routes.delivery_cleanup, "membership_project_ids", flaky)

    data_of(client.delete(f"/api/v1/users/{user_id(db, 'viewer2')}", headers=cookie_headers(client, "admin")), 200)
    assert attempts["n"] == 1, "the first attempt rolled back before reaching the recheck"
    assert calls["n"] >= 3, "the retry never happened"


def test_the_acting_admin_row_is_never_locked_for_update(env):
    """The deadlock fix, as a property of the lock helper rather than of one path.

    `FOR UPDATE` on the actor's row is the only mode that conflicts with the
    `FOR KEY SHARE` a concurrent delivery write takes through
    `delivery_projects.created_by_user_id`; `FOR SHARE` does not.
    """
    _, db, _ = env
    taken: list[tuple[tuple[int, ...], str]] = []
    original = concurrency.lock_users

    def record(session, user_ids, *, mode="share"):
        taken.append((tuple(sorted(set(int(i) for i in user_ids))), mode))
        return original(session, user_ids, mode=mode)

    routes.lock_users = record
    try:
        admin_id, target = user_id(db, "admin"), user_id(db, "viewer2")
        routes._lock_user_rows(db, admin_id, target_id=target)
        assert (admin_id,) in [ids for ids, _ in taken]
        for ids, mode in taken:
            if ids == (admin_id,):
                assert mode == "share", "the acting admin's row is back on FOR UPDATE"
            if ids == (target,):
                assert mode == "update"
        # Ascending id is the lock order.
        assert [ids[0] for ids, _ in taken] == sorted(ids[0] for ids, _ in taken)
    finally:
        routes.lock_users = original
        db.rollback()


# --------------------------------------------------------------------------- #
# 5. The PG17 deadlock between `delete_user` and a delivery write by the account
#    being deleted (`auth/logs/pg.log:2038`). PostgreSQL only: one in-process SQLite
#    engine-wide write lock cannot express two transactions waiting on different rows.
# --------------------------------------------------------------------------- #


def _deadlocks(factory) -> int:
    with factory() as session:
        return session.scalar(
            text("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()")
        )


@requires_pg
def test_delete_user_does_not_deadlock_with_a_delivery_write_by_its_target(
    file_env, monkeypatch
):
    """The recorded cycle, forced.

    The delivery write holds its actor's `users` row `FOR SHARE` (position 1) and then
    needs a foreign-key `FOR KEY SHARE` on the *project creator's* row to touch
    `delivery_projects`. `delete_user` locks `{admin, target}` ascending. With the admin
    row held `FOR UPDATE` the two waits closed a cycle; with it held `FOR SHARE` the
    foreign-key lock is granted, the delivery write commits, and the delete proceeds.
    """
    client, factory, settings = file_env
    with factory() as db:
        admin_id, target = user_id(db, "admin"), user_id(db, "manager2")
    project = make_project(client, settings, slug="deadlock")  # created_by = admin
    add_member(client, settings, project["id"], target, kind="manager", actor="admin")

    held = threading.Event()
    release = threading.Event()
    original_lock_project = concurrency.lock_project

    def pause_between_users_and_project(session, project_id, *, missing_ok=False):
        """After position 1 (users FOR SHARE), before the first `delivery_projects` write —
        which is the statement that needs the creator's foreign-key lock."""
        if not held.is_set():
            held.set()
            release.wait(timeout=25)
        return original_lock_project(session, project_id, missing_ok=missing_ok)

    monkeypatch.setattr(concurrency, "lock_project", pause_between_users_and_project)

    attempts = {"n": 0}
    original_attempt = routes._delete_user_locked

    def counted(*args, **kwargs):
        attempts["n"] += 1
        return original_attempt(*args, **kwargs)

    monkeypatch.setattr(routes, "_delete_user_locked", counted)

    before = _deadlocks(factory)
    out: dict[str, int] = {}

    def delivery_write():
        response = client.patch(
            f"{PREFIX}/{project['id']}",
            json={"name": "Renamed by the account being deleted"},
            headers=headers(settings, "manager2", key="deadlock-write", if_match=project["version"]),
        )
        out["write"] = response.status_code

    def admin_delete():
        response = client.delete(f"/api/v1/users/{target}", headers=headers(settings, "admin"))
        out["delete"] = response.status_code

    writer = threading.Thread(target=delivery_write, name="delivery-write")
    writer.start()
    assert held.wait(timeout=25), "the delivery write never reached position 1"

    deleter = threading.Thread(target=admin_delete, name="delete-user")
    deleter.start()
    # The delete is now blocked on the target's row, which the delivery write holds
    # FOR SHARE. Nothing has answered yet: that is the cycle's first edge.
    deleter.join(timeout=1.0)
    assert out == {}, f"a request finished before the window closed: {out}"

    release.set()
    writer.join(timeout=30)
    deleter.join(timeout=30)
    assert not writer.is_alive() and not deleter.is_alive(), "a request never returned"

    # Every criterion is evaluated and reported together: the pre-fix cycle can be
    # resolved against either side, so stopping at the first breach hides half of it.
    after = _deadlocks(factory)
    breaches = []
    if after != before:
        breaches.append(f"PostgreSQL reported {after - before} deadlock(s)")
    if attempts["n"] != 1:
        breaches.append(f"delete_user used the contention retry ({attempts['n']} attempts)")
    if out.get("write") != 200:
        breaches.append(f"the delivery write answered {out.get('write')}, not 200")
    # The delete is refused only when the account it deletes now holds delivery history
    # (the write that just committed); what matters is that it is not a deadlock retry.
    if out.get("delete") not in (200, 409):
        breaches.append(f"delete_user answered {out.get('delete')}")
    assert not breaches, f"{breaches} (deadlocks {before} -> {after}, responses {out})"


# --------------------------------------------------------------------------- #
# 6. `offset` carries an upper bound on every platform read (m-B).
# --------------------------------------------------------------------------- #


def _platform_offsets(client) -> list[tuple[str, dict]]:
    document = client.get("/openapi.json").json()
    found = []
    for path, operations in document["paths"].items():
        if "/api/v1/platform/" not in path:
            continue
        for method, operation in operations.items():
            if not isinstance(operation, dict):
                continue
            for parameter in operation.get("parameters", ()) or ():
                if parameter.get("name") == "offset" and parameter.get("in") == "query":
                    found.append((f"{method.upper()} {path}", parameter["schema"]))
    return found


def test_every_platform_offset_parameter_is_bounded(env):
    """Derived from the document, not from a list: a new paginated read is covered."""
    client, _, _ = env
    offsets = _platform_offsets(client)
    assert len(offsets) >= 5, offsets
    for label, schema in offsets:
        assert schema.get("minimum") == 0, label
        assert schema.get("maximum") == MAX_PLATFORM_OFFSET, label


def test_an_offset_past_the_bound_is_a_422_on_both_engines(env):
    client, db, settings = env
    for label, _ in _platform_offsets(client):
        method, path = label.split(" ", 1)
        assert method == "GET", label
        # Concrete ids for the templated segments; the 422 must beat every lookup.
        concrete = path.replace("{project_id}", "1").replace("{task_id}", "1")
        response = client.get(
            concrete,
            params={"offset": str(2**63)},
            headers=headers(settings, "admin"),
        )
        assert response.status_code == 422, f"{label} -> {response.status_code}"
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR", body
        errors = body["error"]["details"]["errors"]
        assert [item["loc"] for item in errors] == [["query", "offset"]], body
        # The 422 keeps only type/loc/msg — pydantic's `input`/`ctx`/`url` are stripped,
        # so the refused value is never echoed back.
        assert all(set(item) == {"type", "loc", "msg"} for item in errors), body
        assert errors[0]["type"] == "less_than_equal"


def test_the_largest_allowed_offset_is_still_accepted(env):
    client, db, settings = env
    response = client.get(
        f"{PREFIX}", params={"offset": str(MAX_PLATFORM_OFFSET)}, headers=headers(settings, "admin"),
    )
    assert response.status_code == 200, response.text
    assert data_of(response, 200)["items"] == []


# --------------------------------------------------------------------------- #
# 7. The acting *account* is revalidated under the user lock too (r1 review).
#
#    The credential recheck is not enough on its own: `recheck_credential` returns
#    early for a missing account (the delivery lane answers that with its generic 404)
#    and knows nothing about roles, so before this the four `/users` writes and both
#    change-password routes answered 200 and committed for a demoted, disabled or
#    deleted actor. The statuses are `delete_user`'s own: 401 `Account is disabled`
#    for gone-or-deactivated, 403 `Admin access required` for demoted.
# --------------------------------------------------------------------------- #


def demote_actor(db, username: str):
    def effect(session):
        session.execute(update(User).where(User.username == username).values(role="viewer"))
    return effect


def disable_actor(db, username: str):
    def effect(session):
        session.execute(update(User).where(User.username == username).values(active=False))
    return effect


def delete_actor(db, username: str):
    def effect(session):
        session.execute(User.__table__.delete().where(User.username == username))
    return effect


#: `(label, effect builder, expected status, expected message)`. Deleted and disabled
#: are one refusal by design — telling them apart would be a disclosure channel.
ACTOR_FATES = (
    ("demoted", demote_actor, 403, "Admin access required"),
    ("disabled", disable_actor, 401, "Account is disabled"),
    ("deleted", delete_actor, 401, "Account is disabled"),
)


def change_actor_in_window(monkeypatch, db, effect) -> dict:
    """Apply `effect` to the acting account inside the handler, before its revalidation.

    Same window and same mechanics as `revoke_in_window`: `_lock_user_rows` is the first
    statement of the write transaction, so nothing of the handler's own is pending and
    the commit is faithful to a concurrent admin write.
    """
    seen = {"calls": 0}
    original = routes._lock_user_rows

    def hooked(session, actor_id, *, target_id=None):
        seen["calls"] += 1
        if seen["calls"] == 1:
            effect(session)
            session.commit()
        return original(session, actor_id, target_id=target_id)

    monkeypatch.setattr(routes, "_lock_user_rows", hooked)
    return seen


@pytest.mark.parametrize("write", WRITE_NAMES)
@pytest.mark.parametrize("fate,build,expected,message", ACTOR_FATES, ids=[f[0] for f in ACTOR_FATES])
def test_an_admin_write_is_refused_when_the_actor_loses_authority_in_the_window(
    env, monkeypatch, write, fate, build, expected, message
):
    client, db, settings = env
    send, landed = _writes(client, settings, db)[write]
    seen = change_actor_in_window(monkeypatch, db, build(db, "admin"))

    body = envelope(send(cookie_headers(client, "admin")), expected)

    assert seen["calls"] == 1, "the window was never opened"
    assert body["error"]["message"] == message
    assert not landed(), f"{write} committed for a {fate} actor"


@pytest.mark.parametrize("fate,build,expected,message", ACTOR_FATES, ids=[f[0] for f in ACTOR_FATES])
def test_change_password_is_refused_when_the_actor_loses_its_account_in_the_window(
    env, monkeypatch, fate, build, expected, message
):
    """`change-password` keeps the `must_change_password` exception but not this one —
    except the **role**, which it never required: a demoted actor may still change its
    own password, so that arm expects success."""
    client, db, settings = env
    sent = cookie_headers(client, "admin")
    before = password_hash_of(db, "admin")
    original = routes._recheck_acting_credential
    seen = {"calls": 0}

    def hooked(session, credential, *, require_admin_role, gate_password=True):
        seen["calls"] += 1
        if seen["calls"] == 1:
            build(db, "admin")(session)
            session.commit()
        return original(
            session, credential, require_admin_role=require_admin_role, gate_password=gate_password
        )

    monkeypatch.setattr(routes, "_recheck_acting_credential", hooked)
    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        headers=sent,
    )
    assert seen["calls"] == 1

    if fate == "demoted":
        # A password self-change is not an admin write; `require_admin_role=False`.
        assert response.status_code == 200, response.text
        assert password_hash_of(db, "admin") != before
    elif fate == "deleted":
        # No hash left to compare: the claim is that the write neither resurrected the
        # row nor committed anything of its own alongside the deletion.
        assert envelope(response, expected)["error"]["message"] == message
        assert not user_exists(db, "admin")
    else:
        assert envelope(response, expected)["error"]["message"] == message
        assert password_hash_of(db, "admin") == before


def test_every_user_write_states_whether_it_needs_the_admin_role():
    """`require_admin_role` has no default, so the choice is visible at each call site
    and a new write cannot inherit the wrong one."""
    parameter = inspect.signature(routes._recheck_acting_credential).parameters["require_admin_role"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty
    for name in ("create_user", "update_user", "reset_user_password", "_delete_user_locked"):
        assert "require_admin_role=True" in inspect.getsource(getattr(routes, name)), name
    assert "require_admin_role=False" in inspect.getsource(routes.apply_password_change)
    # And the account revalidation is what carries the two refusals.
    revalidate = inspect.getsource(routes._revalidate_acting_account)
    assert "Account is disabled" in revalidate and "Admin access required" in revalidate
    assert "_revalidate_acting_account" in inspect.getsource(routes._recheck_acting_credential)


def test_the_acting_account_revalidation_runs_before_the_target_checks_in_delete_user():
    """Authority decides before anything about the target does — including the 404."""
    source = inspect.getsource(routes._delete_user_locked)
    assert source.index("_revalidate_acting_account") < source.index('detail="user not found"')


# --------------------------------------------------------------------------- #
# 8. A write that later updates the actor's own row must not hold it FOR SHARE and
#    then upgrade — an admin updating or resetting their own account.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("write", ["update_user", "reset_user_password"])
def test_a_self_targeted_write_takes_one_exclusive_lock_not_a_share_then_upgrade(env, write):
    """`FOR SHARE` on a row this transaction is about to `UPDATE` is a lock upgrade, and
    two such transactions deadlock. `_lock_user_rows` collapses the self case to the one
    `FOR UPDATE` the write actually needs; the cross-actor case keeps `FOR SHARE` on the
    actor, which is never updated by these writes."""
    client, db, settings = env
    admin_id = user_id(db, "admin")
    seen: list[tuple[tuple[int, ...], str]] = []
    original = concurrency.lock_users

    def record(session, user_ids, *, mode="share"):
        seen.append((tuple(sorted(int(i) for i in user_ids)), mode))
        return original(session, user_ids, mode=mode)

    routes.lock_users = record
    try:
        if write == "update_user":
            response = client.patch(
                f"/api/v1/users/{admin_id}",
                json={"display_name": "Renamed Self"},
                headers=cookie_headers(client, "admin"),
            )
        else:
            response = client.post(
                f"/api/v1/users/{admin_id}/reset-password",
                json={"temp_password": NEW_PASSWORD},
                headers=cookie_headers(client, "admin"),
            )
    finally:
        routes.lock_users = original

    assert response.status_code == 200, response.text
    assert seen == [((admin_id,), "update")], seen


@requires_pg
def test_a_self_targeted_write_does_not_deadlock_on_postgresql(file_env):
    """The same claim against the server that actually has row locks."""
    client, factory, settings = file_env
    with factory() as db:
        admin_id = user_id(db, "admin")
    before = _deadlocks(factory)

    renamed = client.patch(
        f"/api/v1/users/{admin_id}",
        json={"display_name": "Renamed Self"},
        headers=headers(settings, "admin"),
    )
    assert renamed.status_code == 200, renamed.text
    reset = client.post(
        f"/api/v1/users/{admin_id}/reset-password",
        json={"temp_password": NEW_PASSWORD},
        headers=headers(settings, "admin"),
    )
    assert reset.status_code == 200, reset.text
    assert _deadlocks(factory) == before


# --------------------------------------------------------------------------- #
# 9. The compare-and-swap in `apply_password_change`, which the W4 carry-forward race
#    test used to reach before the credential recheck started refusing one step earlier.
# --------------------------------------------------------------------------- #


def test_a_reset_landing_between_the_recheck_and_the_write_loses_at_the_compare_and_swap(
    env, monkeypatch
):
    """`UPDATE users SET password_hash=:new WHERE id=:id AND password_hash=:previous`.

    The recheck now catches a reset that commits before it, so the only way to reach the
    CAS with a moved hash is to land the reset *after* it — the window between that read
    and the write, which the CAS exists for and no lock closes on SQLite (`FOR UPDATE`
    compiles away). The refusal is the same 401, and the reset's password survives.
    """
    client, db, settings = env
    rotated = "$2b$12$syntheticrotatedhashsyntheticrotatedhashsyntheticrotatedhash"
    original = routes._recheck_acting_credential
    reached = {"cas": 0}

    def reset_after_the_recheck(session, credential, *, require_admin_role, gate_password=True):
        result = original(
            session, credential, require_admin_role=require_admin_role, gate_password=gate_password
        )
        # Strictly after the recheck returned, so the recheck itself saw a live
        # credential and the CAS is the only guard left.
        session.execute(update(User).where(User.username == "admin").values(password_hash=rotated))
        session.commit()
        reached["cas"] += 1
        return result

    monkeypatch.setattr(routes, "_recheck_acting_credential", reset_after_the_recheck)
    body = envelope(
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            headers=cookie_headers(client, "admin"),
        ),
        401,
    )
    assert reached["cas"] == 1, "the window was never opened"
    assert body["error"]["message"] == "Invalid token", body
    # The admin reset's hash is still in place: the self-change did not reinstate the
    # password it was retiring.
    assert password_hash_of(db, "admin") == rotated


def test_the_compare_and_swap_predicate_is_still_in_the_password_write():
    """Structural, so the CAS cannot be replaced by a blind ORM write now that the
    recheck catches the common case one step earlier."""
    source = inspect.getsource(routes.apply_password_change)
    assert "User.password_hash == previous_hash" in source, source
    assert "result.rowcount != 1" in source
