"""Alembic environment for the Sigma Dashboard schema.

Target metadata comes from the application models (``backend.app.db.Base`` +
``backend.app.models``), never from a database snapshot, so a migration is
always judged against the code that the app actually runs.

The target database must be named **explicitly**, and must be PostgreSQL. There
is deliberately no fallback to the app's ``sqlite:///./dashboard.db`` default:
silently migrating whatever database happened to be configured — a developer's
SQLite file, or the production URL an ambient env var points at — is the one
mistake a migration tool must not make. Resolution order:

  1. ``sqlalchemy.url`` set programmatically on the config (used by tests);
  2. the ``SIGMA_DATABASE_URL`` environment variable;
  3. ``SIGMA_DATABASE_URL`` in the ``.env`` file the app itself reads.

Anything missing or non-PostgreSQL aborts the run. If (1) and (2) both name a
database and they disagree, that is reported as a conflicting configuration
instead of letting the ambient env var quietly win.

A bare ``postgresql://`` URL is rewritten to ``postgresql+psycopg://``: this
repo pins psycopg 3, not psycopg2, and CI/compose snippets habitually hand out
the bare scheme, which SQLAlchemy would otherwise resolve to the missing
psycopg2 driver.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from alembic import util as alembic_util
from sqlalchemy import engine_from_config, pool

ENV_VAR = "SIGMA_DATABASE_URL"

# What SQLAlchemy needs, and the spellings that get rewritten to it.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")  # plain + Heroku-style alias


def _normalize(url: str) -> str:
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def _scheme(url: str) -> str:
    return url.split("://", 1)[0].lower()


def _is_postgres(url: str) -> bool:
    scheme = _scheme(url)
    return scheme in ("postgres", "postgresql") or scheme.startswith("postgresql+")


def _dotenv_url() -> str | None:
    """Read ``SIGMA_DATABASE_URL`` out of the app's own ``.env`` *without*
    importing the app.

    ``backend.app.db`` calls ``create_engine`` at module import time from
    ``Settings``, which reads ``.env``, so a bare ``postgresql://`` configured
    there would raise ``ModuleNotFoundError: psycopg2`` during the import below —
    before anything here could normalize it. Reading the file directly lets this
    module put the normalized URL into the environment first, where it outranks
    ``.env`` in pydantic-settings' precedence order.
    """
    from dotenv import dotenv_values  # a hard dependency of pydantic-settings

    return dotenv_values(".env").get(ENV_VAR) or None


def _resolve_url() -> str:
    """Return the explicit PostgreSQL URL to migrate, or abort.

    Error messages quote only the URL *scheme*, never the URL, so a password in
    a connection string never reaches the log.
    """
    env_url = os.environ.get(ENV_VAR) or None
    configured = config.get_main_option("sqlalchemy.url", None) or None

    if configured and env_url and _normalize(configured) != _normalize(env_url):
        raise alembic_util.CommandError(
            "conflicting database configuration: sqlalchemy.url was set"
            f" programmatically but {ENV_VAR} names a different database."
            " Refusing to guess which one to migrate — unset one of them."
        )

    url = configured or env_url or _dotenv_url()
    if not url:
        raise alembic_util.CommandError(
            f"no target database: set {ENV_VAR} to an explicit PostgreSQL URL"
            " (postgresql://… or postgresql+psycopg://…) before running alembic."
            " There is no default; the app's sqlite fallback is never migrated."
        )
    if not _is_postgres(url):
        raise alembic_util.CommandError(
            f"{ENV_VAR} must be a PostgreSQL URL (postgresql:// ,"
            f" postgresql+psycopg:// or postgres://), not {_scheme(url)}://."
            " This schema is PostgreSQL-only; refusing to migrate it."
        )
    return _normalize(url)


config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Resolved and exported *before* the app imports below — see _dotenv_url().
DATABASE_URL = _resolve_url()
os.environ[ENV_VAR] = DATABASE_URL

# `prepend_sys_path = %(here)s/..` in alembic.ini puts the repo root on sys.path,
# so `backend.*` imports resolve the same way they do for the app and pytest.
# Importing `models` is what registers every table on Base.metadata.
from backend.app import models  # noqa: F401
from backend.app.db import Base

target_metadata = Base.metadata


def get_url() -> str:
    return DATABASE_URL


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
