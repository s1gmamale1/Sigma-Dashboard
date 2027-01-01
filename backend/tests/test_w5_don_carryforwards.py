"""W5 carry-forwards for the systems lane. Two regressions, each failing before
its fix.

1. **SQLite reused a deleted row's id** (Raphael, ``sigma-w4-gate`` §4). Without
   ``AUTOINCREMENT`` SQLite hands the next insert the id of the row that was just
   deleted, so a client's stale ``If-Match`` matches — and edits — the
   *replacement* row. Every delivery table with an integer primary key now
   declares ``sqlite_autoincrement``; an existing file is rebuilt by the opt-in
   ``python -m backend.app.db upgrade-sqlite <path>`` and by nothing else, and a
   file that still reuses ids is refused at boot. The guarantee runs from the
   rebuild forward, not backwards: each id freed before the upgrade, above the
   maximum the rebuild could see, may still be issued once by a subsequent
   insert.
2. **A heartbeat that reconnected lost its bounds.** SQLAlchemy recovers from a
   disconnect by quietly checking a replacement connection out of the pool, and
   that replacement never passed through ``_bound_renewal_waits`` — so one
   dropped connection turned every later renewal unbounded. The thread now
   notices and reopens through ``_heartbeat_connection``.

Only the disconnect is injected; the queue, the schema and the upgrade command
all run against real databases.

    pytest backend/tests/test_w5_don_carryforwards.py -q
    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests/test_w5_don_carryforwards.py -q
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep

import pytest
from sqlalchemy import (
    Index,
    TextClause,
    create_engine,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import bootstrap
from backend.app import db as app_db
from backend.app.db import Base, utc_now
from backend.app.sqlite_w4_schema import W4_SQLITE_SCHEMA
from backend.app.jobs import sheet_sync
from backend.app.jobs.queue import claim_next_job, enqueue_job
from backend.app.models import (
    BackgroundJob,
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryRepoLink,
    User,
)

#: Long enough that a stuck thread is a failure rather than a flake.
WAIT_SECONDS = 10.0
#: Distinct from every default: pysqlite's own busy timeout on the race engine is
#: 10,000 ms and PostgreSQL's lock_timeout is 0, so a connection that was never
#: bounded cannot be mistaken for one that was.
OP_TIMEOUT = 0.25


def _settle(predicate, *, what: str) -> None:
    __tracebackhide__ = True
    deadline = monotonic() + WAIT_SECONDS
    while not predicate() and monotonic() < deadline:
        sleep(0.005)
    assert predicate(), what


# --------------------------------------------------------------------------- #
# 1. SQLite id reuse.
# --------------------------------------------------------------------------- #

#: Every table the models carry ``sqlite_autoincrement`` on, named here as well
#: so the flag cannot be dropped from a table without this test saying so.
#: ``delivery_document_revision_contents`` is the one W6 table absent: its
#: primary key *is* the revision id, so there is no sequence to reuse a value
#: from — and ``AUTOINCREMENT`` is only definable on an integer surrogate key.
EXPECTED_AUTOINCREMENT_TABLES = {
    "delivery_projects",
    "delivery_project_members",
    "delivery_milestones",
    "delivery_tasks",
    "delivery_scope_baselines",
    "delivery_scope_events",
    "delivery_repo_links",
    "platform_idempotency_keys",
    "delivery_documents",
    "delivery_document_revisions",
    "delivery_document_approvals",
}

#: The subset a *genuine W4 file* is missing the flag on, which is exactly the
#: frozen W4 DDL's tables: everything later than W4 was created from the models
#: and so was born with ``AUTOINCREMENT``. Derived from `W4_SQLITE_SCHEMA` rather
#: than listed, so a table joining or leaving the frozen DDL cannot leave this
#: stale — and pinned against the set above, which must contain it.
W4_AUTOINCREMENT_TABLES = set(W4_SQLITE_SCHEMA)
assert W4_AUTOINCREMENT_TABLES <= EXPECTED_AUTOINCREMENT_TABLES


def _user(db: Session, username: str) -> User:
    user = User(
        username=username, display_name=username, password_hash="x",
        role="admin", active=True, must_change_password=False,
    )
    db.add(user)
    db.flush()
    return user


def _project(db: Session, actor: User, slug: str) -> DeliveryProject:
    project = DeliveryProject(slug=slug, name=slug, created_by_user_id=actor.id)
    db.add(project)
    db.flush()
    return project


def _row(db: Session, case: str, project: DeliveryProject, actor: User, n: int):
    """One row of the table under test, for the nth time."""
    if case == "milestone":
        row = DeliveryMilestone(project_id=project.id, title=f"milestone-{n}")
    elif case == "member":
        row = DeliveryProjectMember(project_id=project.id, user_id=_user(db, f"w5-member-{n}").id)
    else:
        # One repo link per project, so each link brings its own project.
        row = DeliveryRepoLink(
            project_id=_project(db, actor, f"w5-repo-{n}").id, provider="github",
            provider_repo_id=f"R_{n}", reserved_by_user_id=actor.id,
        )
    db.add(row)
    db.flush()
    return row


def test_every_delivery_table_with_an_integer_pk_declares_autoincrement() -> None:
    declared = {
        table.name
        for table in Base.metadata.sorted_tables
        if table.dialect_kwargs.get("sqlite_autoincrement")
    }
    assert declared == EXPECTED_AUTOINCREMENT_TABLES
    assert set(app_db.autoincrement_tables()) == EXPECTED_AUTOINCREMENT_TABLES


def test_a_fresh_sqlite_file_gets_autoincrement_on_every_one_of_them(tmp_path: Path) -> None:
    """Fresh files just work: `create_all` carries the keyword, so no upgrade and
    no boot refusal is involved."""
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as conn:
            assert app_db.sqlite_tables_missing_autoincrement(conn) == ()
            ddl = {
                name: sql
                for name, sql in conn.execute(
                    text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                )
            }
    finally:
        engine.dispose()
    for name in EXPECTED_AUTOINCREMENT_TABLES:
        assert "AUTOINCREMENT" in ddl[name], name


@pytest.mark.parametrize("case", ["milestone", "member", "repo_link"])
def test_deleting_the_highest_row_does_not_hand_its_id_to_the_next_insert(
    db_engine: Engine, case: str
) -> None:
    """The reported bug, from the database's side: delete the highest milestone,
    member or repo-link row and the replacement must not inherit its id — a stale
    `If-Match` has to miss, not match."""
    with Session(db_engine, expire_on_commit=False) as db:
        actor = _user(db, "w5-actor")
        project = _project(db, actor, "w5-reuse")
        rows = [_row(db, case, project, actor, n) for n in range(2)]
        db.commit()
        model = type(rows[0])
        highest = max(row.id for row in rows)

        db.delete(db.get(model, highest))
        db.commit()
        assert db.scalar(select(func.count()).select_from(model)) == 1

        replacement = _row(db, case, project, actor, 2)
        db.commit()
        assert replacement.id > highest, "a deleted row's id was handed to its replacement"


# --- the upgrade path for a file that already exists ------------------------ #


#: Tables a genuine W4 file cannot contain, so ``_write_w4_sqlite`` must not
#: create them. W6's four arrived in ``0007_delivery_documents``, long after; a
#: W4 file carrying them would be a W4 file only in name, and every assertion
#: about what the rebuild touches would be measured against the wrong schema.
#: (``delivery_project_icons`` is W5 and is created here, as it always has been:
#: it is not subject to the rebuild and no assertion here keys on it.)
POST_W4_TABLES = frozenset({
    "delivery_documents",
    "delivery_document_revisions",
    "delivery_document_revision_contents",
    "delivery_document_approvals",
})


def _write_w4_sqlite(
    path: Path, customize: Callable[[str, str], str] | None = None,
) -> None:
    """Use frozen W4 DDL for every table subject to the rebuild."""
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn, tables=[
                table for table in Base.metadata.sorted_tables
                if table.name not in W4_SQLITE_SCHEMA and table.name not in POST_W4_TABLES
            ])
            for name, rows in W4_SQLITE_SCHEMA.items():
                for kind, _, sql in sorted(rows, key=lambda row: row[0] != "table"):
                    if customize is not None and kind == "table":
                        sql = customize(name, sql)
                    conn.exec_driver_sql(sql)
    finally:
        engine.dispose()


def _stable(value):
    """Reflection values, with SQL clause objects rendered to their text.

    A partial index reflects its ``WHERE`` as a ``TextClause``, whose repr
    carries the object's address — which would make any two reflections differ.
    """
    if isinstance(value, dict):
        return {key: _stable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_stable(item) for item in value]
    return str(value) if isinstance(value, TextClause) else value


def _sqlite_schema(path: Path) -> dict[str, dict[str, object]]:
    """Every table's reflected shape: columns, primary key, named UNIQUE and
    CHECK constraints, foreign keys and indexes. Reflected rather than compared
    as DDL text, because the rebuild legitimately moves the primary key from a
    table constraint into the column (that is what ``AUTOINCREMENT`` requires)
    and nothing else may move with it."""
    engine = create_engine(f"sqlite:///{path}")
    try:
        inspector = inspect(engine)
        return {
            name: {
                "columns": [
                    (column["name"], str(column["type"]), column["nullable"])
                    for column in inspector.get_columns(name)
                ],
                "pk": _stable(inspector.get_pk_constraint(name)),
                "unique": sorted(str(_stable(c)) for c in inspector.get_unique_constraints(name)),
                "checks": sorted(str(_stable(c)) for c in inspector.get_check_constraints(name)),
                "fks": sorted(str(_stable(c)) for c in inspector.get_foreign_keys(name)),
                "indexes": sorted(str(_stable(ix)) for ix in inspector.get_indexes(name)),
            }
            for name in sorted(inspector.get_table_names())
        }
    finally:
        engine.dispose()


#: The keyword on a primary key, as the DDL actually reads once it is there.
#: Spelled out here rather than taken from ``app_db`` so these assertions stay
#: independent of the tokenizer they are checking, and so the word appearing
#: anywhere else in a table's DDL does not satisfy them.
_AUTOINCREMENT_PK = re.compile(r"\bPRIMARY\s+KEY\s+AUTOINCREMENT\b")


def _autoincrement_ddl(path: Path) -> set[str]:
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as conn:
            return {
                name
                for name, sql in conn.execute(
                    text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                )
                if _AUTOINCREMENT_PK.search(sql or "")
            }
    finally:
        engine.dispose()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _populate(path: Path) -> dict[str, list[int]]:
    """Rows in each rebuilt table, returning the ids that must survive."""
    engine = create_engine(f"sqlite:///{path}")
    try:
        with Session(engine, expire_on_commit=False) as db:
            actor = _user(db, "w5-upgrade")
            project = _project(db, actor, "w5-upgrade")
            milestones = [_row(db, "milestone", project, actor, n) for n in range(3)]
            members = [_row(db, "member", project, actor, n) for n in range(2)]
            links = [_row(db, "repo_link", project, actor, n) for n in range(2)]
            db.commit()
            return {
                "delivery_milestones": [m.id for m in milestones],
                "delivery_project_members": [m.id for m in members],
                "delivery_repo_links": [link.id for link in links],
            }
    finally:
        engine.dispose()


def test_the_upgrade_command_rebuilds_a_w4_file_and_stops_the_reuse(tmp_path: Path) -> None:
    """The operator's path for a file that already exists: every row, index and
    constraint survives, and the reuse stops."""
    target = tmp_path / "w4-style.db"
    _write_w4_sqlite(target)
    ids = _populate(target)
    before = _sqlite_schema(target)
    assert set(app_db.sqlite_tables_missing_autoincrement(create_engine(f"sqlite:///{target}"))) == (
        W4_AUTOINCREMENT_TABLES
    )

    applied = app_db.upgrade_sqlite_audit_columns(target)

    assert {change.split()[1] for change in applied if change.startswith("rebuilt")} == (
        W4_AUTOINCREMENT_TABLES
    )
    after = _sqlite_schema(target)
    for name in W4_AUTOINCREMENT_TABLES:
        # Current models may add indexes; every W4 index must survive.
        assert set(after[name].pop("indexes")) >= set(before[name].pop("indexes"))
    assert after == before
    assert _autoincrement_ddl(target) == W4_AUTOINCREMENT_TABLES

    engine = create_engine(f"sqlite:///{target}")
    try:
        with Session(engine, expire_on_commit=False) as db:
            for table, expected in ids.items():
                kept = [row[0] for row in db.execute(text(f"SELECT id FROM {table} ORDER BY id"))]
                assert kept == sorted(expected), table
                seq = db.scalar(
                    text("SELECT seq FROM sqlite_sequence WHERE name = :name"), {"name": table}
                )
                assert seq == max(expected), table

            # And the point of the whole exercise: the reuse stops from here on.
            # It is not retroactive. The sequence is seeded from MAX(id) of the
            # rows that survived, because a table with no AUTOINCREMENT kept no
            # sequence to read the real high-water mark from — so each id freed
            # *before* the upgrade, above that surviving maximum, may be issued
            # once again, one per subsequent insert in ascending order, and a
            # retained If-Match can land on a row that takes one. The guarantee
            # starts at the upgrade, which is why boot refuses rather than
            # rebuilding. The id deleted below is a post-upgrade delete, which
            # is the case this asserts.
            deleted = max(ids["delivery_milestones"])
            db.delete(db.get(DeliveryMilestone, deleted))
            db.commit()
            milestone = DeliveryMilestone(
                project_id=db.scalar(select(DeliveryProject.id)), title="after-upgrade",
            )
            db.add(milestone)
            db.commit()
            assert milestone.id > deleted
    finally:
        engine.dispose()

    # Idempotent: a second run has nothing left to do.
    assert app_db.upgrade_sqlite_audit_columns(target) == ()


# --- a file the operator has added to -------------------------------------- #

MILESTONES = "delivery_milestones"


def _extra_check(name: str, sql: str) -> str:
    if name == MILESTONES:
        return sql[:-2] + ",\n\tCONSTRAINT ck_ops_milestone_title CHECK (title <> '')\n)"
    return sql


def _nocase_title(name: str, sql: str) -> str:
    if name == MILESTONES:
        assert "title VARCHAR(180)" in sql
        return sql.replace("title VARCHAR(180)", "title VARCHAR(180) COLLATE NOCASE")
    return sql


def _sql(path: Path, *statements: str) -> None:
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as conn:
            for statement in statements:
                conn.exec_driver_sql(statement)
    finally:
        engine.dispose()


def _objects(path: Path) -> set[tuple[str, str]]:
    """Every explicitly created schema object in the file, as (type, name) —
    tables, indexes, triggers and views alike, which reflection does not cover."""
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as conn:
            return set(
                conn.execute(
                    text("SELECT type, name FROM sqlite_master WHERE sql IS NOT NULL")
                ).all()
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize("case", ["column", "index", "expression index", "check", "trigger", "collation"])
def test_the_upgrade_refuses_a_file_carrying_more_than_the_models(
    case: str, tmp_path: Path
) -> None:
    """The rebuild recreates a table from ``Base.metadata``, so anything in the
    file that the models do not declare would be dropped with the old table: an
    operator's column (and its data), index, CHECK constraint or trigger.

    A rebuild cannot carry what it does not know about, so the command refuses
    before it writes anything, and names what it found.

    The ``expression index`` case is the one reflection cannot see: SQLAlchemy's
    SQLite dialect skips an index over an expression rather than reporting it, so
    a preflight built on ``get_indexes`` alone passes clean and the rebuild then
    drops an operator's *uniqueness rule* without a word.
    """
    target = tmp_path / "customized.db"
    _write_w4_sqlite(target, customize={"check": _extra_check, "collation": _nocase_title}.get(case))
    ids = _populate(target)
    if case == "column":
        _sql(
            target,
            f"ALTER TABLE {MILESTONES} ADD COLUMN ops_note TEXT",
            f"UPDATE {MILESTONES} SET ops_note = 'keep me'",
        )
        named = MILESTONES
    elif case == "index":
        _sql(target, f"CREATE INDEX ix_ops_milestone_title ON {MILESTONES} (title)")
        named = "ix_ops_milestone_title"
    elif case == "expression index":
        _sql(
            target,
            "CREATE UNIQUE INDEX uq_ops_milestone_title_ci"
            f" ON {MILESTONES} (project_id, lower(title))",
        )
        named = "uq_ops_milestone_title_ci"
    elif case in {"check", "collation"}:
        named = MILESTONES
    else:
        _sql(
            target,
            f"CREATE TRIGGER trg_ops_no_delete BEFORE DELETE ON {MILESTONES}"
            " BEGIN SELECT RAISE(ABORT, 'ops keeps these'); END",
        )
        named = "trg_ops_no_delete"
    before, objects, schema = _digest(target), _objects(target), _sqlite_schema(target)

    with pytest.raises(app_db.SqliteUpgradeError) as err:
        app_db.upgrade_sqlite_audit_columns(target)

    message = str(err.value)
    assert MILESTONES in message and named in message, message
    assert "Nothing has been written" in message, message
    assert _digest(target) == before, "a refused upgrade must not write to the file"
    assert _objects(target) == objects
    assert _sqlite_schema(target) == schema
    assert _autoincrement_ddl(target) == set(), "nothing was rebuilt"

    engine = create_engine(f"sqlite:///{target}")
    try:
        with engine.connect() as conn:  # No commit: the probes below stay out.
            kept = [row[0] for row in conn.execute(text(f"SELECT id FROM {MILESTONES} ORDER BY id"))]
            assert kept == sorted(ids[MILESTONES])
            if case == "column":
                notes = {row[0] for row in conn.execute(text(f"SELECT ops_note FROM {MILESTONES}"))}
                assert notes == {"keep me"}, "the operator's column lost its data"
            if case == "check":
                with pytest.raises(IntegrityError, match="ck_ops_milestone_title"):
                    conn.execute(
                        text(
                            f"INSERT INTO {MILESTONES} (project_id, title, created_at, updated_at)"
                            " VALUES (1, '', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                        )
                    )
            if case in {"expression index", "collation"}:
                # The operator's case-insensitive uniqueness rule is still armed.
                project_id, title = conn.execute(
                    text(f"SELECT project_id, title FROM {MILESTONES} LIMIT 1")
                ).one()
                match = "uq_ops_milestone_title_ci" if case == "expression index" else "UNIQUE"
                with pytest.raises(IntegrityError, match=match):
                    conn.execute(
                        text(
                            f"INSERT INTO {MILESTONES} (project_id, title, created_at,"
                            " updated_at) VALUES (:project_id, :title,"
                            " '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                        ),
                        {"project_id": project_id, "title": title.upper()},
                    )
            if case == "trigger":
                # RAISE(ABORT) comes back as an integrity failure, like a
                # constraint — the trigger is still guarding the table.
                with pytest.raises(IntegrityError, match="ops keeps these"):
                    conn.execute(text(f"DELETE FROM {MILESTONES}"))
    finally:
        engine.dispose()


# --- the word, where it is not the keyword ---------------------------------- #

#: DDL that does and does not give its primary key ``AUTOINCREMENT``, as text.
#: These are the shapes a substring test gets wrong: the word as part of an
#: identifier (including one that starts with a non-ASCII character, which a
#: word pattern limited to ASCII splits in two and reads as the bare keyword),
#: as a quoted identifier, inside a string default, and in either comment form.
#: SQLite does accept the keyword on a single-column table constraint — the
#: sequence is created and ids stop being reused — so that form is a declaration
#: too, while a two-column list is an error and declares nothing.
DECLARES = [
    'CREATE TABLE t (id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, note TEXT)',
    'CREATE TABLE t ("id" INTEGER PRIMARY KEY ASC AUTOINCREMENT)',
    'CREATE TABLE t (id INTEGER PRIMARY KEY ON CONFLICT ROLLBACK AUTOINCREMENT)',
    'CREATE TABLE t (\n\t-- autoincrement\n\tid INTEGER PRIMARY KEY AUTOINCREMENT)',
    'CREATE TABLE t (id INTEGER NOT NULL, PRIMARY KEY (id AUTOINCREMENT))',
    'CREATE TABLE t (id INTEGER, PRIMARY KEY ("id" DESC AUTOINCREMENT))',
    'CREATE TABLE t (id INTEGER, PRIMARY KEY (id COLLATE NOCASE AUTOINCREMENT))',
    'CREATE TABLE t (id INTEGER, PRIMARY KEY (id AUTOINCREMENT) ON CONFLICT ROLLBACK)',
]
DOES_NOT_DECLARE = [
    'CREATE TABLE t (id INTEGER NOT NULL, PRIMARY KEY (id))',
    'CREATE TABLE t (id INTEGER PRIMARY KEY, autoincrement_note TEXT)',
    'CREATE TABLE t (id INTEGER PRIMARY KEY, éAUTOINCREMENT TEXT)',
    'CREATE TABLE t (id INTEGER, PRIMARY KEY (id), éautoincrement TEXT)',
    'CREATE TABLE t (id INTEGER PRIMARY KEY, "AUTOINCREMENT" TEXT)',
    'CREATE TABLE t (id INTEGER PRIMARY KEY, [AUTOINCREMENT] TEXT)',
    "CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT DEFAULT 'AUTOINCREMENT')",
    'CREATE TABLE t (id INTEGER PRIMARY KEY) -- no AUTOINCREMENT here, deliberately',
    'CREATE TABLE t (/* AUTOINCREMENT was dropped */ id INTEGER PRIMARY KEY)',
    'CREATE TABLE t (id INTEGER, note TEXT, PRIMARY KEY (id, note))',
    'CREATE TABLE t (id INTEGER, note TEXT, PRIMARY KEY (id, note AUTOINCREMENT))',
]


@pytest.mark.parametrize("sql", DECLARES)
def test_declares_autoincrement_reads_the_keyword(sql: str) -> None:
    assert app_db.declares_autoincrement(sql) is True, sql


@pytest.mark.parametrize("sql", DOES_NOT_DECLARE)
def test_declares_autoincrement_ignores_the_word_everywhere_else(sql: str) -> None:
    assert app_db.declares_autoincrement(sql) is False, sql


@pytest.mark.parametrize("sql", DECLARES + DOES_NOT_DECLARE)
def test_the_two_lists_agree_with_sqlite_itself(sql: str) -> None:
    """Both lists are only worth asserting against if SQLite reads them the same
    way, and SQLite says so itself: it creates the ``sqlite_sequence`` table for
    exactly the tables that have ``AUTOINCREMENT``. DDL it rejects outright — a
    two-column list carrying the keyword — can never be a file's stored DDL, so
    reading it as no declaration is right as well."""
    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.execute(sql)
        except sqlite3.DatabaseError:
            declared = False
        else:
            declared = bool(
                conn.execute(
                    "SELECT count(*) FROM sqlite_master WHERE name = 'sqlite_sequence'"
                ).fetchone()[0]
            )
    finally:
        conn.close()
    assert declared is (sql in DECLARES), sql


def _nonascii_word_after_an_inline_pk(name: str, sql: str) -> str:
    """Move the milestones primary key onto its column and follow it, directly,
    with a column whose name merely *starts* with a non-ASCII character.

    A word pattern that stops at ASCII drops the ``é`` and reads the rest as a
    bare keyword sitting exactly where the grammar accepts one, so this valid W4
    table was reported as already carrying AUTOINCREMENT.
    """
    if name != MILESTONES:
        return sql
    assert "\tid INTEGER NOT NULL, \n" in sql and "\tPRIMARY KEY (id), \n" in sql, sql
    return sql.replace(
        "\tid INTEGER NOT NULL, \n",
        "\tid INTEGER NOT NULL PRIMARY KEY, \n\téautoincrement TEXT, \n",
    ).replace("\tPRIMARY KEY (id), \n", "")


@pytest.mark.parametrize(
    ("column", "customize"),
    [
        ("autoincrement_note TEXT", None),
        ("ops_note TEXT DEFAULT 'autoincrement'", None),
        (None, _nonascii_word_after_an_inline_pk),
    ],
    ids=["identifier", "default", "non-ascii-identifier"],
)
def test_a_w4_table_carrying_the_word_is_still_missing_autoincrement(
    column: str | None,
    customize: Callable[[str, str], str] | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The W5 detection used a substring test, so an operator's column — or a
    default — carrying the word read as "already upgraded"; the tokenizer that
    replaced it was ASCII-only, so a column named ``éautoincrement`` right after
    an inline primary key read the same way.

    Either way the table dropped out of the rebuild *and*, because both are
    driven off the same tuple, out of the DDL preflight that would otherwise
    have refused the extra column: the command exited 0 having rebuilt the other
    tables, never naming the one it skipped, and the boot guard then passed the
    file through to serve ids it still reuses.
    """
    target = tmp_path / "worded.db"
    _write_w4_sqlite(target, customize=customize)
    ids = _populate(target)
    if column is not None:
        _sql(target, f"ALTER TABLE {MILESTONES} ADD COLUMN {column}")
    before, objects, schema = _digest(target), _objects(target), _sqlite_schema(target)

    engine = create_engine(f"sqlite:///{target}")
    try:
        assert set(app_db.sqlite_tables_missing_autoincrement(engine)) == (
            W4_AUTOINCREMENT_TABLES
        )
    finally:
        engine.dispose()

    # And so it reaches the preflight, which refuses the operator's column.
    with pytest.raises(app_db.SqliteUpgradeError) as err:
        app_db.upgrade_sqlite_audit_columns(target)

    message = str(err.value)
    assert MILESTONES in message and "Nothing has been written" in message, message
    assert _digest(target) == before, "a refused upgrade must not write to the file"
    assert _objects(target) == objects
    assert _sqlite_schema(target) == schema
    assert _autoincrement_ddl(target) == set(), "nothing was rebuilt"

    # Boot refuses it too, rather than serving a file that still reuses ids.
    monkeypatch.setattr(bootstrap, "engine", create_engine(f"sqlite:///{target}"))
    with pytest.raises(RuntimeError) as boot:
        bootstrap.init_db()
    assert "upgrade-sqlite" in str(boot.value)
    assert MILESTONES in str(boot.value) and "AUTOINCREMENT" in str(boot.value)
    assert _digest(target) == before, "a refused boot must not write to the file"

    engine = create_engine(f"sqlite:///{target}")
    try:
        with engine.connect() as conn:
            kept = conn.execute(text(f"SELECT id FROM {MILESTONES} ORDER BY id")).scalars().all()
            assert kept == sorted(ids[MILESTONES])
    finally:
        engine.dispose()


