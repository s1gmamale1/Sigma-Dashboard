"""W5 cleanup carry-forwards: the legacy change-password limit, and `0006` under `--sql`.

Two findings, both from the W5 cleanup QA gate, both regressed here.

1. **The legacy `POST /api/v1/auth/change-password` reserved no rate-limit slot at all**
   (I-1), while `POST /api/v1/platform/auth/change-password` reserved one. Both routes are
   reachable with a session cookie as well as a bearer token, so the limit the platform
   route enforces could be stepped around by sending the very same session to the legacy
   path: five wrong current passwords there were five 400s and a sixth 400, the budget
   still untouched, and a password change still committed while the platform route
   answered 429. The new `routes.password_change_budget` is the one admission policy both
   routes now run — reserve before the write, 429 when refused, charge a 400 and nothing
   else, release in `finally` — so neither the limit nor the refund can drift between
   them. These regressions run on **both** engines (`env` follows `SIGMA_TEST_PG_URL`),
   for bearer and for cookie, because `get_current_user` accepts both here.

2. **`0006_audit_log_widths`'s downgrade could not generate offline SQL** (M-1). Its guard
   measures `max(length(...))` on a live connection, and a `--sql` run has none, so the
   real `alembic ... --sql` exited 1 part-way through emitting the script. The downgrade
   now branches on `context.is_offline_mode()` and emits the same three steps as a static
   script — the `LOCK TABLE`, a PL/pgSQL `DO` block that scans both columns and
   `RAISE EXCEPTION`s, then the two ALTERs — so an operator who deploys by reviewing SQL
   gets a guard rather than a traceback. One test checks that order without a server; one
   executes the generated script on PostgreSQL and shows it refusing.

Synthetic data only. No wait here is unbounded, and no value under test is a credential:
the "passwords" are deliberately wrong strings and the stored hashes are the suite's own
synthetic constants.
"""

from __future__ import annotations

import ast
import inspect
import io
import pathlib
import shutil
import subprocess
import textwrap
from collections.abc import Iterator

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import URL

from backend.app import ratelimit, routes
from backend.app.models import User
from backend.app.platform import routes as platform_routes
from backend.app.platform.sessions import CSRF_HEADER
from backend.tests._pg_helper import ALEMBIC_INI, requires_pg, throwaway_database
from backend.tests._w4_helpers import env as env
from backend.tests._w4_helpers import envelope, headers
from backend.tests.conftest import COOKIE_PASSWORD, PASSWORD_HASH, cookie_login

LEGACY_CHANGE_PASSWORD = "/api/v1/auth/change-password"
PLATFORM_CHANGE_PASSWORD = "/api/v1/platform/auth/change-password"
PLATFORM_LOGIN = "/api/v1/platform/auth/login"
NEW_PASSWORD = "SyntheticW5LegacyLimit!1"
#: Deliberately not any account's password. A wrong current password is the one outcome
#: either route charges, so this is what drives the budget down.
WRONG_PASSWORD = "NotTheCurrentPassword!1"
#: What `rotate_the_stored_password` leaves behind. Not a bcrypt hash and not a password:
#: the request under test is refused before anything verifies it.
ROTATED_HASH = "synthetic-w5-legacy-limit-rotated-password-hash"

WRONG_PASSWORD_MESSAGE = "Current password is incorrect"
REFUSED_MESSAGE = "Too many attempts — try again in a minute"

PRIOR_REVISION = "0005_review_queue_index"
HEAD_REVISION = "0006_audit_log_widths"
#: The widths `0001_baseline` created, and the ones `0006_audit_log_widths` sets.
OLD_WIDTHS = {"actor": 80, "resource": 120}
NEW_WIDTHS = {"actor": 120, "resource": 125}
#: Bound on the `psql` run that executes the generated script, in seconds.
PSQL_TIMEOUT = 60.0


# --------------------------------------------------------------------------- #
# 1. The legacy change-password route and the per-client budget (I-1).
# --------------------------------------------------------------------------- #


def stored_hash(db, username: str) -> str:
    db.rollback()  # the `env` session autoflushes; read what is committed
    return db.scalar(select(User.password_hash).where(User.username == username))


def wrong_password_body() -> dict:
    return {"current_password": WRONG_PASSWORD, "new_password": NEW_PASSWORD}


def legacy_bearer(client, settings, body: dict, *, username: str = "viewer"):
    """The legacy route as the bearer app on :8001 drives it."""
    return client.post(LEGACY_CHANGE_PASSWORD, json=body, headers=headers(settings, username))


