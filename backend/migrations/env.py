"""Alembic environment for the Sigma Dashboard schema.

Target metadata comes from the application models (``backend.app.db.Base`` +
``backend.app.models``), never from a database snapshot, so a migration is
always judged against the code that the app actually runs.

URL resolution order:
  1. ``SIGMA_DATABASE_URL`` (the app's own env var — ``Settings`` uses the
     ``SIGMA_`` prefix, so this is the same knob the app reads).
  2. ``sqlalchemy.url`` set programmatically on the config (used by tests).
  3. ``backend.app.config.get_settings().database_url`` (the app default).

A bare ``postgresql://`` URL is rewritten to ``postgresql+psycopg://``: this
repo pins psycopg 3, not psycopg2, and CI/compose snippets habitually hand out
the bare scheme, which SQLAlchemy would otherwise resolve to the missing
psycopg2 driver.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool


def _normalize(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    if url.startswith("postgres://"):  # Heroku-style alias
        return "postgresql+psycopg://" + url[len("postgres://") :]
    return url


def _normalize_env() -> None:
    """Rewrite SIGMA_DATABASE_URL in place *before* anything imports the app.

    This has to happen first: ``backend.app.db`` calls ``create_engine`` at
    module import time, so a bare ``postgresql://`` URL would blow up with
    ``ModuleNotFoundError: psycopg2`` during the import below — long before
    ``get_url()`` ever got the chance to fix it up.
    """
    url = os.environ.get("SIGMA_DATABASE_URL")
    if url:
        os.environ["SIGMA_DATABASE_URL"] = _normalize(url)


_normalize_env()

# `prepend_sys_path = %(here)s/..` in alembic.ini puts the repo root on sys.path,
# so `backend.*` imports resolve the same way they do for the app and pytest.
# Importing `models` is what registers every table on Base.metadata.
from backend.app import models  # noqa: F401
from backend.app.db import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_url() -> str:
    env_url = os.environ.get("SIGMA_DATABASE_URL")
    if env_url:
        return _normalize(env_url)

    configured = config.get_main_option("sqlalchemy.url", None)
    if configured:
        return _normalize(configured)

    from backend.app.config import get_settings

    return _normalize(get_settings().database_url)


# Options shared by offline and online runs. `compare_type` / `compare_server_default`
# make `alembic check` catch a column whose type or default drifted from the model,
# not just added/dropped tables and columns.
CONTEXT_OPTS = {
    "target_metadata": target_metadata,
    "compare_type": True,
    "compare_server_default": True,
    # SQLite cannot ALTER most things in place; harmless on PostgreSQL.
    "render_as_batch": True,
}


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **CONTEXT_OPTS,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = get_url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(connection=connection, **CONTEXT_OPTS)
        with context.begin_transaction():
            context.run_migrations()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
