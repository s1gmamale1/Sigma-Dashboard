"""Run the suite's database-backed tests against a real PostgreSQL server.

Opt in with ``SIGMA_TEST_PG_URL``; with it unset every fixture built on this
module stays on fast in-memory SQLite, so the default run is unchanged.

    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests

Three rules shape everything here, the first two from the PR #11 review and the
third from the W2 review:

1. **The supplied URL is a server (maintenance) connection, never the database
   under test.** An earlier iteration of the PostgreSQL fixtures got a virgin
   schema by running ``DROP SCHEMA public CASCADE`` on whatever the env var
   named — one stray variable away from erasing a developer's own database.
   Instead each session CREATEs its own ``sigma_test_<uuid8>`` database, which
   is virgin by construction and disposable by definition, and DROPs only that.
   No schema in the supplied database is ever touched.
2. **No credentials in output.** Our own messages render the URL with the
   password hidden *and the query string reduced to ``host``/``port``*, and
   anything raised out of the driver is re-raised with the password scrubbed,
   because a fixture error is printed in full by pytest. A URL carries secrets
   in more places than ``userinfo``: ``?password=`` is a documented libpq
   parameter, so no query parameter is rendered unless it is on the whitelist.
3. **The connection is proved to be on the throwaway database before anything
   destructive runs.** ``URL.set(database=...)`` rewrites only the path, and
   *keeps the query string* — so a maintenance URL carrying ``?dbname=live``
   yields a "throwaway" URL that psycopg resolves to ``live``, because libpq
   honours the ``dbname`` keyword over the path. ``?service=`` is the same hole
   one indirection further out (a ``pg_service.conf`` section supplies
   host/port/dbname). Both are **refused** while parsing the env var, both are
   stripped when a throwaway URL is built, and every connection that is about
   to be migrated or truncated first asks the server ``SELECT
   current_database()`` and compares it to the name this module minted.

``backend/tests/test_alembic_baseline.py`` deliberately keeps its own, narrower
copy of the create/drop dance: it is the test of the migration machinery, so it
must not call a helper that itself runs ``upgrade head``. It does import the URL
guards below, which only parse and compare strings.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import quote_plus

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Connection, Engine, make_url

# Importing `models` is what registers the tables on Base.metadata.
from backend.app import models  # noqa: F401
from backend.app.db import Base

PG_URL_ENV = "SIGMA_TEST_PG_URL"
APP_URL_ENV = "SIGMA_DATABASE_URL"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ALEMBIC_INI = os.path.join(REPO_ROOT, "backend", "alembic.ini")

# This repo ships psycopg 3, not psycopg2, so the bare scheme (what CI services
# and compose snippets hand out) must be steered to the driver that exists.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")

#: Query parameters that override the database named by the URL path. libpq
#: honours the ``dbname`` keyword over the path, and ``service`` names a
#: ``pg_service.conf`` section that can supply host, port *and* dbname. Either
#: one turns ``URL.set(database=throwaway)`` into a no-op and would point
#: ``upgrade head`` / ``TRUNCATE`` at the supplied database instead.
OVERRIDING_QUERY_KEYS = ("dbname", "service")

#: The only query parameters :func:`safe` will render. Everything else is
#: withheld by count: ``?password=`` is the obvious leak, and an unrecognised
#: key may carry anything at all.
RENDERABLE_QUERY_KEYS = ("host", "port")

#: Query parameters whose *value* is a credential, harvested for scrubbing.
SECRET_QUERY_KEYS = ("password", "sslpassword")

#: Database names this module is willing to TRUNCATE or migrate. Every fixture
#: that creates a throwaway database mints its name with one of these prefixes,
#: so the check doubles as "is this a database we created?".
THROWAWAY_PREFIXES = ("sigma_test_", "sigma_alembic_test_", "sigma_reconcile_test_")

requires_pg = pytest.mark.skipif(
    not os.environ.get(PG_URL_ENV),
    reason=f"{PG_URL_ENV} is not set; PostgreSQL-only test skipped",
)


class PgFixtureError(RuntimeError):
    """A PostgreSQL fixture refused to run, or could not.

    Every message raised as one of these is written here and is safe to print:
    it quotes database and parameter *names*, never a URL and never a value.
    """


def normalize_url(url: str) -> str:
    """``postgresql://`` / ``postgres://`` → ``postgresql+psycopg://``."""
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def overriding_query_keys(url: URL) -> list[str]:
    """The database-overriding query parameters present on ``url``, if any."""
    return sorted({key for key in url.query if key.lower() in OVERRIDING_QUERY_KEYS})


def require_no_database_override(url: URL) -> URL:
    """Refuse a URL whose query string can redirect the connection.

    This is the isolation bypass the W2 review found: the fixtures below treat
    the supplied URL as a *server* connection and CREATE/DROP their own database
    on it, which is only safe while the database a connection lands on is the one
    the URL path names.
    """
    offending = overriding_query_keys(url)
    if offending:
        raise PgFixtureError(
            f"{PG_URL_ENV} carries the query parameter(s)"
            f" {', '.join(offending)}, which override the database named by the"
            " URL itself (libpq honours ?dbname= over the URL path, and"
            " ?service= reads host, port and dbname out of pg_service.conf)."
            " These fixtures CREATE, migrate, TRUNCATE and DROP a throwaway"
            " database, so a URL that can silently resolve somewhere else is"
            " refused. Name the maintenance database in the URL path instead."
            " The value is withheld: it may contain a password."
        )
    return url