def _table_level_autoincrement(name: str, sql: str) -> str:
    """Give milestones the keyword the other way SQLite accepts it: on the
    single-column ``PRIMARY KEY`` table constraint the W4 DDL already has."""
    if name != MILESTONES:
        return sql
    assert "\tPRIMARY KEY (id), \n" in sql, sql
    return sql.replace("\tPRIMARY KEY (id), \n", "\tPRIMARY KEY (id AUTOINCREMENT), \n")


def _table_sql(path: Path, name: str) -> str:
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as conn:
            return conn.execute(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"),
                {"name": name},
            ).scalar_one()
    finally:
        engine.dispose()


def test_a_table_level_autoincrement_counts_and_is_left_alone(tmp_path: Path) -> None:
    """A table constraint carrying the keyword is the real thing, not a word in
    the DDL: SQLite creates the sequence and stops reusing ids. So this table is
    already up to date — it must not be reported missing (which would refuse the
    file at boot) and the upgrade must not rebuild it."""
    target = tmp_path / "table-level.db"
    _write_w4_sqlite(target, customize=_table_level_autoincrement)
    ids = _populate(target)
    milestones_ddl = _table_sql(target, MILESTONES)
    assert "PRIMARY KEY (id AUTOINCREMENT)" in milestones_ddl

    engine = create_engine(f"sqlite:///{target}")
    try:
        assert set(app_db.sqlite_tables_missing_autoincrement(engine)) == (
            W4_AUTOINCREMENT_TABLES - {MILESTONES}
        )
        with Session(engine, expire_on_commit=False) as db:
            # SQLite's own record of the keyword, and the behaviour behind it.
            highest = max(ids[MILESTONES])
            assert db.scalar(
                text("SELECT seq FROM sqlite_sequence WHERE name = :name"), {"name": MILESTONES}
            ) == highest
            db.delete(db.get(DeliveryMilestone, highest))
            db.commit()
            replacement = DeliveryMilestone(
                project_id=db.scalar(select(DeliveryProject.id)), title="after-delete",
            )
            db.add(replacement)
            db.commit()
            assert replacement.id > highest, "the table constraint's AUTOINCREMENT did nothing"
    finally:
        engine.dispose()

    # The rest of the file still upgrades, and this table is not touched by it.
    app_db.upgrade_sqlite_audit_columns(target)
    assert _table_sql(target, MILESTONES) == milestones_ddl
    engine = create_engine(f"sqlite:///{target}")
    try:
        assert app_db.sqlite_tables_missing_autoincrement(engine) == ()
    finally:
        engine.dispose()


