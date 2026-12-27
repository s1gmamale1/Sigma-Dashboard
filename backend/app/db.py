import re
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
from .sqlite_w4_schema import W4_SQLITE_SCHEMA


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
        connection = sqlite3.connect(uri, uri=True, isolation_level=None)
        # Explicit, and set before any transaction because the pragma is a no-op
        # inside one: the W5 rebuild drops a renamed copy of a referenced table,
        # which FK enforcement would turn into a cascade.
        connection.execute("PRAGMA foreign_keys = OFF")
        return connection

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


def autoincrement_tables() -> tuple[str, ...]:
    """The tables whose models declare ``sqlite_autoincrement``, in DDL order.

    Read off the models rather than listed again here, so adding the flag to a
    new table is enough to bring it under the check and the rebuild below.
    """
    _register_models()
    return tuple(
        table.name
        for table in Base.metadata.sorted_tables
        if table.dialect_kwargs.get("sqlite_autoincrement")
    )


#: Everything in a ``CREATE TABLE`` that is text rather than SQL: SQLite's two
#: comment forms, string literals, and all three of its quoted-identifier forms
#: (``"x"``, ``[x]``, ```x```). An unterminated block comment runs to the end,
#: which is what SQLite itself does.
_SQLITE_NON_CODE = re.compile(
    r"""--[^\n]*
      | /\*.*?(?:\*/|\Z)
      | '(?:[^']|'')*'
      | "(?:[^"]|"")*"
      | `(?:[^`]|``)*`
      | \[[^\]]*\]""",
    re.VERBOSE | re.DOTALL,
)

#: A bare SQLite identifier or keyword. ``$`` is a legal continuation character
#: and so is every character above ASCII, so ``autoincrement_note``,
#: ``autoincrement$1`` and ``éautoincrement`` are each *one* word and none of
#: them is the keyword.
_SQLITE_WORD = re.compile(r"[A-Za-z_-\U0010FFFF][A-Za-z_0-9$-\U0010FFFF]*")

#: A word, or any other non-space character on its own, so that punctuation
#: stays a boundary rather than vanishing between the words it separates — the
#: comma in ``id INTEGER PRIMARY KEY, note TEXT`` ends that column definition.
_SQLITE_TOKEN = re.compile(rf"{_SQLITE_WORD.pattern}|\S")

#: Every word SQLite's grammar allows between ``PRIMARY KEY`` and
#: ``AUTOINCREMENT`` in a column definition: a sort order, then a conflict
#: clause. Anything else means this ``PRIMARY KEY`` is not the one.
_BEFORE_AUTOINCREMENT = frozenset(
    {"ASC", "DESC", "ON", "CONFLICT", "ROLLBACK", "ABORT", "FAIL", "IGNORE", "REPLACE"}
)


def _sqlite_tokens(sql: str) -> list[str]:
    """``sql`` as code tokens: comments, string literals and quoted identifiers
    dropped, words folded to upper case, every other character kept as its own
    token.

    Only ASCII words are folded. Case folding a word holding anything else can
    invent ASCII letters that were not written (``'ﬀ'.upper() == 'FF'``), and a
    word with a non-ASCII character in it can never be an ASCII keyword anyway.
    """
    return [
        token.upper() if token.isascii() else token
        for token in _SQLITE_TOKEN.findall(_SQLITE_NON_CODE.sub(" ", sql))
    ]


def _column_list_declares_autoincrement(tokens: list[str]) -> bool:
    """Whether a table constraint's ``PRIMARY KEY (`` … ``)`` list carries the
    keyword — ``tokens`` starts just after the opening paren.

    SQLite does accept it here, as the last word of a *single*-column list:
    ``PRIMARY KEY (id COLLATE NOCASE DESC AUTOINCREMENT)`` creates the sequence
    exactly like the column form does, and a second column in the list is an
    error ("AUTOINCREMENT is only allowed on an INTEGER PRIMARY KEY"). So the
    scan stops at the first comma and at the closing paren, and the word is read
    past an optional collation and sort order. The column name is optional here
    only because a quoted one was dropped with the other quoted text; a bare one
    cannot be ``autoincrement``, which SQLite reserves.
    """
    skip_collation_name = False
    for token in tokens:
        if skip_collation_name:  # a collation name may be any word
            skip_collation_name = False
            continue
        if token == "AUTOINCREMENT":
            return True
        if token == "COLLATE":
            skip_collation_name = True
        elif token not in {"ASC", "DESC"} and not _SQLITE_WORD.fullmatch(token):
            return False  # punctuation: the comma or paren that ends the column
    return False


