"""The W6 documents schema (plan §3) on both engines, and the triggers that are its point.

Four new tables: ``delivery_documents`` is mutable in exactly four columns,
``delivery_document_revisions``, ``delivery_document_revision_contents`` and
``delivery_document_approvals`` are append-only. §3.4 says code-only enforcement is not
acceptable, so the refusal has to come from the database — and the database is two
different ones:

* **PostgreSQL** gets the tables *and* the triggers from ``0007_delivery_documents``;
* **SQLite** never runs Alembic at all (``backend/migrations/env.py`` refuses any non-PG
  URL), so it gets both from ``Base.metadata.create_all`` — the tables the ordinary way and
  the triggers through the ``after_create`` listener in ``backend/app/models.py``.

Those are different mechanisms with the same contract, which is why nearly every test here
is parametrized over both and why the SQLite half runs against a **file-backed** database
built by a real ``create_all`` (twice, because a second ``create_all`` must re-create no
trigger) rather than the suite's shared in-memory fixture. The PostgreSQL half asserts
``dialect.name == "postgresql"`` before it asserts anything else: a ``requires_pg`` fixture
that quietly fell back to SQLite would make this file's hardest assertions pass for the
wrong reason, so the dialect is proved rather than assumed, and the half **skips** — never
substitutes — when ``SIGMA_TEST_PG_URL`` is unset.

The trigger messages are asserted verbatim, not as "something raised". A UNIQUE, a CHECK, a
foreign key and a trigger all surface as the same exception class on SQLite, so a test that
only checks the class proves nothing about which guard did the work — and on PostgreSQL the
two halves' wordings could silently drift apart, since the SQLite DDL lives in `models.py`
and the PostgreSQL function lives in the revision.

Test row 1b of ``docs/plans/w6-documents-tests.md`` is :data:`FORBIDDEN_STATEMENTS`.
"""

from __future__ import annotations

import importlib.util
import io
import itertools
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from backend.app import models
from backend.app.db import Base
from backend.tests._pg_helper import (
    PG_URL_ENV,
    migrate_to_head,
    pg_url_from_env,
    throwaway_database,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = str(REPO_ROOT / "backend" / "alembic.ini")
REVISION_PATH = REPO_ROOT / "backend" / "migrations" / "versions" / "0007_delivery_documents.py"

#: The revision this wave adds, and the one it revises.
W6_REVISION = "0007_delivery_documents"
W5_HEAD_REVISION = "0006_audit_log_widths"

#: The four tables, parents before children — the order `upgrade()` creates them in.
DOCUMENT_TABLES = (
    "delivery_documents",
    "delivery_document_revisions",
    "delivery_document_revision_contents",
    "delivery_document_approvals",
)

#: The three PL/pgSQL functions `0007` creates. They are what a downgrade would leave
#: behind if it only dropped tables, and a leftover one breaks the next upgrade.
PG_TRIGGER_FUNCTIONS = (
    "delivery_document_append_only",
    "delivery_document_update_guard",
    "delivery_document_delete_guard",
)

#: PostgreSQL SQLSTATEs. A trigger's `RAISE EXCEPTION` is P0001 and a CHECK is 23514, so
#: asserting the code is how "the trigger refused" is told apart from "a constraint did".
RAISE_EXCEPTION = "P0001"
CHECK_VIOLATION = "23514"
UNIQUE_VIOLATION = "23505"

# A real bcrypt-shaped string so nothing here resembles a usable credential.
SYNTHETIC_HASH = "$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsynt"

#: Synthetic, and small enough to read in a failure message.
SYNTHETIC_CONTENT = b"# W6\nsynthetic document bytes\n"
SYNTHETIC_SHA256 = "0" * 64

_counter = itertools.count()


def _unique(prefix: str) -> str:
    """A name no other test in this session has used.

    The PostgreSQL database here is session-scoped and is never truncated — it cannot be,
    since the triggers refuse every DELETE on three of its four tables — so rows
    accumulate across tests and every slug and username has to be its own.
    """
    return f"w6-{prefix}-{next(_counter)}"


# --------------------------------------------------------------------------- #
# Engines. One file-backed SQLite database per test, one migrated PostgreSQL
# database per session.
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="session")
def pg_documents_url() -> Iterator[URL | None]:
    """A throwaway PostgreSQL database at ``head``, or None when PostgreSQL is off.

    Its own database rather than ``conftest.py``'s: that one is truncated before every
    test, and ``TRUNCATE`` is exactly the statement these tables' triggers do *not* see,
    so sharing it would mix this file's accumulated rows with everybody else's resets.
    """
    __tracebackhide__ = True
    if pg_url_from_env() is None:
        yield None
        return
    with throwaway_database() as url:
        migrate_to_head(url)
        yield url


