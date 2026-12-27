import sqlite3
from collections.abc import Generator
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import Connection, DateTime, create_engine, event, inspect, make_url, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateIndex

from .config import Settings, get_settings


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


settings = get_settings()
connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# W4: the one SQLite schema change, as an explicit opt-in command.
#
# Alembic is PostgreSQL-only here (`backend/migrations/env.py` refuses any other
# URL), and the legacy :8001 SQLite file has no migration history at all — its
# schema is still owned by `create_all` plus the two rebuilds in bootstrap.py.
# `create_all` issues CREATE TABLE IF NOT EXISTS, so it will never add a column
# to an `audit_logs` table that already exists.
#
# Jorvis' ruling: never upgrade an existing SQLite file automatically on boot.
# So `init_db()` *refuses to start* against a stale file and names the command
# below, and the command below is the only thing that writes the change. An
# operator runs it, on a file they name, having taken their own backup:
#
#     python -m backend.app.db upgrade-sqlite /path/to/dashboard.db
# --------------------------------------------------------------------------- #

#: The two columns W4 adds to the existing `audit_logs` table (schema contract
#: §2.9). Both nullable with no default, so every pre-W4 row stays valid.
AUDIT_DELIVERY_COLUMNS: tuple[str, ...] = ("actor_user_id", "project_id")

#: The index W4 adds alongside them, so "every audit event for this project" is
#: an indexed query.
AUDIT_DELIVERY_INDEX = "ix_audit_logs_project_created"

#: Every file-backed SQLite database starts with this 16-byte header
#: (https://sqlite.org/fileformat.html#the_database_header). Checking it is how
#: the command refuses a file that is not a SQLite database *before* opening a
#: connection, because the driver would otherwise create or clobber one.
_SQLITE_MAGIC = b"SQLite format 3\x00"


class SqliteUpgradeError(RuntimeError):
    """The opt-in SQLite upgrade refused to run. Always safe to print: it names
    a filesystem path the operator passed in and nothing else."""


def _sqlite_file_path(url: str) -> Path | None:
    """The file a ``sqlite:///...`` URL names, or ``None`` for anything else —
    another dialect, a malformed URL, or in-memory ``sqlite://``.

    A rejected URL is never echoed back: this returns ``None`` and the caller
    reports in its own words. Database URLs are the one place in this codebase
    that can carry a password, and that habit is worth keeping even where the
    dialect in question cannot.
    """
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 — the driver's text may quote the whole URL
        return None
    if not parsed.drivername.startswith("sqlite") or not parsed.database:
        return None
    return Path(parsed.database)


def _default_sqlite_path() -> Path | None:
    """The file the app's *default* database URL names, read off the Settings
    field rather than spelled out again here, so the two cannot drift."""
    default = Settings.model_fields["database_url"].default
    return _sqlite_file_path(default) if isinstance(default, str) else None


def _is_the_default_database(target: Path) -> bool:
    """Is ``target`` the app's default ``dashboard.db``, however it is spelled?

    ``samefile`` compares device and inode, so a symlink, a relative spelling,
    a ``./`` prefix and a path through ``..`` all resolve to the same answer.
    The resolved-path comparison is a second opinion for the case where the
    default does not exist yet and ``samefile`` therefore cannot be asked.
    """
    default = _default_sqlite_path()
    if default is None:
        return False
    try:
        if target.samefile(default):
            return True
    except OSError:
        pass  # The default does not exist (or is unreadable) — fall through.
    try:
        return target.resolve(strict=True) == default.resolve(strict=True)
    except OSError:
        # Deliberately strict on both sides: Python 3.13's non-strict resolve
        # silently flattens a symlink loop instead of raising, so a missing or
        # looping path is treated as "not the default" and the existence and
        # header checks below decide the target's fate on their own terms.
        return False