def legacy_cookie(client, csrf: str, body: dict):
    """The legacy route driven by a *session cookie* — the bypass the gate measured.

    No `Authorization` header: a 400 rather than a 401 is what proves the cookie
    authenticated this legacy request, because an unauthenticated caller never reaches
    the password compare.
    """
    return client.post(LEGACY_CHANGE_PASSWORD, json=body, headers={CSRF_HEADER: csrf})


def platform_cookie(client, csrf: str, body: dict):
    return client.post(PLATFORM_CHANGE_PASSWORD, json=body, headers={CSRF_HEADER: csrf})


def spend_the_budget(attempt, body: dict) -> list[int]:
    """`MAX_ATTEMPTS` wrong current passwords through `attempt`; returns their statuses."""
    return [attempt(body).status_code for _ in range(ratelimit.MAX_ATTEMPTS)]


@pytest.mark.parametrize("credential", ["bearer", "cookie"])
def test_five_wrong_current_passwords_on_the_legacy_route_are_400_and_the_sixth_is_429(
    env, credential
):
    """The finding itself: this route used to answer a sixth 400 with the budget at zero."""
    client, db, settings = env
    client.cookies.clear()
    csrf = cookie_login(client, "viewer")
    if credential == "bearer":
        client.cookies.clear()

        def attempt(body):
            return legacy_bearer(client, settings, body)
    else:

        def attempt(body):
            return legacy_cookie(client, csrf, body)

    for round_number in range(ratelimit.MAX_ATTEMPTS):
        body = envelope(attempt(wrong_password_body()), 400)
        assert body["error"]["message"] == WRONG_PASSWORD_MESSAGE, (round_number, body)

    refused = envelope(attempt(wrong_password_body()), 429)
    assert refused["error"]["message"] == REFUSED_MESSAGE, refused
    # The sixth attempt was turned away rather than verified, so it is not a sixth failure.
    assert list(ratelimit.snapshot().values()) == [(ratelimit.MAX_ATTEMPTS, 0)]
    assert stored_hash(db, "viewer") == PASSWORD_HASH, "a refused attempt moved the password"


def test_exhausting_the_legacy_route_blocks_the_platform_route(env):
    """One budget per client, not one per route — in the direction that was missing."""
    client, db, settings = env
    client.cookies.clear()
    csrf = cookie_login(client, "viewer")

    assert spend_the_budget(
        lambda body: legacy_bearer(client, settings, body), wrong_password_body()
    ) == [400] * ratelimit.MAX_ATTEMPTS

    refused = envelope(platform_cookie(client, csrf, wrong_password_body()), 429)
    assert refused["error"]["message"] == REFUSED_MESSAGE, refused
    # And the login it shares the budget with, which is what a lockout actually costs.
    client.cookies.clear()
    blocked = client.post(PLATFORM_LOGIN, json={"username": "viewer2", "password": COOKIE_PASSWORD})
    assert blocked.status_code == 429, blocked.text


