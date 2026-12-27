"""W5 reviews queue: the partial index `0005_review_queue_index` adds.

The reviews page is the one cross-project delivery read, and it is ordered —
`ORDER BY submitted_at, id LIMIT/OFFSET` over `status = 'in_review'`. An index on
the ordering columns alone would be maintained by every task write; a *partial*
one is maintained only by a submit or an accept, and `in_review` is a small slice
of a large table. Four things have to hold, and each is one test below:

1. The index exists, over `(submitted_at, id)`, **with the predicate** — on both
   engines. A partial index that quietly lost its `WHERE` would still serve the
   query and would silently cost what the partial one was chosen to avoid.
2. `0005` goes up, down and up on PostgreSQL without disturbing a `delivery_tasks`
   row, and leaves no model/migration drift behind.
3. A genuine W4 SQLite file (frozen W4 DDL, so it predates the index) gains it
   through the operator's `upgrade-sqlite` command.
4. A fresh SQLite file has it from `create_all`.

Plus a plan test: on a modest fixture the page query must be *served* by the
index rather than sorting the whole `in_review` set. The 100,000-row measurement
that decided against a second `(project_id, submitted_at, id)` index lives in
`receipts/w5-combined/review-index-plans.md`, not here — a suite that builds a
synthetic backlog is a suite nobody runs.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command as alembic_command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from backend.app import db as app_db
from backend.app.db import Base
from backend.app.models import DeliveryProject, DeliveryTask, User
from backend.app.sqlite_w4_schema import W4_SQLITE_SCHEMA
from backend.tests._pg_helper import ALEMBIC_INI, requires_pg, throwaway_database

#: The index this revision adds, and the revisions either side of it.
INDEX = "ix_delivery_tasks_review_queue"
HEAD_REVISION = "0005_review_queue_index"
PRIOR_REVISION = "0004_project_icons"

#: What the predicate must mention. Asserted as terms rather than as text because
#: each server renders it its own way — PostgreSQL stores
#: `((status)::text = 'in_review'::text)`, SQLite the literal `status = 'in_review'`.
PREDICATE_TERMS = ("status", "in_review")

SYNTHETIC_HASH = "$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsynt"
BASE_TIME = datetime(2026, 3, 1, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Helpers.
# --------------------------------------------------------------------------- #


def _review_index(engine: Engine) -> dict[str, object]:
    """The reflected `delivery_tasks` index, or fail naming what was found."""
    __tracebackhide__ = True
    found = {ix["name"]: ix for ix in inspect(engine).get_indexes("delivery_tasks")}
    assert INDEX in found, f"{INDEX} missing; delivery_tasks has {sorted(found)}"
    return found[INDEX]


def _predicate(engine: Engine) -> str:
    """The index's `WHERE`, straight from the engine's own catalog.

    Reflection does not report a partial index's predicate on either dialect, so
    this reads the catalog: `pg_get_expr` on PostgreSQL, the stored
    `CREATE INDEX` text on SQLite.
    """
    with engine.connect() as conn:
        if engine.dialect.name == "postgresql":
            return conn.execute(
                text(
                    "SELECT pg_get_expr(indpred, indrelid) FROM pg_index"
                    " WHERE indexrelid = CAST(:name AS regclass)"
                ),
                {"name": INDEX},
            ).scalar_one()
        sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :name"),
            {"name": INDEX},
        ).scalar_one()
        return sql.split(" WHERE ", 1)[1]


def _assert_review_index(engine: Engine) -> None:
    __tracebackhide__ = True
    index = _review_index(engine)
    assert list(index["column_names"]) == ["submitted_at", "id"]
    assert not index["unique"]
    predicate = _predicate(engine)
    assert predicate, f"{INDEX} is not partial on {engine.dialect.name}"
    for term in PREDICATE_TERMS:
        assert term in predicate, f"{term!r} missing from {INDEX} predicate {predicate!r}"


def _seed(db: Session, waiting: int = 2_000, other: int = 2_000) -> None:
    """A backlog of `waiting` rows `in_review` and `other` rows not.

    Deliberately modest — this is a *plan* fixture, not a benchmark — but
    `waiting` has to exceed the page's `LIMIT` by a wide margin or there is
    nothing for the index to save: sorting fewer rows than the limit is free, and
    the planner would be right to do it. Bulk-inserted through Core so four
    thousand rows cost a fraction of a second on both engines.
    """
    actor = User(
        username="w5-review-index",
        display_name="W5 Review Index",
        role="admin",
        password_hash=SYNTHETIC_HASH,
    )
    db.add(actor)
    db.flush()
    projects = [
        DeliveryProject(slug=f"rq-{n}", name=f"Review Queue {n}", created_by_user_id=actor.id)
        for n in range(4)
    ]
    db.add_all(projects)
    db.flush()
    db.execute(
        DeliveryTask.__table__.insert(),
        [
            {
                "project_id": projects[n % len(projects)].id,
                "title": f"Task {n}",
                "description": "",
                "weight": 1,
                "committed": True,
                "status": "in_review" if n < waiting else "todo",
                "submitted_by_user_id": actor.id if n < waiting else None,
                "submitted_at": BASE_TIME + timedelta(seconds=n) if n < waiting else None,
                "reopen_count": 0,
                "version": 1,
                "created_at": BASE_TIME,
                "updated_at": BASE_TIME,
            }
            for n in range(waiting + other)
        ],
    )
    db.commit()


#: The page query, written the way `platform/delivery/reviews.py` builds it: the
#: literal status, the left join to memberships on the actor, and the total order
#: that the partial index exists to serve.
PAGE_QUERY = """
SELECT dt.id
FROM delivery_tasks dt
JOIN delivery_projects dp ON dp.id = dt.project_id
LEFT OUTER JOIN delivery_project_members m
  ON m.project_id = dt.project_id AND m.user_id = 1
