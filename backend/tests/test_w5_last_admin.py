"""W5 QA carry-forwards on the **last-admin race and three neighbouring refusals**.

Four findings from the W5 admin-write gate are regressed here.

1. **The last active admin can be raced away on PostgreSQL (I-2).** A *self*-demotion
   or self-disable locks only the actor's own row, while the last-admin guard reads the
   aggregate `_active_admin_count`, which no row lock holds still — so two admins
   retiring themselves at the same moment hold disjoint rows, both count 2, and both
   commit. The measured result was **0 active admins and no account left that can reach
   `PATCH /users/{id}`**. The fix takes `_lock_user_removals`, the advisory lock
   `delete_user` already used, in `update_user` too whenever the payload could remove an
   admin — so the second transaction reads the count after the first committed and gets
   the 409 that already existed. The same-actor races below hold the window open by
   parking every transaction at a barrier in `_lock_user_rows`, which is the first
   statement of the write transaction on **both** the pre-fix and post-fix code: pre-fix
   they are released together and both commit; post-fix only the advisory-lock winner
   ever arrives and the barrier simply times out. The three-lane race, where one lane's
   row is uncontended and so would otherwise commit first by luck, instead *parks* that
   lane after its aggregate read and releases it last, which is the one order the defect
   shows in.

2. **`create_user` could commit after its credential expired (I-1).** Production
   sessions are `autoflush=False`, so the INSERT's first arrival at the server was inside
   `commit()` — after the last expiry read. An uncommitted insert of the same username in
   another transaction makes that arrival wait on the unique index, and the credential
   died during the wait. The fix flushes before `check_credential_expiry`.

3. **A refused change-password charged the login budget (M-3).** Every 401 out of
   `apply_password_change` is a recheck refusal — revoked, expired, retired or a lost
   compare-and-swap — and spending a shared per-IP login slot on one let a concurrent
   reset/logout storm lock a whole NAT address out of signing in.

4. **`touch_session` answered a bare 500 (M-1).** It runs on every cookie-authenticated
   request; when `delete_user` removed the account's session rows in the window, the ORM
   `UPDATE` matched 0 rows and the `StaleDataError` escaped with no envelope at all.

Synthetic data only. Every cross-connection and cross-thread wait is bounded, and a
dedicated test re-reads this file's own source to keep it that way.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import sqlite3
import threading
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from backend.app import auth, ratelimit, routes
from backend.app.config import get_settings
from backend.app.db import Base, get_db, utc_now
from backend.app.main import create_app
from backend.app.models import AuthSession, User
from backend.app.platform import sessions as platform_sessions
from backend.app.platform.delivery import concurrency
from backend.app.platform.sessions import CSRF_HEADER
from backend.tests._pg_helper import requires_pg
from backend.tests._w4_helpers import (
    _settings as w4_settings,
    env as env,
    envelope,
    file_env as file_env,
    headers,
    seed_accounts,
    user_id,
)
from backend.tests.conftest import COOKIE_PASSWORD, cookie_login

NEW_PASSWORD = "SyntheticW5LastAdmin!1"
CHANGE_PASSWORD = "/api/v1/platform/auth/change-password"
LOGIN = "/api/v1/platform/auth/login"

#: How long one transaction waits for the others to reach the same point, in seconds.
#: Bounded and short on purpose: once the write is serialized the other arrivals never
#: come, and that wait is paid once per race.
GATE_SECONDS = 1.0

#: Bound on every second-connection wait, in seconds. The competitor is expected to lose.
BUSY_TIMEOUT = 0.25

#: Bound on "is the request blocked yet?" polling, in seconds.
BLOCK_TIMEOUT = 20.0

#: How long a deliberately parked request may stay parked, in seconds. The test releases
#: it itself; this is only the backstop that keeps a broken hook from hanging the suite.
PARK_SECONDS = 20.0
#: The head start each later lane is given before the parked one is released, in seconds.
#: Enough for the pre-fix code to commit, and expected to expire unused once the write is
#: serialized, so it is paid at most twice per race.
HEAD_START_SECONDS = 2.0
#: Bound on the final join of every lane, in seconds. Once the hold is released they all
#: have to finish; this is what turns "still parked" into a failure instead of a hang.
JOIN_SECONDS = 30.0


# --------------------------------------------------------------------------- #
# Shared readers.
# --------------------------------------------------------------------------- #


def active_admins(factory) -> int:
    with factory() as db:
        return db.scalar(
            select(func.count(User.id)).where(User.role == "admin", User.active.is_(True))
        )


def deadlocks(factory) -> int:
    with factory() as db:
        return db.scalar(
            text("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()")
        )


def promote(factory, username: str) -> None:
    with factory() as db:
        db.execute(update(User).where(User.username == username).values(role="admin", active=True))
        db.commit()


def gate_at_the_user_lock(monkeypatch, parties: int) -> dict:
    """Park every racing transaction at a barrier inside `_lock_user_rows`.

    That call is the first statement of the write transaction in `update_user`,
    `reset_user_password` and `_delete_user_locked` alike, on the pre-fix code as well as
    the post-fix code — which is what makes the same harness read both. Pre-fix the
    parties are released together, each takes its own disjoint row lock and each reads
    the admin aggregate against a snapshot the other is about to invalidate. Post-fix
    only the advisory-lock winner ever arrives, the barrier times out, and the next
    arrival finds it already broken and carries straight on.

    `BrokenBarrierError` is therefore the *expected* outcome of the fix, not a failure.
    Whether the parties were ever inside together is recorded for the failure message
    rather than asserted, so a different valid fix does not fail these tests.
    """
    gate = threading.Barrier(parties)
    state: dict = {"gate": gate, "arrived": 0, "together": False}
    seen: set[int] = set()
    guard = threading.Lock()
    original = routes._lock_user_rows

    def hooked(session, actor_id, *, target_id=None):
        with guard:
            first = threading.get_ident() not in seen
            seen.add(threading.get_ident())
            if first:
                state["arrived"] += 1
        if first:
            # One wait per request, not per attempt: `delete_user` retries its whole
            # body, and a second wait would be a window that no real client opens.
            try:
                gate.wait(timeout=GATE_SECONDS)
                state["together"] = True
            except threading.BrokenBarrierError:
                pass
        return original(session, actor_id, target_id=target_id)

    monkeypatch.setattr(routes, "_lock_user_rows", hooked)
    return state


def run_race(calls: list, state: dict) -> tuple[dict, list[str]]:
    """Start one thread per call, join them all under a bound, never leave one parked.

    Returns the per-call `(status, body)` map and the names of any thread still running,
    which is the "no deadlock" half of every race below.
    """
    out: dict = {}

    def wrap(tag, call):
        def run() -> None:
            response = call()
            out[tag] = (response.status_code, response.text[:200])

        return run

    threads = [
        threading.Thread(target=wrap(tag, call), name=f"race-{tag}", daemon=True)
        for tag, call in calls
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    finally:
        # Nothing may stay parked on the barrier if an assertion fails above.
        state["gate"].abort()
    return out, [thread.name for thread in threads if thread.is_alive()]


def race_breaches(alive: list[str], before: int, after: int) -> list[str]:
    breaches = []
    if alive:
        breaches.append(f"a request never returned: {alive}")
    if after != before:
        breaches.append(f"PostgreSQL reported {after - before} deadlock(s)")
    return breaches


# --------------------------------------------------------------------------- #
# 1. The last-admin race (I-2). PostgreSQL only: one in-process SQLite engine-wide
#    write lock cannot express two transactions holding disjoint rows.
# --------------------------------------------------------------------------- #


@requires_pg
@pytest.mark.parametrize(
    "payload", [{"role": "viewer"}, {"active": False}], ids=["self-demote", "self-disable"]
)
def test_two_admins_retiring_themselves_at_once_leave_one_active_admin(
    file_env, monkeypatch, payload
):
    """Exactly one success, one 409, and an admin still standing."""
    client, factory, settings = file_env
    with factory() as db:
        ids = {name: user_id(db, name) for name in ("admin", "admin2")}
    assert active_admins(factory) == 2

    state = gate_at_the_user_lock(monkeypatch, 2)
    before = deadlocks(factory)
    out, alive = run_race(
        [
            (
                name,
                (
                    lambda n=name: client.patch(
                        f"/api/v1/users/{ids[n]}", json=payload, headers=headers(settings, n)
                    )
                ),
            )
            for name in ("admin", "admin2")
        ],
        state,
    )
    after = deadlocks(factory)

    codes = sorted(status for status, _ in out.values())
    remaining = active_admins(factory)
    breaches = race_breaches(alive, before, after)
    if codes != [200, 409]:
        breaches.append(f"expected one 200 and one 409, got {codes}")
    if remaining != 1:
        breaches.append(f"{remaining} active admin(s) remain, expected 1")
    assert not breaches, f"{breaches} (responses {out}, both inside at once: {state['together']})"


@requires_pg
def test_three_admins_retiring_themselves_at_once_leave_one_active_admin(file_env, monkeypatch):
    """Not a two-party artefact: three disjoint rows, and the floor still holds.

    The serialized outcome is two successes and one 409 — the third transaction is the
    only one that finds a single admin left — so this asserts the *floor*, which is the
    invariant, rather than a success count that depends on how many admins started.
    """
    client, factory, settings = file_env
    promote(factory, "manager")
    trio = ("admin", "admin2", "manager")
    with factory() as db:
        ids = {name: user_id(db, name) for name in trio}
    assert active_admins(factory) == 3

    state = gate_at_the_user_lock(monkeypatch, 3)
    before = deadlocks(factory)
    out, alive = run_race(
        [
            (
                name,
                (
                    lambda n=name: client.patch(
                        f"/api/v1/users/{ids[n]}",
                        json={"role": "viewer"},
                        headers=headers(settings, n),
                    )
                ),
            )
            for name in trio
        ],
        state,
    )
    after = deadlocks(factory)

    codes = sorted(status for status, _ in out.values())
    remaining = active_admins(factory)
    breaches = race_breaches(alive, before, after)
    if codes != [200, 200, 409]:
        breaches.append(f"expected two 200s and one 409, got {codes}")
    if remaining != 1:
        breaches.append(f"{remaining} active admin(s) remain, expected 1")
    assert not breaches, f"{breaches} (responses {out}, all inside at once: {state['together']})"


def park_after_the_admin_count_read(monkeypatch, path: str) -> dict:
    """Park the request for `path` immediately after its `_active_admin_count` read.

    Releasing three lanes from one barrier and letting the scheduler finish them in
    whatever order it likes does not reproduce the defect: the lane whose row nobody
    contends almost always commits *first*, after which the remaining two read the
    aggregate serially and the floor holds by accident. The hazard needs the opposite
    order — the lane that read `3` has to be the **last** to commit — so it is forced
    here rather than hoped for.

    The hook has to tell the lanes apart, and it cannot do that from the thread that
    called `client.patch`: FastAPI runs a sync endpoint in its own worker thread, so the
    caller's thread name is not the route body's. `request_credential` is the first thing
    every one of these routes calls and it *does* run on the worker thread, so the
    request path is stashed there, in a thread-local the hook then reads. Keying on the
    path rather than on a header keeps the requests the production client would send.

    Returns the handles: `held` is set once that lane is parked, `release` lets it go,
    and `order` records each lane's arrival for the failure message.
    """
    held = threading.Event()
    release = threading.Event()
    lane = threading.local()
    order: list[str] = []
    guard = threading.Lock()
    original_count = routes._active_admin_count
    original_credential = routes.request_credential

    def credential(request):
        lane.path = request.url.path
        return original_credential(request)

    def hooked(db):
        count = original_count(db)
        parked = getattr(lane, "path", None) == path
        with guard:
            order.append(f"{getattr(lane, 'path', '?')}{' (parked)' if parked else ''}")
        if parked:
            held.set()
            # Bounded: on the fixed code this lane holds the advisory lock and the test
            # releases it, but a hook that could wait forever is a suite that hangs.
            release.wait(timeout=PARK_SECONDS)
        return count

    monkeypatch.setattr(routes, "request_credential", credential)
    monkeypatch.setattr(routes, "_active_admin_count", hooked)
    return {"held": held, "release": release, "order": order}


@requires_pg
def test_a_delete_racing_two_other_admins_demoting_themselves_leaves_one(file_env, monkeypatch):
    """Three admins, three removals that together cover all three — and one must lose.

    `admin2` deletes `admin3` while the two admins that would be left — `admin` and
    `admin2` itself — retire themselves. Nothing here is self-targeted twice over: the
    delete and `admin`'s demotion are issued by **different** admins, which matters,
    because `_lock_user_rows` locks the acting admin's own row and so serializes two
    lanes acting as the same admin all by itself. Unserialized, all three read three
    active admins, all three see a survivor that another lane is about to remove, and the
    floor reaches **zero** with no account left that could reach this route to undo it.

    The order is forced, because the defect only shows in one of them. `admin`'s
    self-demotion — the lane whose row nobody else touches — is parked right after it
    reads the aggregate as 3. The delete runs, then `admin2`'s self-demotion, each given
    a bounded head start; only then is the parked lane released, so it commits *last*,
    against a count that two commits have already invalidated. Pre-fix nothing stops it:
    the delete removes one admin, `admin2` retires itself against the count the delete
    left, and the released lane retires `admin` against its stale 3 — **zero** active
    admins. Post-fix `_lock_user_removals` is taken ahead of every row lock, so the
    parked lane holds the advisory lock, the other two are still queued behind it when
    their head starts expire, and they run after it in whatever order the lock grants.

    Serialized on the one key the outcome is always two successes and one coded refusal,
    whichever order the three arrive in: the third removal either finds a single admin
    left (**409**) or finds that its own actor has just been demoted (**403**). The
    assertion is the floor, which is the invariant, plus "exactly one lane lost".
    """
    client, factory, settings = file_env
    promote(factory, "manager")
    with factory() as db:
        ids = {name: user_id(db, name) for name in ("admin", "admin2", "manager")}
    assert active_admins(factory) == 3

    park = park_after_the_admin_count_read(monkeypatch, f"/api/v1/users/{ids['admin']}")
    out: dict = {}

    def lane(tag, call):
        def run() -> None:
            response = call()
            out[tag] = (response.status_code, response.text[:200])

        return threading.Thread(target=run, name=f"race-{tag}", daemon=True)

    parked = lane(
        "admin-self-demotes",
        lambda: client.patch(
            f"/api/v1/users/{ids['admin']}",
            json={"role": "viewer"},
            headers=headers(settings, "admin"),
        ),
    )
    deleting = lane(
        "admin2-deletes-manager",
        lambda: client.delete(
            f"/api/v1/users/{ids['manager']}", headers=headers(settings, "admin2")
        ),
    )
    demoting = lane(
        "admin2-self-demotes",
        lambda: client.patch(
            f"/api/v1/users/{ids['admin2']}",
            json={"role": "viewer"},
            headers=headers(settings, "admin2"),
        ),
    )

    before = deadlocks(factory)
    threads = [parked, deleting, demoting]
    try:
        parked.start()
        assert park["held"].wait(timeout=PARK_SECONDS), (
            "the self-demotion never reached its admin-count read"
        )
        # A head start each, in this order, and a join rather than a sleep so the pre-fix
        # code really does commit both before the parked lane is let go. Post-fix both are
        # queued behind the advisory lock and these two waits simply expire — joining them
        # without a bound would deadlock the test against its own hold.
        for thread in (deleting, demoting):
            thread.start()
            thread.join(timeout=HEAD_START_SECONDS)
    finally:
        # Nothing may stay parked, whatever happened above.
        park["release"].set()
    for thread in threads:
        thread.join(timeout=JOIN_SECONDS)
    alive = [thread.name for thread in threads if thread.is_alive()]
    after = deadlocks(factory)

    codes = sorted(status for status, _ in out.values())
    remaining = active_admins(factory)
    breaches = race_breaches(alive, before, after)
    if codes.count(200) != 2:
        breaches.append(f"expected exactly two successes, got {codes}")
    refusals = [code for code in codes if code != 200]
    if any(code not in (403, 409) for code in refusals):
        breaches.append(f"a lane answered something other than a coded refusal: {refusals}")
    if remaining != 1:
        breaches.append(f"{remaining} active admin(s) remain, expected 1")
    assert not breaches, f"{breaches} (responses {out}, arrivals {park['order']})"


def test_every_write_that_reads_the_admin_floor_is_serialized_on_one_key():
    """Structural, so a new last-admin check cannot be added without the lock.

    `_active_admin_count` is the aggregate no row lock can hold still, so every function
    that reads it has to take `_lock_user_removals` first. Derived from the source rather
    than listed, so a third caller fails this test instead of shipping unserialized.
    """
    tree = ast.parse(pathlib.Path(inspect.getfile(routes)).read_text())
    readers: dict[str, ast.FunctionDef] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        calls = {
            child.func.id
            for child in ast.walk(node)
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
        }
        if "_active_admin_count" in calls:
            readers[node.name] = node
    assert set(readers) == {"update_user", "_delete_user_locked"}, sorted(readers)
    for name, node in readers.items():
        body = ast.get_source_segment(pathlib.Path(inspect.getfile(routes)).read_text(), node)
        assert "_lock_user_removals(db)" in body, name
        assert body.index("_lock_user_removals(db)") < body.index("_lock_user_rows("), name

    advisory = inspect.getsource(routes._lock_user_removals)
    assert "pg_advisory_xact_lock" in advisory, advisory
    assert 'dialect.name != "postgresql"' in advisory, advisory
    # Transaction-scoped: released by the commit *and* by the rollback the delete retry
    # does. A session-scoped lock would leak across attempts.
    assert "pg_advisory_lock(" not in advisory, advisory
    # One key for both lanes, which is the whole point of sharing the helper.
    assert inspect.getsource(routes.update_user).count("_lock_user_removals(db)") == 1
    assert inspect.getsource(routes._delete_user_locked).count("_lock_user_removals(db)") == 1


def test_only_update_user_can_retire_an_active_admin():
    """The audit behind "check whether any other code path can remove an active admin".

    `role` and `active` are the two columns the floor is counted on. Every assignment to
    either, anywhere under `backend/app`, is collected here and has to sit in a named
    allowlist — so a new writer of those columns is a failing test rather than a silent
    second route into the same race.
    """
    app_root = pathlib.Path(inspect.getfile(routes)).parent
    writers: set[str] = set()
    for path in sorted(app_root.glob("**/*.py")):
        if path.name == "models.py":  # the column definitions themselves
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for child in ast.walk(node):
                targets = []
                if isinstance(child, ast.Assign):
                    targets = child.targets
                elif isinstance(child, ast.AugAssign):
                    targets = [child.target]
                for target in targets:
                    if isinstance(target, ast.Attribute) and target.attr in ("role", "active"):
                        writers.add(f"{path.relative_to(app_root)}::{node.name}")
    assert writers == {
        # The one admin write that can demote or disable an account.
        "routes.py::update_user",
        # A project *topic*'s own `active` flag; nothing to do with accounts.
        "services.py::update_project",
    }, sorted(writers)


# --------------------------------------------------------------------------- #
# 2. `create_user` must wait on a duplicate INSERT before it reads the clock (I-1).
# --------------------------------------------------------------------------- #


def wait_until_blocked(factory, deadline: float) -> bool:
    """True once a backend on this database is waiting on a lock for an `INSERT`.

    This is the direct observation the QA probe made with `pg_stat_activity`: the
    handler's own INSERT is parked on the other transaction's uncommitted row. Bounded,
    so a request that never blocks fails the test instead of hanging it.
    """
    while time.monotonic() < deadline:
        with factory() as db:
            waiting = db.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND wait_event_type = 'Lock' AND query ILIKE '%insert into users%'"
                )
            )
        if waiting:
            return True
        time.sleep(0.05)
    return False


def announce_before_the_flush(monkeypatch, reached: threading.Event) -> None:
    """Fire `reached` at the last statement before the flush.

    `_audit` is the call immediately before it in `create_user`, so this marks the
    instant the pending INSERT is about to go to the server — on the pre-fix code that is
    the instant before `check_credential_expiry`, which is exactly the ordering at issue.
    """
    original = routes._audit

    def hooked(session, *args, **kwargs):
        result = original(session, *args, **kwargs)
        reached.set()
        return result

    monkeypatch.setattr(routes, "_audit", hooked)


@requires_pg
@pytest.mark.parametrize("kind", ["cookie", "bearer"])
@pytest.mark.parametrize("expire", [True, False], ids=["credential-expires", "positive-control"])
def test_create_user_blocked_on_a_duplicate_insert_is_refused_when_the_credential_dies(
    file_env, monkeypatch, kind, expire
):
    """A second connection holds an uncommitted insert of the same username.

    The handler cannot see it, so it proceeds; the flush then waits on the unique index.
    The acting credential expires during that wait, and the request must be refused 401
    with nothing stored. The positive control is the identical mechanics with a live
    credential and must still answer 200, so the 401 is the expiry and not the probe.
    """
    client, factory, settings = file_env
    username = "w5_blocked_create"
    if kind == "cookie":
        sent = {CSRF_HEADER: cookie_login(client, "admin")}
    else:
        client.cookies.clear()
        sent = headers(settings, "admin")

    reached = threading.Event()
    announce_before_the_flush(monkeypatch, reached)

    blocker = factory()
    blocker.add(
        User(
            username=username,
            display_name="Blocker",
            role="viewer",
            password_hash="$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsy",
        )
    )
    blocker.flush()  # uncommitted: holds the unique key, commits nothing

    out: dict = {}

    def send() -> None:
        response = client.post(
            "/api/v1/users",
            json={
                "username": username,
                "display_name": "Raced",
                "role": "viewer",
                "temp_password": NEW_PASSWORD,
            },
            headers=sent,
        )
        out["status"] = response.status_code
        out["body"] = response.text[:300]

    thread = threading.Thread(target=send, name="create-user", daemon=True)
    try:
        thread.start()
        assert reached.wait(timeout=BLOCK_TIMEOUT), "create_user never reached its pending INSERT"
        blocked = wait_until_blocked(factory, time.monotonic() + BLOCK_TIMEOUT)
        if expire:
            # Only `concurrency.utc_now` moves: the auth dependency ran on the real clock
            # and really did accept a live credential. This covers both kinds — a bearer
            # `exp` claim and a session row's `expires_at` are both read against it.
            monkeypatch.setattr(concurrency, "utc_now", lambda: utc_now() + timedelta(days=2))
    finally:
        blocker.rollback()
        blocker.close()
        thread.join(timeout=30)

    breaches = []
    if thread.is_alive():
        breaches.append("the request never returned")
    if not blocked:
        breaches.append("the request never waited on the duplicate INSERT")
    expected = 401 if expire else 200
    if out.get("status") != expected:
        breaches.append(f"expected {expected}, got {out}")
    with factory() as db:
        stored = db.scalar(select(func.count(User.id)).where(User.username == username))
    if stored != (0 if expire else 1):
        breaches.append(f"{stored} row(s) stored for the raced username")
    assert not breaches, f"{breaches} ({out})"


@requires_pg
def test_create_user_answers_409_when_the_duplicate_commits_during_the_flush(
    file_env, monkeypatch
):
    """The other half of the new flush: a blocker that *commits* is a duplicate username.

    Before the flush this collision surfaced out of `db.commit()` as an unhandled 500
    with no envelope; it is now the same 409 the pre-flush lookup already gives.
    """
    client, factory, settings = file_env
    username = "w5_committed_dupe"
    client.cookies.clear()
    reached = threading.Event()
    announce_before_the_flush(monkeypatch, reached)

    blocker = factory()
    blocker.add(
        User(
            username=username,
            display_name="Blocker",
            role="viewer",
            password_hash="$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsy",
        )
    )
    blocker.flush()

    out: dict = {}

    def send() -> None:
        response = client.post(
            "/api/v1/users",
            json={
                "username": username,
                "display_name": "Raced",
                "role": "viewer",
                "temp_password": NEW_PASSWORD,
            },
            headers=headers(settings, "admin"),
        )
        out["response"] = response

    thread = threading.Thread(target=send, name="create-user-409", daemon=True)
    try:
        thread.start()
        assert reached.wait(timeout=BLOCK_TIMEOUT), "create_user never reached its pending INSERT"
        assert wait_until_blocked(factory, time.monotonic() + BLOCK_TIMEOUT)
        blocker.commit()  # the username really is taken now
    finally:
        blocker.close()
        thread.join(timeout=30)

    assert not thread.is_alive()
    body = envelope(out["response"], 409)
    assert body["error"]["message"] == "A user with that username already exists"


def test_the_pending_insert_reaches_the_server_before_the_expiry_check():
    """Structural companion: the flush is between the audit row and the clock read."""
    source = inspect.getsource(routes.create_user)
    # `rindex` for the commit: the comment above the handler explains what used to
    # surface out of `db.commit()`, and an `index` would find that mention instead.
    assert source.index("db.add(user)") < source.index("db.flush()") < source.index(
        "check_credential_expiry(db, credential)"
    ) < source.rindex("db.commit()"), source
    assert "except IntegrityError:" in source, source


# --------------------------------------------------------------------------- #
# 3. A change-password refused by the recheck must refund its rate-limit slot (M-3).
#    Both engines: the budget is in-process and the refusal is engine-independent.
# --------------------------------------------------------------------------- #


def refuse_at_the_recheck(monkeypatch) -> dict:
    """Revoke the acting session inside the handler, after `reserve()` has been taken.

    A session revoked *before* the request is caught by `get_current_user`, which runs
    ahead of the reservation and can never charge it. The lost race the finding is about
    only exists inside `apply_password_change`, so the revocation is committed on the
    request's own session at its recheck — the same window a concurrent logout or admin
    reset opens.
    """
    seen = {"calls": 0}
    original = routes._recheck_acting_credential

    def hooked(session, credential, *, require_admin_role, gate_password=True):
        seen["calls"] += 1
        session.execute(
            update(AuthSession)
            .where(
                AuthSession.token_hash == credential.session_token_hash,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=utc_now())
        )
        session.commit()
        return original(
            session, credential, require_admin_role=require_admin_role, gate_password=gate_password
        )

    monkeypatch.setattr(routes, "_recheck_acting_credential", hooked)
    return seen


def test_recheck_refusals_do_not_spend_the_login_budget(env, monkeypatch):
    """Five lost races from one client leave the budget untouched and logins working."""
    client, db, settings = env
    seen = refuse_at_the_recheck(monkeypatch)

    for attempt in range(ratelimit.MAX_ATTEMPTS):
        client.cookies.clear()
        csrf = cookie_login(client, "viewer")
        response = client.post(
            CHANGE_PASSWORD,
            json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            headers={CSRF_HEADER: csrf},
        )
        body = envelope(response, 401)
        assert body["error"]["message"] == "Invalid session", (attempt, body)

    assert seen["calls"] == ratelimit.MAX_ATTEMPTS
    assert ratelimit.snapshot() == {}, "a recheck refusal was charged to the login budget"
    client.cookies.clear()
    healthy = client.post(LOGIN, json={"username": "viewer2", "password": COOKIE_PASSWORD})
    assert healthy.status_code == 200, healthy.text


def test_wrong_current_passwords_still_exhaust_the_login_budget(env):
    """The guessing gate is unchanged: five 400s from one client still end in 429."""
    client, db, settings = env
    client.cookies.clear()
    csrf = cookie_login(client, "viewer")

    for attempt in range(ratelimit.MAX_ATTEMPTS):
        response = client.post(
            CHANGE_PASSWORD,
            json={"current_password": "NotTheCurrentPassword!1", "new_password": NEW_PASSWORD},
            headers={CSRF_HEADER: csrf},
        )
        body = envelope(response, 400)
        assert body["error"]["message"] == "Current password is incorrect", (attempt, body)

    assert list(ratelimit.snapshot().values()) == [(ratelimit.MAX_ATTEMPTS, 0)]
    client.cookies.clear()
    refused = client.post(LOGIN, json={"username": "viewer2", "password": COOKIE_PASSWORD})
    assert refused.status_code == 429, refused.text


# --------------------------------------------------------------------------- #
# 4. `touch_session` answers 401, not a bare 500, when its row vanished (M-1).
#    File-backed SQLite: the deletion has to commit on a *second* connection, and
#    in-memory SQLite shares one (StaticPool) so there is nothing to delete from.
# --------------------------------------------------------------------------- #


@pytest.fixture
def sqlite_file_env(tmp_path):
    """`file_env`'s shape, pinned to file-backed SQLite whichever engine the run targets."""
    path = tmp_path / "w5_last_admin.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with factory() as db:
        seed_accounts(db)
    settings = w4_settings()
    application = create_app()

    def per_request_session():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = per_request_session
    application.dependency_overrides[get_settings] = lambda: settings
    ratelimit.reset()
    client = TestClient(application)
    try:
        yield client, factory, settings, str(path)
    finally:
        client.close()
        application.dependency_overrides.clear()
        engine.dispose()