def test_an_upgraded_table_stays_up_to_date_when_the_word_is_added_to_it(
    tmp_path: Path,
) -> None:
    """The other direction of the same test: tightening the detection must not
    turn a table that really does carry the keyword into a false positive
    because something else in its DDL now mentions the word."""
    target = tmp_path / "upgraded-worded.db"
    _write_w4_sqlite(target)
    _populate(target)
    app_db.upgrade_sqlite_audit_columns(target)
    _sql(
        target,
        f"ALTER TABLE {MILESTONES} ADD COLUMN autoincrement_note TEXT",
        f"ALTER TABLE {MILESTONES} ADD COLUMN ops_note TEXT DEFAULT 'autoincrement'",
    )

    engine = create_engine(f"sqlite:///{target}")
    try:
        assert app_db.sqlite_tables_missing_autoincrement(engine) == ()
    finally:
        engine.dispose()


@pytest.mark.parametrize("kind", ["view", "trigger"])
def test_the_upgrade_refuses_external_dependencies(kind: str, tmp_path: Path) -> None:
    target = tmp_path / "dependent.db"
    _write_w4_sqlite(target)
    _populate(target)
    _sql(target, "CREATE TABLE ops_notes (id INTEGER PRIMARY KEY, note TEXT)")
    name = f"ops_{kind}"
    if kind == "view":
        statement = f'CREATE VIEW {name} AS SELECT title FROM "DeLiVeRy_MiLeStOnEs"'
    else:
        statement = (
            f"CREATE TRIGGER {name} AFTER INSERT ON ops_notes BEGIN"
            ' SELECT title FROM [DELIVERY_MILESTONES]; END'
        )
    _sql(target, statement, "INSERT INTO ops_notes (note) VALUES ('keep me')")
    before = _digest(target)

    with pytest.raises(app_db.SqliteUpgradeError) as err:
        app_db.upgrade_sqlite_audit_columns(target)

    assert f"{MILESTONES} is referenced by {kind} {name}" in str(err.value)
    assert _digest(target) == before