def _open_exactly(target: Path) -> Engine:
    """An engine bound to *exactly* the file ``target`` names, read-write, with
    real transactions.

    Three things this does not do, each of which was a way to write to the wrong
    file or to leave half a change behind:

    * **It never interpolates the path into a URL.** ``sqlite:///{target}`` looks
      harmless until the path contains a character the URL grammar claims: a file
      genuinely named ``dashboard.db?copy`` parses back out as the database
      ``dashboard.db``, so the command would pass its own default-database
      refusal and then upgrade the live database anyway. The path goes in as a
      percent-encoded `SQLite URI filename
      <https://sqlite.org/uri.html>`_ handed straight to the driver instead, so
      ``?``, ``#``, ``%`` and spaces are data.
    * **It never creates a file.** ``mode=rw`` opens an existing database and
      fails if it is not there, which is a second lock on the existence check
      above — the default ``mode=rwc`` is what would quietly create one.
    * **It leaves transaction control to us.** ``isolation_level=None`` turns off
      pysqlite's legacy implicit ``BEGIN``, which it emits for DML only and never
      for DDL or ``SELECT``; without this, ``engine.begin()`` opens no driver
      transaction at all and each ``ALTER TABLE`` commits on its own. The
      ``begin`` handler then issues ``BEGIN IMMEDIATE``, so the write lock is
      taken before the first read and ``COMMIT``/``ROLLBACK`` mean what they say.
    """
    uri = f"file:{quote(str(target))}?mode=rw"

    def connect() -> sqlite3.Connection:
        return sqlite3.connect(uri, uri=True, isolation_level=None)

    engine = create_engine("sqlite://", creator=connect, poolclass=NullPool)

    @event.listens_for(engine, "begin")
    def _begin_immediate(conn: sqlite3.Connection) -> None:  # pragma: no branch
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def missing_audit_delivery_columns(target: Engine | Connection) -> tuple[str, ...]:
    """Which of :data:`AUDIT_DELIVERY_COLUMNS` an existing ``audit_logs`` table
    is missing, in declaration order.

    Empty when the table does not exist at all — a fresh or in-memory database
    has nothing to upgrade, and ``create_all`` builds the table complete — and
    empty when both columns are already there. So a non-empty result means
    exactly one thing: a pre-W4 ``audit_logs`` table that holds rows.
    """
    inspector = inspect(target)
    if not inspector.has_table("audit_logs"):
        return ()
    present = {column["name"] for column in inspector.get_columns("audit_logs")}
    return tuple(name for name in AUDIT_DELIVERY_COLUMNS if name not in present)


def _audit_logs_table():
    """``audit_logs`` off ``Base.metadata``, so the DDL below carries the model's
    own column types, FK targets and index definition rather than a second copy
    of them.

    Imported here and not at module scope: ``models`` imports *this* module, so
    a top-level import would be a cycle.
    """
    from . import models  # noqa: F401 — the import is what registers the tables

    return Base.metadata.tables["audit_logs"]