def declares_autoincrement(sql: str) -> bool:
    """Whether this ``CREATE TABLE`` gives its primary key ``AUTOINCREMENT``.

    A substring test is not this question. ``AUTOINCREMENT`` is an ordinary word
    anywhere else in the DDL — a column or index named ``autoincrement_note``, a
    ``DEFAULT 'autoincrement'``, a comment explaining why the table has none —
    and a file carrying any of those would be read as already upgraded, skipping
    the rebuild *and* (because the two are driven off the same tuple) the DDL
    preflight, with the boot guard then passing it too.

    So the DDL is tokenized instead, and the keyword only counts where SQLite's
    grammar actually accepts it: immediately after a column's ``PRIMARY KEY``,
    past an optional sort order and conflict clause, or as the last word of a
    table constraint's single-column ``PRIMARY KEY`` list.
    """
    tokens = _sqlite_tokens(sql)
    for position in range(len(tokens) - 1):
        if tokens[position : position + 2] != ["PRIMARY", "KEY"]:
            continue
        rest = tokens[position + 2 :]
        if rest[:1] == ["("]:
            if _column_list_declares_autoincrement(rest[1:]):
                return True
            continue
        for token in rest:
            if token == "AUTOINCREMENT":
                return True
            if token not in _BEFORE_AUTOINCREMENT:
                break
    return False


def sqlite_tables_missing_autoincrement(target: Engine | Connection) -> tuple[str, ...]:
    """Which :func:`autoincrement_tables` exist in this SQLite database without
    ``AUTOINCREMENT``, in DDL order.

    Empty for a table that does not exist yet — ``create_all`` builds it with the
    keyword — so a non-empty result means a pre-W5 file whose deleted ids are
    still being handed back out.

    SQLite-only: it reads ``sqlite_master``. The caller is responsible for the
    dialect check; on PostgreSQL there is nothing to ask, because a sequence
    never reuses a value.
    """
    wanted = autoincrement_tables()
    if not wanted:  # pragma: no cover — only if the flag is removed everywhere
        return ()
    connection = target.connect() if isinstance(target, Engine) else target
    try:
        existing = {
            name: sql or ""
            for name, sql in connection.execute(
                text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
            )
        }
    finally:
        if isinstance(target, Engine):
            connection.close()
    return tuple(
        name for name in wanted if name in existing and not declares_autoincrement(existing[name])
    )


def unrecognized_sqlite_schema(conn: Connection, names: tuple[str, ...]) -> tuple[str, ...]:
    """Require exact W4 DDL and refuse dependent views or triggers."""
    problems: list[str] = []
    for name in names:
        expected = W4_SQLITE_SCHEMA.get(name)
        if expected is None:
            problems.append(f"{name} has no frozen W4 table definition")
            continue
        actual = set(conn.execute(
            text(
                "SELECT type, name, sql FROM sqlite_master"
                " WHERE tbl_name = :name AND sql IS NOT NULL"
            ),
            {"name": name},
        ).all())
        if actual == expected:
            continue
        wanted = {(kind, obj): sql for kind, obj, sql in expected}
        found = {(kind, obj): sql for kind, obj, sql in actual}
        for kind, obj in sorted(found.keys() - wanted.keys()):
            problems.append(f"{name} has an unexpected {kind} {obj}")
        for kind, obj in sorted(wanted.keys() - found.keys()):
            problems.append(f"{name} is missing the {kind} {obj}")
        for kind, obj in sorted(wanted.keys() & found.keys()):
            if wanted[kind, obj] != found[kind, obj]:
                problems.append(f"{name} has a differing {kind} {obj} from frozen W4 DDL")

    references = {
        name: re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])", re.IGNORECASE)
        for name in names
    }
    for kind, obj, sql in conn.execute(text(
        "SELECT type, name, sql FROM sqlite_master"
        " WHERE type IN ('view', 'trigger') AND sql IS NOT NULL ORDER BY type, name"
    )):
        for name, pattern in references.items():
            if pattern.search(sql):
                problems.append(f"{name} is referenced by {kind} {obj}")
    return tuple(problems)


