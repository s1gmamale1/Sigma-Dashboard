"""Every CHECK constraint in ``backend/app/models.py`` really rejects bad data.

Declaring a ``CheckConstraint`` on a model proves nothing about the running
database, and three separate gaps make that worth a test of its own:

* the PostgreSQL schema is built by the Alembic baseline, not by
  ``Base.metadata.create_all``, so the two can drift apart;
* ``alembic``'s ``compare_metadata`` — the drift check in
  ``test_alembic_baseline.py`` — ignores CHECK constraints entirely;
* reading a constraint back off ``information_schema`` (also
  ``test_alembic_baseline.py``) shows that a *name* and an *expression* exist,
  not that the expression is the one the models meant.

So this file closes the loop from the other end: for each constraint it feeds
PostgreSQL rows that must be accepted and rows that must be refused, and
demands the refusal arrive as a check violation naming that constraint, with
the session usable again after the rollback.

``test_cases_cover_every_check_constraint_in_models`` runs everywhere and fails
if a constraint is added to the models without a case here, so the "every" in
the title stays true. The enforcement tests need a server and skip cleanly
without ``SIGMA_TEST_PG_URL``; see ``backend/tests/_pg_helper.py``.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

import pytest
from sqlalchemy import CheckConstraint, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import Table

from backend.app import models
from backend.app.db import Base, utc_now
from backend.tests._pg_helper import PG_URL_ENV, requires_pg

# SQLSTATE 23514 — PostgreSQL's class for "check_violation". Asserting on it
# keeps this test honest: a unique or not-null violation is also an
# IntegrityError, and would otherwise look like a passing CHECK.
CHECK_VIOLATION = "23514"

# A real bcrypt-shaped string so nothing here resembles a usable credential.
SYNTHETIC_HASH = "$2b$12$syntheticsyntheticsyntheticsyntheticsyntheticsyntheticsynt"

BASE_DATE = date(2026, 6, 1)
_counter = itertools.count()


def _unique(prefix: str) -> str:
    """A fresh natural key, so inserting several valid rows in a row cannot trip
    a UNIQUE constraint and masquerade as a CHECK result."""
    return f"{prefix}-{next(_counter)}"


def _unique_date() -> date:
    return BASE_DATE + timedelta(days=next(_counter))


def _person_id(db: Session) -> int:
    """The id of a parent ``people`` row, created on first use.

    Committed rather than flushed: each rejected insert below is followed by a
    rollback, which would otherwise take the parent with it.
    """
    person_id = db.scalar(select(models.Person.id).limit(1))
    if person_id is None:
        person = models.Person(slug=_unique("ck-person"), display_name="CK Person")
        db.add(person)
        db.commit()
        person_id = person.id
    return person_id


# Row builders: every column valid, so the only thing under test in a given
# case is the one column the case overrides.


def _user(db: Session, **overrides: object) -> models.User:
    return models.User(**{
        "username": _unique("ck-user"),
        "display_name": "CK User",
        "password_hash": SYNTHETIC_HASH,
        "role": "viewer",
        **overrides,
    })


def _attendance_record(db: Session, **overrides: object) -> models.AttendanceRecord:
    return models.AttendanceRecord(**{
        "person_id": _person_id(db),
        "shift_date": _unique_date(),
        "status": "on_time",
        "minutes_late": 0,
        "chase_state": "none",
        **overrides,
    })


def _report(db: Session, **overrides: object) -> models.Report:
    return models.Report(**{
        "person_id": _person_id(db),
        "report_date": _unique_date(),
        "summary": "Synthetic report",
        "rating": 50,
        **overrides,
    })


def _goal(db: Session, **overrides: object) -> models.Goal:
    return models.Goal(**{
        "slug": _unique("ck-goal"),
        "title": "Synthetic goal",
        "status": "active",
        "progress_percent": 0,
        **overrides,
    })


def _sheet_sync_run(db: Session, **overrides: object) -> models.SheetSyncRun:
    now = utc_now()
    return models.SheetSyncRun(**{
        "sync_type": "attendance",
        "status": "success",
        "started_at": now,
        "finished_at": now,
        **overrides,
    })


def _background_job(db: Session, **overrides: object) -> models.BackgroundJob:
    now = utc_now()
    return models.BackgroundJob(**{
        "job_type": "attendance_sheet_import",
        "status": "pending",
        "payload_json": "{}",
        "attempts": 0,
        "max_attempts": 5,
        "run_after": now,
        **overrides,
    })


@dataclass(frozen=True)
class Case:
    """One CHECK constraint, and the values that must and must not get past it."""

    table: str
    constraint: str
    column: str
    build: Callable[..., object]
    valid: Sequence[object]
    invalid: Sequence[object]


# Invalid values are chosen to catch the mistakes a CHECK is actually there to
# stop: a neighbouring-but-wrong enum member, a case variant (PostgreSQL string
# comparison is case-sensitive, so 'ADMIN' must be refused), the empty string,
# and off-by-one ends of a numeric range.
CASES: tuple[Case, ...] = (
    Case(
        "users", "ck_user_role", "role", _user,
        valid=models.USER_ROLES,
        invalid=("", "root", "Admin", "ADMIN", "superuser", "viewer "),
    ),
    Case(
        "attendance_records", "ck_attendance_status", "status", _attendance_record,
        valid=models.ATTENDANCE_STATUSES,
        invalid=("", "ON_TIME", "on time", "late_30", "present", "holiday"),
    ),
    Case(
        "attendance_records", "ck_chase_state", "chase_state", _attendance_record,
        valid=models.CHASE_STATES,
        invalid=("", "NONE", "needs-chase", "pending", "closed"),
    ),
    Case(
        "reports", "ck_report_rating", "rating", _report,
        valid=(None, 0, 1, 50, 99, 100),
        invalid=(-1, 101, -100, 1000),
    ),
    Case(
        "goals", "ck_goal_status", "status", _goal,
        valid=models.GOAL_STATUSES,
        invalid=("", "ACTIVE", "archived", "complete", "done "),
    ),
    Case(
        "goals", "ck_goal_progress", "progress_percent", _goal,
        valid=(0, 1, 50, 99, 100),
        invalid=(-1, 101, -100, 1000),
    ),
    Case(
        "sheet_sync_runs", "ck_sheet_sync_status", "status", _sheet_sync_run,
        valid=models.SYNC_STATUSES,
        invalid=("", "SUCCESS", "pending", "error", "failure"),
    ),
    Case(
        "background_jobs", "ck_background_job_status", "status", _background_job,
        valid=("pending", "running", "succeeded", "failed"),
        invalid=("", "PENDING", "done", "canceled", "queued"),
    ),
    Case(
        "background_jobs", "ck_background_job_attempts", "attempts", _background_job,
        valid=(0, 1, 5),
        invalid=(-1, -100),
    ),
    Case(
        "background_jobs", "ck_background_job_max_attempts", "max_attempts", _background_job,
        valid=(1, 5, 10),
        invalid=(0, -1, -5),
    ),
)


def _declared_check_constraints() -> set[tuple[str, str]]:
    """``(table, constraint name)`` for every CHECK constraint on the models."""
    return {
        (table.name, constraint.name)
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint) and constraint.name is not None
    }


def _count(db: Session, table: Table) -> int:
    return db.scalar(select(func.count()).select_from(table))


@pytest.fixture
def pg_db(db_engine) -> Iterator[Session]:
    """A session on the migrated throwaway PostgreSQL database (see conftest).

    Only reachable from `requires_pg` tests, so the engine is PostgreSQL by
    construction — the assert is there to catch a future conftest change that
    silently hands back SQLite and turns this whole file into a no-op.
    """
    __tracebackhide__ = True
    assert db_engine.dialect.name == "postgresql", (
        f"{PG_URL_ENV} is set but db_engine is {db_engine.dialect.name!r};"
        " these tests only mean anything against PostgreSQL"
    )
    with Session(db_engine) as db:
        yield db


def test_cases_cover_every_check_constraint_in_models() -> None:
    declared = _declared_check_constraints()
    assert declared, "no named CHECK constraints found — check the models import"
    covered = {(case.table, case.constraint) for case in CASES}
    assert covered == declared, (
        "CASES is out of step with backend/app/models.py:"
        f" uncovered={sorted(declared - covered)} stale={sorted(covered - declared)}"
    )


def test_no_check_constraint_is_left_unnamed() -> None:
    """An unnamed CHECK cannot be covered above (nothing to key a case on) and
    cannot be asserted on in a migration either, so the models must not grow
    one."""
    unnamed = [
        (table.name, str(constraint.sqltext))
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint) and constraint.name is None
    ]
    assert unnamed == [], f"unnamed CHECK constraints: {unnamed}"


@requires_pg
@pytest.mark.parametrize("case", CASES, ids=[case.constraint for case in CASES])
def test_postgres_enforces_check_constraint(pg_db: Session, case: Case) -> None:
    table = Base.metadata.tables[case.table]

    for value in case.valid:
        row = case.build(pg_db, **{case.column: value})
        pg_db.add(row)
        pg_db.commit()
        assert getattr(row, case.column) == value, (case.constraint, value)
    accepted = _count(pg_db, table)
    assert accepted == len(case.valid), (
        f"{case.constraint}: expected {len(case.valid)} valid rows in"
        f" {case.table}, found {accepted}"
    )

    for value in case.invalid:
        row = case.build(pg_db, **{case.column: value})
        pg_db.add(row)
        with pytest.raises(IntegrityError) as excinfo:
            pg_db.commit()

        # psycopg exposes the server's own verdict; assert on that rather than on
        # the message text, which is localized by the server's lc_messages.
        orig = excinfo.value.orig
        assert getattr(orig, "sqlstate", None) == CHECK_VIOLATION, (
            f"{case.table}.{case.column}={value!r} was refused, but as SQLSTATE"
            f" {getattr(orig, 'sqlstate', None)}, not a check violation"
        )
        diagnostics = orig.diag
        assert diagnostics.constraint_name == case.constraint, (
            f"{case.table}.{case.column}={value!r} violated"
            f" {diagnostics.constraint_name!r}, expected {case.constraint!r}"
        )
        assert diagnostics.table_name == case.table

        # The failed statement must leave a session that still works, and no row
        # behind: a CHECK that aborted the transaction without rolling back
        # cleanly would wedge every later request on the same session.
        pg_db.rollback()
        assert _count(pg_db, table) == accepted, (
            f"{case.table}.{case.column}={value!r} was refused but the row count"
            " changed — the rollback did not undo the failed insert"
        )