WHERE dt.status = 'in_review'
ORDER BY dt.submitted_at ASC, dt.id ASC
LIMIT 50 OFFSET 0
"""


# --------------------------------------------------------------------------- #
# 1. The index exists, with its predicate, on both engines.
# --------------------------------------------------------------------------- #


def test_the_review_queue_index_is_partial_on_the_live_engine(db_engine: Engine) -> None:
    """Runs on SQLite by default and on PostgreSQL under `SIGMA_TEST_PG_URL`, so
    one test covers both engines in the two runs CI does."""
    _assert_review_index(db_engine)


def test_a_fresh_sqlite_file_has_the_review_queue_index(tmp_path: Path) -> None:
    """`create_all` is the path a new deployment takes, and `sqlite_where` is a
    dialect kwarg — easy to write for one dialect and forget for the other."""
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    try:
        Base.metadata.create_all(engine)
        _assert_review_index(engine)
    finally:
        engine.dispose()


def test_the_models_declare_the_predicate_for_both_dialects() -> None:
    """The index object itself, before any engine renders it: a missing
    `sqlite_where` is invisible on a PostgreSQL-only run, and vice versa."""
    index = next(
        ix for ix in Base.metadata.tables["delivery_tasks"].indexes if ix.name == INDEX
    )
    for dialect in ("sqlite", "postgresql"):
        where = index.dialect_options[dialect]["where"]
        assert where is not None, f"{INDEX} has no {dialect}_where"
        assert "in_review" in str(where)


# --------------------------------------------------------------------------- #
# 2. The migration, on PostgreSQL only (env.py refuses any other URL).
# --------------------------------------------------------------------------- #


@pytest.fixture
def migration_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A throwaway database this test migrates by hand, revision by revision."""
    __tracebackhide__ = True
    with throwaway_database() as url:
        monkeypatch.setenv("SIGMA_DATABASE_URL", url.render_as_string(hide_password=False))
        yield url


def _task_rows(engine: Engine) -> list[tuple[object, ...]]:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT id, project_id, title, status, submitted_by_user_id,"
                " submitted_at, version FROM delivery_tasks ORDER BY id"
            )
        ).all()