@pytest.mark.parametrize("change", ["missing", "different", "whitespace"])
def test_the_upgrade_requires_exact_index_ddl(change: str, tmp_path: Path) -> None:
    target = tmp_path / "index-ddl.db"
    _write_w4_sqlite(target)
    _populate(target)
    _, name, sql = next(row for row in W4_SQLITE_SCHEMA[MILESTONES] if row[0] == "index")
    _sql(target, f'DROP INDEX "{name}"')
    if change == "different":
        _sql(target, f'CREATE INDEX "{name}" ON {MILESTONES} (title)')
    elif change == "whitespace":
        _sql(target, sql.replace(" ON ", "  ON "))
    before = _digest(target)

    with pytest.raises(app_db.SqliteUpgradeError) as err:
        app_db.upgrade_sqlite_audit_columns(target)

    assert MILESTONES in str(err.value) and name in str(err.value)
    assert _digest(target) == before


def test_genuine_w4_upgrades_with_a_later_model_index(tmp_path: Path) -> None:
    target = tmp_path / "genuine-w4.db"
    table = Base.metadata.tables["delivery_tasks"]
    index = next((ix for ix in table.indexes if ix.name == "ix_delivery_tasks_review_queue"), None)
    added = index is None
    if added:
        index = Index("ix_delivery_tasks_review_queue", table.c.project_id, table.c.status)
    try:
        _write_w4_sqlite(target)
        ids = _populate(target)
        engine = create_engine(f"sqlite:///{target}")
        try:
            with engine.connect() as conn:
                for name, expected in W4_SQLITE_SCHEMA.items():
                    actual = set(conn.execute(text(
                        "SELECT type, name, sql FROM sqlite_master"
                        " WHERE tbl_name = :name AND sql IS NOT NULL"
                    ), {"name": name}).all())
                    assert actual == expected
            assert ("index", index.name) not in _objects(target)

            app_db.upgrade_sqlite_audit_columns(target)

            assert ("index", index.name) in _objects(target)
            assert _autoincrement_ddl(target) == W4_AUTOINCREMENT_TABLES
            with engine.connect() as conn:
                for name, expected_ids in ids.items():
                    kept = conn.execute(text(f'SELECT id FROM "{name}" ORDER BY id')).scalars().all()
                    assert kept == sorted(expected_ids)
        finally:
            engine.dispose()
    finally:
        if added:
            table.indexes.remove(index)


