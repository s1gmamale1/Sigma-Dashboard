"""W5 cleanup: the two product findings the last-admin QA gate carried forward.

1. **A double-submitted change-password spent a login attempt (M-7).**
   `apply_password_change` reads the account row — `FOR UPDATE` on PostgreSQL — and then
   verifies the typed current password against it. A password change that commits between
   the auth dependency accepting the credential and that read makes the loser compare its
   (formerly correct) password against the winner's hash, so the route answered **400**,
   which is the one status this route charges: five double-submits from one address locked
   that address out of signing in. The stored hash is now compared against the revision
   the credential authenticated with, before bcrypt, and a moved row is the recheck's own
   **401**, which refunds its reservation.

2. **A 120-character username was a 500 (M-8).** `audit_logs.actor` was `varchar(80)` and
   `resource` `varchar(120)` while the `/users` writes record the username and
   `"user:" + username`, so on PostgreSQL the overflow raised `StringDataRightTruncation`
   — a `DataError`, not an `IntegrityError`, so nothing classified it. The columns are now
   120 and 125, widened on an existing database by `0006_audit_log_widths`.

The item 1 regressions run on **both** engines (`env` follows `SIGMA_TEST_PG_URL`); item 2
is PostgreSQL only, because Alembic refuses any other URL and SQLite does not enforce
`VARCHAR` lengths in the first place. Synthetic data only, and every wait is bounded.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Iterator

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy import create_engine, event, select, text, update
from sqlalchemy.engine import URL, Engine

from backend.app import ratelimit, routes
from backend.app.db import utc_now
from backend.app.models import AuditLog, AuthSession, User
from backend.app.platform import routes as platform_routes
from backend.app.platform.sessions import CSRF_HEADER
from backend.tests._pg_helper import ALEMBIC_INI, requires_pg, throwaway_database
from backend.tests._w4_helpers import (
    env as env,
    envelope,
    file_env as file_env,
    headers,
    user_id,
)
from backend.tests.conftest import COOKIE_PASSWORD, PASSWORD_HASH, cookie_login

CHANGE_PASSWORD = "/api/v1/platform/auth/change-password"
LOGIN = "/api/v1/platform/auth/login"
PROJECTS = "/api/v1/platform/projects"
NEW_PASSWORD = "SyntheticW5Cleanup!1"

#: What the winning request leaves in `password_hash`. Not a bcrypt hash and not a
#: password: these requests are refused before anything verifies it, and `check_password`
#: answers `False` for an unparsable hash, so the pre-fix path is a clean 400.
ROTATED_HASH = "synthetic-w5-cleanup-rotated-password-hash"

#: `UserCreate.username`'s own limit, and the longest `"user:" + username` it implies.
LONG_USERNAME = "w5-cleanup-" + "u" * (120 - len("w5-cleanup-"))
#: The widths `0001_baseline` created, and the ones `0006_audit_log_widths` sets.
OLD_WIDTHS = {"actor": 80, "resource": 120}
NEW_WIDTHS = {"actor": 120, "resource": 125}
PRIOR_REVISION = "0005_review_queue_index"
HEAD_REVISION = "0006_audit_log_widths"


# --------------------------------------------------------------------------- #
# 1. The stored password moving between authentication and the row read (M-7).
# --------------------------------------------------------------------------- #


def stored_hash(db, username: str) -> str:
    db.rollback()  # the `env` session autoflushes; read what is committed
    return db.scalar(select(User.password_hash).where(User.username == username))


def restore_password(db, username: str) -> None:
    """Fixture plumbing between rounds, never evidence."""
    db.execute(update(User).where(User.username == username).values(password_hash=PASSWORD_HASH))
    db.commit()


def rotate_the_stored_password_mid_request(monkeypatch, username: str) -> dict:
    """Commit a new `password_hash` between authentication and the row read.

    The hook wraps `apply_password_change` itself, which is the first thing the route body
    does after `ratelimit.reserve()`: the credential has already been resolved from the
    live row by the dependency, nothing of the request is pending, and the function then
    reads the row for the first time. That is exactly the window a second tab's submit, a
    concurrent self-change or an admin reset lands in — recreated without a second
    connection, which in-memory SQLite's `StaticPool` cannot give (it shares one).

    The route module imported the function by name, so the patch has to be on *its*
    reference.
    """
    seen = {"calls": 0}
    original = platform_routes.apply_password_change

    def hooked(db, user, payload, *, credential):
        seen["calls"] += 1
        db.execute(
            update(User).where(User.username == username).values(password_hash=ROTATED_HASH)
        )
        db.commit()
        return original(db, user, payload, credential=credential)

    monkeypatch.setattr(platform_routes, "apply_password_change", hooked)
    return seen


def revoke_the_session_mid_request(monkeypatch) -> dict:
    """Revoke the acting session in the same window, leaving the password column alone."""
    seen = {"calls": 0}
    original = platform_routes.apply_password_change

    def hooked(db, user, payload, *, credential):
        seen["calls"] += 1
        db.execute(
            update(AuthSession)
            .where(
                AuthSession.token_hash == credential.session_token_hash,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=utc_now())
        )
        db.commit()
        return original(db, user, payload, credential=credential)

    monkeypatch.setattr(platform_routes, "apply_password_change", hooked)
    return seen


def test_a_password_change_committed_before_the_row_read_is_an_unbilled_401(env, monkeypatch):
    """The loser of a double submit is a 401 that costs nothing, not a charged 400."""
    client, db, settings = env
    seen = rotate_the_stored_password_mid_request(monkeypatch, "viewer")
    csrf = cookie_login(client, "viewer")

    response = client.post(
        CHANGE_PASSWORD,
        json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        headers={CSRF_HEADER: csrf},
    )

    body = envelope(response, 401)
    assert body["error"]["message"] == "Invalid session", body
    assert seen["calls"] == 1
    assert ratelimit.snapshot() == {}, "a moved-row refusal was charged to the login budget"
    # The winner's password stands: the loser wrote nothing over it.
    assert stored_hash(db, "viewer") == ROTATED_HASH


def test_five_double_submits_do_not_lock_out_the_next_sign_in(env, monkeypatch):
    """`MAX_ATTEMPTS` losers from one client, and signing in still works."""
    client, db, settings = env
    seen = rotate_the_stored_password_mid_request(monkeypatch, "viewer")

    for attempt in range(ratelimit.MAX_ATTEMPTS):
        restore_password(db, "viewer")  # the previous round's winner moved it
        client.cookies.clear()
        csrf = cookie_login(client, "viewer")
        body = envelope(
            client.post(
                CHANGE_PASSWORD,
                json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
                headers={CSRF_HEADER: csrf},
            ),
            401,
        )
        assert body["error"]["message"] == "Invalid session", (attempt, body)

    assert seen["calls"] == ratelimit.MAX_ATTEMPTS
    assert ratelimit.snapshot() == {}, "double submits were charged to the login budget"
    client.cookies.clear()
    healthy = client.post(LOGIN, json={"username": "viewer2", "password": COOKIE_PASSWORD})
    assert healthy.status_code == 200, healthy.text


def test_five_wrong_current_passwords_still_exhaust_the_budget(env, monkeypatch):
    """The guessing gate is untouched: an unchanged stored password still charges."""
    client, db, settings = env
    client.cookies.clear()
    csrf = cookie_login(client, "viewer")

    for attempt in range(ratelimit.MAX_ATTEMPTS):
        body = envelope(
            client.post(
                CHANGE_PASSWORD,
                json={"current_password": "NotTheCurrentPassword!1", "new_password": NEW_PASSWORD},
                headers={CSRF_HEADER: csrf},
            ),
            400,
        )
        assert body["error"]["message"] == "Current password is incorrect", (attempt, body)

    assert list(ratelimit.snapshot().values()) == [(ratelimit.MAX_ATTEMPTS, 0)]
    assert stored_hash(db, "viewer") == PASSWORD_HASH
    client.cookies.clear()
    refused = client.post(LOGIN, json={"username": "viewer2", "password": COOKIE_PASSWORD})
    assert refused.status_code == 429, refused.text


def test_a_wrong_password_is_still_a_charged_400_when_the_session_was_revoked(env, monkeypatch):
    """Only the password column decides the new 401. A revocation in the same window is
    still a wrong-password 400, and still charged — the revocation is caught at the
    recheck, which runs after the compare, exactly as before."""
    client, db, settings = env
    seen = revoke_the_session_mid_request(monkeypatch)
    csrf = cookie_login(client, "viewer")

    body = envelope(
        client.post(
            CHANGE_PASSWORD,
            json={"current_password": "NotTheCurrentPassword!1", "new_password": NEW_PASSWORD},
            headers={CSRF_HEADER: csrf},
        ),
        400,
    )

    assert body["error"]["message"] == "Current password is incorrect", body
    assert seen["calls"] == 1
    assert list(ratelimit.snapshot().values()) == [(1, 0)], ratelimit.snapshot()
    assert stored_hash(db, "viewer") == PASSWORD_HASH


def test_the_moved_row_check_runs_before_bcrypt_and_takes_no_lock():
    """Structural: the compare is a digest compare, ahead of the two bcrypt calls.

    Parsed rather than string-searched, so a comment naming a call is not a position. The
    check must not reach for `_take_write_lock` — this function deliberately holds no
    SQLite write lock while bcrypt runs, because ~600 ms under an engine-wide lock
    serializes every other writer.
    """
    source = textwrap.dedent(inspect.getsource(routes.apply_password_change))
    positions: dict[str, tuple[int, int]] = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            key = node.func.id
            positions[key] = min(positions.get(key, (1 << 30, 0)), (node.lineno, node.col_offset))

    assert "credential_password_unmoved" in positions, positions
    assert positions["credential_password_unmoved"] < positions["check_password"]
    assert positions["credential_password_unmoved"] < positions["_hash_or_422"]
    assert "_take_write_lock" not in positions, positions


# --------------------------------------------------------------------------- #
# 2. The audit-log widths a 120-character username needs (M-8). PostgreSQL only.
# --------------------------------------------------------------------------- #


@pytest.fixture
def migration_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A throwaway database this test migrates by hand, revision by revision."""
    __tracebackhide__ = True
    with throwaway_database() as url:
        monkeypatch.setenv("SIGMA_DATABASE_URL", url.render_as_string(hide_password=False))
        yield url


