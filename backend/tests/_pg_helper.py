"""Run the suite's database-backed tests against a real PostgreSQL server.

Opt in with ``SIGMA_TEST_PG_URL``; with it unset every fixture built on this
module stays on fast in-memory SQLite, so the default run is unchanged.

    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests

Two rules shape everything here, both from the PR #11 review:

1. **The supplied URL is a server (maintenance) connection, never the database
   under test.** An earlier iteration of the PostgreSQL fixtures got a virgin
   schema by running ``DROP SCHEMA public CASCADE`` on whatever the env var
   named — one stray variable away from erasing a developer's own database.
   Instead each session CREATEs its own ``sigma_test_<uuid8>`` database, which
   is virgin by construction and disposable by definition, and DROPs only that.
   No schema in the supplied database is ever touched.
2. **No credentials in output.** Our own messages render the URL with the
   password hidden, and anything raised out of the driver is re-raised with the
   password scrubbed, because a fixture error is printed in full by pytest.

``backend/tests/test_alembic_baseline.py`` deliberately keeps its own, narrower
copy of the create/drop dance: it is the test of the migration machinery, so it
must not import a helper that itself runs ``upgrade head``.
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
from sqlalchemy.engine import URL, Engine, make_url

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

requires_pg = pytest.mark.skipif(
    not os.environ.get(PG_URL_ENV),
    reason=f"{PG_URL_ENV} is not set; PostgreSQL-only test skipped",
)


def normalize_url(url: str) -> str:
    """``postgresql://`` / ``postgres://`` → ``postgresql+psycopg://``."""
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def pg_url_from_env() -> URL | None:
    """The configured maintenance URL, normalized — or None when PG is off."""
    raw = os.environ.get(PG_URL_ENV)
    return make_url(normalize_url(raw)) if raw else None


def safe(url: URL) -> str:
    """Render a URL for human eyes: password replaced by ``***``."""
    return url.render_as_string(hide_password=True)


def _scrub(message: str, url: URL) -> str:
    """Remove `url`'s password from a driver message, raw and percent-encoded."""
    password = url.password
    if password:
        for form in (password, quote_plus(password)):
            message = message.replace(form, "***")
    return message


def _reraise(what: str, exc: Exception, url: URL) -> None:
    """Re-raise `exc` with the password stripped.

    ``from None``, not ``from exc``: chaining would print the original,
    unscrubbed message right underneath this one.
    """
    raise RuntimeError(
        f"{what} ({safe(url)}): {type(exc).__name__}: {_scrub(str(exc), url)}"
    ) from None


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
    target = admin_url.set(database=db_name)

    # CREATE/DROP DATABASE cannot run inside a transaction block.
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        except Exception as exc:  # noqa: BLE001 — scrub before it reaches pytest
            _reraise(f"could not create test database {db_name}", exc, admin_url)
        try:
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
    """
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
    """
    tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