def validate_admin_url(url: URL) -> URL:
    """Scheme, database name and query string of the maintenance URL.

    A SQLite URL or a PostgreSQL URL with no database both used to be accepted
    here; the first cannot CREATE DATABASE at all, and the second connects to
    the server's default database (usually the role's own name), which is
    exactly the database these fixtures promise never to touch.
    """
    # get_backend_name() drops the driver: postgresql+psycopg -> postgresql.
    if url.get_backend_name() not in ("postgres", "postgresql"):
        raise PgFixtureError(
            f"{PG_URL_ENV} must be a PostgreSQL URL (postgresql://,"
            f" postgresql+psycopg:// or postgres://), not {url.drivername}://."
            " These fixtures CREATE and DROP a throwaway database on the server"
            " it names, which no other backend can do. Value withheld."
        )
    if not (url.database or "").strip():
        raise PgFixtureError(
            f"{PG_URL_ENV} names no database. A {url.drivername}:// URL with no"
            " /dbname connects to the server's default database, which is the one"
            " database these fixtures must never land on — name the maintenance"
            " database explicitly (…@host:5432/postgres, or"
            " …@/postgres?host=/tmp over a unix socket). Value withheld."
        )
    return require_no_database_override(url)


def parse_url(raw: str) -> URL:
    """``make_url`` + :func:`validate_admin_url`, with nothing echoed on failure.

    ``ArgumentError`` embeds the string it failed on, on some SQLAlchemy
    versions, so a malformed URL carrying a password would print the password.
    Nothing from the original exception is re-raised or chained.
    """
    try:
        parsed = make_url(normalize_url(raw))
    except Exception:  # noqa: BLE001 — see docstring
        raise PgFixtureError(
            f"{PG_URL_ENV} is not a parsable database URL. Its value is withheld"
            " from this message because it may contain a password; the expected"
            " form is postgresql+psycopg://user:password@host:port/dbname."
        ) from None
    return validate_admin_url(parsed)


def pg_url_from_env() -> URL | None:
    """The configured maintenance URL, normalized and validated — or None when
    PostgreSQL is off."""
    raw = os.environ.get(PG_URL_ENV)
    return parse_url(raw) if raw else None


def throwaway_target(admin_url: URL, db_name: str) -> URL:
    """The URL of the throwaway database ``db_name`` on ``admin_url``'s server.

    ``URL.set(database=...)`` alone is not enough: it rewrites the path and keeps
    the query string, so a ``?dbname=`` left on the maintenance URL would win at
    connect time. :func:`parse_url` already refuses such a URL; stripping the
    keys here as well means a target built from a hand-made URL (a test, a
    future caller) cannot carry the bypass back in.
    """
    query = {k: v for k, v in admin_url.query.items() if k.lower() not in OVERRIDING_QUERY_KEYS}
    return URL.create(
        drivername=admin_url.drivername,
        username=admin_url.username,
        password=admin_url.password,
        host=admin_url.host,
        port=admin_url.port,
        database=db_name,
        query=query,
    )


def safe(url: URL) -> str:
    """Render a URL for human eyes: password hidden, query string whitelisted.

    Only ``host`` and ``port`` survive — they are what makes a unix-socket URL
    readable and neither can be a credential. Anything else is reported as a
    count, because ``?password=`` is a real libpq parameter and an unknown key
    could be anything.
    """
    kept = {k: v for k, v in url.query.items() if k.lower() in RENDERABLE_QUERY_KEYS}
    withheld = len(url.query) - len(kept)
    rendered = URL.create(
        drivername=url.drivername,
        username=url.username,
        password=url.password,
        host=url.host,
        port=url.port,
        database=url.database,
        query=kept,
    ).render_as_string(hide_password=True)
    if withheld:
        rendered += f" [+{withheld} query parameter(s) withheld]"
    return rendered


def _secrets(url: URL) -> set[str]:
    """Every credential ``url`` carries, decoded and percent-encoded."""
    values: set[str] = set()
    candidates = [url.password]
    for key, value in url.query.items():
        if key.lower() in SECRET_QUERY_KEYS:
            candidates.extend(value if isinstance(value, tuple) else [value])
    for candidate in candidates:
        if candidate:
            values.add(str(candidate))
            values.add(quote_plus(str(candidate)))
    return values


def _scrub(message: str, url: URL) -> str:
    """Remove `url`'s credentials from a driver message, raw and encoded."""
    for form in sorted(_secrets(url), key=len, reverse=True):
        message = message.replace(form, "***")
    return message


def _reraise(what: str, exc: Exception, url: URL) -> None:
    """Re-raise `exc` with the credentials stripped.

    ``from None``, not ``from exc``: chaining would print the original,
    unscrubbed message right underneath this one.
    """
    raise PgFixtureError(
        f"{what} ({safe(url)}): {type(exc).__name__}: {_scrub(str(exc), url)}"
    ) from None


