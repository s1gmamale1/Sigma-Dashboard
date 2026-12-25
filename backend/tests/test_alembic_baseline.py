"""Round-trip the Alembic baseline against a real PostgreSQL database.

Skipped unless ``SIGMA_TEST_PG_URL`` is set, because the thing under test is
exactly the behaviour SQLite cannot model (named CHECK constraints, real
ALTER support, ``timestamptz`` vs ``timestamp``). The default test run stays
SQLite-only and unaffected.

    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/sigma_don_test \
        pytest backend/tests/test_alembic_baseline.py

WARNING: point ``SIGMA_TEST_PG_URL`` at a throwaway database only. To start
from a known-empty state, the fixture drops and recreates the ``public``
schema. CI gives it a fresh ``postgres:17`` service container.

What it proves, in order:
  1. ``upgrade head`` succeeds on a virgin database;
  2. every table the models declare actually exists afterwards;
  3. autogenerate finds no difference between the migrated database and
     ``Base.metadata`` — i.e. the migration has not drifted from the models;
  4. ``downgrade base`` removes every one of those tables.
"""

from __future__ import annotations

import os

import pytest
from alembic import command as alembic_command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

# Importing `models` is what registers the tables on Base.metadata.
from backend.app import models  # noqa: F401
from backend.app.db import Base

PG_URL_ENV = "SIGMA_TEST_PG_URL"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ALEMBIC_INI = os.path.join(REPO_ROOT, "backend", "alembic.ini")

pytestmark = pytest.mark.skipif(
    not os.environ.get(PG_URL_ENV),
    reason=f"{PG_URL_ENV} is not set; PostgreSQL migration round-trip skipped",
)


def _normalize(url: str) -> str:
    """Mirror of ``migrations/env.py``: this repo ships psycopg 3, not psycopg2,
    so a bare ``postgresql://`` must be steered to the driver that exists.
    (env.py cannot be imported — importing it *runs* a migration.)"""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


@pytest.fixture
def pg_url(monkeypatch: pytest.MonkeyPatch) -> str:
    """Reset the target schema and point Alembic at it.

    ``env.py`` resolves ``SIGMA_DATABASE_URL`` ahead of everything else, so we
    set it here rather than passing the URL through alembic.ini: that keeps the
    test honest (it exercises the same resolution path the app and CI use) and
    stops an ambient ``SIGMA_DATABASE_URL`` from silently redirecting the run at
    the developer's own database.
    """
    url = _normalize(os.environ[PG_URL_ENV])
    monkeypatch.setenv("SIGMA_DATABASE_URL", url)

    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    return url


def _config() -> Config:
    cfg = Config(ALEMBIC_INI)
    # Quiet the per-revision INFO chatter in test output.
    cfg.set_main_option("sqlalchemy.url", "")
    return cfg


def test_baseline_upgrades_matches_models_and_downgrades(pg_url: str) -> None:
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

        # 3b. ADR 0003 sessions table: pin the constraints autogenerate is weak on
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
        assert all(not cols[n]["nullable"] for n in ("token_hash", "csrf_hash", "user_id"))

        # 4. downgrade removes every model table. `alembic_version` is Alembic's
        #    own bookkeeping and is expected to survive.
        alembic_command.downgrade(cfg, "base")
        remaining = set(inspect(engine).get_table_names()) - {"alembic_version"}
        assert remaining == set(), f"downgrade base left tables behind: {sorted(remaining)}"
    finally:
        engine.dispose()