def test_the_upgrade_ignores_additions_outside_the_tables_it_rebuilds(tmp_path: Path) -> None:
    """The refusal above is scoped to the tables being rebuilt: an operator's own
    table, or an index on a table the command only adds columns to, is no reason
    to refuse — nothing drops them."""
    target = tmp_path / "ops-extras.db"
    _write_w4_sqlite(target)
    _populate(target)
    _sql(
        target,
        "CREATE TABLE ops_notes (id INTEGER PRIMARY KEY, note TEXT)",
        "INSERT INTO ops_notes (note) VALUES ('keep me')",
        "CREATE INDEX ix_ops_audit_action ON audit_logs (action)",
        "CREATE VIEW ops_view AS SELECT note FROM ops_notes",
        "CREATE TRIGGER ops_trigger AFTER INSERT ON ops_notes BEGIN SELECT 1; END",
    )

    applied = app_db.upgrade_sqlite_audit_columns(target)

    assert {change.split()[1] for change in applied if change.startswith("rebuilt")} == (
        W4_AUTOINCREMENT_TABLES
    )
    assert {"ops_notes", "ix_ops_audit_action"} <= {name for _, name in _objects(target)}
    engine = create_engine(f"sqlite:///{target}")
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT note FROM ops_notes")).scalars().all() == ["keep me"]
    finally:
        engine.dispose()