def _widths(engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {
            column: length
            for column, length in conn.execute(
                text(
                    "SELECT column_name, character_maximum_length FROM information_schema.columns"
                    " WHERE table_name = 'audit_logs'"
                    "   AND column_name IN ('actor', 'resource')"
                )
            ).all()
        }


def _insert_audit_row(engine, actor: str, resource: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_logs (actor, action, resource, detail_json, created_at)"
                " VALUES (:actor, 'w5_cleanup_probe', :resource, '{}', now())"
            ),
            {"actor": actor, "resource": resource},
        )


#: The **last** of the downgrade's two length scans (`_WIDTHS` is ordered actor, resource),
#: so a listener firing *after* it stands between both scans and both ALTERs — the exact
#: window a row has to be unable to appear in. Matched on the aggregate rather than the
#: whole statement so reformatting the migration does not quietly stop the listener; an
#: assertion below fails if it never fires at all.
_LAST_SCAN_MARKER = "max(length(resource))"
#: An `actor` whose *only* excess over varchar(80) is one trailing space. PostgreSQL's
#: assignment cast discards exactly that, so this is the value a narrowing ALTER shortens
#: without raising, and the one a scan therefore has to be trusted to see.
_TRAILING_SPACE_ACTOR = "x" * 80 + " "
#: Bound on the competing writer's wait for the table lock. It is expected to lose.
_LOCK_TIMEOUT = "250ms"


