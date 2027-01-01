"""The W4 delivery schema, from four angles the other schema tests cannot cover.

``test_alembic_baseline.py`` already proves that ``upgrade head`` on a virgin
database matches ``Base.metadata`` and that ``downgrade base`` leaves nothing
behind. That says nothing about the three things W4 actually risks:

1. **A populated upgrade.** ``0003_delivery_core`` is the first revision to
   touch an *existing* table: it adds two columns to ``audit_logs``. A virgin
   round-trip cannot show whether pre-existing audit rows survive the upgrade,
   the downgrade back to ``0002_background_jobs``, and the upgrade again.
2. **Constraints on both engines.** ``alembic``'s ``compare_metadata`` ignores
   CHECK constraints, and PostgreSQL-only tests say nothing about SQLite, which
   is the engine the legacy deployment actually runs. Every new CHECK and every
   new UNIQUE is therefore fed its own violation on whichever engine the suite
   is pointed at.
3. **The on-delete graph.** ``compare_metadata`` does not compare FK
   ``ON DELETE`` either, and SQLite does not enforce foreign keys in this app at
   all, so CASCADE / RESTRICT / SET NULL and the composite milestone FK are
   exercised against PostgreSQL directly.
4. **The SQLite upgrade path.** Alembic is PostgreSQL-only here, so an existing
   SQLite file is upgraded by the opt-in ``python -m backend.app.db
   upgrade-sqlite <path>`` command and by nothing else — in particular not by
   booting the app, which refuses instead. Both halves are driven against
   synthetic files under ``tmp_path``; no test here ever opens a real database.

The PostgreSQL halves skip cleanly without ``SIGMA_TEST_PG_URL``; see
``backend/tests/_pg_helper.py``.
"""

from __future__ import annotations