def test_the_upgrade_command_still_refuses_the_default_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal the rebuild must not have widened a hole in: the live file is
    upgraded by copying it, never in place."""
    target = tmp_path / "dashboard.db"
    _write_w4_sqlite(target)
    before = _digest(target)
    monkeypatch.setattr(app_db, "_default_sqlite_path", lambda: target)

    with pytest.raises(app_db.SqliteUpgradeError, match="default database"):
        app_db.upgrade_sqlite_audit_columns(target)

    assert _digest(target) == before


def test_init_db_refuses_a_w4_file_naming_the_command_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jorvis' ruling, extended to W5: an existing SQLite file is never rebuilt
    on boot. So the boot stops, before `create_all` and the legacy rebuilds, and
    names the command that does the job."""
    target = tmp_path / "w4-style.db"
    _write_w4_sqlite(target)
    _populate(target)
    before = _digest(target)
    monkeypatch.setattr(bootstrap, "engine", create_engine(f"sqlite:///{target}"))

    with pytest.raises(RuntimeError) as err:
        bootstrap.init_db()

    message = str(err.value)
    assert "upgrade-sqlite" in message
    assert "delivery_milestones" in message and "AUTOINCREMENT" in message
    assert _digest(target) == before, "a refused boot must not write to the file"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["w4-style.db"]