def _sqlstate(error: BaseException | None) -> str | None:
    """psycopg 3 exposes SQLSTATE as `sqlstate`, psycopg 2 as `pgcode`."""
    original = getattr(error, "orig", error)
    return getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)


def _insert_from_a_second_connection(url: URL, actor: str) -> BaseException | None:
    """Try the competing insert on its own connection; return the error, or None.

    `lock_timeout` bounds the wait, so this returns whatever the migration is doing and
    cannot hang the suite: either the insert gets the ROW EXCLUSIVE lock it needs (no
    error, which is the pre-fix outcome) or it waits out the timeout and raises 55P03.
    """
    writer = create_engine(url)
    try:
        with writer.connect() as conn:
            conn.execute(text(f"SET lock_timeout = '{_LOCK_TIMEOUT}'"))
            try:
                conn.execute(
                    text(
                        "INSERT INTO audit_logs (actor, action, resource, detail_json,"
                        " created_at)"
                        " VALUES (:actor, 'w5_cleanup_writer', 'user:writer', '{}', now())"
                    ),
                    {"actor": actor},
                )
                conn.commit()
                return None
            except Exception as exc:  # noqa: BLE001 — the error *is* the measurement
                conn.rollback()
                return exc
    finally:
        writer.dispose()


@requires_pg
def test_pg_the_downgrade_lock_shuts_out_a_writer_between_its_scan_and_its_alters(
    migration_url: URL,
) -> None:
    """The window the lock closes, driven at the one instant it exists.

    The listener fires *after* the second length scan and therefore before any ALTER:
    both columns have already been measured as empty, so an insert landing here is
    invisible to the checks and still present for the narrowing. With the lock the writer
    waits and dies on its own `lock_timeout` (**55P03 `lock_not_available`**). Without it
    the insert commits, the downgrade *succeeds*, and `'x' * 80 || ' '` comes out the
    other side as `'x' * 80` — no error raised anywhere, which is the data loss this test
    exists for; both the 55P03 assertion and the stored-rows assertion below catch it.
    """
    config = Config(ALEMBIC_INI)
    alembic_command.upgrade(config, HEAD_REVISION)

    engine = create_engine(migration_url)
    attempt: dict[str, object] = {}

    def after_last_scan(conn, cursor, statement, parameters, context, executemany):
        # Once per downgrade: one wait per migration, not one per statement.
        if _LAST_SCAN_MARKER in statement and "error" not in attempt:
            attempt["error"] = _insert_from_a_second_connection(
                migration_url, _TRAILING_SPACE_ACTOR
            )

    event.listen(Engine, "after_cursor_execute", after_last_scan)
    try:
        alembic_command.downgrade(config, PRIOR_REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", after_last_scan)

    try:
        assert "error" in attempt, "the listener never saw the second length scan"
        error = attempt["error"]
        assert error is not None, (
            "the competing insert committed inside the scan→ALTER window:"
            " the downgrade is not holding ACCESS EXCLUSIVE"
        )
        assert _sqlstate(error) == "55P03", (type(error).__name__, str(error)[:200])

        # The downgrade still finished, and nothing of the writer's survived — in
        # particular not a silently shortened 80-character copy of it.
        assert _widths(engine) == OLD_WIDTHS
        with engine.connect() as conn:
            stored = conn.execute(text("SELECT actor FROM audit_logs")).scalars().all()
        assert stored == [], stored
    finally:
        engine.dispose()


@requires_pg
def test_pg_a_value_whose_only_excess_is_a_trailing_space_is_refused(
    migration_url: URL,
) -> None:
    """The case an ALTER would take silently is the case the scan must refuse.

    81 characters, of which the 81st is a space: `StringDataRightTruncation` never fires
    for it, so only the length scan stands between this row and a silent shortening.
    """
    config = Config(ALEMBIC_INI)
    alembic_command.upgrade(config, HEAD_REVISION)

    engine = create_engine(migration_url)
    try:
        _insert_audit_row(engine, _TRAILING_SPACE_ACTOR, "user:trailing-space")

        with pytest.raises(RuntimeError) as refusal:
            alembic_command.downgrade(config, PRIOR_REVISION)
        message = str(refusal.value)
        assert "audit_logs.actor" in message, message
        assert f"{len(_TRAILING_SPACE_ACTOR)} characters" in message, message

        # Nothing narrowed, and the value still has its trailing space.
        assert _widths(engine) == NEW_WIDTHS
        with engine.connect() as conn:
            kept = conn.execute(text("SELECT actor FROM audit_logs")).scalar_one()
        assert kept == _TRAILING_SPACE_ACTOR and len(kept) == 81
    finally:
        engine.dispose()


@requires_pg
def test_pg_audit_log_widths_go_up_down_and_up_and_refuse_a_lossy_downgrade(
    migration_url: URL,
) -> None:
    """Up, down, up — and a downgrade that would truncate a stored entry refuses instead."""
    config = Config(ALEMBIC_INI)
    alembic_command.upgrade(config, PRIOR_REVISION)

    engine = create_engine(migration_url)
    try:
        assert _widths(engine) == OLD_WIDTHS

        alembic_command.upgrade(config, HEAD_REVISION)
        assert _widths(engine) == NEW_WIDTHS

        # The row the old widths cannot hold: a 120-character username and `"user:"`
        # plus that username, which is exactly what the `/users` writes record.
        _insert_audit_row(engine, LONG_USERNAME, f"user:{LONG_USERNAME}")

        with pytest.raises(RuntimeError) as refusal:
            alembic_command.downgrade(config, PRIOR_REVISION)
        message = str(refusal.value)
        assert "audit_logs.actor" in message and "audit_logs.resource" in message, message
        assert "120 characters" in message and "125 characters" in message, message
        # Nothing was narrowed and nothing was truncated.
        assert _widths(engine) == NEW_WIDTHS
        with engine.connect() as conn:
            kept = conn.execute(
                text("SELECT actor, resource FROM audit_logs ORDER BY id DESC LIMIT 1")
            ).one()
        assert kept == (LONG_USERNAME, f"user:{LONG_USERNAME}")

        # With only values the old widths can hold, the downgrade goes through.
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM audit_logs"))
        _insert_audit_row(engine, "w5-cleanup-short", "user:w5-cleanup-short")
        alembic_command.downgrade(config, PRIOR_REVISION)
        assert _widths(engine) == OLD_WIDTHS

        alembic_command.upgrade(config, HEAD_REVISION)
        assert _widths(engine) == NEW_WIDTHS
    finally:
        engine.dispose()


@requires_pg
def test_pg_a_120_character_username_can_be_created_and_be_the_audit_actor(file_env) -> None:
    """The whole round trip the narrow columns used to turn into a 500."""
    client, factory, settings = file_env

    created = envelope(
        client.post(
            "/api/v1/users",
            json={
                "username": LONG_USERNAME,
                "display_name": "Long Username",
                "temp_password": COOKIE_PASSWORD,
                "role": "admin",
                "must_change_password": False,
            },
            headers=headers(settings, "admin"),
        ),
        200,
    )
    assert created["data"]["username"] == LONG_USERNAME
    assert len(LONG_USERNAME) == 120

    with factory() as db:
        rows = db.execute(
            select(AuditLog.actor, AuditLog.resource).where(AuditLog.action == "create_user")
        ).all()
        assert rows == [("admin", f"user:{LONG_USERNAME}")], rows
        # Fixture plumbing: the bearer token this suite mints is bound to the seeded
        # hash, and the account above was created with a password of its own.
        db.execute(
            update(User).where(User.username == LONG_USERNAME).values(password_hash=PASSWORD_HASH)
        )
        db.commit()
        target = user_id(db, "viewer")

    # A `/users` write, where `actor` is the 120-character username itself.
    envelope(
        client.patch(
            f"/api/v1/users/{target}",
            json={"display_name": "Renamed By A Long Name"},
            headers=headers(settings, LONG_USERNAME),
        ),
        200,
    )
    # A delivery write, which records the same actor through its own audit writer.
    envelope(
        client.post(
            PROJECTS,
            json={"slug": "w5-cleanup", "name": "W5 Cleanup"},
            headers=headers(settings, LONG_USERNAME, key="w5-cleanup-create"),
        ),
        201,
    )

    with factory() as db:
        actors = db.execute(
            select(AuditLog.action, AuditLog.actor)
            .where(AuditLog.action.in_(("update_user", "delivery.project.created")))
            .order_by(AuditLog.id)
        ).all()
    assert [actor for _, actor in actors] == [LONG_USERNAME] * 2, actors