def delete_account_on_another_connection(path: str, account_id: int) -> bool:
    """`delete_user`'s own effect, committed from a second connection.

    `BEGIN IMMEDIATE` asks for the write lock up front and `timeout` bounds the wait, so
    this returns within `BUSY_TIMEOUT` whatever the request is doing.
    """
    connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM auth_sessions WHERE user_id = ?", (account_id,))
        connection.execute("DELETE FROM users WHERE id = ?", (account_id,))
        connection.execute("COMMIT")
        return True
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        return False
    finally:
        connection.close()


def test_a_deleted_account_between_lookup_and_touch_answers_401(sqlite_file_env, monkeypatch):
    """The recorded 500 with no envelope at all, now the 401 `lookup_session` gives."""
    client, factory, settings, path = sqlite_file_env
    cookie_login(client, "viewer")
    with factory() as db:
        account_id = user_id(db, "viewer")

    fired: list[bool] = []
    original = auth.touch_session

    def hooked(session, row):
        if not fired:
            fired.append(delete_account_on_another_connection(path, account_id))
        return original(session, row)

    monkeypatch.setattr(auth, "touch_session", hooked)

    response = client.get("/api/v1/platform/auth/session")
    body = envelope(response, 401)
    assert fired == [True], "the competing delete never committed"
    assert body["error"]["message"] == "Invalid session", body