def upgrade_sqlite_audit_columns(path: str | Path) -> tuple[str, ...]:
    """Add the two W4 ``audit_logs`` columns and their index to one SQLite file.

    Returns what it changed, in the order it changed it; an empty tuple means
    the file was already up to date. Idempotent, so re-running it is a no-op
    rather than an error.

    Everything happens in a single ``BEGIN IMMEDIATE`` transaction — SQLite's DDL
    is transactional, and :func:`_open_exactly` is what makes the transaction
    real — so the file is either fully upgraded or untouched, inspection
    included. Existing rows are preserved: nullable ``ADD COLUMN`` with no
    default rewrites nothing, and the table is never rebuilt (a rebuild is what
    would put the rows at risk).

    Refusals, all before any connection is opened so no file is ever created or
    clobbered by the attempt:

    * the app's default ``dashboard.db``, however it is spelled — upgrading the
      live database has to be a deliberate act against a named copy;
    * a path that does not exist, or is not a regular file;
    * a file that is not a SQLite database, by its own header.

    The foreign keys are added as column-level ``CONSTRAINT ... REFERENCES``
    clauses, which is the only form SQLite's ``ALTER TABLE ADD COLUMN`` accepts
    and therefore the only form that preserves the rows. They carry the same
    names the models and the PostgreSQL migration give them, read off the model
    rather than spelled again here.
    """
    target = Path(path)

    if _is_the_default_database(target):
        raise SqliteUpgradeError(
            f"{target} is the application's default database. This command will not"
            " touch it: upgrade a named copy, verify it, and swap it in."
        )
    if not target.is_file():
        raise SqliteUpgradeError(
            f"{target} is not an existing file. This command upgrades a database"
            " that already exists and never creates one."
        )
    try:
        with target.open("rb") as handle:
            header = handle.read(len(_SQLITE_MAGIC))
    except OSError as exc:
        raise SqliteUpgradeError(f"{target} could not be read ({type(exc).__name__}).") from None
    if header != _SQLITE_MAGIC:
        raise SqliteUpgradeError(f"{target} is not a SQLite database file.")

    audit_logs = _audit_logs_table()
    index = next(ix for ix in audit_logs.indexes if ix.name == AUDIT_DELIVERY_INDEX)

    applied: list[str] = []
    target_engine = _open_exactly(target)
    try:
        # `begin()` here is a genuine BEGIN IMMEDIATE, so a failure anywhere
        # below — including on the index, after both columns are added — rolls
        # the whole thing back and leaves the file as it was found.
        with target_engine.begin() as conn:
            inspector = inspect(conn)
            if not inspector.has_table("audit_logs"):
                raise SqliteUpgradeError(
                    f"{target} has no audit_logs table, so it is not a Sigma Dashboard"
                    " database. Refusing rather than guessing."
                )
            for name in missing_audit_delivery_columns(conn):
                column = audit_logs.columns[name]
                (foreign_key,) = column.foreign_keys
                conn.execute(
                    text(
                        f'ALTER TABLE audit_logs ADD COLUMN "{name}"'
                        f" {column.type.compile(target_engine.dialect)}"
                        f" CONSTRAINT {foreign_key.constraint.name}"
                        f" REFERENCES {foreign_key.column.table.name}"
                        f"({foreign_key.column.name}) ON DELETE {foreign_key.ondelete}"
                    )
                )
                applied.append(f"added column audit_logs.{name}")
            existing = {ix["name"] for ix in inspect(conn).get_indexes("audit_logs")}
            if AUDIT_DELIVERY_INDEX not in existing:
                conn.execute(CreateIndex(index))
                applied.append(f"created index {AUDIT_DELIVERY_INDEX}")
    finally:
        target_engine.dispose()
    return tuple(applied)


#: What `init_db()` says when it refuses a stale SQLite file. It lives here, next
#: to the command it names, so the two cannot drift apart.
SQLITE_NOT_UPGRADED = (
    "the SQLite database at this target has an audit_logs table that predates"
    " W4: it is missing {columns}. Refusing to start, and nothing has been"
    " written. Alembic does not manage SQLite here and this app will not"
    " upgrade an existing SQLite file on boot, so back the file up and run"
    " `python -m backend.app.db upgrade-sqlite <path-to-that-file>` against it"
    " explicitly."
)


def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.db upgrade-sqlite <path>``.

    A command, not a boot step: it has to be typed, at a named file, by someone
    who meant it.
    """
    import sys

    args = sys.argv[1:] if argv is None else list(argv)
    if len(args) != 2 or args[0] != "upgrade-sqlite":
        print(
            "usage: python -m backend.app.db upgrade-sqlite <path-to-sqlite-file>\n"
            "\n"
            "Adds the W4 audit_logs delivery columns and their index to an"
            " existing SQLite database.\n"
            "Refuses the application's default database, a missing path and a"
            " non-SQLite file. Idempotent.",
            file=sys.stderr,
        )
        return 2
    try:
        applied = upgrade_sqlite_audit_columns(args[1])
    except SqliteUpgradeError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    if not applied:
        print(f"{args[1]}: already up to date; nothing to do.")
    else:
        for change in applied:
            print(f"{args[1]}: {change}")
    return 0


if __name__ == "__main__":  # pragma: no cover — exercised as a subprocess
    # `python -m backend.app.db` executes this file a *second* time, under the
    # name `__main__`, with its own `Base` — and `models` registers its tables on
    # the `Base` of the first copy. Delegating to the canonical module is what
    # makes `Base.metadata.tables["audit_logs"]` resolve at all.
    from backend.app.db import main as _main

    raise SystemExit(_main())
