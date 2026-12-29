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


def _user_id(db: Session) -> int:
    """The id of a parent ``users`` row — every delivery table references one.
    Committed on first use, for the same reason as ``_person_id``."""
    user_id = db.scalar(select(models.User.id).limit(1))
    if user_id is None:
        user = _user(db)
        db.add(user)
        db.commit()
        user_id = user.id
    return user_id


def _delivery_project_id(db: Session) -> int:
    """The id of a parent ``delivery_projects`` row, created on first use.

    The project row itself is valid, so a case against a *child* table cannot be
    refused by the parent's own CHECKs; the cases against ``delivery_projects``
    build their own row and ignore this one.
    """
    project_id = db.scalar(select(models.DeliveryProject.id).limit(1))
    if project_id is None:
        project = models.DeliveryProject(
            slug=_unique("ck-project"), name="CK Project", created_by_user_id=_user_id(db)
        )
        db.add(project)
        db.commit()
        project_id = project.id
    return project_id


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


# --- W4 delivery row builders ---------------------------------------------- #
#
# Each mints whatever natural keys its table requires, so inserting several valid
# rows in a row cannot trip a UNIQUE constraint and masquerade as a CHECK result.


def _delivery_project(db: Session, **overrides: object) -> models.DeliveryProject:
    return models.DeliveryProject(**{
        "slug": _unique("ck-project"),
        "name": "CK Project",
        "created_by_user_id": _user_id(db),
        **overrides,
    })


def _delivery_member(db: Session, **overrides: object) -> models.DeliveryProjectMember:
    # One membership row per person per project, so a fresh account per row.
    member_user = _user(db)
    db.add(member_user)
    db.commit()
    return models.DeliveryProjectMember(**{
        "project_id": _delivery_project_id(db),
        "user_id": member_user.id,
        **overrides,
    })


def _delivery_milestone(db: Session, **overrides: object) -> models.DeliveryMilestone:
    return models.DeliveryMilestone(**{
        "project_id": _delivery_project_id(db),
        "title": _unique("CK Milestone"),
        **overrides,
    })


def _delivery_task(db: Session, **overrides: object) -> models.DeliveryTask:
    return models.DeliveryTask(**{
        "project_id": _delivery_project_id(db),
        "title": "CK Task",
        **overrides,
    })


def _delivery_baseline(db: Session, **overrides: object) -> models.DeliveryScopeBaseline:
    return models.DeliveryScopeBaseline(**{
        "project_id": _delivery_project_id(db),
        "sequence": next(_counter) + 1,
        "committed_weight": 0,
        "committed_task_count": 0,
        "created_by_user_id": _user_id(db),
        **overrides,
    })


def _delivery_scope_event(db: Session, **overrides: object) -> models.DeliveryScopeEvent:
    return models.DeliveryScopeEvent(**{
        "project_id": _delivery_project_id(db),
        "kind": "baseline_set",
        "actor_user_id": _user_id(db),
        "committed_weight_after": 0,
        **overrides,
    })


def _delivery_repo_link(db: Session, **overrides: object) -> models.DeliveryRepoLink:
    # One repo link per project *and* one project per repo, so a fresh project
    # and a fresh provider repo id per row.
    project = models.DeliveryProject(
        slug=_unique("ck-link-project"), name="CK Link Project", created_by_user_id=_user_id(db)
    )
    db.add(project)
    db.commit()
    return models.DeliveryRepoLink(**{
        "project_id": project.id,
        "provider": "github",
        "provider_repo_id": _unique("R_kgDO"),
        "reserved_by_user_id": _user_id(db),
        **overrides,
    })