@pytest.fixture(scope="session")
def pg_documents_engine(pg_documents_url: URL | None) -> Iterator[Engine | None]:
    __tracebackhide__ = True
    if pg_documents_url is None:
        yield None
        return
    engine = create_engine(pg_documents_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def documents_engine(
    request: pytest.FixtureRequest, tmp_path: Path, pg_documents_engine: Engine | None
) -> Iterator[Engine]:
    """A database carrying the W6 schema, built the way that engine really builds it.

    SQLite: a fresh file on disk from ``create_all`` — run **twice**, because
    ``create_all`` is ``CREATE TABLE IF NOT EXISTS`` per table and the ``after_create``
    listener must therefore fire exactly once per table however many times it is called. A
    file rather than ``:memory:`` so the triggers are read back out of a real
    ``sqlite_master``.

    PostgreSQL: the session's migrated database, with its dialect proved.
    """
    __tracebackhide__ = True
    if request.param == "postgresql":
        if pg_documents_engine is None:
            pytest.skip(f"{PG_URL_ENV} is not set; the PostgreSQL half is skipped")
        assert pg_documents_engine.dialect.name == "postgresql", (
            "the PostgreSQL half must run on PostgreSQL; a silent SQLite fallback would"
            " make every assertion below pass for the wrong engine"
        )
        yield pg_documents_engine
        return

    engine = create_engine(f"sqlite:///{tmp_path / 'w6-documents.db'}")
    Base.metadata.create_all(engine)
    Base.metadata.create_all(engine)
    assert engine.dialect.name == "sqlite"
    try:
        yield engine
    finally:
        engine.dispose()


def _is_postgres(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


# --------------------------------------------------------------------------- #
# A populated world, built identically on either engine.
# --------------------------------------------------------------------------- #


@dataclass
class World:
    """Ids of one committed row in each of the four tables, plus what they hang off.

    Committed rather than flushed: every refused statement below is followed by a
    rollback, which would otherwise take the parents with it.
    """

    user_a: int
    user_b: int
    project: int
    other_project: int
    document: int
    revision: int
    second_revision: int
    approval: int
    created_at: datetime


def _user(db: Session, role: str) -> models.User:
    user = models.User(
        username=_unique("user"),
        display_name="W6 User",
        password_hash=SYNTHETIC_HASH,
        role=role,
    )
    db.add(user)
    db.flush()
    return user


def _revision(document_id: int, revision_no: int, user_id: int) -> models.DeliveryDocumentRevision:
    return models.DeliveryDocumentRevision(
        document_id=document_id,
        revision_no=revision_no,
        content_type="text/markdown",
        size_bytes=len(SYNTHETIC_CONTENT),
        sha256=SYNTHETIC_SHA256,
        original_filename=f"synthetic-{revision_no}.md",
        created_by_user_id=user_id,
    )


def _build_world(db: Session) -> World:
    user_a = _user(db, "admin")
    user_b = _user(db, "manager")

    project = models.DeliveryProject(
        slug=_unique("project"), name="W6 Project", created_by_user_id=user_a.id
    )
    other = models.DeliveryProject(
        slug=_unique("project"), name="Other Project", created_by_user_id=user_a.id
    )
    db.add_all([project, other])
    db.flush()

    document = models.DeliveryDocument(
        project_id=project.id, title="Scope letter", created_by_user_id=user_a.id
    )
    db.add(document)
    db.flush()

    first = _revision(document.id, 1, user_a.id)
    second = _revision(document.id, 2, user_a.id)
    db.add_all([first, second])
    db.flush()

    db.add_all(
        [
            models.DeliveryDocumentRevisionContent(
                revision_id=first.id, data=SYNTHETIC_CONTENT
            ),
            models.DeliveryDocumentRevisionContent(
                revision_id=second.id, data=SYNTHETIC_CONTENT
            ),
        ]
    )
    approval = models.DeliveryDocumentApproval(
        revision_id=first.id, decision="approved", actor_user_id=user_b.id, note="looks right"
    )
    db.add(approval)
    db.commit()

    return World(
        user_a=user_a.id,
        user_b=user_b.id,
        project=project.id,
        other_project=other.id,
        document=document.id,
        revision=first.id,
        second_revision=second.id,
        approval=approval.id,
        created_at=document.created_at,
    )


@pytest.fixture
def world(documents_engine: Engine) -> Iterator[tuple[Engine, World]]:
    with Session(documents_engine) as db:
        yield documents_engine, _build_world(db)


# --------------------------------------------------------------------------- #
# 1. The ORM can build the whole aggregate on either engine.
# --------------------------------------------------------------------------- #


def test_the_orm_builds_a_document_with_revisions_contents_and_an_approval(
    world: tuple[Engine, World],
) -> None:
    """Before anything is refused, prove the allowed shape is insertable at all.

    Every other test here drives a refusal, and a schema that refused *everything* —
    a mis-scoped trigger, a CHECK with its comparison the wrong way round — would pass
    all of them.
    """
    engine, w = world
    with Session(engine) as db:
        document = db.get(models.DeliveryDocument, w.document)
        assert document is not None
        assert document.version == 1, "the default is the ETag a create publishes"
        assert document.archived_at is None, "null archived_at is the active state"
        assert document.title == "Scope letter"

        revisions = db.scalars(
            select(models.DeliveryDocumentRevision)
            .where(models.DeliveryDocumentRevision.document_id == w.document)
            .order_by(models.DeliveryDocumentRevision.revision_no)
        ).all()
        assert [r.revision_no for r in revisions] == [1, 2]
        # The two columns whose server defaults only exist because the API may omit them.
        assert [r.note for r in revisions] == ["", ""]
        assert [r.restored_from_revision_id for r in revisions] == [None, None]

        content = db.get(models.DeliveryDocumentRevisionContent, w.revision)
        assert content is not None and content.data == SYNTHETIC_CONTENT

        approval = db.get(models.DeliveryDocumentApproval, w.approval)
        assert approval is not None
        assert (approval.revision_id, approval.decision) == (w.revision, "approved")


# --------------------------------------------------------------------------- #
# 2. Test row 1b — every forbidden statement, refused by the trigger that names it.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ForbiddenStatement:
    """One raw statement §3.4 must refuse, and the sentence it must be refused with."""

    label: str
    sql: str
    params: Callable[[World], dict[str, object]]
    message: str


def _append_only(table: str, operation: str) -> str:
    return models.APPEND_ONLY_MESSAGE.format(table=table, operation=operation)


#: Test row 1b: six statements against the three append-only tables (UPDATE and DELETE
#: each), plus five against `delivery_documents` — one per immutable column, and the
#: DELETE. The row names nine; `id` and `created_at` are the other two immutable columns,
#: and a guard that listed only `project_id` and `created_by_user_id` would pass a
#: nine-statement test while leaving a document's identity and its creation stamp
#: rewritable.
FORBIDDEN_STATEMENTS: tuple[ForbiddenStatement, ...] = (
    ForbiddenStatement(
        "revisions UPDATE",
        "UPDATE delivery_document_revisions SET note = 'rewritten' WHERE id = :revision",
        lambda w: {"revision": w.revision},
        _append_only("delivery_document_revisions", "UPDATE"),
    ),
    ForbiddenStatement(
        "revisions DELETE",
        "DELETE FROM delivery_document_revisions WHERE id = :revision",
        lambda w: {"revision": w.second_revision},
        _append_only("delivery_document_revisions", "DELETE"),
    ),
    ForbiddenStatement(
        "contents UPDATE",
        "UPDATE delivery_document_revision_contents SET data = :data WHERE revision_id = :revision",
        lambda w: {"revision": w.revision, "data": b"rewritten"},
        _append_only("delivery_document_revision_contents", "UPDATE"),
    ),
    ForbiddenStatement(
        "contents DELETE",
        "DELETE FROM delivery_document_revision_contents WHERE revision_id = :revision",
        lambda w: {"revision": w.revision},
        _append_only("delivery_document_revision_contents", "DELETE"),
    ),
    ForbiddenStatement(
        "approvals UPDATE",
        "UPDATE delivery_document_approvals SET decision = 'rejected' WHERE id = :approval",
        lambda w: {"approval": w.approval},
        _append_only("delivery_document_approvals", "UPDATE"),
    ),
    ForbiddenStatement(
        "approvals DELETE",
        "DELETE FROM delivery_document_approvals WHERE id = :approval",
        lambda w: {"approval": w.approval},
        _append_only("delivery_document_approvals", "DELETE"),
    ),
    ForbiddenStatement(
        "documents UPDATE project_id",
        "UPDATE delivery_documents SET project_id = :other WHERE id = :document",
        lambda w: {"document": w.document, "other": w.other_project},
        models.DOCUMENT_UPDATE_MESSAGE,
    ),
    ForbiddenStatement(
        "documents UPDATE created_by_user_id",
        "UPDATE delivery_documents SET created_by_user_id = :user WHERE id = :document",
        lambda w: {"document": w.document, "user": w.user_b},
        models.DOCUMENT_UPDATE_MESSAGE,
    ),
    ForbiddenStatement(
        "documents UPDATE id",
        "UPDATE delivery_documents SET id = :new_id WHERE id = :document",
        lambda w: {"document": w.document, "new_id": w.document + 10_000},
        models.DOCUMENT_UPDATE_MESSAGE,
    ),
    ForbiddenStatement(
        "documents UPDATE created_at",
        "UPDATE delivery_documents SET created_at = :stamp WHERE id = :document",
        lambda w: {"document": w.document, "stamp": w.created_at - timedelta(days=365)},
        models.DOCUMENT_UPDATE_MESSAGE,
    ),
    ForbiddenStatement(
        "documents DELETE",
        "DELETE FROM delivery_documents WHERE id = :document",
        lambda w: {"document": w.document},
        models.DOCUMENT_DELETE_MESSAGE,
    ),
)


def _statement(case: ForbiddenStatement, w: World) -> sa.TextClause:
    """`case` with its parameters bound, typed where the driver needs the type.

    ``created_at`` is the one parameter that cannot travel untyped: pysqlite has adapted
    no ``datetime`` since Python 3.12, so the value has to go through SQLAlchemy's own
    ``DateTime`` bind processor to reach either driver in the spelling it expects.
    """
    params = case.params(w)
    bind_params = [
        sa.bindparam(
            name,
            value,
            type_=sa.DateTime(timezone=True) if isinstance(value, datetime) else None,
        )
        for name, value in params.items()
    ]
    return text(case.sql).bindparams(*bind_params)


def _refusal(engine: Engine, case: ForbiddenStatement, w: World) -> BaseException | None:
    """Run `case` in its own transaction; return the driver error it was refused with.

    Its own transaction, and its own connection, because every case here aborts one: on
    PostgreSQL the rest of a failed transaction is unusable, and sharing a connection would
    make the second case fail for that reason instead of its own.
    """
    __tracebackhide__ = True
    with engine.connect() as conn, pytest.raises(DBAPIError) as caught, conn.begin():
        conn.execute(_statement(case, w))
    return caught.value.orig


@pytest.mark.parametrize("case", FORBIDDEN_STATEMENTS, ids=lambda c: c.label)
def test_row_1b_every_forbidden_statement_is_refused_by_its_trigger(
    world: tuple[Engine, World], case: ForbiddenStatement
) -> None:
    """Raw SQL, not the ORM: this is the backstop for a bug in code that bypasses the ORM.

    The message is matched exactly rather than "an error was raised". On SQLite a UNIQUE, a
    CHECK and a ``RAISE(ABORT)`` are all ``IntegrityError``, so the class says nothing about
    which guard refused; and on PostgreSQL ``SQLSTATE P0001`` is asserted as well, which is
    what tells a trigger's ``RAISE EXCEPTION`` apart from a constraint violation.
    """
    engine, w = world
    orig = _refusal(engine, case, w)
    assert orig is not None
    assert case.message in str(orig), f"{case.label}: refused, but not by the trigger: {orig}"
    if _is_postgres(engine):
        assert getattr(orig, "sqlstate", None) == RAISE_EXCEPTION, (
            f"{case.label}: refused as SQLSTATE {getattr(orig, 'sqlstate', None)},"
            " not a trigger's RAISE EXCEPTION"
        )


def test_the_refused_statements_changed_nothing(world: tuple[Engine, World]) -> None:
    """A ``BEFORE`` trigger that returned NULL instead of raising would drop the write
    silently, so "it raised" and "nothing changed" are two different claims."""
    engine, w = world
    for case in FORBIDDEN_STATEMENTS:
        _refusal(engine, case, w)

    with Session(engine) as db:
        document = db.get(models.DeliveryDocument, w.document)
        assert document is not None, "the DELETE case must not have landed"
        assert document.project_id == w.project
        assert document.created_by_user_id == w.user_a
        assert document.created_at == w.created_at
        assert db.get(models.DeliveryDocumentRevision, w.second_revision) is not None
        assert db.get(models.DeliveryDocumentRevision, w.revision).note == ""
        assert db.get(models.DeliveryDocumentRevisionContent, w.revision).data == SYNTHETIC_CONTENT
        assert db.get(models.DeliveryDocumentApproval, w.approval).decision == "approved"


# --------------------------------------------------------------------------- #
# 3. The four columns a document update *may* change.
# --------------------------------------------------------------------------- #


def test_the_four_mutable_document_columns_can_be_updated(
    world: tuple[Engine, World],
) -> None:
    """§3.4 restricts ``delivery_documents``; it does not freeze it.

    All four together and then one at a time: a ``WHEN`` clause that compared the wrong
    columns could still let a four-column update through while refusing ``title`` alone.
    """
    engine, w = world
    stamp = w.created_at + timedelta(minutes=5)

    def _update(assignments: str, **params: object) -> None:
        bind_params = [
            sa.bindparam(
                name,
                value,
                type_=sa.DateTime(timezone=True) if isinstance(value, datetime) else None,
            )
            for name, value in params.items()
        ]
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    f"UPDATE delivery_documents SET {assignments} WHERE id = :document"
                ).bindparams(*bind_params)
            )
            assert result.rowcount == 1, assignments

    _update(
        "version = version + 1, title = :title, archived_at = :stamp, updated_at = :stamp",
        document=w.document,
        title="Scope letter v2",
        stamp=stamp,
    )
    _update("title = :title", document=w.document, title="Scope letter v3")
    _update("version = version + 1", document=w.document)
    _update("archived_at = NULL", document=w.document)
    _update("updated_at = :stamp", document=w.document, stamp=stamp)

    with Session(engine) as db:
        document = db.get(models.DeliveryDocument, w.document)
        assert (document.version, document.title) == (3, "Scope letter v3")
        assert document.archived_at is None, "unarchive is an allowed update, not a delete"
        assert document.created_at == w.created_at