import hashlib
import itertools
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from alembic import command as alembic_command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import (
    CheckConstraint,
    UniqueConstraint,
    create_engine,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from backend.app import bootstrap
from backend.app import db as app_db
from backend.app import models
from backend.app.db import Base, utc_now
from backend.tests._pg_helper import PG_URL_ENV, requires_pg, throwaway_database

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = str(REPO_ROOT / "backend" / "alembic.ini")

#: The revision this wave adds, and the one it revises.
W4_REVISION = "0003_delivery_core"
W3_REVISION = "0002_background_jobs"
#: W5's revisions, stacked on top of W4's, and W6's on top of those; the last is the head.
W5_REVISION = "0004_project_icons"
W5_INDEX_REVISION = "0005_review_queue_index"
W5_AUDIT_REVISION = "0006_audit_log_widths"
HEAD_REVISION = "0007_delivery_documents"

#: The eight tables `0003_delivery_core` creates, parents before children —
#: which is also the order `upgrade()` creates them in.
DELIVERY_TABLES = (
    "delivery_projects",
    "delivery_project_members",
    "delivery_milestones",
    "delivery_tasks",
    "delivery_scope_baselines",
    "delivery_scope_events",
    "delivery_repo_links",
    "platform_idempotency_keys",
)

# PostgreSQL SQLSTATEs. Asserting on these keeps the tests honest: a CHECK, a
# UNIQUE and an FK violation are all `IntegrityError`, so "it raised" proves
# nothing about *which* constraint did the work.
CHECK_VIOLATION = "23514"
UNIQUE_VIOLATION = "23505"
FK_VIOLATION = "23503"

# A real bcrypt-shaped string so nothing here resembles a usable credential.
SYNTHETIC_HASH = "$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsynt"

_counter = itertools.count()


def _unique(prefix: str) -> str:
    return f"{prefix}-{next(_counter)}"


# --------------------------------------------------------------------------- #
# A populated world, built identically on either engine.
# --------------------------------------------------------------------------- #


@dataclass
class World:
    """Ids of one committed row in each delivery table, plus two accounts.

    Committed rather than flushed: every rejected insert below is followed by a
    rollback, which would otherwise take the parents with it.
    """

    user_a: int
    user_b: int
    project: int
    project_slug: str
    other_project: int
    milestone: int
    task: int
    member: int
    baseline: int
    repo_link: int
    idempotency: int


def _user(db: Session, role: str) -> models.User:
    user = models.User(
        username=_unique("w4-user"),
        display_name="W4 User",
        password_hash=SYNTHETIC_HASH,
        role=role,
    )
    db.add(user)
    db.flush()
    return user


def _build_world(db: Session) -> World:
    user_a = _user(db, "admin")
    user_b = _user(db, "viewer")

    project = models.DeliveryProject(
        slug=_unique("w4-project"), name="W4 Project", created_by_user_id=user_a.id
    )
    other = models.DeliveryProject(
        slug=_unique("w4-project"), name="Other Project", created_by_user_id=user_a.id
    )
    db.add_all([project, other])
    db.flush()

    milestone = models.DeliveryMilestone(project_id=project.id, title="M1")
    db.add(milestone)
    db.flush()

    task = models.DeliveryTask(
        project_id=project.id, milestone_id=milestone.id, title="T1", weight=3
    )
    member = models.DeliveryProjectMember(
        project_id=project.id, user_id=user_a.id, kind="manager"
    )
    baseline = models.DeliveryScopeBaseline(
        project_id=project.id,
        sequence=1,
        committed_weight=0,
        committed_task_count=0,
        created_by_user_id=user_a.id,
    )
    repo_link = models.DeliveryRepoLink(
        project_id=project.id,
        provider="github",
        provider_repo_id="R_kgDO_world",
        reserved_by_user_id=user_a.id,
    )
    idempotency = models.IdempotencyRecord(
        user_id=user_a.id,
        key="world-key",
        method="POST",
        route="/api/v1/platform/projects",
        request_hash="0" * 64,
        response_status=201,
        response_body_json='{"data": {}, "meta": {}, "error": null}',
    )
    db.add_all([task, member, baseline, repo_link, idempotency])
    db.commit()

    return World(
        user_a=user_a.id,
        user_b=user_b.id,
        project=project.id,
        project_slug=project.slug,
        other_project=other.id,
        milestone=milestone.id,
        task=task.id,
        member=member.id,
        baseline=baseline.id,
        repo_link=repo_link.id,
        idempotency=idempotency.id,
    )


@pytest.fixture
def schema_db(db_engine: Engine) -> Iterator[tuple[Session, World]]:
    """A session on an empty database of whichever engine the suite is pointed
    at, pre-populated with :func:`_build_world`."""
    with Session(db_engine) as db:
        yield db, _build_world(db)


def _is_postgres(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _assert_check_violation(db: Session, orig: BaseException, constraint: str, table: str) -> None:
    """The refusal arrived *as a check violation naming this constraint*."""
    __tracebackhide__ = True
    if _is_postgres(db):
        # psycopg exposes the server's own verdict. Never match on the message
        # text, which the server localizes through lc_messages.
        assert getattr(orig, "sqlstate", None) == CHECK_VIOLATION, (
            f"{constraint}: refused as SQLSTATE {getattr(orig, 'sqlstate', None)},"
            " not a check violation"
        )
        assert orig.diag.constraint_name == constraint
        assert orig.diag.table_name == table
    else:
        # SQLite names the constraint in its message and offers nothing else.
        assert f"CHECK constraint failed: {constraint}" in str(orig), str(orig)


def _assert_unique_violation(
    db: Session, orig: BaseException, constraint: str, table: str, columns: Sequence[str]
) -> None:
    __tracebackhide__ = True
    if _is_postgres(db):
        assert getattr(orig, "sqlstate", None) == UNIQUE_VIOLATION, (
            f"{constraint}: refused as SQLSTATE {getattr(orig, 'sqlstate', None)},"
            " not a unique violation"
        )
        assert orig.diag.constraint_name == constraint
        assert orig.diag.table_name == table
    else:
        # SQLite reports the *columns*, not the constraint name, so that is what
        # pins which unique index did the refusing.
        expected = ", ".join(f"{table}.{column}" for column in columns)
        assert f"UNIQUE constraint failed: {expected}" in str(orig), str(orig)


# --------------------------------------------------------------------------- #
# 1. Every new CHECK rejects its violation, on both engines.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CheckCase:
    constraint: str
    table: str
    build: Callable[[World], object]


CHECK_CASES: tuple[CheckCase, ...] = (
    CheckCase(
        "ck_delivery_project_status", "delivery_projects",
        lambda w: models.DeliveryProject(
            slug=_unique("ck"), name="N", created_by_user_id=w.user_a, status="paused",
        ),
    ),
    CheckCase(
        "ck_delivery_project_version", "delivery_projects",
        lambda w: models.DeliveryProject(
            slug=_unique("ck"), name="N", created_by_user_id=w.user_a, version=0,
        ),
    ),
    CheckCase(
        "ck_delivery_project_write_seq", "delivery_projects",
        lambda w: models.DeliveryProject(
            slug=_unique("ck"), name="N", created_by_user_id=w.user_a, write_seq=-1,
        ),
    ),
    CheckCase(
        # 'archived' with no archived_at: the half-archived row the biconditional
        # exists to stop.
        "ck_delivery_project_archived_at", "delivery_projects",
        lambda w: models.DeliveryProject(
            slug=_unique("ck"), name="N", created_by_user_id=w.user_a,
            status="archived", archived_at=None,
        ),
    ),
    CheckCase(
        "ck_delivery_member_kind", "delivery_project_members",
        lambda w: models.DeliveryProjectMember(
            project_id=w.project, user_id=w.user_b, kind="owner",
        ),
    ),
    CheckCase(
        "ck_delivery_member_version", "delivery_project_members",
        lambda w: models.DeliveryProjectMember(
            project_id=w.project, user_id=w.user_b, version=0,
        ),
    ),
    CheckCase(
        "ck_delivery_milestone_status", "delivery_milestones",
        lambda w: models.DeliveryMilestone(
            project_id=w.project, title=_unique("ck"), status="done",
        ),
    ),
    CheckCase(
        "ck_delivery_milestone_version", "delivery_milestones",
        lambda w: models.DeliveryMilestone(
            project_id=w.project, title=_unique("ck"), version=0,
        ),
    ),
    CheckCase(
        "ck_delivery_task_status", "delivery_tasks",
        lambda w: models.DeliveryTask(project_id=w.project, title="T", status="blocked"),
    ),
    CheckCase(
        "ck_delivery_task_weight", "delivery_tasks",
        lambda w: models.DeliveryTask(project_id=w.project, title="T", weight=0),
    ),
    CheckCase(
        "ck_delivery_task_version", "delivery_tasks",
        lambda w: models.DeliveryTask(project_id=w.project, title="T", version=0),
    ),
    CheckCase(
        "ck_delivery_task_reopen_count", "delivery_tasks",
        lambda w: models.DeliveryTask(project_id=w.project, title="T", reopen_count=-1),
    ),
    CheckCase(
        # in_review without a submitter: a reviewable task must name who
        # submitted it.
        "ck_delivery_task_submitted_fields", "delivery_tasks",
        lambda w: models.DeliveryTask(
            project_id=w.project, title="T", status="in_review",
            submitted_by_user_id=None, submitted_at=None,
        ),
    ),
    CheckCase(
        # accepted with the acceptance fields empty.
        "ck_delivery_task_accepted_fields", "delivery_tasks",
        lambda w: models.DeliveryTask(
            project_id=w.project, title="T", status="accepted",
            submitted_by_user_id=w.user_b, submitted_at=utc_now(),
            accepted_by_user_id=None, accepted_at=None,
        ),
    ),
    CheckCase(
        # The submitter accepting their own work — valid against every other
        # CHECK on the row, which is the point of having this one.
        "ck_delivery_task_no_self_accept", "delivery_tasks",
        lambda w: models.DeliveryTask(
            project_id=w.project, title="T", status="accepted",
            submitted_by_user_id=w.user_a, submitted_at=utc_now(),
            accepted_by_user_id=w.user_a, accepted_at=utc_now(),
        ),
    ),
    CheckCase(
        "ck_delivery_baseline_sequence", "delivery_scope_baselines",
        lambda w: models.DeliveryScopeBaseline(
            project_id=w.other_project, sequence=0, committed_weight=0,
            committed_task_count=0, created_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        "ck_delivery_baseline_committed_weight", "delivery_scope_baselines",
        lambda w: models.DeliveryScopeBaseline(
            project_id=w.other_project, sequence=1, committed_weight=-1,
            committed_task_count=0, created_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        "ck_delivery_baseline_task_count", "delivery_scope_baselines",
        lambda w: models.DeliveryScopeBaseline(
            project_id=w.other_project, sequence=2, committed_weight=0,
            committed_task_count=-1, created_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        "ck_delivery_scope_event_kind", "delivery_scope_events",
        lambda w: models.DeliveryScopeEvent(
            project_id=w.project, kind="task_renamed", actor_user_id=w.user_a,
            committed_weight_after=0,
        ),
    ),
    CheckCase(
        "ck_delivery_scope_event_committed_weight_after", "delivery_scope_events",
        lambda w: models.DeliveryScopeEvent(
            project_id=w.project, kind="baseline_set", actor_user_id=w.user_a,
            committed_weight_after=-1,
        ),
    ),
    CheckCase(
        "ck_delivery_repo_link_provider", "delivery_repo_links",
        lambda w: models.DeliveryRepoLink(
            project_id=w.other_project, provider="gitlab",
            provider_repo_id=_unique("R"), reserved_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        "ck_delivery_repo_link_version", "delivery_repo_links",
        lambda w: models.DeliveryRepoLink(
            project_id=w.other_project, provider="github",
            provider_repo_id=_unique("R"), reserved_by_user_id=w.user_a, version=0,
        ),
    ),
    CheckCase(
        # Whitespace is not an id: a blank reservation would reserve nothing
        # while still occupying the project's one repo-link slot.
        "ck_delivery_repo_link_id_nonblank", "delivery_repo_links",
        lambda w: models.DeliveryRepoLink(
            project_id=w.other_project, provider="github",
            provider_repo_id="   ", reserved_by_user_id=w.user_a,
        ),
    ),
    CheckCase(
        "ck_platform_idempotency_key_nonblank", "platform_idempotency_keys",
        lambda w: models.IdempotencyRecord(
            user_id=w.user_a, key="  ", method="POST", route="/r",
            request_hash="1" * 64, response_status=201, response_body_json="{}",
        ),
    ),
    CheckCase(
        "ck_platform_idempotency_response_status", "platform_idempotency_keys",
        lambda w: models.IdempotencyRecord(
            user_id=w.user_a, key=_unique("k"), method="POST", route="/r",
            request_hash="1" * 64, response_status=99, response_body_json="{}",
        ),
    ),
)


def _declared_checks(tables: Sequence[str]) -> set[tuple[str, str]]:
    return {
        (table_name, constraint.name)
        for table_name in tables
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, CheckConstraint) and constraint.name is not None
    }


def test_check_cases_cover_every_new_check_constraint() -> None:
    """Runs without a server: a CHECK added to a delivery table without a
    violation case here would otherwise be asserted by nothing."""
    declared = _declared_checks(DELIVERY_TABLES)
    covered = {(case.table, case.constraint) for case in CHECK_CASES}
    assert covered == declared, (
        "CHECK_CASES is out of step with the delivery tables:"
        f" uncovered={sorted(declared - covered)} stale={sorted(covered - declared)}"
    )


@pytest.mark.parametrize("case", CHECK_CASES, ids=[case.constraint for case in CHECK_CASES])
def test_every_new_check_rejects_its_violation(
    schema_db: tuple[Session, World], case: CheckCase
) -> None:
    db, world = schema_db
    table = Base.metadata.tables[case.table]
    before = db.scalar(select(func.count()).select_from(table))

    db.add(case.build(world))
    with pytest.raises(IntegrityError) as excinfo:
        db.commit()
    _assert_check_violation(db, excinfo.value.orig, case.constraint, case.table)

    # The failed statement must leave a usable session and no row behind.
    db.rollback()
    assert db.scalar(select(func.count()).select_from(table)) == before


# --------------------------------------------------------------------------- #
# 2. Every new UNIQUE rejects a duplicate, on both engines.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class UniqueCase:
    constraint: str
    table: str
    columns: tuple[str, ...]
    build: Callable[[World], object]


UNIQUE_CASES: tuple[UniqueCase, ...] = (
    UniqueCase(
        "uq_delivery_project_slug", "delivery_projects", ("slug",),
        lambda w: models.DeliveryProject(
            slug=w.project_slug, name="Duplicate", created_by_user_id=w.user_a,
        ),
    ),
    UniqueCase(
        "uq_delivery_member_project_user", "delivery_project_members",
        ("project_id", "user_id"),
        lambda w: models.DeliveryProjectMember(
            project_id=w.project, user_id=w.user_a, kind="member",
        ),
    ),
    UniqueCase(
        "uq_delivery_milestone_project_title", "delivery_milestones",
        ("project_id", "title"),
        lambda w: models.DeliveryMilestone(project_id=w.project, title="M1"),
    ),
    UniqueCase(
        "uq_delivery_baseline_project_sequence", "delivery_scope_baselines",
        ("project_id", "sequence"),
        lambda w: models.DeliveryScopeBaseline(
            project_id=w.project, sequence=1, committed_weight=0,
            committed_task_count=0, created_by_user_id=w.user_a,
        ),
    ),
    UniqueCase(
        # One repo link per project: a second link for the same project, naming
        # a different repo, is still refused.
        "uq_delivery_repo_link_project", "delivery_repo_links", ("project_id",),
        lambda w: models.DeliveryRepoLink(
            project_id=w.project, provider="github",
            provider_repo_id=_unique("R"), reserved_by_user_id=w.user_a,
        ),
    ),
    UniqueCase(
        # One project per repo, globally: a *different* project cannot reserve a
        # repo that is already taken.
        "uq_delivery_repo_link_provider_repo", "delivery_repo_links",
        ("provider", "provider_repo_id"),
        lambda w: models.DeliveryRepoLink(
            project_id=w.other_project, provider="github",
            provider_repo_id="R_kgDO_world", reserved_by_user_id=w.user_a,
        ),
    ),
    UniqueCase(
        "uq_platform_idempotency_user_key", "platform_idempotency_keys",
        ("user_id", "key"),
        lambda w: models.IdempotencyRecord(
            user_id=w.user_a, key="world-key", method="POST", route="/r",
            request_hash="2" * 64, response_status=201, response_body_json="{}",
        ),
    ),
)

#: `uq_delivery_milestone_id_project` cannot be given a duplicate case: `id` is
#: already the primary key, so any duplicate `(id, project_id)` pair is first a
#: duplicate `id`. It exists purely so the composite FK in `delivery_tasks` has
#: a unique index to reference, which is asserted structurally instead — see
#: `test_milestone_composite_unique_index_exists`.
_UNIQUE_WITHOUT_A_DUPLICATE_CASE = {
    ("delivery_milestones", "uq_delivery_milestone_id_project"),
}


def test_unique_cases_cover_every_new_unique_constraint() -> None:
    declared = {
        (table_name, constraint.name)
        for table_name in DELIVERY_TABLES
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, UniqueConstraint) and constraint.name is not None
    }
    covered = {(case.table, case.constraint) for case in UNIQUE_CASES}
    assert covered | _UNIQUE_WITHOUT_A_DUPLICATE_CASE == declared, (
        "UNIQUE_CASES is out of step with the delivery tables:"
        f" uncovered={sorted(declared - covered - _UNIQUE_WITHOUT_A_DUPLICATE_CASE)}"
        f" stale={sorted(covered - declared)}"
    )


@pytest.mark.parametrize("case", UNIQUE_CASES, ids=[case.constraint for case in UNIQUE_CASES])
def test_every_new_unique_rejects_a_duplicate(
    schema_db: tuple[Session, World], case: UniqueCase
) -> None:
    db, world = schema_db
    table = Base.metadata.tables[case.table]
    before = db.scalar(select(func.count()).select_from(table))

    db.add(case.build(world))
    with pytest.raises(IntegrityError) as excinfo:
        db.commit()
    _assert_unique_violation(db, excinfo.value.orig, case.constraint, case.table, case.columns)

    db.rollback()
    assert db.scalar(select(func.count()).select_from(table)) == before


def test_milestone_composite_unique_index_exists(db_engine: Engine) -> None:
    """`uq_delivery_milestone_id_project` is not decoration: both engines need a
    unique index on exactly `(id, project_id)` before `fk_delivery_task_milestone`
    can reference that pair."""
    constraints = {
        c.name: c
        for c in Base.metadata.tables["delivery_milestones"].constraints
        if isinstance(c, UniqueConstraint)
    }
    assert list(constraints["uq_delivery_milestone_id_project"].columns.keys()) == [
        "id", "project_id",
    ]
    indexes = {
        ix["name"]: ix
        for ix in inspect(db_engine).get_indexes("delivery_milestones")
    }
    unique_pairs = {
        tuple(ix["column_names"]) for ix in indexes.values() if ix["unique"]
    } | {
        tuple(c.columns.keys()) for c in constraints.values()
    }
    assert ("id", "project_id") in unique_pairs


# --------------------------------------------------------------------------- #
# 3. The agreed weight bound: 1000 in, 1001 out. Both engines.
# --------------------------------------------------------------------------- #


def test_weight_upper_bound_is_inclusive_at_1000(schema_db: tuple[Session, World]) -> None:
    db, world = schema_db

    accepted = models.DeliveryTask(
        project_id=world.project, title="At the cap", weight=models.DELIVERY_TASK_MAX_WEIGHT
    )
    db.add(accepted)
    db.commit()
    assert accepted.weight == 1000

    db.add(
        models.DeliveryTask(
            project_id=world.project,
            title="Over the cap",
            weight=models.DELIVERY_TASK_MAX_WEIGHT + 1,
        )
    )
    with pytest.raises(IntegrityError) as excinfo:
        db.commit()
    _assert_check_violation(db, excinfo.value.orig, "ck_delivery_task_weight", "delivery_tasks")
    db.rollback()


# --------------------------------------------------------------------------- #
# 4. PostgreSQL: the on-delete graph and the composite milestone FK.
#
# SQLite does not enforce foreign keys in this app, so none of this is
# observable there; the service layer is the guard that behaves identically on
# both engines, and these tests pin the PostgreSQL backstop behind it.
# --------------------------------------------------------------------------- #


@pytest.fixture
def pg_db(db_engine: Engine) -> Iterator[Session]:
    """A session on the migrated throwaway PostgreSQL database.

    Only reachable from `requires_pg` tests, so the engine is PostgreSQL by
    construction — the assert catches a future conftest change that silently
    hands back SQLite and turns these tests into no-ops.
    """
    __tracebackhide__ = True
    assert db_engine.dialect.name == "postgresql", (
        f"{PG_URL_ENV} is set but db_engine is {db_engine.dialect.name!r};"
        " these tests only mean anything against PostgreSQL"
    )
    with Session(db_engine) as db:
        yield db


def _count(db: Session, table_name: str, **where: int) -> int:
    table = Base.metadata.tables[table_name]
    statement = select(func.count()).select_from(table)
    for column, value in where.items():
        statement = statement.where(table.c[column] == value)
    return db.scalar(statement)


@requires_pg
def test_pg_composite_fk_refuses_a_milestone_from_another_project(pg_db: Session) -> None:
    """A task may only point at a milestone of its *own* project. On PostgreSQL
    that is a database invariant, not just a service check."""
    world = _build_world(pg_db)

    pg_db.add(
        models.DeliveryTask(
            project_id=world.other_project, milestone_id=world.milestone, title="Foreign"
        )
    )
    with pytest.raises(IntegrityError) as excinfo:
        pg_db.commit()
    orig = excinfo.value.orig
    assert orig.sqlstate == FK_VIOLATION
    assert orig.diag.constraint_name == "fk_delivery_task_milestone"
    pg_db.rollback()


@requires_pg
def test_pg_composite_fk_restricts_deleting_a_non_empty_milestone(pg_db: Session) -> None:
    world = _build_world(pg_db)

    # RESTRICT is non-deferrable, so it raises at the end of the statement
    # itself rather than at COMMIT.
    with pytest.raises(IntegrityError) as excinfo:
        pg_db.execute(
            text("DELETE FROM delivery_milestones WHERE id = :id"), {"id": world.milestone}
        )
    orig = excinfo.value.orig
    assert orig.sqlstate == FK_VIOLATION
    assert orig.diag.constraint_name == "fk_delivery_task_milestone"
    pg_db.rollback()

    # Emptying it first is what makes the delete legal.
    pg_db.execute(text("DELETE FROM delivery_tasks WHERE id = :id"), {"id": world.task})
    pg_db.execute(
        text("DELETE FROM delivery_milestones WHERE id = :id"), {"id": world.milestone}
    )
    pg_db.commit()
    assert _count(pg_db, "delivery_milestones") == 0


@requires_pg
def test_pg_deleting_a_project_cascades_to_every_child(pg_db: Session) -> None:
    """Six children cascade; the audit row does not — it is nulled and kept.

    Worth asserting rather than assuming: `delivery_tasks` holds a RESTRICT
    composite FK to `delivery_milestones`, and both tables cascade from the same
    project row, so "does the project delete trip its own grandchild's RESTRICT?"
    is a real question. It does not.
    """
    world = _build_world(pg_db)
    pg_db.add(
        models.DeliveryScopeEvent(
            project_id=world.project, task_id=world.task, task_title="T1",
            kind="task_committed", actor_user_id=world.user_a, committed_weight_after=3,
        )
    )
    pg_db.add(
        models.AuditLog(
            actor="admin", action="delivery.scope.committed", resource="delivery_task:1",
            detail_json="{}", created_at=utc_now(),
            actor_user_id=world.user_a, project_id=world.project,
        )
    )
    pg_db.commit()

    pg_db.execute(text("DELETE FROM delivery_projects WHERE id = :id"), {"id": world.project})
    pg_db.commit()

    for table_name in (
        "delivery_project_members",
        "delivery_milestones",
        "delivery_tasks",
        "delivery_scope_baselines",
        "delivery_scope_events",
        "delivery_repo_links",
    ):
        assert _count(pg_db, table_name, project_id=world.project) == 0, table_name
    # The other project is untouched.
    assert _count(pg_db, "delivery_projects", id=world.other_project) == 1
    # The audit row survives with its project reference nulled.
    audit = pg_db.execute(
        select(models.AuditLog.action, models.AuditLog.project_id, models.AuditLog.actor_user_id)
    ).all()
    assert audit == [("delivery.scope.committed", None, world.user_a)]


@requires_pg
@pytest.mark.parametrize(
    "column",
    [
        "delivery_projects.created_by_user_id",
        "delivery_tasks.assignee_user_id",
        "delivery_tasks.submitted_by_user_id",
        "delivery_tasks.accepted_by_user_id",
        "delivery_repo_links.reserved_by_user_id",
        "delivery_scope_baselines.created_by_user_id",
        "delivery_scope_events.actor_user_id",
    ],
)
def test_pg_restrict_blocks_deleting_a_user_with_delivery_history(
    pg_db: Session, column: str
) -> None:
    """Who accepted what must not be erasable. Accounts are hard-deleted in this
    app, so every historical person reference is RESTRICT — including the
    baseline creator, which is easy to forget."""
    world = _build_world(pg_db)
    # Point exactly the column under test at user_b, leaving the rest on user_a.
    if column == "delivery_projects.created_by_user_id":
        subject = models.DeliveryProject(
            slug=_unique("restrict"), name="N", created_by_user_id=world.user_b
        )
    elif column.startswith("delivery_tasks."):
        field = column.split(".", 1)[1]
        values: dict[str, object] = {"project_id": world.project, "title": "T"}
        if field == "submitted_by_user_id":
            values |= {"status": "in_review", "submitted_at": utc_now()}
        elif field == "accepted_by_user_id":
            values |= {
                "status": "accepted",
                "submitted_by_user_id": world.user_a,
                "submitted_at": utc_now(),
                "accepted_at": utc_now(),
            }
        subject = models.DeliveryTask(**values, **{field: world.user_b})
    elif column == "delivery_repo_links.reserved_by_user_id":
        subject = models.DeliveryRepoLink(
            project_id=world.other_project, provider="github",
            provider_repo_id=_unique("R"), reserved_by_user_id=world.user_b,
        )
    elif column == "delivery_scope_baselines.created_by_user_id":
        subject = models.DeliveryScopeBaseline(
            project_id=world.other_project, sequence=1, committed_weight=0,
            committed_task_count=0, created_by_user_id=world.user_b,
        )
    else:
        subject = models.DeliveryScopeEvent(
            project_id=world.project, kind="baseline_set",
            actor_user_id=world.user_b, committed_weight_after=0,
        )
    pg_db.add(subject)
    pg_db.commit()

    with pytest.raises(IntegrityError) as excinfo:
        pg_db.execute(text("DELETE FROM users WHERE id = :id"), {"id": world.user_b})
    orig = excinfo.value.orig
    assert orig.sqlstate == FK_VIOLATION
    # The refusal must come from *this* column's constraint, not from some other
    # reference that happens to exist — the table name is how that is pinned.
    assert orig.diag.table_name == column.split(".", 1)[0]
    pg_db.rollback()
    assert _count(pg_db, "users", id=world.user_b) == 1


@requires_pg
def test_pg_set_null_keeps_history_when_its_referent_goes(pg_db: Session) -> None:
    """The three SET NULL edges, each of which exists so a row outlives what it
    points at: scope history outlives a deleted uncommitted task, a membership
    outlives whoever added it, and an audit row outlives its actor."""
    world = _build_world(pg_db)
    adder = _user(pg_db, "manager")
    pg_db.flush()
    member = models.DeliveryProjectMember(
        project_id=world.other_project, user_id=world.user_b, added_by_user_id=adder.id
    )
    event = models.DeliveryScopeEvent(
        project_id=world.project, task_id=world.task, task_title="T1",
        kind="task_uncommitted", actor_user_id=world.user_a,
        committed_weight_after=0, reason="descoped",
    )
    audit = models.AuditLog(
        actor="manager", action="delivery.member.added", resource="delivery_project:1",
        detail_json="{}", created_at=utc_now(), actor_user_id=adder.id,
    )
    pg_db.add_all([member, event, audit])
    pg_db.commit()
    adder_id = adder.id

    # The task goes; its scope history stays, readable through the snapshotted title.
    pg_db.execute(text("DELETE FROM delivery_tasks WHERE id = :id"), {"id": world.task})
    pg_db.commit()
    pg_db.expire_all()
    assert pg_db.get(models.DeliveryScopeEvent, event.id).task_id is None
    assert pg_db.get(models.DeliveryScopeEvent, event.id).task_title == "T1"

    # The account that added the member goes; it holds no RESTRICT history.
    pg_db.execute(text("DELETE FROM users WHERE id = :id"), {"id": adder_id})
    pg_db.commit()
    pg_db.expire_all()
    assert pg_db.get(models.DeliveryProjectMember, member.id).added_by_user_id is None
    surviving = pg_db.get(models.AuditLog, audit.id)
    assert surviving is not None and surviving.actor_user_id is None
    # `actor` still names them: the string column is the trail of record.
    assert surviving.actor == "manager"


# --------------------------------------------------------------------------- #
# 5. PostgreSQL: the populated migration round trip and model/migration parity.
# --------------------------------------------------------------------------- #


@pytest.fixture
def migration_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A throwaway database this test migrates by hand, step by step.

    Separate from the session-scoped fixture in `conftest.py` (which is already
    at head and is shared): the point here is to stand at `0002_background_jobs`
    with rows in `audit_logs` and walk forwards and back.

    `env.py` resolves `SIGMA_DATABASE_URL` ahead of `.env`, so the URL is handed
    over that way — the same resolution path the app and CI use, and it stops an
    ambient value from redirecting the run.
    """
    __tracebackhide__ = True
    with throwaway_database() as url:
        monkeypatch.setenv("SIGMA_DATABASE_URL", url.render_as_string(hide_password=False))
        yield url


def _audit_columns(engine: Engine) -> set[str]:
    return {column["name"] for column in inspect(engine).get_columns("audit_logs")}


@requires_pg
def test_pg_upgrade_downgrade_upgrade_preserves_an_existing_audit_row(
    migration_url: URL,
) -> None:
    """0003 is the first revision to touch a table that already holds rows.

    The full-base downgrade in `test_alembic_baseline.py` cannot show this: it
    drops `audit_logs` outright, so "were the existing rows preserved?" never
    gets asked. Here the database stops at `0002_background_jobs`, takes a row,
    and the row has to be identical on the other side of up → down → up.
    """
    config = Config(ALEMBIC_INI)
    alembic_command.upgrade(config, W3_REVISION)

    engine = create_engine(migration_url)
    try:
        assert _audit_columns(engine) == set(AUDIT_LEGACY_COLUMNS)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (username, display_name, password_hash, role,"
                    " active, must_change_password, created_at, updated_at)"
                    " VALUES ('pre-w4', 'Pre W4', :hash, 'admin', true, false, now(), now())"
                ),
                {"hash": SYNTHETIC_HASH},
            )
            conn.execute(
                text(
                    "INSERT INTO audit_logs (actor, action, resource, detail_json, created_at)"
                    " VALUES ('system', 'bootstrap', 'database', '{\"seeded\": true}',"
                    " '2026-01-01T00:00:00+00:00')"
                )
            )
        original = _audit_rows(engine)
        assert original == [
            (
                1,
                "system",
                "bootstrap",
                "database",
                '{"seeded": true}',
                datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
        ]

        # Forward: the row survives and picks up two NULLs.
        alembic_command.upgrade(config, "head")
        present = set(inspect(engine).get_table_names())
        assert set(DELIVERY_TABLES) <= present
        assert _audit_columns(engine) >= {"actor_user_id", "project_id"}
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT actor_user_id, project_id FROM audit_logs")
            ).all() == [(None, None)]
        assert _audit_rows(engine) == original

        # Back: the two columns and the index go, the row stays, the delivery
        # tables are gone and `audit_logs` itself is not rebuilt.
        alembic_command.downgrade(config, W3_REVISION)
        assert _audit_columns(engine) == set(AUDIT_LEGACY_COLUMNS)
        assert set(DELIVERY_TABLES) & set(inspect(engine).get_table_names()) == set()
        assert "ix_audit_logs_project_created" not in {
            ix["name"] for ix in inspect(engine).get_indexes("audit_logs")
        }
        assert _audit_rows(engine) == original

        # Forward again: a downgraded database is upgradeable, which is the
        # property a one-way migration quietly loses.
        alembic_command.upgrade(config, "head")
        assert _audit_rows(engine) == original
        assert set(DELIVERY_TABLES) <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


#: Every column `audit_logs` had before 0003. The preservation test compares all
#: six, `id` and `created_at` included: a rebuild that re-keys the table or
#: re-stamps the row would leave the other four looking untouched.
AUDIT_LEGACY_COLUMNS = ("id", "actor", "action", "resource", "detail_json", "created_at")


def _audit_rows(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        return conn.execute(
            text(f"SELECT {', '.join(AUDIT_LEGACY_COLUMNS)} FROM audit_logs ORDER BY id")
        ).all()


@requires_pg
def test_pg_migration_matches_the_models(migration_url: URL) -> None:
    """Model/migration parity for everything `compare_metadata` is blind to.

    Autogenerate compares columns, types and server defaults. It ignores CHECK
    constraints and FK `ON DELETE` entirely, which between them are most of what
    §2 of the schema contract actually specifies — so those are read back off
    the server and compared to `Base.metadata` by hand.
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

        for table_name in (*DELIVERY_TABLES, "audit_logs"):
            table = Base.metadata.tables[table_name]

            expected_checks = {
                c.name for c in table.constraints
                if isinstance(c, CheckConstraint) and c.name is not None
            }
            actual_checks = {
                c["name"] for c in inspector.get_check_constraints(table_name) if c.get("name")
            }
            assert actual_checks == expected_checks, table_name

            expected_unique = {
                (c.name, tuple(c.columns.keys())) for c in table.constraints
                if isinstance(c, UniqueConstraint) and c.name is not None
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
            assert expected_indexes <= actual_indexes, table_name

            # FK ON DELETE: not compared by autogenerate, and the whole of §2.0.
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

        # The two audit FKs are named explicitly so the downgrade can drop them
        # by name rather than by guessing the server's generated one.
        assert {
            fk["name"] for fk in inspector.get_foreign_keys("audit_logs")
        } == {"fk_audit_logs_actor_user_id", "fk_audit_logs_project_id"}
    finally:
        engine.dispose()


@requires_pg
def test_pg_revision_chain_places_0003_after_0002(migration_url: URL) -> None:
    """`0003_delivery_core` revises `0002_background_jobs`, and the chain stays
    linear, so `init_db`'s Alembic guard has exactly one revision to expect.

    W5 stacks `0004_project_icons`, `0005_review_queue_index` and then
    `0006_audit_log_widths` on top of W4's, and W6 `0007_delivery_documents` on top of
    those; this test owns the 0002→0003 link, and the whole chain above it is pinned here
    so a second head (a branch) still fails loudly from the W4 side.
    """
    from alembic.script import ScriptDirectory

    scripts = ScriptDirectory.from_config(Config(ALEMBIC_INI))
    assert scripts.get_heads() == [HEAD_REVISION]
    assert scripts.get_revision(W4_REVISION).down_revision == W3_REVISION
    assert scripts.get_revision(W5_REVISION).down_revision == W4_REVISION
    assert scripts.get_revision(W5_INDEX_REVISION).down_revision == W5_REVISION
    assert scripts.get_revision(W5_AUDIT_REVISION).down_revision == W5_INDEX_REVISION
    assert scripts.get_revision(HEAD_REVISION).down_revision == W5_AUDIT_REVISION


# --------------------------------------------------------------------------- #
# 6. The SQLite path: the opt-in command, and the boot refusal behind it.
#
# Every file below is synthesised under `tmp_path`. Nothing here reads, opens or
# names a real database.
# --------------------------------------------------------------------------- #

#: `audit_logs` exactly as it stood before W4.
_PRE_W4_AUDIT_LOGS = (
    "CREATE TABLE audit_logs ("
    " id INTEGER NOT NULL,"
    " actor VARCHAR(80) NOT NULL,"
    " action VARCHAR(120) NOT NULL,"
    " resource VARCHAR(120) NOT NULL,"
    " detail_json TEXT NOT NULL,"
    " created_at DATETIME NOT NULL,"
    " PRIMARY KEY (id))"
)

_PRE_W4_AUDIT_ROW = ("system", "bootstrap", "database", '{"seeded": true}')


def _write_pre_w4_sqlite(path: Path) -> None:
    """A SQLite file shaped like one this app wrote before W4: the current
    schema, with `audit_logs` rolled back to its pre-W4 columns and carrying a
    row, exactly the way the legacy :8001 file would.

    Built by rebuilding the table rather than `DROP COLUMN`, which mirrors how
    `bootstrap.migrate_off_day` does its own legacy rebuilds and avoids SQLite's
    restrictions on dropping an indexed or referenced column.
    """
    # Not `sqlite:///{path}`: one test below names its file `dashboard.db?copy`
    # on purpose, and that URL would send the fixture to `dashboard.db` instead.
    uri = f"file:{quote(str(path))}?mode=rwc"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text("DROP INDEX ix_audit_logs_project_created"))
            conn.execute(text("ALTER TABLE audit_logs RENAME TO audit_logs_w4_tmp"))
            conn.execute(text(_PRE_W4_AUDIT_LOGS))
            conn.execute(
                text(
                    "INSERT INTO audit_logs (actor, action, resource, detail_json, created_at)"
                    " VALUES (:actor, :action, :resource, :detail, '2026-01-01 00:00:00')"
                ),
                dict(zip(("actor", "action", "resource", "detail"), _PRE_W4_AUDIT_ROW)),
            )
            conn.execute(text("DROP TABLE audit_logs_w4_tmp"))
    finally:
        engine.dispose()


def _read_only(path: Path) -> sqlite3.Connection:
    """A read-only connection to exactly ``path``.

    The path is percent-encoded rather than pasted into the URI, because one of
    the tests below deliberately uses a filename containing a ``?``.
    """
    return sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)


def _audit_logs_contents(path: Path) -> tuple[list[str], list[tuple]]:
    connection = _read_only(path)
    try:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(audit_logs)")]
        rows = connection.execute(
            "SELECT actor, action, resource, detail_json FROM audit_logs ORDER BY id"
        ).fetchall()
        return columns, rows
    finally:
        connection.close()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_sqlite_upgrade_adds_both_columns_and_the_index_preserving_rows(tmp_path: Path) -> None:
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    assert _audit_logs_contents(target) == (
        ["id", "actor", "action", "resource", "detail_json", "created_at"],
        [_PRE_W4_AUDIT_ROW],
    )

    applied = app_db.upgrade_sqlite_audit_columns(target)

    assert applied == (
        "added column audit_logs.actor_user_id",
        "added column audit_logs.project_id",
        "created index ix_audit_logs_project_created",
    )
    columns, rows = _audit_logs_contents(target)
    assert columns[-2:] == ["actor_user_id", "project_id"]
    # The pre-existing row is still there, verbatim, with the new columns NULL.
    assert rows == [_PRE_W4_AUDIT_ROW]
    connection = _read_only(target)
    try:
        assert connection.execute(
            "SELECT actor_user_id, project_id FROM audit_logs"
        ).fetchall() == [(None, None)]
        # The foreign keys really are declared, even though SQLite does not
        # enforce them in this app.
        references = connection.execute(
            "SELECT \"table\", \"from\" FROM pragma_foreign_key_list('audit_logs')"
        ).fetchall()
        assert set(references) == {("users", "actor_user_id"), ("delivery_projects", "project_id")}
        # ...and under the names the models and `0003_delivery_core` use, so the
        # upgraded file does not describe its own schema differently from one
        # `create_all` built or from PostgreSQL.
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'audit_logs'"
        ).fetchone()[0]
        assert "CONSTRAINT fk_audit_logs_actor_user_id REFERENCES users(id)" in sql
        assert "CONSTRAINT fk_audit_logs_project_id REFERENCES delivery_projects(id)" in sql
    finally:
        connection.close()


def test_sqlite_upgrade_is_idempotent(tmp_path: Path) -> None:
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    app_db.upgrade_sqlite_audit_columns(target)

    assert app_db.upgrade_sqlite_audit_columns(target) == ()
    assert _audit_logs_contents(target)[1] == [_PRE_W4_AUDIT_ROW]


def test_sqlite_upgrade_adds_a_missing_index_on_an_already_columned_file(tmp_path: Path) -> None:
    """Converge on the target state rather than keying off the columns alone: a
    file upgraded by an older hand-run that stopped after the ALTERs still gets
    its index."""
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    app_db.upgrade_sqlite_audit_columns(target)
    engine = create_engine(f"sqlite:///{target}")
    try:
        with engine.begin() as conn:
            conn.execute(text("DROP INDEX ix_audit_logs_project_created"))
    finally:
        engine.dispose()

    assert app_db.upgrade_sqlite_audit_columns(target) == (
        "created index ix_audit_logs_project_created",
    )


@pytest.mark.parametrize("spelling", ["dashboard.db", "./dashboard.db", "alias.db", "absolute"])
def test_sqlite_upgrade_refuses_the_default_database_however_it_is_spelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    """`sqlite:///./dashboard.db` is the app's default, and this command will not
    touch it under any name: a relative spelling, a `./` prefix, an absolute
    path and a symlink all resolve to the same file.

    The file is a synthetic one in `tmp_path` that the test makes the default by
    changing directory; the real `dashboard.db` is never looked at.
    """
    default = tmp_path / "dashboard.db"
    _write_pre_w4_sqlite(default)
    (tmp_path / "alias.db").symlink_to(default)
    monkeypatch.chdir(tmp_path)
    before = _digest(default)

    requested = str(default) if spelling == "absolute" else spelling
    with pytest.raises(app_db.SqliteUpgradeError, match="default database"):
        app_db.upgrade_sqlite_audit_columns(requested)

    # A refusal writes nothing at all — not even a journal sidecar.
    assert _digest(default) == before
    assert _audit_logs_contents(default)[0] == [
        "id", "actor", "action", "resource", "detail_json", "created_at"
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["alias.db", "dashboard.db"]


def test_sqlite_upgrade_refuses_a_missing_file_and_does_not_create_it(tmp_path: Path) -> None:
    target = tmp_path / "nothing-here.db"

    with pytest.raises(app_db.SqliteUpgradeError, match="not an existing file"):
        app_db.upgrade_sqlite_audit_columns(target)

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_sqlite_upgrade_refuses_a_non_sqlite_file_byte_for_byte(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_bytes(b"this is not a database\n")
    before = _digest(target)

    with pytest.raises(app_db.SqliteUpgradeError, match="not a SQLite database"):
        app_db.upgrade_sqlite_audit_columns(target)

    assert _digest(target) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt"]


def test_sqlite_upgrade_refuses_a_directory(tmp_path: Path) -> None:
    with pytest.raises(app_db.SqliteUpgradeError, match="not an existing file"):
        app_db.upgrade_sqlite_audit_columns(tmp_path)


def test_sqlite_upgrade_refuses_a_database_with_no_audit_logs(tmp_path: Path) -> None:
    """A valid SQLite file that is not this application's database."""
    target = tmp_path / "stranger.db"
    connection = sqlite3.connect(target)
    try:
        connection.execute("CREATE TABLE something_else (id INTEGER PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()
    before = _digest(target)

    with pytest.raises(app_db.SqliteUpgradeError, match="no audit_logs table"):
        app_db.upgrade_sqlite_audit_columns(target)

    assert _digest(target) == before


# --- the target is the file that was named, and nothing else ---------------- #


@pytest.mark.parametrize("name", ["dashboard.db?copy", "dashboard.db#1", "dash board.db", "a%2fb.db"])
def test_sqlite_upgrade_writes_to_the_named_file_not_a_url_reading_of_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A filename is a filename, not a URL.

    `sqlite:///{path}` reads a literal `?`, `#` or `%` in the path as URL
    punctuation: a genuine file named `dashboard.db?copy` parses back out as the
    database `dashboard.db`. That file is a *different* inode, so it passes the
    default-database refusal honestly — and the connection then went to the live
    default anyway, reporting the named file as upgraded while leaving it
    untouched. Both files here are synthetic and live in `tmp_path`.
    """
    default = tmp_path / "dashboard.db"
    _write_pre_w4_sqlite(default)
    target = tmp_path / name
    _write_pre_w4_sqlite(target)
    monkeypatch.chdir(tmp_path)  # makes `default` the app's default database
    default_before = _digest(default)

    applied = app_db.upgrade_sqlite_audit_columns(target)

    assert applied[:2] == (
        "added column audit_logs.actor_user_id",
        "added column audit_logs.project_id",
    )
    assert _audit_logs_contents(target)[0][-2:] == ["actor_user_id", "project_id"]
    assert _audit_logs_contents(target)[1] == [_PRE_W4_AUDIT_ROW]
    # The default database is byte-identical: it was never opened.
    assert _digest(default) == default_before
    assert _audit_logs_contents(default)[0] == [
        "id", "actor", "action", "resource", "detail_json", "created_at"
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["dashboard.db", name])


@pytest.mark.parametrize("name", ["ghost.db", "ghost.db?mode=rwc", "ghost.db#1"])
def test_sqlite_upgrade_creates_no_file_whatever_the_path_looks_like(
    tmp_path: Path, name: str
) -> None:
    """`mode=rw` on top of the existence check: the driver is never allowed to
    create the database, so a mistyped path cannot leave a stray empty file
    behind — nor a file under some *other* name a URL reading would have picked
    out of this one."""
    with pytest.raises(app_db.SqliteUpgradeError, match="not an existing file"):
        app_db.upgrade_sqlite_audit_columns(tmp_path / name)

    assert list(tmp_path.iterdir()) == []


# --- all of it, or none of it ----------------------------------------------- #


class _FailAfterStatements:
    """Stand-in for `app_db.text` that raises once `allowed` statements have been
    built, so the upgrade can be interrupted part-way through its ALTERs."""

    def __init__(self, allowed: int) -> None:
        self.allowed = allowed
        self.seen = 0

    def __call__(self, statement: str):
        self.seen += 1
        if self.seen > self.allowed:
            raise RuntimeError("injected failure")
        return text(statement)


@pytest.mark.parametrize("allowed", [0, 1])
def test_sqlite_upgrade_rolls_back_a_failure_part_way_through_the_alters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allowed: int
) -> None:
    """`allowed=0` fails before the first ALTER, `allowed=1` after it.

    pysqlite's legacy transaction handling emits its implicit BEGIN for DML
    only — never for DDL — so `engine.begin()` alone opened no driver
    transaction and each ALTER committed on its own. `BEGIN IMMEDIATE` is what
    makes the rollback real, and a half-upgraded file is exactly what the boot
    guard cannot see: it checks for the columns, and the columns would be there.
    """
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    before = _digest(target)
    monkeypatch.setattr(app_db, "text", _FailAfterStatements(allowed))

    with pytest.raises(RuntimeError, match="injected failure"):
        app_db.upgrade_sqlite_audit_columns(target)

    assert _audit_logs_contents(target) == (
        ["id", "actor", "action", "resource", "detail_json", "created_at"],
        [_PRE_W4_AUDIT_ROW],
    )
    assert _digest(target) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["legacy.db"]


def test_sqlite_upgrade_rolls_back_a_failure_creating_the_index(tmp_path: Path) -> None:
    """The failure the boot guard would otherwise accept, injected without a
    mock: SQLite index names are database-wide, so an index of that name on
    another table makes `CREATE INDEX` fail *after* both ALTERs have run while
    `get_indexes('audit_logs')` still reports it absent."""
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    engine = create_engine(f"sqlite:///{target}")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE INDEX ix_audit_logs_project_created ON users (id)"))
    finally:
        engine.dispose()
    before = _digest(target)

    with pytest.raises(OperationalError, match="already exists"):
        app_db.upgrade_sqlite_audit_columns(target)

    assert _audit_logs_contents(target) == (
        ["id", "actor", "action", "resource", "detail_json", "created_at"],
        [_PRE_W4_AUDIT_ROW],
    )
    assert _digest(target) == before
    # And the boot guard still refuses the file, instead of being told the
    # upgrade landed.
    engine = create_engine(f"sqlite:///{target}")
    try:
        assert app_db.missing_audit_delivery_columns(engine) == ("actor_user_id", "project_id")
    finally:
        engine.dispose()


def test_sqlite_upgrade_holds_a_write_lock_for_every_statement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guarantee under the two rollback tests, observed from outside.

    `BEGIN IMMEDIATE` takes the write lock up front, before the inspection that
    decides what to do, so no other writer can slip a change in between deciding
    and doing. A second connection with no busy timeout therefore gets
    `SQLITE_BUSY` at every point during the upgrade — and succeeds once it is
    over, so the lock really was released.
    """
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    real_text = app_db.text
    outcomes: list[str] = []

    def write_from_another_connection() -> str:
        other = sqlite3.connect(f"file:{quote(str(target))}?mode=rw", uri=True, timeout=0)
        try:
            other.execute(
                "INSERT INTO audit_logs (actor, action, resource, detail_json, created_at)"
                " VALUES ('other', 'a', 'b', '{}', '2026-02-02 00:00:00')"
            )
            other.commit()
            return "wrote"
        except sqlite3.OperationalError as exc:
            return str(exc)
        finally:
            other.close()

    def spy_text(statement: str):
        outcomes.append(write_from_another_connection())
        return real_text(statement)

    monkeypatch.setattr(app_db, "text", spy_text)
    app_db.upgrade_sqlite_audit_columns(target)

    # Every statement, however many the command grows to (W5 added the
    # AUTOINCREMENT inspection), sees a locked database.
    assert outcomes and set(outcomes) == {"database is locked"}
    monkeypatch.undo()
    assert write_from_another_connection() == "wrote"
    # Only the row the released lock allowed in; nothing leaked from the attempts.
    assert [row[0] for row in _audit_logs_contents(target)[1]] == [
        _PRE_W4_AUDIT_ROW[0], "other"
    ]


def test_sqlite_upgrade_command_is_runnable_as_a_module(tmp_path: Path) -> None:
    """The documented invocation really works. Worth a subprocess: `python -m`
    imports this module a second time as `__main__`, with its own `Base`, and
    the metadata the DDL is built from has to be the one `models` populated."""
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)

    completed = subprocess.run(
        [sys.executable, "-m", "backend.app.db", "upgrade-sqlite", str(target)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "SIGMA_DATABASE_URL": "sqlite://"},
    )

    assert completed.returncode == 0, completed.stderr
    assert "added column audit_logs.actor_user_id" in completed.stdout
    assert _audit_logs_contents(target)[1] == [_PRE_W4_AUDIT_ROW]

    # And the usage text, on no arguments, without touching anything.
    usage = subprocess.run(
        [sys.executable, "-m", "backend.app.db"],
        cwd=REPO_ROOT, capture_output=True, text=True,
        env={**os.environ, "SIGMA_DATABASE_URL": "sqlite://"},
    )
    assert usage.returncode == 2
    assert "upgrade-sqlite" in usage.stderr


# --- the boot refusal ------------------------------------------------------- #


def _install_sqlite_engine(monkeypatch: pytest.MonkeyPatch, path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{path}")
    monkeypatch.setattr(bootstrap, "engine", engine)
    return engine


def test_init_db_refuses_a_stale_sqlite_file_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ruling is that an existing SQLite file is never upgraded on boot. So
    the boot has to stop — before `migrate_off_day`, `migrate_report_rating` and
    `create_all`, so a refused boot leaves the file byte-identical — and name
    the command that does the job."""
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    before = _digest(target)
    _install_sqlite_engine(monkeypatch, target)

    with pytest.raises(RuntimeError) as err:
        bootstrap.init_db()

    message = str(err.value)
    assert "upgrade-sqlite" in message
    assert "actor_user_id" in message and "project_id" in message
    assert _digest(target) == before, "a refused boot must not write to the file"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["legacy.db"]


def test_init_db_refuses_when_only_one_of_the_two_columns_is_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A half-applied upgrade is as unusable as none, and naming only the
    genuinely missing column is the whole diagnostic value of the message."""
    target = tmp_path / "half.db"
    _write_pre_w4_sqlite(target)
    engine = create_engine(f"sqlite:///{target}")
    try:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE audit_logs ADD COLUMN actor_user_id INTEGER"))
    finally:
        engine.dispose()
    _install_sqlite_engine(monkeypatch, target)

    with pytest.raises(RuntimeError) as err:
        bootstrap.init_db()

    message = str(err.value)
    assert "project_id" in message
    assert "actor_user_id" not in message


def test_init_db_starts_normally_on_a_fresh_sqlite_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing to upgrade: a database with no `audit_logs` table at all gets the
    complete schema from `create_all`, new columns included."""
    engine = _install_sqlite_engine(monkeypatch, tmp_path / "fresh.db")

    bootstrap.init_db()

    columns = {c["name"] for c in inspect(engine).get_columns("audit_logs")}
    assert {"actor_user_id", "project_id"} <= columns
    assert set(DELIVERY_TABLES) <= set(inspect(engine).get_table_names())


def test_init_db_starts_on_an_in_memory_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shape every test fixture uses. `StaticPool` so the one in-memory
    database survives `init_db`'s several connections."""
    from sqlalchemy.pool import StaticPool

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    monkeypatch.setattr(bootstrap, "engine", engine)

    bootstrap.init_db()

    assert set(DELIVERY_TABLES) <= set(inspect(engine).get_table_names())


def test_a_file_upgraded_by_the_command_then_boots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The round trip the operator actually performs: refused boot → run the
    command → boot, with the pre-existing audit row intact throughout."""
    target = tmp_path / "legacy.db"
    _write_pre_w4_sqlite(target)
    _install_sqlite_engine(monkeypatch, target)
    with pytest.raises(RuntimeError, match="upgrade-sqlite"):
        bootstrap.init_db()

    app_db.upgrade_sqlite_audit_columns(target)

    engine = _install_sqlite_engine(monkeypatch, target)
    bootstrap.init_db()

    columns, rows = _audit_logs_contents(target)
    assert {"actor_user_id", "project_id"} <= set(columns)
    # Seeding adds no second bootstrap row, because one already exists.
    assert rows == [_PRE_W4_AUDIT_ROW]
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(models.AttendancePolicy)) == 1


def test_missing_audit_delivery_columns_is_quiet_on_a_current_schema(db_engine: Engine) -> None:
    """The helper `init_db` keys off: no table means nothing to upgrade, and a
    current schema means nothing to upgrade either. Only a pre-W4 `audit_logs`
    is loud."""
    assert app_db.missing_audit_delivery_columns(db_engine) == ()
    empty = create_engine("sqlite://")
    try:
        assert app_db.missing_audit_delivery_columns(empty) == ()
    finally:
        empty.dispose()