def _delivery_project_icon(db: Session, **overrides: object) -> models.DeliveryProjectIcon:
    # One icon per project, so each row gets a fresh project.
    project = models.DeliveryProject(
        slug=_unique("ck-icon-project"), name="CK Icon Project", created_by_user_id=_user_id(db)
    )
    db.add(project)
    db.commit()
    return models.DeliveryProjectIcon(**{
        "project_id": project.id,
        "content_type": "image/png",
        "data": b"\x89PNG\r\n\x1a\n-synthetic-not-a-real-png",
        "sha256": "0" * 64,
        "width": 256,
        "height": 256,
        "byte_size": 32,
        "version": 1,
        "uploaded_by_user_id": _user_id(db),
        **overrides,
    })


def _delivery_document(db: Session, **overrides: object) -> models.DeliveryDocument:
    return models.DeliveryDocument(**{
        "project_id": _delivery_project_id(db),
        "title": "CK Document",
        "created_by_user_id": _user_id(db),
        **overrides,
    })


def _delivery_document_revision(
    db: Session, **overrides: object
) -> models.DeliveryDocumentRevision:
    # `revision_no` is unique per document, so each row gets a fresh document
    # rather than a minted number — which leaves `revision_no` free to be the
    # value under test, including the same one twice.
    document = _delivery_document(db)
    db.add(document)
    db.commit()
    return models.DeliveryDocumentRevision(**{
        "document_id": document.id,
        "revision_no": 1,
        "content_type": "text/markdown",
        "size_bytes": 32,
        "sha256": "0" * 64,
        "original_filename": "ck-document.md",
        "created_by_user_id": _user_id(db),
        **overrides,
    })


def _delivery_document_approval(
    db: Session, **overrides: object
) -> models.DeliveryDocumentApproval:
    # One decision per revision, so each row gets a fresh revision.
    revision = _delivery_document_revision(db)
    db.add(revision)
    db.commit()
    return models.DeliveryDocumentApproval(**{
        "revision_id": revision.id,
        "decision": "approved",
        "actor_user_id": _user_id(db),
        **overrides,
    })


def _idempotency_record(db: Session, **overrides: object) -> models.IdempotencyRecord:
    return models.IdempotencyRecord(**{
        "user_id": _user_id(db),
        "key": _unique("ck-key"),
        "method": "POST",
        "route": "/api/v1/platform/projects",
        "request_hash": "0" * 64,
        "response_status": 201,
        "response_body_json": '{"data": {}, "meta": {}, "error": null}',
        **overrides,
    })


# Deferred values for the multi-column delivery cases: the id of an account and
# "now" are only knowable once a session exists, and a case is built at import
# time. `_resolve` below calls these with the session.
def _actor(db: Session) -> int:
    return _user_id(db)


def _other_actor(db: Session) -> int:
    """A *second* account, so an acceptance row can name a submitter and an
    accepter that differ — which is the whole point of
    ``ck_delivery_task_no_self_accept``."""
    ids = db.scalars(select(models.User.id).order_by(models.User.id).limit(2)).all()
    while len(ids) < 2:
        extra = _user(db)
        db.add(extra)
        db.commit()
        ids = db.scalars(select(models.User.id).order_by(models.User.id).limit(2)).all()
    return ids[1]


def _now(db: Session) -> object:
    return utc_now()


@dataclass(frozen=True)
class Case:
    """One CHECK constraint, and the values that must and must not get past it.

    ``valid``/``invalid`` entries are normally scalars applied to ``column``. A
    constraint that spans several columns — the task acceptance and submission
    rules, and the project archived-at biconditional — instead lists ``dict``s
    of column overrides, and ``column`` is then only the name the case is
    described by. A value inside either form may be a one-argument callable,
    which is called with the session (see ``_actor`` / ``_now`` above).
    """

    table: str
    constraint: str
    column: str
    build: Callable[..., object]
    valid: Sequence[object]
    invalid: Sequence[object]


def _resolve(db: Session, value: object) -> object:
    return value(db) if callable(value) else value


def _overrides(db: Session, case: Case, value: object) -> dict[str, object]:
    raw = dict(value) if isinstance(value, dict) else {case.column: value}
    return {column: _resolve(db, item) for column, item in raw.items()}