@requires_pg
def test_pg_upgrade_downgrade_upgrade_preserves_delivery_task_rows(
    migration_url: URL,
) -> None:
    """0005 is index-only, so the row it indexes must be byte-identical on the
    other side of up → down → up — and the index must come back."""
    config = Config(ALEMBIC_INI)
    alembic_command.upgrade(config, PRIOR_REVISION)

    engine = create_engine(migration_url)
    try:
        assert INDEX not in {ix["name"] for ix in inspect(engine).get_indexes("delivery_tasks")}
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (username, display_name, password_hash, role,"
                    " active, must_change_password, created_at, updated_at)"
                    " VALUES ('w5-pre-index', 'Pre Index', :hash, 'admin', true, false,"
                    " now(), now())"
                ),
                {"hash": SYNTHETIC_HASH},
            )
            conn.execute(
                text(
                    "INSERT INTO delivery_projects (slug, name, description, status,"
                    " created_by_user_id, version, write_seq, created_at, updated_at)"
                    " VALUES ('pre-index', 'Pre Index', '', 'active', 1, 1, 0, now(), now())"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO delivery_tasks (project_id, title, description, weight,"
                    " committed, status, submitted_by_user_id, submitted_at, reopen_count,"
                    " version, created_at, updated_at)"
                    " VALUES (1, 'Waiting', '', 1, true, 'in_review', 1,"
                    " '2026-03-01T00:00:00+00:00', 0, 4, now(), now())"
                )
            )
        original = _task_rows(engine)
        assert len(original) == 1 and original[0][3] == "in_review"

        alembic_command.upgrade(config, HEAD_REVISION)
        _assert_review_index(engine)
        assert _task_rows(engine) == original

        # No drift: the gate in `test_alembic_baseline.py` must stay clean, which
        # is what proves the migration renders what the models declare.
        with engine.connect() as conn:
            context = MigrationContext.configure(conn)
            assert compare_metadata(context, Base.metadata) == []

        alembic_command.downgrade(config, PRIOR_REVISION)
        assert INDEX not in {ix["name"] for ix in inspect(engine).get_indexes("delivery_tasks")}
        assert _task_rows(engine) == original

        alembic_command.upgrade(config, HEAD_REVISION)
        _assert_review_index(engine)
        assert _task_rows(engine) == original
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# 3. The SQLite upgrade path: a genuine W4 file predates the index.
# --------------------------------------------------------------------------- #


def _write_w4_sqlite(path: Path) -> None:
    """Frozen W4 DDL for every table the rebuild touches — so `delivery_tasks`
    really is as W4 left it, without this index."""
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(
                conn,
                tables=[
                    table
                    for table in Base.metadata.sorted_tables
                    if table.name not in W4_SQLITE_SCHEMA
                ],
            )
            for name, rows in W4_SQLITE_SCHEMA.items():
                for kind, _, sql in sorted(rows, key=lambda row: row[0] != "table"):
                    conn.exec_driver_sql(sql)
    finally:
        engine.dispose()


def test_upgrade_sqlite_adds_the_index_to_a_genuine_w4_file(tmp_path: Path) -> None:
    """The operator's path for an existing file. `delivery_tasks` is rebuilt from
    the models, so the index arrives with the rebuild — and the rows survive it."""
    target = tmp_path / "w4-review-index.db"
    _write_w4_sqlite(target)

    engine = create_engine(f"sqlite:///{target}")
    try:
        assert INDEX not in {ix["name"] for ix in inspect(engine).get_indexes("delivery_tasks")}
        with Session(engine) as db:
            _seed(db, waiting=3, other=3)
        ids = [row[0] for row in _task_rows(engine)]
        assert len(ids) == 6

        app_db.upgrade_sqlite_audit_columns(target)

        _assert_review_index(engine)
        assert [row[0] for row in _task_rows(engine)] == ids
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# 4. The plan. Fast fixture, because the question is the plan's *shape*.
# --------------------------------------------------------------------------- #


def test_the_page_query_is_served_by_the_index_without_a_full_sort(
    db_engine: Engine,
) -> None:
    """The index exists to make the page an ordered walk of the `in_review` slice
    stopped by `LIMIT`, not a sort of all of it. On SQLite that is the absence of
    `USE TEMP B-TREE FOR ORDER BY`; on PostgreSQL the absence of a `Sort` node.

    No planner hints: the fixture is sized so that both planners choose the index
    on their own, which is the only version of this assertion worth making.
    """
    with Session(db_engine) as db:
        _seed(db)
    with db_engine.connect() as conn:
        if db_engine.dialect.name == "postgresql":
            conn.execute(text("ANALYZE delivery_tasks"))
            conn.commit()
            plan = "\n".join(
                str(row[0]) for row in conn.execute(text("EXPLAIN " + PAGE_QUERY))
            )
            assert "Sort" not in plan, plan
        else:
            conn.execute(text("ANALYZE"))
            conn.commit()
            plan = "\n".join(
                str(row) for row in conn.execute(text("EXPLAIN QUERY PLAN " + PAGE_QUERY))
            )
            assert "TEMP B-TREE" not in plan, plan
        assert INDEX in plan, plan