def test_touch_session_does_not_swallow_other_database_errors(sqlite_file_env, monkeypatch):
    """Only the vanished row is converted; anything else is still an error, not a 401.

    A driver failure keeps reaching the platform prefix's own 500 envelope instead of
    being reported to the caller as a dead session, which would send a signed-in visitor
    back to the sign-in screen over a transient database fault.
    """
    client, factory, settings, path = sqlite_file_env
    cookie_login(client, "viewer")

    def exploding(self, *args, **kwargs):
        raise OperationalError("UPDATE auth_sessions", {}, Exception("synthetic driver failure"))

    monkeypatch.setattr(platform_sessions.Session, "commit", exploding)
    response = client.get("/api/v1/platform/auth/session")
    body = envelope(response, 500, code="INTERNAL_ERROR")
    assert body["error"]["message"] != "Invalid session", body


def test_touch_session_converts_only_the_vanished_row():
    """Structural: one named exception, rolled back, answered with the dependency's 401."""
    source = inspect.getsource(platform_sessions.touch_session)
    assert "except StaleDataError:" in source, source
    assert source.index("db.rollback()") < source.index("HTTP_401_UNAUTHORIZED"), source
    assert "except Exception" not in source, source


# --------------------------------------------------------------------------- #
# Hang-proofing for this module itself.
# --------------------------------------------------------------------------- #


def test_every_wait_in_this_module_is_bounded():
    """A regression that can block forever turns a suite into a hang.

    Parsed, not grepped: a docstring that *mentions* `.wait(...)` is not a call.
    """
    source = pathlib.Path(__file__).read_text()
    unbounded = [
        f"{node.func.attr}() at line {node.lineno}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("wait", "join")
        and not isinstance(node.func.value, ast.Constant)  # not str.join
        and not any(keyword.arg == "timeout" for keyword in node.keywords)
    ]
    assert unbounded == [], unbounded
    assert "timeout=BUSY_TIMEOUT" in inspect.getsource(delete_account_on_another_connection)
    assert "time.monotonic() < deadline" in inspect.getsource(wait_until_blocked)


def test_no_receipt_paths_are_cited_in_this_module():
    """A QA receipt path means nothing to anyone reading the repo later."""
    body = pathlib.Path(__file__).read_text()
    # Spelled in halves so this gate does not match its own source.
    offenders = [
        needle
        for needle in ("qa-" + "receipts", "VERDI" + "CT.md", "/work" + "space/", "/home/" + "box")
        if needle in body
    ]
    assert offenders == [], offenders