#: An accepted task, every other CHECK on the row satisfied. Spelled once
#: because four separate cases need "a row that is only wrong in one way".
_ACCEPTED_ROW: dict[str, object] = {
    "status": "accepted",
    "submitted_by_user_id": _actor,
    "submitted_at": _now,
    "accepted_by_user_id": _other_actor,
    "accepted_at": _now,
}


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
    # --- W4 delivery core ------------------------------------------------- #
    Case(
        "delivery_projects", "ck_delivery_project_status", "status", _delivery_project,
        # 'archived' is only valid alongside an archived_at, per the
        # biconditional below, so the two vocabulary members differ in shape.
        valid=({"status": "active"}, {"status": "archived", "archived_at": _now}),
        invalid=("", "ACTIVE", "active ", "deleted", "paused"),
    ),
    Case(
        "delivery_projects", "ck_delivery_project_version", "version", _delivery_project,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        "delivery_projects", "ck_delivery_project_write_seq", "write_seq", _delivery_project,
        valid=(0, 1, 500),
        invalid=(-1, -100),
    ),
    Case(
        # `(status = 'archived') = (archived_at IS NOT NULL)`: both halves of a
        # half-archived row are refused, in both directions.
        "delivery_projects", "ck_delivery_project_archived_at", "archived_at", _delivery_project,
        valid=(
            {"status": "active", "archived_at": None},
            {"status": "archived", "archived_at": _now},
        ),
        invalid=(
            {"status": "archived", "archived_at": None},
            {"status": "active", "archived_at": _now},
        ),
    ),
    Case(
        "delivery_project_members", "ck_delivery_member_kind", "kind", _delivery_member,
        valid=models.DELIVERY_MEMBER_KINDS,
        invalid=("", "MANAGER", "owner", "admin", "member "),
    ),
    Case(
        "delivery_project_members", "ck_delivery_member_version", "version", _delivery_member,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        "delivery_milestones", "ck_delivery_milestone_status", "status", _delivery_milestone,
        valid=models.DELIVERY_MILESTONE_STATUSES,
        invalid=("", "OPEN", "done", "closed ", "archived"),
    ),
    Case(
        "delivery_milestones", "ck_delivery_milestone_version", "version", _delivery_milestone,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        "delivery_tasks", "ck_delivery_task_status", "status", _delivery_task,
        valid=(
            "todo",
            "in_progress",
            {"status": "in_review", "submitted_by_user_id": _actor, "submitted_at": _now},
            _ACCEPTED_ROW,
        ),
        invalid=("", "TODO", "in review", "blocked", "done", "accepted "),
    ),
    Case(
        # The agreed W4 bound: a fixed positive weight, capped at 1000 so that no
        # number of individually valid weights can overflow the committed-weight
        # aggregate.
        "delivery_tasks", "ck_delivery_task_weight", "weight", _delivery_task,
        valid=(1, 2, 500, 999, 1000),
        invalid=(0, -1, 1001, 1002, 100000),
    ),
    Case(
        "delivery_tasks", "ck_delivery_task_version", "version", _delivery_task,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        "delivery_tasks", "ck_delivery_task_reopen_count", "reopen_count", _delivery_task,
        valid=(0, 1, 7),
        invalid=(-1, -100),
    ),
    Case(
        # A reviewable task always names its submitter — both of them, both ways.
        "delivery_tasks", "ck_delivery_task_submitted_fields", "submitted_by_user_id",
        _delivery_task,
        valid=(
            {"status": "todo"},
            {"status": "in_progress"},
            {"status": "in_review", "submitted_by_user_id": _actor, "submitted_at": _now},
            _ACCEPTED_ROW,
        ),
        invalid=(
            {"status": "in_review"},
            {"status": "in_review", "submitted_by_user_id": _actor},
            {"status": "in_review", "submitted_at": _now},
            {"status": "accepted", "accepted_by_user_id": _other_actor, "accepted_at": _now},
        ),
    ),
    Case(
        # Acceptance fields exist iff accepted; a reopen clears them.
        "delivery_tasks", "ck_delivery_task_accepted_fields", "accepted_by_user_id",
        _delivery_task,
        valid=({"status": "in_progress"}, _ACCEPTED_ROW),
        invalid=(
            {"status": "accepted", "submitted_by_user_id": _actor, "submitted_at": _now},
            {
                "status": "accepted", "submitted_by_user_id": _actor,
                "submitted_at": _now, "accepted_by_user_id": _other_actor,
            },
            {"status": "in_progress", "accepted_by_user_id": _other_actor, "accepted_at": _now},
        ),
    ),
    Case(
        # The DB backstop for "the submitter cannot accept": the invalid row is
        # valid against every other CHECK on the table, which is the point.
        "delivery_tasks", "ck_delivery_task_no_self_accept", "accepted_by_user_id", _delivery_task,
        valid=({"status": "todo"}, _ACCEPTED_ROW),
        invalid=({**_ACCEPTED_ROW, "accepted_by_user_id": _actor},),
    ),
    Case(
        "delivery_scope_baselines", "ck_delivery_baseline_sequence", "sequence",
        _delivery_baseline,
        valid=(1, 2, 99),
        invalid=(0, -1, -100),
    ),
    Case(
        # BigInteger, so a realistic project-wide aggregate is exercised too.
        "delivery_scope_baselines", "ck_delivery_baseline_committed_weight", "committed_weight",
        _delivery_baseline,
        valid=(0, 1, 10**12),
        invalid=(-1, -100),
    ),
    Case(
        "delivery_scope_baselines", "ck_delivery_baseline_task_count",
        "committed_task_count", _delivery_baseline,
        valid=(0, 1, 5000),
        invalid=(-1, -100),
    ),
    Case(
        "delivery_scope_events", "ck_delivery_scope_event_kind", "kind", _delivery_scope_event,
        valid=models.DELIVERY_SCOPE_EVENT_KINDS,
        invalid=("", "BASELINE_SET", "task_renamed", "reopened ", "baseline set"),
    ),
    Case(
        "delivery_scope_events", "ck_delivery_scope_event_committed_weight_after",
        "committed_weight_after", _delivery_scope_event,
        valid=(0, 1, 10**12),
        invalid=(-1, -100),
    ),
    Case(
        # A one-member vocabulary: the case that `f"provider in {TUPLE}"` would
        # have rendered as the syntactically invalid `('github',)`.
        "delivery_repo_links", "ck_delivery_repo_link_provider", "provider", _delivery_repo_link,
        valid=models.DELIVERY_REPO_PROVIDERS,
        invalid=("", "GITHUB", "GitHub", "github ", "gitlab", "bitbucket"),
    ),
    Case(
        "delivery_repo_links", "ck_delivery_repo_link_version", "version", _delivery_repo_link,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        # Whitespace is not an id: a blank reservation would reserve nothing
        # while still occupying the project's one repo-link slot. (`trim` strips
        # spaces only on PostgreSQL, so every invalid value here is spaces.)
        "delivery_repo_links", "ck_delivery_repo_link_id_nonblank", "provider_repo_id",
        _delivery_repo_link,
        valid=("R_kgDOabcdef", "1", " padded "),
        invalid=("", " ", "  ", "     "),
    ),
    # W5 project icons. The pipeline already guarantees every one of these; the
    # CHECKs are the backstop against a future caller that inserts a row without
    # going through `normalize_icon`.
    Case(
        "delivery_project_icons", "ck_delivery_project_icon_content_type", "content_type",
        _delivery_project_icon,
        valid=models.DELIVERY_ICON_CONTENT_TYPES,
        invalid=("", "image/PNG", "image/jpeg", "image/webp", "image/svg+xml", "text/html"),
    ),
    Case(
        "delivery_project_icons", "ck_delivery_project_icon_width", "width",
        _delivery_project_icon,
        valid=(1, 128, 256),
        invalid=(0, -1, 257, 4096),
    ),
    Case(
        "delivery_project_icons", "ck_delivery_project_icon_height", "height",
        _delivery_project_icon,
        valid=(1, 128, 256),
        invalid=(0, -1, 257, 4096),
    ),
    Case(
        "delivery_project_icons", "ck_delivery_project_icon_byte_size", "byte_size",
        _delivery_project_icon,
        valid=(1, 32, 1024),
        invalid=(0, -1),
    ),
    Case(
        "delivery_project_icons", "ck_delivery_project_icon_version", "version",
        _delivery_project_icon,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        # A short digest is a digest of nothing, and the route serves these bytes
        # with the hash as the validator. Longer than 64 is not listed: VARCHAR(64)
        # refuses it as a DataError before any CHECK is evaluated, so it would
        # prove the column type, not this constraint.
        "delivery_project_icons", "ck_delivery_project_icon_sha256_length", "sha256",
        _delivery_project_icon,
        valid=("0" * 64, "a" * 64, "f" * 64),
        invalid=("", "0" * 63, "0" * 32, "deadbeef"),
    ),
    # W6 documents. `delivery_document_revision_contents` is absent because it
    # carries no CHECK: it is a primary key and a blob, and "one content row per
    # revision" is the primary key itself.
    Case(
        "delivery_documents", "ck_delivery_document_version", "version", _delivery_document,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        # Monotonic per document from 1, so 0 is the boundary that matters.
        "delivery_document_revisions", "ck_delivery_document_revision_no", "revision_no",
        _delivery_document_revision,
        valid=(1, 2, 100),
        invalid=(0, -1, -100),
    ),
    Case(
        # The four *stored* types. `image/jpeg` and `image/webp` are declarable on
        # upload and must still be refused here: every image family re-encodes to
        # PNG, so neither is ever a stored type (plan §4.1).
        "delivery_document_revisions", "ck_delivery_document_revision_content_type",
        "content_type", _delivery_document_revision,
        valid=models.DELIVERY_DOCUMENT_CONTENT_TYPES,
        invalid=("", "text/PLAIN", "text/plain ", "image/jpeg", "image/webp", "application/zip"),
    ),
    Case(
        # Of the *stored* bytes, after any re-encode — and an empty file is a
        # 422 `EMPTY_FILE` long before this, so zero can only be a bug.
        "delivery_document_revisions", "ck_delivery_document_revision_size_bytes", "size_bytes",
        _delivery_document_revision,
        valid=(1, 32, 1024),
        invalid=(0, -1, -100),
    ),
    Case(
        # Stored and published as these two words, so there is no third state to
        # mean "pending": an undecided revision simply has no approval row.
        "delivery_document_approvals", "ck_delivery_document_approval_decision", "decision",
        _delivery_document_approval,
        valid=models.DELIVERY_DOCUMENT_DECISIONS,
        invalid=("", "APPROVED", "Approved", "approved ", "pending", "withdrawn"),
    ),
    Case(
        "platform_idempotency_keys", "ck_platform_idempotency_key_nonblank", "key",
        _idempotency_record,
        valid=("idem-key-1", "a", " padded "),
        invalid=("", " ", "  ", "     "),
    ),
    Case(
        "platform_idempotency_keys", "ck_platform_idempotency_response_status", "response_status",
        _idempotency_record,
        valid=(100, 200, 201, 412, 599),
        invalid=(99, 600, 0, -1, 1000),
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
        overrides = _overrides(pg_db, case, value)
        row = case.build(pg_db, **overrides)
        pg_db.add(row)
        pg_db.commit()
        for column, expected in overrides.items():
            assert getattr(row, column) == expected, (case.constraint, column, expected)
    accepted = _count(pg_db, table)
    assert accepted == len(case.valid), (
        f"{case.constraint}: expected {len(case.valid)} valid rows in"
        f" {case.table}, found {accepted}"
    )

    for value in case.invalid:
        row = case.build(pg_db, **_overrides(pg_db, case, value))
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