def test_a_rebuilt_file_then_boots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refused boot → run the command → boot."""
    target = tmp_path / "w4-style.db"
    _write_w4_sqlite(target)
    monkeypatch.setattr(bootstrap, "engine", create_engine(f"sqlite:///{target}"))
    with pytest.raises(RuntimeError, match="upgrade-sqlite"):
        bootstrap.init_db()

    app_db.upgrade_sqlite_audit_columns(target)

    monkeypatch.setattr(bootstrap, "engine", create_engine(f"sqlite:///{target}"))
    bootstrap.init_db()


# --------------------------------------------------------------------------- #
# 2. The heartbeat's connection after a disconnect.
# --------------------------------------------------------------------------- #


@pytest.fixture
def race_engine(db_engine: Engine, tmp_path: Path) -> Iterator[Engine]:
    """An engine whose sessions really do get separate connections: the default
    in-memory SQLite fixture pools exactly one, which the heartbeat refuses."""
    if db_engine.dialect.name != "sqlite":
        yield db_engine
        return
    engine = create_engine(f"sqlite:///{tmp_path / 'w5-race.db'}", connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _timeouts(connection):
    """The renewal's waiting bounds, read back off the server."""
    if connection.dialect.name == "postgresql":
        return (
            connection.exec_driver_sql("SHOW lock_timeout").scalar(),
            connection.exec_driver_sql("SHOW statement_timeout").scalar(),
        )
    return connection.exec_driver_sql("PRAGMA busy_timeout").scalar()