def _register_models() -> None:
    """Import ``models`` for its side effect of registering the tables.

    Imported in a function and not at module scope: ``models`` imports *this*
    module, so a top-level import would be a cycle.
    """
    from . import models  # noqa: F401 — the import is what registers the tables


def _rebuild_with_autoincrement(conn: Connection, name: str) -> None:
    """Rebuild one table so its integer primary key is ``AUTOINCREMENT``.

    ``AUTOINCREMENT`` is part of a table's ``CREATE TABLE``, so there is no
    ``ALTER`` for it: the table is renamed aside, recreated from
    ``Base.metadata`` (same columns, same named constraints, same indexes) and
    its rows copied back with their ids. The caller holds one
    ``BEGIN IMMEDIATE`` over every table, so a failure anywhere leaves the file
    exactly as it was found.

    Two details that would otherwise lose data:

    * ``PRAGMA legacy_alter_table`` is on for the rename. Modern SQLite rewrites
      *other* tables' ``REFERENCES`` clauses to follow a renamed table, which
      would silently re-point the whole delivery graph at ``..._w5_old``.
    * the old table's explicitly created indexes are dropped before the recreate,
      because they follow the rename and would collide by name.

    Copying rows with their ids is also what seeds ``sqlite_sequence``; the
    caller re-checks it rather than trusting that.
    """
    table = Base.metadata.tables[name]
    old = f"{name}_w5_old"
    conn.exec_driver_sql("PRAGMA legacy_alter_table = ON")
    try:
        conn.execute(text(f'ALTER TABLE "{name}" RENAME TO "{old}"'))
    finally:
        conn.exec_driver_sql("PRAGMA legacy_alter_table = OFF")
    for (index_name,) in conn.execute(
        text(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
            " AND tbl_name = :old AND sql IS NOT NULL"
        ),
        {"old": old},
    ).all():
        conn.execute(text(f'DROP INDEX "{index_name}"'))
    table.create(conn)
    carried = [
        column.name
        for column in table.columns
        if column.name in {row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info("{old}")')}
    ]
    columns = ", ".join(f'"{column}"' for column in carried)
    conn.execute(text(f'INSERT INTO "{name}" ({columns}) SELECT {columns} FROM "{old}"'))
    conn.execute(text(f'DROP TABLE "{old}"'))
    _seed_sqlite_sequence(conn, name)


def _seed_sqlite_sequence(conn: Connection, name: str) -> None:
    """Make the next generated id exceed every id the table already holds.

    Copying the rows above already raises ``sqlite_sequence`` to the maximum
    rowid inserted, so this is a check rather than a fix — but it is the one
    thing that makes "no id generated from here on is reused" true of the
    rebuilt file, so it is asserted here rather than assumed.

    What it cannot do is recover ids freed *before* the upgrade. The high-water
    mark it seeds is ``MAX(id)`` of the rows that survived, because a table with
    no ``AUTOINCREMENT`` kept no sequence to read the real one from — so each
    id freed above that maximum may be issued once again, one per subsequent
    insert in ascending order, until the sequence climbs past the old high-water
    mark, and a client's retained ``If-Match`` can land on a row that takes one.
    The guarantee starts at the upgrade; it is not retroactive, which is why
    boot refuses an un-upgraded file rather than rebuilding it.
    """
    highest = conn.execute(text(f'SELECT MAX(id) FROM "{name}"')).scalar()
    if highest is None:
        return
    current = conn.execute(
        text("SELECT seq FROM sqlite_sequence WHERE name = :name"), {"name": name}
    ).scalar()
    if current is None:
        conn.execute(
            text("INSERT INTO sqlite_sequence (name, seq) VALUES (:name, :seq)"),
            {"name": name, "seq": highest},
        )
    elif current < highest:
        conn.execute(
            text("UPDATE sqlite_sequence SET seq = :seq WHERE name = :name"),
            {"name": name, "seq": highest},
        )


def _audit_logs_table():
    """``audit_logs`` off ``Base.metadata``, so the DDL below carries the model's
    own column types, FK targets and index definition rather than a second copy
    of them."""
    _register_models()
    return Base.metadata.tables["audit_logs"]


def upgrade_sqlite_audit_columns(path: str | Path) -> tuple[str, ...]:
    """Bring one SQLite file up to the current schema: the two W4 ``audit_logs``
    columns and their index, then the W5 ``AUTOINCREMENT`` rebuild of every
    delivery table that predates it (:func:`sqlite_tables_missing_autoincrement`).

    Returns what it changed, in the order it changed it; an empty tuple means
    the file was already up to date. Idempotent, so re-running it is a no-op
    rather than an error.

    Everything happens in a single ``BEGIN IMMEDIATE`` transaction — SQLite's DDL
    is transactional, and :func:`_open_exactly` is what makes the transaction
    real — so the file is either fully upgraded or untouched, inspection
    included. Existing rows are preserved: nullable ``ADD COLUMN`` with no
    default rewrites nothing, and the W5 rebuilds copy every row back with its
    own id and are row-counted before the transaction is allowed to commit.

    Refusals, all before any connection is opened so no file is ever created or
    clobbered by the attempt:

    * the app's default ``dashboard.db``, however it is spelled — upgrading the
      live database has to be a deliberate act against a named copy;
    * a path that does not exist, or is not a regular file;
    * a file that is not a SQLite database, by its own header.

    Inside the transaction, preflight requires exact frozen W4 DDL and refuses
    views or triggers referencing rebuilt tables before any write.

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
            # Refuse unknown DDL and dependencies before the first write.
            rebuild = sqlite_tables_missing_autoincrement(conn)
            unrecognized = unrecognized_sqlite_schema(conn, rebuild)
            if unrecognized:
                raise SqliteUpgradeError(
                    f"{target}: rebuilding with AUTOINCREMENT recreates a table from this"
                    " app's own models, which would drop anything else it carries —"
                    f" {'; '.join(unrecognized)}. Nothing has been written. Reconcile the"
                    " file with the application schema (or rebuild those tables yourself,"
                    " keeping your additions) and run this command again."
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
            for name in rebuild:
                rows = conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar()
                _rebuild_with_autoincrement(conn, name)
                carried = conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar()
                if carried != rows:  # pragma: no cover — the rollback below is the point
                    raise SqliteUpgradeError(
                        f"{target}: rebuilding {name} with AUTOINCREMENT would have carried"
                        f" {carried} of {rows} rows. Nothing has been written."
                    )
                applied.append(f"rebuilt {name} with AUTOINCREMENT ({rows} rows)")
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


#: What `init_db()` says when it refuses a SQLite file whose delivery tables
#: predate W5. Same command, same ruling as above: an existing file is never
#: rebuilt on boot.
SQLITE_NOT_AUTOINCREMENT = (
    "the SQLite database at this target has delivery tables that predate W5:"
    " {tables} were created without AUTOINCREMENT, so a deleted row's id is"
    " handed to the next insert and a stale If-Match hits the replacement."
    " Refusing to start, and nothing has been written. Back the file up and run"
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
            " existing SQLite database, and rebuilds the W5 delivery tables with"
            " AUTOINCREMENT so no id is reused from the upgrade forward. Ids"
            " freed before it are not recovered: a table with no AUTOINCREMENT"
            " kept no sequence, so each id freed above the surviving maximum may"
            " still be issued once by a subsequent insert.\n"
            "Refuses the application's default database, a missing path, a"
            " non-SQLite file, and a table to be rebuilt that carries anything"
            " this app's models do not describe. Idempotent.",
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