def assert_connected_database(conn: Connection, expected: str) -> None:
    """Ask the server which database this connection actually landed on.

    The authority on that is the server, not the URL: libpq resolves
    ``?dbname=``, ``?service=``, ``PGDATABASE`` and the path, and only it knows
    the answer. Called before every migration and every TRUNCATE. Database names
    are not credentials, so both sides of the comparison can be printed.
    """
    actual = conn.execute(text("SELECT current_database()")).scalar_one()
    if actual != expected:
        raise PgFixtureError(
            f"connection landed on database {actual!r}, not the throwaway"
            f" database {expected!r} this fixture created. Refusing to migrate or"
            " truncate it. A query parameter (?dbname= / ?service=), PGDATABASE,"
            " or a pg_service.conf entry can redirect a connection away from the"
            " database its URL names."
        )


def require_throwaway_database(conn: Connection) -> str:
    """Refuse to run a destructive statement outside a throwaway database.

    The last line of defence, independent of every URL check above: whatever the
    URL said, the database the server reports must be one this module minted.
    """
    actual = str(conn.execute(text("SELECT current_database()")).scalar_one())
    if not actual.startswith(THROWAWAY_PREFIXES):
        raise PgFixtureError(
            f"refusing to TRUNCATE database {actual!r}: it is not a throwaway"
            f" database created by these fixtures (expected a name starting with"
            f" one of {', '.join(THROWAWAY_PREFIXES)})."
        )
    return actual


def verify_throwaway(url: URL, db_name: str) -> None:
    """Connect to ``url`` once and prove it is ``db_name``, nothing else."""
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert_connected_database(conn, db_name)
    except PgFixtureError:
        raise
    except Exception as exc:  # noqa: BLE001 — scrub before it reaches pytest
        _reraise(f"could not connect to the test database {db_name}", exc, url)
    finally:
        engine.dispose()


@contextmanager
def _env_var(name: str, value: str) -> Iterator[None]:
    """Set an environment variable for the duration of the block.

    `monkeypatch` would be the obvious tool, but it is function-scoped and the
    throwaway database is created once per session.
    """
    missing = object()
    previous: object = os.environ.get(name, missing)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is missing:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous  # type: ignore[arg-type]


@contextmanager
def throwaway_database() -> Iterator[URL]:
    """CREATE a uniquely-named database on the configured server, yield its URL,
    DROP it afterwards.

    ``WITH (FORCE)`` on the drop terminates any connection a test left behind (a
    pooled engine, or a session aborted by a failing assert) so teardown cannot
    hang and leak the database.
    """
    admin_url = pg_url_from_env()
    assert admin_url is not None, f"{PG_URL_ENV} is not set"
    db_name = f"sigma_test_{uuid.uuid4().hex[:8]}"
    target = throwaway_target(admin_url, db_name)

    # CREATE/DROP DATABASE cannot run inside a transaction block.
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        except Exception as exc:  # noqa: BLE001 — scrub before it reaches pytest
            _reraise(f"could not create test database {db_name}", exc, admin_url)
        try:
            # Before anything is migrated or truncated: prove the target URL
            # really resolves to the database just created.
            verify_throwaway(target, db_name)
            yield target
        finally:
            with admin_engine.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
    finally:
        admin_engine.dispose()


def migrate_to_head(url: URL) -> None:
    """Build the schema the way production does: ``alembic upgrade head``.

    The URL is handed over through ``SIGMA_DATABASE_URL`` rather than
    ``alembic.ini`` because that is the resolution path the app and CI use, and
    because an ambient value would otherwise redirect the run (env.py treats a
    programmatic URL plus a *different* env var as a configuration conflict).

    The target is re-verified here rather than trusted from the caller: this is
    the function that writes a schema, so it is where "which database is this,
    really?" has to be answered.
    """
    assert url.database, "migrate_to_head needs a URL that names a database"
    verify_throwaway(url, url.database)
    with _env_var(APP_URL_ENV, url.render_as_string(hide_password=False)):
        try:
            alembic_command.upgrade(Config(ALEMBIC_INI), "head")
        except Exception as exc:  # noqa: BLE001 — scrub before it reaches pytest
            _reraise("alembic upgrade head failed", exc, url)


def make_engine(url: URL) -> Engine:
    return create_engine(url)


def truncate_all(engine: Engine) -> None:
    """Return the migrated database to its empty state between tests.

    One statement over every model table: ``RESTART IDENTITY`` resets the
    sequences so ids start at 1 for each test (matching the SQLite runs), and
    ``CASCADE`` makes the order of the table list irrelevant. Alembic's own
    ``alembic_version`` is not a model table and is deliberately left alone —
    truncating it would un-migrate the database.

    The server is asked which database it is before the statement runs: a
    ``TRUNCATE`` that landed on a developer's own database would be silent and
    irreversible.
    """
    tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    with engine.begin() as conn:
        require_throwaway_database(conn)
        conn.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