def _claim(engine: Engine, worker_id: str) -> int:
    with Session(engine, expire_on_commit=False) as session:
        enqueue_job(session, job_type="test", run_after=utc_now())
        claimed = claim_next_job(session, worker_id=worker_id, lease_seconds=300)
        session.commit()
        return claimed.id


def test_a_disconnected_heartbeat_reopens_a_bounded_connection(race_engine, monkeypatch) -> None:
    """A renewal that loses its connection must not come back unbounded.

    SQLAlchemy's own recovery is the bug: the next use of an invalidated
    ``Connection`` checks a replacement out of the pool, and nothing reapplies
    ``PRAGMA busy_timeout`` / ``SET lock_timeout`` to it — so after one dropped
    connection every renewal could block without end, which is precisely the
    thread that outlives its block. Every renewal here, before and after the
    disconnect, must see the bound.
    """
    job_id = _claim(race_engine, "owner")
    opened: list = []
    seen: list = []
    real_open = sheet_sync._heartbeat_connection
    real_renew = sheet_sync.renew_lease

    def spy_open(engine, op_timeout):
        connection = real_open(engine, op_timeout)
        opened.append(connection)
        return connection

    def flaky_renew(session, *args, **kwargs):
        connection = session.connection()
        seen.append(_timeouts(connection))
        if len(seen) == 1:
            # A real disconnect: the driver connection goes away underneath
            # SQLAlchemy, and the renewal below is what discovers it.
            connection.connection.driver_connection.close()
        return real_renew(session, *args, **kwargs)

    monkeypatch.setattr(sheet_sync, "_heartbeat_connection", spy_open)
    monkeypatch.setattr(sheet_sync, "renew_lease", flaky_renew)

    with sheet_sync.lease_heartbeat(
        race_engine, job_id=job_id, worker_id="owner", lease_seconds=300,
        interval=0.01, op_timeout=OP_TIMEOUT,
    ) as renewals:
        _settle(
            lambda: bool(renewals),
            what="the heartbeat never renewed again after its connection dropped",
        )

    expected = ("250ms", "250ms") if race_engine.dialect.name == "postgresql" else 250
    assert len(opened) >= 2, "the disconnected connection was reused instead of reopened"
    assert len(seen) >= 2 and all(bound == expected for bound in seen), seen
    assert not any(t.name == f"sheet-sync-lease-{job_id}" for t in threading.enumerate())
    with Session(race_engine) as session:
        job = session.get(BackgroundJob, job_id)
        assert job.lease_owner == "owner"
        assert _utc(job.lease_expires_at) > datetime.now(timezone.utc)
    # Nothing recycled: the next borrower still gets a clean connection.
    with race_engine.connect() as fresh:
        assert _timeouts(fresh) != expected


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
