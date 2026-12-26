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

The URL must also *name a database*. ``postgresql://user@host:5432`` connects to
the server's default database (usually the role's own name), so a URL with no
``/dbname`` would migrate whatever that happens to be — the same accident as
migrating an implicit target, one slash later.

A bare ``postgresql://`` URL is rewritten to ``postgresql+psycopg://``: this
repo pins psycopg 3, not psycopg2, and CI/compose snippets habitually hand out
the bare scheme, which SQLAlchemy would otherwise resolve to the missing
psycopg2 driver.

**No error raised here ever contains the URL.** A connection string carries a
password, and alembic prints its errors to the console and the log. Messages
quote the parsed *driver name* and nothing else; the URL is parsed through
``make_url`` with its ``ArgumentError`` swallowed (that exception embeds the
string it failed on), and a message that comes from a driver instead of from
here is **not quoted at all** — only its exception class name is reported.
Redacting it was not enough: SQLAlchemy renders a rejected ``?port=`` value
through ``repr``, so a password containing a newline reached the log in the
escaped ``\\n`` spelling, which no literal replace could catch.

A password does not only live in ``userinfo``. ``?password=`` is a documented
libpq parameter, so every query parameter that carries a credential is harvested
into :data:`_SECRETS` alongside the userinfo password, and the whole error
boundary — URL parsing, the ``backend.app`` import that builds the engine,
``engine_from_config`` and the first ``connect()`` — reports through
:func:`_withheld`, which quotes nothing a driver wrote. :func:`_redact` survives
as defence in depth and now covers the escaped and percent-encoded spellings as
well as the literal one. The resolution order below runs **before**
``backend.app.db`` is imported, because that module calls ``create_engine`` at
import time.
"""

from __future__ import annotations

import os
import re
from logging.config import fileConfig
from typing import Any
from urllib.parse import quote, quote_plus

from alembic import context
from alembic import util as alembic_util
from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import URL, make_url

ENV_VAR = "SIGMA_DATABASE_URL"

# What SQLAlchemy needs, and the spellings that get rewritten to it.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")  # plain + Heroku-style alias

# Every password seen while resolving the target, in both its decoded form and
# exactly as it was spelled in the URL (a `%40` stays `%40` in anything that
# echoes the raw string). Used only to scrub it back out of foreign messages.
_SECRETS: set[str] = set()

# `scheme://user:password@host` — the password as written, before unquoting.
_RAW_PASSWORD_RE = re.compile(r"://[^/@]*?:([^@/]+)@")

# `?password=…` / `&sslpassword=…` as written, before unquoting. libpq reads
# these keywords, so a URL can carry a credential with an empty userinfo.
_RAW_QUERY_SECRET_RE = re.compile(r"[?&](?:password|sslpassword)=([^&#]+)", re.IGNORECASE)

#: Query parameter names whose value is a credential.
_SECRET_QUERY_KEYS = ("password", "sslpassword")

#: Query parameter names that override the database named by the URL path.
#: libpq honours ``dbname`` over the path and ``service`` names a
#: ``pg_service.conf`` section that supplies host, port *and* dbname — either
#: one would migrate a database other than the one validated here.
_OVERRIDING_QUERY_KEYS = ("dbname", "service")


def _remember_secret(url: str) -> None:
    """Harvest every credential ``url`` carries, parsable or not.

    Both spellings are kept: the raw substring (what an echoing message would
    print) and the decoded value (what a driver reports back). The regexes run
    even when ``make_url`` fails, which is the case that matters most — an
    unparsable URL is the one whose text tends to end up in an exception.
    """
    for secret in _RAW_PASSWORD_RE.findall(url):
        _SECRETS.add(secret)
    for secret in _RAW_QUERY_SECRET_RE.findall(url):
        _SECRETS.add(secret)
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 — unparsable; the regexes above are all we get
        return
    values: list[Any] = [parsed.password]
    for key, value in parsed.query.items():
        if key.lower() in _SECRET_QUERY_KEYS:
            values.extend(value if isinstance(value, tuple) else [value])
    for value in values:
        if value:
            _SECRETS.add(str(value))


def _secret_forms(secret: str) -> set[str]:
    """Every spelling of ``secret`` a foreign message could print.

    ``str.replace`` only catches the literal value, and a credential does not
    always reach a log literally. SQLAlchemy renders a rejected ``?port=`` value
    through ``repr``, so a password containing a newline arrives as the two
    characters ``\\n`` and survives a literal replace — that is the W2 round-2
    finding. ``repr(secret)[1:-1]`` is exactly that escaped spelling, with the
    surrounding quotes stripped. The percent-encoded forms cover a message that
    echoed the raw URL text instead of the decoded value.
    """
    forms = {secret, repr(secret)[1:-1], quote(secret, safe=""), quote_plus(secret)}
    return {form for form in forms if form}


def _redact(message: str) -> str:
    """Strip known passwords out of a message this module did not write.

    Defence in depth only: every boundary that can hold a connection string now
    withholds foreign text *entirely* (see :func:`_withheld`), because scrubbing
    somebody else's string is a denylist and a denylist loses to any escaping the
    other side invents.
    """
    forms = {form for secret in _SECRETS for form in _secret_forms(secret)}
    # Longest first: a short secret that is a substring of a longer one must not
    # chop the longer one into unrecognisable pieces.
    for form in sorted(forms, key=len, reverse=True):
        message = message.replace(form, "***")
    return message


def _withheld(what: str, exc: Exception) -> str:
    """Report a foreign exception without quoting one character of its text.

    At a boundary that is *known* to be holding a connection string — URL
    parsing, engine construction, the first ``connect()`` — the only safe amount
    of driver text is none. Only the exception's class name survives, which
    SQLAlchemy and psycopg both derive from the code, never from the URL. The
    result still goes through :func:`_redact` so an accidental interpolation in
    ``what`` cannot slip past.
    """
    return _redact(
        f"{what}: {type(exc).__name__}. The driver's own message is"
        " withheld in full because it can embed the connection string — SQLAlchemy"
        " quotes a rejected query parameter through repr(), so a password spelled"
        " in ?port= would arrive escaped and outlive any redaction. Check the"
        " URL's driver, host, port and query parameters by hand; a non-integer"
        " ?port= or a dialect argument the driver rejects is the usual cause."
    )


def _normalize(url: str) -> str:
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def _parse(url: str) -> URL:
    """``make_url``, but its failure can never reach a log.

    ``ArgumentError`` is raised with the offending string in its message on some
    SQLAlchemy versions, so a typo in a URL that carries a password would print
    the password. Nothing from the original exception is re-raised or chained.
    """
    try:
        return make_url(url)
    except Exception:  # noqa: BLE001 — see docstring
        raise alembic_util.CommandError(
            f"{ENV_VAR} is not a parsable database URL. Its value is withheld"
            " from this message because it may contain a password; the expected"
            " form is postgresql+psycopg://user:password@host:port/dbname."
        ) from None


def _is_postgres(parsed: URL) -> bool:
    # get_backend_name() drops the driver: postgresql+psycopg -> postgresql.
    return parsed.get_backend_name() in ("postgres", "postgresql")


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

    Error messages quote only the parsed *driver name*, never the URL, so a
    password in a connection string never reaches the log.
    """
    env_url = os.environ.get(ENV_VAR) or None
    configured = config.get_main_option("sqlalchemy.url", None) or None
    for candidate in (env_url, configured):
        if candidate:
            _remember_secret(candidate)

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
    _remember_secret(url)  # may have come from .env, which is not scanned above

    parsed = _parse(url)
    if not _is_postgres(parsed):
        raise alembic_util.CommandError(
            f"{ENV_VAR} must be a PostgreSQL URL (postgresql:// ,"
            f" postgresql+psycopg:// or postgres://), not {parsed.drivername}://."
            " This schema is PostgreSQL-only; refusing to migrate it."
        )
    if not (parsed.database or "").strip():
        raise alembic_util.CommandError(
            f"{ENV_VAR} names no database. A {parsed.drivername}:// URL with no"
            " /dbname connects to the server's default database, which is not"
            " something a migration may pick by accident — name the database"
            " explicitly (…@host:5432/sigma, or …@/sigma?host=/tmp over a unix"
            " socket)."
        )
    overriding = sorted({k for k in parsed.query if k.lower() in _OVERRIDING_QUERY_KEYS})
    if overriding:
        raise alembic_util.CommandError(
            f"{ENV_VAR} carries the query parameter(s) {', '.join(overriding)},"
            " which override the database named by the URL itself (libpq honours"
            " ?dbname= over the URL path, and ?service= reads host, port and"
            " dbname out of pg_service.conf). The check above would then be"
            " checking one database while the migration ran against another —"
            " name the target in the URL path instead. Value withheld."
        )
    # Normalized by prefix swap, not by re-rendering the parsed URL: whatever
    # quoting the operator wrote is handed to the driver byte for byte.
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
#
# This import *builds an engine*: `backend.app.db` calls `create_engine` at
# module scope from `Settings`. The URL it reads is the one resolved above, so
# it is already known to be a parsable PostgreSQL URL naming a database — but
# `create_engine` can still raise (a missing driver, a dialect argument it
# rejects) with the connection string in the message, so the import sits inside
# the same redacting boundary as everything else that touches the URL.
try:
    from backend.app import models  # noqa: F401,E402
    from backend.app.db import Base  # noqa: E402
except Exception as exc:  # noqa: BLE001 — any import-time engine error must be withheld
    raise alembic_util.CommandError(
        _withheld(f"could not initialise the application models for {ENV_VAR}", exc)
    ) from None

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

    # Engine construction and the first connect() are the two places a *driver*
    # gets to write the message, and drivers are not careful about the URL. The
    # driver's text is discarded outright (see _withheld) and both are re-raised
    # with `from None`, so neither the message nor a chained traceback can carry
    # the password. Running the migrations themselves is deliberately left
    # outside: a failing migration should surface its own error, unmolested.
    try:
        connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    except Exception as exc:  # noqa: BLE001 — any driver error must be withheld
        raise alembic_util.CommandError(
            _withheld(f"could not build an engine for {ENV_VAR}", exc)
        ) from None
    try:
        connection_ctx = connectable.connect()
    except Exception as exc:  # noqa: BLE001 — any driver error must be withheld
        connectable.dispose()
        raise alembic_util.CommandError(
            _withheld(f"could not connect to the database named by {ENV_VAR}", exc)
        ) from None

    with connection_ctx as connection:
        context.configure(connection=connection, **CONTEXT_OPTS)
        with context.begin_transaction():
            context.run_migrations()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