def test_exhausting_the_platform_route_blocks_the_legacy_route(env):
    """The bypass, closed: the legacy route no longer answers while the platform route is 429."""
    client, db, settings = env
    client.cookies.clear()
    csrf = cookie_login(client, "viewer")

    assert spend_the_budget(
        lambda body: platform_cookie(client, csrf, body), wrong_password_body()
    ) == [400] * ratelimit.MAX_ATTEMPTS

    # Pre-fix both of these answered: the wrong password reached bcrypt for a 400, and the
    # *correct* one committed a real password change while the platform route was 429.
    refused_wrong = envelope(legacy_cookie(client, csrf, wrong_password_body()), 429)
    assert refused_wrong["error"]["message"] == REFUSED_MESSAGE, refused_wrong
    refused_right = envelope(
        legacy_bearer(
            client,
            settings,
            {"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        ),
        429,
    )
    assert refused_right["error"]["message"] == REFUSED_MESSAGE, refused_right
    assert stored_hash(db, "viewer") == PASSWORD_HASH, "a refused change-password committed"


def test_a_success_on_the_legacy_route_spends_nothing(env):
    """`release()` refunds the happy path, so rotating a password is not a failed attempt."""
    client, db, settings = env
    client.cookies.clear()

    changed = envelope(
        legacy_bearer(
            client,
            settings,
            {"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        ),
        200,
    )

    assert changed["data"]["username"] == "viewer", changed
    assert stored_hash(db, "viewer") != PASSWORD_HASH, "the password did not move"
    assert ratelimit.snapshot() == {}, "a successful change-password spent budget"


def rotate_the_stored_password(monkeypatch, username: str) -> dict:
    """Commit a new `password_hash` between authentication and the row read.

    The hook wraps `apply_password_change` on the *legacy* route's own module reference —
    the credential has already been resolved from the live row by the dependency and the
    reservation has already been taken, so this lands in exactly the window a second tab's
    submit or an admin reset lands in, and the early digest compare refuses it with a 401.
    That 401 is the one this test needs: it is raised *inside* the budget helper, so only a
    helper that charges the 400 alone leaves the budget untouched.
    """
    seen = {"calls": 0}
    original = routes.apply_password_change

    def hooked(db, user, payload, *, credential):
        seen["calls"] += 1
        db.execute(
            update(User).where(User.username == username).values(password_hash=ROTATED_HASH)
        )
        db.commit()
        return original(db, user, payload, credential=credential)

    monkeypatch.setattr(routes, "apply_password_change", hooked)
    return seen


def test_a_401_on_the_legacy_route_spends_nothing(env, monkeypatch):
    """A moved row is a recheck refusal, not a guess, so it is refunded — as on the platform route."""
    client, db, settings = env
    seen = rotate_the_stored_password(monkeypatch, "viewer")
    client.cookies.clear()

    body = envelope(
        legacy_bearer(
            client,
            settings,
            {"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        ),
        401,
    )

    assert body["error"]["message"] == "Invalid token", body
    assert seen["calls"] == 1
    assert ratelimit.snapshot() == {}, "a moved-row refusal was charged to the login budget"


def test_five_401s_on_the_legacy_route_do_not_lock_out_the_next_sign_in(env, monkeypatch):
    """`MAX_ATTEMPTS` refunded refusals from one client, and signing in still works."""
    client, db, settings = env
    seen = rotate_the_stored_password(monkeypatch, "viewer")

    for round_number in range(ratelimit.MAX_ATTEMPTS):
        db.execute(update(User).where(User.username == "viewer").values(
            password_hash=PASSWORD_HASH))  # the previous round's rotation
        db.commit()
        client.cookies.clear()
        body = envelope(
            legacy_bearer(
                client,
                settings,
                {"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
            ),
            401,
        )
        assert body["error"]["message"] == "Invalid token", (round_number, body)

    assert seen["calls"] == ratelimit.MAX_ATTEMPTS
    assert ratelimit.snapshot() == {}, "moved-row refusals were charged to the login budget"
    client.cookies.clear()
    healthy = client.post(PLATFORM_LOGIN, json={"username": "viewer2", "password": COOKIE_PASSWORD})
    assert healthy.status_code == 200, healthy.text


def test_both_change_password_routes_run_the_same_budget_helper():
    """Structural, so the two cannot drift again.

    Parsed rather than grepped: a docstring that *mentions* the helper is not a call. The
    finding was two copies of one admission policy, one of which was empty, so what this
    pins is that there is exactly one copy — neither route may reach for `ratelimit`
    itself, and both must enter the shared context manager.
    """
    for module, name in (
        (routes, "change_password"),
        (platform_routes, "session_change_password"),
    ):
        source = textwrap.dedent(inspect.getsource(getattr(module, name)))
        calls = [
            node.func.id
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        ]
        attributes = [
            f"{node.func.value.id}.{node.func.attr}"
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
        ]
        assert "password_change_budget" in calls, (name, calls)
        assert [call for call in attributes if call.startswith("ratelimit.")] == [], (
            name,
            attributes,
        )

    # And the helper is one object, not two imports of two definitions.
    assert platform_routes.password_change_budget is routes.password_change_budget


# --------------------------------------------------------------------------- #
# 2. The `0006` downgrade under `--sql` (M-1). PostgreSQL only, as the revision is.
# --------------------------------------------------------------------------- #


def offline_downgrade_sql(url: URL | str) -> str:
    """`alembic downgrade 0006:0005 --sql`, captured, through Alembic's own API.

    `output_buffer` is where a `--sql` run writes its script, so this is the same text the
    operator's command prints — no connection is opened, which is the entire point of the
    mode and the reason this test needs no server.
    """
    buffer = io.StringIO()
    config = Config(ALEMBIC_INI, output_buffer=buffer)
    config.set_main_option(
        "sqlalchemy.url",
        url if isinstance(url, str) else url.render_as_string(hide_password=False),
    )
    alembic_command.downgrade(config, f"{HEAD_REVISION}:{PRIOR_REVISION}", sql=True)
    return buffer.getvalue()


def test_the_offline_downgrade_emits_the_lock_then_the_guard_then_the_alters(monkeypatch):
    """The order *is* the guarantee: a scan that runs before the lock is not a measurement.

    No server: `--sql` never connects, so this runs on either engine's suite. The URL is a
    synthetic placeholder that only has to parse as PostgreSQL, because `env.py` refuses
    any other scheme.
    """
    monkeypatch.setenv("SIGMA_DATABASE_URL", "postgresql+psycopg://sigma@localhost/offline_sql_probe")
    script = offline_downgrade_sql("postgresql+psycopg://sigma@localhost/offline_sql_probe")

    lock = script.index("LOCK TABLE audit_logs IN ACCESS EXCLUSIVE MODE")
    guard = script.index("DO $sigma_0006$")
    raise_at = script.index("RAISE EXCEPTION")
    actor_alter = script.index("ALTER COLUMN actor TYPE VARCHAR(80)")
    resource_alter = script.index("ALTER COLUMN resource TYPE VARCHAR(120)")
    assert lock < guard < raise_at < actor_alter < resource_alter, script

    # Both columns are scanned, inside the block, against their pre-`0006` widths.
    block = script[guard:raise_at]
    for column, old_width in OLD_WIDTHS.items():
        assert f"max(length({column}))" in block, (column, block)
        assert f"IF longest > {old_width} THEN" in block, (column, block)
    # One refusal, naming every breach, worded exactly as the online path words it.
    assert script.count("RAISE EXCEPTION") == 1, script
    assert "Cannot narrow audit_logs: stored audit entries would be truncated." in script
    assert "array_to_string(breaches, '; ')" in script
    # The scan has to be a measurement the server makes, not a value Python interpolated:
    # a `--sql` script is static and cannot carry a length read at generation time.
    assert "SELECT coalesce" in block and "INTO longest" in block, block


def test_the_online_downgrade_path_is_unchanged_by_the_offline_branch():
    """The offline branch is an early return, so the live downgrade is the same code it was.

    Parsed rather than grepped: what has to hold is the *shape* — one `is_offline_mode()`
    guard that returns, and after it the original connection-bound measure-and-raise, with
    no second mode check threaded through it.
    """
    body = ast.parse(textwrap.dedent(_downgrade_source())).body[0].body
    guard = body[0]
    assert isinstance(guard, ast.If), ast.dump(guard)
    assert "is_offline_mode" in ast.dump(guard.test), ast.dump(guard.test)
    assert isinstance(guard.body[-1], ast.Return), ast.dump(guard)
    rest = ast.dump(ast.Module(body=body[1:], type_ignores=[]))
    assert "get_bind" in rest and "RuntimeError" in rest, rest
    assert "is_offline_mode" not in rest, rest


def _downgrade_source() -> str:
    """`downgrade()`'s source, read from the revision file (it is not an importable module)."""
    path = (
        pathlib.Path(inspect.getfile(routes)).parent.parent
        / "migrations"
        / "versions"
        / "0006_audit_log_widths.py"
    )
    tree = ast.parse(path.read_text())
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "downgrade":
            return ast.get_source_segment(path.read_text(), node)
    raise AssertionError("0006_audit_log_widths.py has no downgrade()")


@pytest.fixture
def migration_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A throwaway database this test migrates by hand, revision by revision."""
    __tracebackhide__ = True
    with throwaway_database() as url:
        monkeypatch.setenv("SIGMA_DATABASE_URL", url.render_as_string(hide_password=False))
        yield url


def _libpq_url(url: URL) -> str:
    """The same target as a libpq connection string. These URLs carry no password."""
    assert url.password is None, "the test URL must not carry a password"
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def run_offline_sql(url: URL, script: str, tmp_path) -> subprocess.CompletedProcess:
    """Execute the generated script the way an operator would: `psql -f`, stopping on error.

    `ON_ERROR_STOP=1` is what turns the `DO` block's `RAISE EXCEPTION` into a non-zero
    exit instead of a message followed by more statements; the script carries its own
    `BEGIN`/`COMMIT`, so the ALTERs roll back with it.
    """
    path = tmp_path / "downgrade_0006.sql"
    path.write_text(script)
    return subprocess.run(
        ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-f", str(path), _libpq_url(url)],
        check=False,  # the non-zero exit *is* the measurement
        capture_output=True,
        text=True,
        timeout=PSQL_TIMEOUT,
    )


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


def _version(engine) -> str:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT version_num FROM alembic_version"))


def _insert_audit_row(engine, actor: str, resource: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_logs (actor, action, resource, detail_json, created_at)"
                " VALUES (:actor, 'w5_legacy_limit_probe', :resource, '{}', now())"
            ),
            {"actor": actor, "resource": resource},
        )


#: Each case is (id, actor, resource, the column the refusal must name). The third is the
#: one a narrowing ALTER would *not* raise on by itself: PostgreSQL's assignment cast
#: silently discards excess **trailing spaces**, so `'x' * 80 + ' '` would come through one
#: character shorter with no error anywhere — which is why the guard measures first.
_REFUSED = [
    ("actor-over-by-one", "a" * 81, "user:short", "actor"),
    ("resource-over-by-one", "short", "r" * 121, "resource"),
    ("actor-excess-is-only-a-trailing-space", "x" * 80 + " ", "user:short", "actor"),
]


@pytest.mark.skipif(shutil.which("psql") is None, reason="psql is not installed")
@requires_pg
@pytest.mark.parametrize(
    "actor,resource,named", [case[1:] for case in _REFUSED], ids=[case[0] for case in _REFUSED]
)
def test_pg_the_generated_offline_sql_refuses_an_over_long_value(
    migration_url, tmp_path, actor, resource, named
):
    """The `DO` block does on a static script what the online path does on a connection."""
    engine = create_engine(migration_url)
    try:
        alembic_command.upgrade(Config(ALEMBIC_INI), HEAD_REVISION)
        _insert_audit_row(engine, actor, resource)
        assert _widths(engine) == NEW_WIDTHS

        script = offline_downgrade_sql(migration_url)
        result = run_offline_sql(migration_url, script, tmp_path)

        assert result.returncode != 0, result.stdout
        assert "Cannot narrow audit_logs" in result.stderr, result.stderr
        assert f"audit_logs.{named} holds a value of" in result.stderr, result.stderr
        # Nothing was narrowed and the revision did not move: the raise aborted the whole
        # transaction, ALTERs included, exactly as the online `RuntimeError` does.
        assert _widths(engine) == NEW_WIDTHS, "a refused downgrade narrowed a column"
        assert _version(engine) == HEAD_REVISION
        with engine.connect() as conn:
            kept = conn.execute(
                text("SELECT actor, resource FROM audit_logs ORDER BY id DESC LIMIT 1")
            ).one()
        assert kept == (actor, resource), "the stored value was altered by a refused downgrade"
    finally:
        engine.dispose()


@pytest.mark.skipif(shutil.which("psql") is None, reason="psql is not installed")
@requires_pg
def test_pg_the_generated_offline_sql_succeeds_on_short_values(migration_url, tmp_path):
    """A non-zero exit above is a real refusal only if a conforming database gets through."""
    engine = create_engine(migration_url)
    try:
        alembic_command.upgrade(Config(ALEMBIC_INI), HEAD_REVISION)
        _insert_audit_row(engine, "a" * OLD_WIDTHS["actor"], "r" * OLD_WIDTHS["resource"])
        assert _widths(engine) == NEW_WIDTHS

        result = run_offline_sql(migration_url, offline_downgrade_sql(migration_url), tmp_path)

        assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
        assert _widths(engine) == OLD_WIDTHS
        assert _version(engine) == PRIOR_REVISION
        with engine.connect() as conn:
            kept = conn.execute(
                text("SELECT length(actor), length(resource) FROM audit_logs")
            ).one()
        assert kept == (OLD_WIDTHS["actor"], OLD_WIDTHS["resource"])
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# Hygiene for this module itself.
# --------------------------------------------------------------------------- #


def test_every_wait_in_this_module_is_bounded():
    """A regression that can block forever turns a suite into a hang."""
    source = pathlib.Path(__file__).read_text()
    unbounded = [
        f"{node.func.attr}() at line {node.lineno}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("wait", "join", "run")
        and not isinstance(node.func.value, ast.Constant)  # not str.join
        and not any(keyword.arg == "timeout" for keyword in node.keywords)
    ]
    assert unbounded == [], unbounded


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
