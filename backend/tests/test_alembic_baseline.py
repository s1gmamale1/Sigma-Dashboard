"""Round-trip the Alembic baseline against a real PostgreSQL database.

The round-trip is skipped unless ``SIGMA_TEST_PG_URL`` is set, because the thing
under test is exactly the behaviour SQLite cannot model (named CHECK
constraints, real ALTER support, ``timestamptz`` vs ``timestamp``). The default
test run stays SQLite-only and unaffected.

    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests/test_alembic_baseline.py

``SIGMA_TEST_PG_URL`` is a **server (maintenance) connection**, not the database
under test: the fixture CREATEs a uniquely-named throwaway database, migrates
that, and DROPs it in teardown. The database the URL itself names is only ever
connected to — never dropped, and no schema in it is touched.

What it proves, in order:
  1. ``upgrade head`` succeeds on a virgin database;
  2. every table the models declare actually exists afterwards;
  3. autogenerate finds no difference between the migrated database and
     ``Base.metadata`` — i.e. the migration has not drifted from the models;
  3b. the constraints autogenerate does *not* compare — FK ``ON DELETE``, and
     every named CHECK — match the models when read back off the server;
  4. ``downgrade base`` removes every one of those tables.

The guard tests at the bottom run without PostgreSQL: they pin env.py's refusal
to migrate an implicit or non-PostgreSQL target.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import CheckConstraint, create_engine, inspect, text
from sqlalchemy.engine import URL

# Importing `models` is what registers the tables on Base.metadata.
from backend.app import models  # noqa: F401
from backend.app.db import Base

# Only the URL guards and the credential-safe engine boundary are borrowed from
# the shared helper — they parse and compare strings and open at most a
# `SELECT current_database()`. The create/drop dance below stays local on
# purpose: this file is the test of the migration machinery, so it must not call
# a helper that runs `upgrade head`.
from backend.tests._pg_helper import (
    PG_URL_ENV,
    _reraise,
    engine_for,
    parse_url,
    throwaway_target,
    verify_throwaway,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ALEMBIC_INI = os.path.join(REPO_ROOT, "backend", "alembic.ini")

requires_pg = pytest.mark.skipif(
    not os.environ.get(PG_URL_ENV),
    reason=f"{PG_URL_ENV} is not set; PostgreSQL migration round-trip skipped",
)


@pytest.fixture
def pg_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """Create a throwaway database, point Alembic at it, drop it afterwards.

    An earlier version of this fixture got its virgin schema by running ``DROP
    SCHEMA public CASCADE`` on whatever ``SIGMA_TEST_PG_URL`` named — one stray
    env var away from erasing a developer's own database. Instead the supplied
    URL is treated as a maintenance connection and each run gets its own
    ``sigma_alembic_test_<uuid8>`` database, which is virgin by construction and
    disposable by definition.

    ``parse_url`` refuses a maintenance URL whose query string can redirect the
    connection (``?dbname=`` / ``?service=``), ``throwaway_target`` strips those
    keys from the URL it builds, and ``verify_throwaway`` asks the server
    ``SELECT current_database()`` before ``upgrade head`` is allowed to run —
    because ``URL.set(database=...)`` rewrites only the path, and libpq honours
    ``?dbname=`` over the path.

    ``env.py`` resolves ``SIGMA_DATABASE_URL`` ahead of ``.env``, so the URL is
    handed over that way rather than through alembic.ini: it exercises the same
    resolution path the app and CI use, and it stops an ambient
    ``SIGMA_DATABASE_URL`` from redirecting the run somewhere else.
    """
    __tracebackhide__ = True
    admin_url = parse_url(os.environ[PG_URL_ENV])
    db_name = f"sigma_alembic_test_{uuid.uuid4().hex[:8]}"
    target = throwaway_target(admin_url, db_name)

    # CREATE/DROP DATABASE cannot run inside a transaction block. Construction,
    # the CREATE and the teardown DROP are all credential-bearing boundaries —
    # `create_engine` quotes a rejected query parameter through `repr`, and
    # pytest prints a fixture or teardown error in full — so each one reports
    # through `_reraise`, which quotes none of the driver's own text.
    admin_engine = engine_for(
        admin_url, "could not build a maintenance engine", isolation_level="AUTOCOMMIT"
    )
    try:
        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        except Exception as exc:  # noqa: BLE001 — withhold before it reaches pytest
            _reraise(f"could not create test database {db_name}", exc, admin_url)
        try:
            verify_throwaway(target, db_name)
            monkeypatch.setenv("SIGMA_DATABASE_URL", target.render_as_string(hide_password=False))
            yield target
        finally:
            # FORCE terminates any connection the test left behind (a pooled
            # engine, or a session aborted by a failing assert) so the drop
            # cannot hang and leak the database.
            try:
                with admin_engine.connect() as conn:
                    conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
            except Exception as exc:  # noqa: BLE001 — withhold before it reaches pytest
                _reraise(f"could not drop test database {db_name}", exc, admin_url)
    finally:
        admin_engine.dispose()


def _config() -> Config:
    return Config(ALEMBIC_INI)


def _expected_check_constraints() -> dict[str, set[str]]:
    """Named CHECK constraints per table, straight off ``Base.metadata``."""
    expected: dict[str, set[str]] = {}
    for table in Base.metadata.tables.values():
        names = {
            c.name
            for c in table.constraints
            if isinstance(c, CheckConstraint) and c.name is not None
        }
        if names:
            expected[table.name] = names
    return expected


@requires_pg
def test_baseline_upgrades_matches_models_and_downgrades(pg_url: URL) -> None:
    __tracebackhide__ = True
    cfg = _config()
    expected_tables = set(Base.metadata.tables)
    assert expected_tables, "no model tables registered — check the models import"

    alembic_command.upgrade(cfg, "head")

    engine = create_engine(pg_url)
    try:
        # 2. every model table exists
        present = set(inspect(engine).get_table_names())
        missing = sorted(expected_tables - present)
        assert not missing, f"upgrade head did not create: {missing}"

        # 3. no drift between the migrated database and the models. Same
        #    comparison options as env.py, so this agrees with `alembic check`.
        with engine.connect() as conn:
            context = MigrationContext.configure(
                conn,
                opts={
                    "compare_type": True,
                    "compare_server_default": True,
                    "target_metadata": Base.metadata,
                },
            )
            diff = compare_metadata(context, Base.metadata)
        assert diff == [], f"schema drifted from models: {diff}"

        # 3a. ADR 0003 sessions table: pin the constraints autogenerate is weak on
        #     (FK ON DELETE is not compared by `compare_metadata`).
        insp = inspect(engine)
        indexes = {ix["name"]: ix for ix in insp.get_indexes("auth_sessions")}
        assert indexes["ix_auth_sessions_token_hash"]["unique"] is True
        assert indexes["ix_auth_sessions_token_hash"]["column_names"] == ["token_hash"]
        assert indexes["ix_auth_sessions_user_id"]["column_names"] == ["user_id"]
        assert indexes["ix_auth_sessions_expires_at"]["column_names"] == ["expires_at"]
        (fk,) = insp.get_foreign_keys("auth_sessions")
        assert fk["referred_table"] == "users" and fk["constrained_columns"] == ["user_id"]
        assert (fk.get("options") or {}).get("ondelete", "").upper() == "CASCADE"
        cols = {c["name"]: c for c in insp.get_columns("auth_sessions")}
        for name in ("created_at", "expires_at", "last_used_at", "revoked_at"):
            assert getattr(cols[name]["type"], "timezone", False) is True, name
        assert cols["revoked_at"]["nullable"] is True

        # 3a'. No naive timestamps anywhere (TimestampMixin is timezone-aware
        #      since W1): every datetime column on the server is timestamptz.
        naive = [
            f"{t}.{c['name']}"
            for t in insp.get_table_names()
            if t != "alembic_version"
            for c in insp.get_columns(t)
            if str(c["type"]).upper().startswith("TIMESTAMP")
            and not getattr(c["type"], "timezone", False)
        ]
        assert naive == [], f"naive timestamp columns: {naive}"
        assert all(not cols[n]["nullable"] for n in ("token_hash", "csrf_hash", "user_id"))

        # 3b. CHECK constraints: `compare_metadata` ignores them entirely, so a
        #     migration that dropped `ck_attendance_status` or renamed
        #     `ck_goal_progress` would pass step 3 and silently stop enforcing the
        #     enum/range. Read them back off the server and demand that every
        #     table's set of CHECK names matches the models exactly, with a
        #     non-empty expression behind each name.
        expected_checks = _expected_check_constraints()
        assert expected_checks, "no named CHECK constraints on the models — check the import"
        for table_name, names in sorted(expected_checks.items()):
            actual = {
                c["name"]: c for c in insp.get_check_constraints(table_name) if c.get("name")
            }
            assert set(actual) == names, (
                f"{table_name}: CHECK constraints in the database"
                f" {sorted(actual)} != models {sorted(names)}"
            )
            for name in sorted(names):
                assert (actual[name].get("sqltext") or "").strip(), (
                    f"{table_name}.{name} exists but carries no expression"
                )

        # 4. downgrade removes every model table. `alembic_version` is Alembic's
        #    own bookkeeping and is expected to survive.
        alembic_command.downgrade(cfg, "base")
        remaining = set(inspect(engine).get_table_names()) - {"alembic_version"}
        assert remaining == set(), f"downgrade base left tables behind: {sorted(remaining)}"
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# env.py target guards — no PostgreSQL needed: each case must be refused before
# env.py ever opens a connection.
# --------------------------------------------------------------------------- #


def test_env_refuses_implicit_target(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With nothing configured, the run must abort instead of quietly migrating
    the app's `sqlite:///./dashboard.db` default."""
    monkeypatch.delenv("SIGMA_DATABASE_URL", raising=False)
    # alembic.ini and prepend_sys_path are absolute, so an empty cwd only hides
    # a developer's own `.env` from the `.env` lookup in env.py.
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CommandError, match="no target database"):
        alembic_command.upgrade(_config(), "head")


def test_env_refuses_non_postgres_target(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIGMA_DATABASE_URL", "sqlite:///./dashboard.db")

    with pytest.raises(CommandError, match="must be a PostgreSQL URL"):
        alembic_command.upgrade(_config(), "head")


def test_env_refuses_conflicting_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """A programmatically-set URL plus a *different* ambient SIGMA_DATABASE_URL is
    a configuration conflict, not a precedence question."""
    monkeypatch.setenv("SIGMA_DATABASE_URL", "postgresql://localhost/ambient_db")
    cfg = _config()
    cfg.set_main_option("sqlalchemy.url", "postgresql://localhost/configured_db")

    with pytest.raises(CommandError, match="conflicting database configuration"):
        alembic_command.upgrade(cfg, "head")