def test_the_orm_can_rename_and_archive_a_document(world: tuple[Engine, World]) -> None:
    """The same four columns through the ORM, which also rewrites ``updated_at`` by
    itself (``TimestampMixin.onupdate``) — so an ORM update touches two of the four at
    once and would abort if ``updated_at`` were not on the allowed list."""
    engine, w = world
    with Session(engine) as db:
        document = db.get(models.DeliveryDocument, w.document)
        before = document.updated_at
        document.title = "Renamed through the ORM"
        document.archived_at = w.created_at + timedelta(hours=1)
        document.version += 1
        db.commit()
        db.refresh(document)
        assert document.title == "Renamed through the ORM"
        assert document.archived_at is not None
        assert document.updated_at >= before


# --------------------------------------------------------------------------- #
# 4. Every new CHECK rejects its violation, on both engines.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CheckCase:
    constraint: str
    table: str
    build: Callable[[World], object]


CHECK_CASES: tuple[CheckCase, ...] = (
    CheckCase(
        "ck_delivery_document_version", "delivery_documents",
        lambda w: models.DeliveryDocument(
            project_id=w.project, title="T", created_by_user_id=w.user_a, version=0,
        ),
    ),
    CheckCase(
        "ck_delivery_document_revision_no", "delivery_document_revisions",
        lambda w: models.DeliveryDocumentRevision(
            document_id=w.document, revision_no=0, content_type="text/plain",
            size_bytes=1, sha256=SYNTHETIC_SHA256, original_filename="n.txt",
            created_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        # A *declared* type that is never a *stored* one: six types are accepted on
        # upload and four are storable, and this is the gap.
        "ck_delivery_document_revision_content_type", "delivery_document_revisions",
        lambda w: models.DeliveryDocumentRevision(
            document_id=w.document, revision_no=9, content_type="image/jpeg",
            size_bytes=1, sha256=SYNTHETIC_SHA256, original_filename="n.jpg",
            created_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        "ck_delivery_document_revision_size_bytes", "delivery_document_revisions",
        lambda w: models.DeliveryDocumentRevision(
            document_id=w.document, revision_no=9, content_type="text/plain",
            size_bytes=0, sha256=SYNTHETIC_SHA256, original_filename="n.txt",
            created_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        "ck_delivery_document_approval_decision", "delivery_document_approvals",
        lambda w: models.DeliveryDocumentApproval(
            revision_id=w.second_revision, decision="pending", actor_user_id=w.user_b,
        ),
    ),
)


@pytest.mark.parametrize("case", CHECK_CASES, ids=lambda c: c.constraint)
def test_every_new_check_constraint_rejects_its_violation(
    world: tuple[Engine, World], case: CheckCase
) -> None:
    engine, w = world
    with Session(engine) as db:
        db.add(case.build(w))
        with pytest.raises(DBAPIError) as caught:
            db.flush()
    orig = caught.value.orig
    if _is_postgres(engine):
        # psycopg exposes the server's own verdict; the message text is localized by
        # lc_messages, so it is never matched on.
        assert getattr(orig, "sqlstate", None) == CHECK_VIOLATION, (
            f"{case.constraint}: refused as SQLSTATE {getattr(orig, 'sqlstate', None)},"
            " not a check violation"
        )
        assert orig.diag.constraint_name == case.constraint
        assert orig.diag.table_name == case.table
    else:
        assert f"CHECK constraint failed: {case.constraint}" in str(orig), str(orig)


# --------------------------------------------------------------------------- #
# 5. Both new UNIQUEs, in the exact §10 wording each engine produces.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class UniqueCase:
    constraint: str
    table: str
    #: The columns SQLite names, in the order it names them (plan §10).
    columns: Sequence[str]
    build: Callable[[World], object]


UNIQUE_CASES: tuple[UniqueCase, ...] = (
    UniqueCase(
        "uq_delivery_document_revision_number", "delivery_document_revisions",
        ("document_id", "revision_no"),
        lambda w: models.DeliveryDocumentRevision(
            document_id=w.document, revision_no=1, content_type="text/plain",
            size_bytes=1, sha256=SYNTHETIC_SHA256, original_filename="n.txt",
            created_by_user_id=w.user_a,
        ),
    ),
    UniqueCase(
        "uq_delivery_document_approval_revision", "delivery_document_approvals",
        ("revision_id",),
        lambda w: models.DeliveryDocumentApproval(
            revision_id=w.revision, decision="rejected", actor_user_id=w.user_a,
        ),
    ),
)


@pytest.mark.parametrize("case", UNIQUE_CASES, ids=lambda c: c.constraint)
def test_both_new_unique_constraints_refuse_a_duplicate(
    world: tuple[Engine, World], case: UniqueCase
) -> None:
    """The two UNIQUEs of §10, and the exact wording each engine refuses with.

    That wording is a handoff, not decoration: ``concurrency._INTEGRITY_CONFLICTS`` maps a
    losing insert to a 409 by matching the constraint *name* on PostgreSQL and the
    *column list* on SQLite, so the strings asserted here are the strings that table has to
    carry. Leonardo owns that edit (§2.1 item 4); this is the schema-side half of it.
    """
    engine, w = world
    with Session(engine) as db:
        db.add(case.build(w))
        with pytest.raises(DBAPIError) as caught:
            db.flush()
    orig = caught.value.orig
    if _is_postgres(engine):
        assert getattr(orig, "sqlstate", None) == UNIQUE_VIOLATION, (
            f"{case.constraint}: refused as SQLSTATE {getattr(orig, 'sqlstate', None)},"
            " not a unique violation"
        )
        assert orig.diag.constraint_name == case.constraint
        assert orig.diag.table_name == case.table
    else:
        expected = ", ".join(f"{case.table}.{column}" for column in case.columns)
        assert f"UNIQUE constraint failed: {expected}" in str(orig), str(orig)


def test_the_four_tables_add_exactly_two_unique_constraints(
    documents_engine: Engine,
) -> None:
    """§10 calls the two above "the complete list of new UNIQUEs", which is what lets
    Leonardo's mapping gate stay exhaustive.

    ``delivery_document_revision_contents`` is the case the claim rests on: one content
    row per revision is expressed as ``revision_id`` being the *primary key*, which that
    gate does not collect, rather than as a third named UNIQUE.
    """
    inspector = inspect(documents_engine)
    found = {
        constraint["name"]
        for table in DOCUMENT_TABLES
        for constraint in inspector.get_unique_constraints(table)
    }
    assert found == {case.constraint for case in UNIQUE_CASES}
    assert inspector.get_pk_constraint("delivery_document_revision_contents")[
        "constrained_columns"
    ] == ["revision_id"]


# --------------------------------------------------------------------------- #
# 6. The two halves say the same thing. SQLite's DDL is in `models.py`, PostgreSQL's
#    function is in the revision, and nothing but a test stops them drifting.
# --------------------------------------------------------------------------- #


def _revision_module():
    """``0007_delivery_documents`` imported by path — it is not on any import path.

    Importing it is safe: a revision file defines constants and two functions and runs no
    ``op`` call until one of them is called.
    """
    spec = importlib.util.spec_from_file_location("w6_revision_0007", REVISION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_sqlite_and_postgresql_trigger_messages_are_the_same_sentence() -> None:
    """One wording per refusal, whichever engine refused — so a client, an operator and
    the test above all read the same sentence.

    The append-only message is the interesting one: ``models.py`` interpolates the table
    and the operation with ``str.format`` because SQLite has to spell six triggers by hand,
    while the revision hands both to PostgreSQL's own ``RAISE`` as ``%`` placeholders filled
    from ``TG_TABLE_NAME`` and ``TG_OP``. Substituting ``%`` for both fields is what makes
    the two spellings comparable.
    """
    revision = _revision_module()
    assert (
        models.APPEND_ONLY_MESSAGE.format(table="%", operation="%")
        == revision._APPEND_ONLY_MESSAGE
    )
    assert models.DOCUMENT_UPDATE_MESSAGE == revision._DOCUMENT_UPDATE_MESSAGE
    assert models.DOCUMENT_DELETE_MESSAGE == revision._DOCUMENT_DELETE_MESSAGE
    # And the two halves guard the same tables and the same columns.
    assert models.APPEND_ONLY_TABLES == revision._APPEND_ONLY_TABLES
    assert models.DOCUMENT_IMMUTABLE_COLUMNS == revision._IMMUTABLE_DOCUMENT_COLUMNS
    # The CHECK expressions are spelled twice for the reason `0004` spells its twice; the
    # rendering has to match exactly or a vocabulary means two different things.
    assert (
        models.sql_in("content_type", models.DELIVERY_DOCUMENT_CONTENT_TYPES)
        == revision._CONTENT_TYPES
    )
    assert models.sql_in("decision", models.DELIVERY_DOCUMENT_DECISIONS) == revision._DECISIONS


def test_sqlite_creates_eight_triggers_and_a_second_create_all_adds_none(
    tmp_path: Path,
) -> None:
    """The ``after_create`` listener, read back out of ``sqlite_master``.

    Eight, not five: SQLite fires a trigger on one event only, so PostgreSQL's three
    ``BEFORE UPDATE OR DELETE`` triggers are six here. A second ``create_all`` must add
    none — ``CREATE TRIGGER`` has no ``IF NOT EXISTS`` in the DDL emitted here, so a
    listener that fired on an already-existing table would raise rather than duplicate.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'second-create-all.db'}")
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as conn:
            first = sorted(
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                )
            )
        Base.metadata.create_all(engine)
        with engine.connect() as conn:
            second = sorted(
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                )
            )
    finally:
        engine.dispose()

    expected = sorted(
        [
            "trg_delivery_documents_update_guard",
            "trg_delivery_documents_delete_guard",
            *(
                f"trg_{table}_no_{operation}"
                for table in models.APPEND_ONLY_TABLES
                for operation in ("update", "delete")
            ),
        ]
    )
    assert first == expected
    assert second == first


# --------------------------------------------------------------------------- #
# 7. PostgreSQL only: the on-delete graph, the round trip, and model parity.
# --------------------------------------------------------------------------- #


@pytest.fixture
def migration_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A throwaway database this test migrates by hand, step by step.

    Separate from the session fixture above (which is already at head and is shared): the
    point here is to stand at ``0006_audit_log_widths`` and walk forwards and back.
    ``env.py`` resolves ``SIGMA_DATABASE_URL`` ahead of ``.env``, so the URL is handed over
    that way — the same resolution path the app and CI use.
    """
    __tracebackhide__ = True
    if pg_url_from_env() is None:
        pytest.skip(f"{PG_URL_ENV} is not set; PostgreSQL-only test skipped")
    with throwaway_database() as url:
        monkeypatch.setenv("SIGMA_DATABASE_URL", url.render_as_string(hide_password=False))
        yield url


def test_pg_every_new_foreign_key_is_on_delete_restrict(
    pg_documents_engine: Engine | None,
) -> None:
    """Read off the server, because ``compare_metadata`` does not compare ``ON DELETE``
    at all and SQLite enforces no foreign keys in this app.

    RESTRICT everywhere is a consequence of §3.4 rather than a preference: a cascade *is* a
    DELETE, which the append-only triggers abort — so a cascading parent delete would stop
    halfway through somebody else's statement instead of being refused cleanly. That
    includes the two FKs into ``delivery_projects``, where every other delivery table
    cascades.
    """
    if pg_documents_engine is None:
        pytest.skip(f"{PG_URL_ENV} is not set; PostgreSQL-only test skipped")
    assert pg_documents_engine.dialect.name == "postgresql"
    inspector = inspect(pg_documents_engine)
    seen = 0
    for table in DOCUMENT_TABLES:
        for fk in inspector.get_foreign_keys(table):
            ondelete = ((fk.get("options") or {}).get("ondelete") or "NO ACTION").upper()
            assert ondelete == "RESTRICT", (table, fk["constrained_columns"], ondelete)
            seen += 1
    # Eight: project + author on the document (2), document + restored-from + author on a
    # revision (3), revision on a content row (1), revision + actor on an approval (2).
    assert seen == 8


def test_pg_the_revision_round_trips_and_leaves_no_trigger_function_behind(
    migration_url: URL,
) -> None:
    """upgrade → downgrade → upgrade, with rows in the tables on the way down.

    The leftover-function check is the reason this test exists rather than relying on
    ``test_alembic_baseline``'s virgin round trip: ``DROP TABLE`` takes a table's triggers
    with it but leaves the PL/pgSQL functions they called, and a surviving
    ``delivery_document_append_only`` makes the *next* ``upgrade`` fail on
    ``CREATE FUNCTION``. Upgrading a second time is what proves the downgrade was clean.
    """
    config = Config(ALEMBIC_INI)
    alembic_command.upgrade(config, W5_HEAD_REVISION)

    engine = create_engine(migration_url)
    try:
        assert set(DOCUMENT_TABLES) & set(inspect(engine).get_table_names()) == set()
        assert _pg_functions(engine) == set()

        alembic_command.upgrade(config, W6_REVISION)
        assert set(DOCUMENT_TABLES) <= set(inspect(engine).get_table_names())
        assert _pg_functions(engine) == set(PG_TRIGGER_FUNCTIONS)
        with Session(engine) as db:
            world = _build_world(db)
        assert world.document

        # Down, with rows present: the plan calls the downgrade a plain drop, and a
        # trigger that refused DELETE must not also refuse DROP.
        alembic_command.downgrade(config, W5_HEAD_REVISION)
        assert set(DOCUMENT_TABLES) & set(inspect(engine).get_table_names()) == set()
        assert _pg_functions(engine) == set(), "a leftover function breaks the next upgrade"

        alembic_command.upgrade(config, W6_REVISION)
        assert set(DOCUMENT_TABLES) <= set(inspect(engine).get_table_names())
        assert _pg_functions(engine) == set(PG_TRIGGER_FUNCTIONS)
    finally:
        engine.dispose()


def _pg_functions(engine: Engine) -> set[str]:
    """Which of this revision's trigger functions exist right now."""
    with engine.connect() as conn:
        return {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT p.proname FROM pg_proc p"
                    " JOIN pg_namespace n ON n.oid = p.pronamespace"
                    " WHERE n.nspname = 'public' AND p.proname = ANY(:names)"
                ),
                {"names": list(PG_TRIGGER_FUNCTIONS)},
            )
        }


def test_pg_the_migration_matches_the_models_for_the_new_tables(migration_url: URL) -> None:
    """Model/migration parity, including everything ``compare_metadata`` is blind to.

    Autogenerate compares columns, types and server defaults — and nothing else: CHECK
    constraints, UNIQUE names and FK ``ON DELETE`` are all invisible to it, which between
    them are most of what §3 actually specifies. So those are read back off the server and
    compared to ``Base.metadata`` by hand, for the four new tables.
    """
    alembic_command.upgrade(Config(ALEMBIC_INI), "head")

    engine = create_engine(migration_url)
    try:
        inspector = inspect(engine)
        with engine.connect() as conn:
            context = MigrationContext.configure(
                conn,
                opts={
                    "compare_type": True,
                    "compare_server_default": True,
                    "target_metadata": Base.metadata,
                },
            )
            assert compare_metadata(context, Base.metadata) == []

        for table_name in DOCUMENT_TABLES:
            table = Base.metadata.tables[table_name]

            expected_checks = {
                c.name for c in table.constraints
                if isinstance(c, sa.CheckConstraint) and c.name is not None
            }
            actual_checks = {
                c["name"] for c in inspector.get_check_constraints(table_name) if c.get("name")
            }
            assert actual_checks == expected_checks, table_name

            expected_unique = {
                (c.name, tuple(c.columns.keys())) for c in table.constraints
                if isinstance(c, sa.UniqueConstraint) and c.name is not None
            }
            actual_unique = {
                (c["name"], tuple(c["column_names"]))
                for c in inspector.get_unique_constraints(table_name)
            }
            assert actual_unique == expected_unique, table_name

            expected_indexes = {(ix.name, tuple(ix.columns.keys())) for ix in table.indexes}
            actual_indexes = {
                (ix["name"], tuple(ix["column_names"]))
                for ix in inspector.get_indexes(table_name)
                if not ix.get("unique")
            }
            assert expected_indexes == actual_indexes, table_name

            expected_fks = {
                (
                    tuple(element.parent.name for element in c.elements),
                    c.referred_table.name,
                    tuple(element.column.name for element in c.elements),
                    (c.ondelete or "NO ACTION").upper(),
                )
                for c in table.foreign_key_constraints
            }
            actual_fks = {
                (
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                    ((fk.get("options") or {}).get("ondelete") or "NO ACTION").upper(),
                )
                for fk in inspector.get_foreign_keys(table_name)
            }
            assert actual_fks == expected_fks, table_name
    finally:
        engine.dispose()


def test_the_revision_chain_puts_0007_after_0006_and_keeps_one_head() -> None:
    """One linear chain, so ``init_db``'s Alembic guard has exactly one revision to
    expect — and so a second head (a branch) fails loudly from this wave's side."""
    from alembic.script import ScriptDirectory

    scripts = ScriptDirectory.from_config(Config(ALEMBIC_INI))
    assert scripts.get_heads() == [W6_REVISION]
    assert scripts.get_revision(W6_REVISION).down_revision == W5_HEAD_REVISION


# --------------------------------------------------------------------------- #
# 8. Offline (`--sql`) generation. No server: `--sql` never connects, which is the
#    whole point of the mode and the reason this runs on either engine's suite.
# --------------------------------------------------------------------------- #

_OFFLINE_URL = "postgresql+psycopg://sigma@localhost/offline_sql_probe"


def _offline_sql(direction: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """``alembic upgrade|downgrade 0006:0007 --sql``, captured through Alembic's own API.

    ``output_buffer`` is where a ``--sql`` run writes its script, so this is the same text
    the operator's command prints. The URL is a synthetic placeholder that only has to
    parse as PostgreSQL, because ``env.py`` refuses any other scheme.
    """
    monkeypatch.setenv("SIGMA_DATABASE_URL", _OFFLINE_URL)
    buffer = io.StringIO()
    config = Config(ALEMBIC_INI, output_buffer=buffer)
    config.set_main_option("sqlalchemy.url", _OFFLINE_URL)
    if direction == "upgrade":
        alembic_command.upgrade(config, f"{W5_HEAD_REVISION}:{W6_REVISION}", sql=True)
    else:
        alembic_command.downgrade(config, f"{W6_REVISION}:{W5_HEAD_REVISION}", sql=True)
    return buffer.getvalue()


def test_the_offline_upgrade_creates_every_table_function_and_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operator who applies this wave from a reviewed script must get the triggers too.

    A revision that reads from the database to decide what to emit cannot do this at all —
    ``0006``'s downgrade needed a whole PL/pgSQL ``DO`` block to stay offline-capable — so
    the thing being asserted is that ``0007`` emits one static script, triggers included,
    with each table created before the trigger that guards it.
    """
    script = _offline_sql("upgrade", monkeypatch)

    for table in DOCUMENT_TABLES:
        assert f"CREATE TABLE {table}" in script, table
    for function in PG_TRIGGER_FUNCTIONS:
        assert f"CREATE FUNCTION {function}()" in script, function

    # A trigger can only follow its table and its function.
    for table in models.APPEND_ONLY_TABLES:
        trigger = f"CREATE TRIGGER trg_{table}_append_only"
        assert script.index(f"CREATE TABLE {table}") < script.index(trigger), table
        assert script.index("CREATE FUNCTION delivery_document_append_only()") < script.index(
            trigger
        ), table
        assert f"BEFORE UPDATE OR DELETE ON {table}" in script, table

    for guard in ("update", "delete"):
        trigger = f"CREATE TRIGGER trg_delivery_documents_{guard}_guard"
        assert script.index("CREATE TABLE delivery_documents") < script.index(trigger), guard
        assert script.index(f"CREATE FUNCTION delivery_document_{guard}_guard()") < script.index(
            trigger
        ), guard

    # The messages travel in the script, so the refusal an operator's database gives is
    # the one this file asserts everywhere else.
    assert models.DOCUMENT_UPDATE_MESSAGE in script
    assert models.DOCUMENT_DELETE_MESSAGE in script
    # NULL-safe, in the script rather than only in the live path.
    for column in models.DOCUMENT_IMMUTABLE_COLUMNS:
        assert f"NEW.{column} IS DISTINCT FROM OLD.{column}" in script, column


def test_the_offline_downgrade_drops_the_triggers_then_the_functions_then_the_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Order is the whole content of the downgrade: a function cannot be dropped while a
    trigger still names it, and the functions have to go before the tables take their
    triggers with them silently."""
    script = _offline_sql("downgrade", monkeypatch)

    last_trigger = max(script.index(line) for line in _drop_triggers())
    first_function = min(script.index(f"DROP FUNCTION {f}()") for f in PG_TRIGGER_FUNCTIONS)
    last_function = max(script.index(f"DROP FUNCTION {f}()") for f in PG_TRIGGER_FUNCTIONS)
    first_table = min(script.index(f"DROP TABLE {table}") for table in DOCUMENT_TABLES)
    assert last_trigger < first_function
    assert last_function < first_table

    # Children before parents, so no drop trips a surviving reference.
    assert [table for table in DOCUMENT_TABLES if f"DROP TABLE {table}" in script] == list(
        DOCUMENT_TABLES
    )
    order = [script.index(f"DROP TABLE {table}") for table in DOCUMENT_TABLES]
    assert order == sorted(order, reverse=True), script


def _drop_triggers() -> tuple[str, ...]:
    append_only = tuple(
        f"DROP TRIGGER trg_{table}_append_only ON {table}"
        for table in models.APPEND_ONLY_TABLES
    )
    return (
        *append_only,
        "DROP TRIGGER trg_delivery_documents_update_guard ON delivery_documents",
        "DROP TRIGGER trg_delivery_documents_delete_guard ON delivery_documents",
    )
