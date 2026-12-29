from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy import LargeBinary  # W5 project icons; its own line to keep the append isolated
from sqlalchemy import DDL, event  # W6 document triggers; same reason, see SQLITE_DOCUMENT_TRIGGERS
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, TimestampMixin, utc_now


ATTENDANCE_STATUSES = ("on_time", "late", "late_15", "no_show", "absent", "off_day")
CHASE_STATES = ("none", "needs_chase", "chased", "resolved")
GOAL_STATUSES = ("active", "overdue", "done", "paused")
SYNC_STATUSES = ("success", "failed")
USER_ROLES = ("admin", "manager", "viewer")

# --------------------------------------------------------------------------- #
# W4 delivery vocabularies. Module-level tuples beside USER_ROLES above, so the
# Python-side vocabulary and the database CHECK cannot drift: every one of them
# is rendered into its CheckConstraint by `sql_in` below.
# --------------------------------------------------------------------------- #
DELIVERY_PROJECT_STATUSES = ("active", "archived")
DELIVERY_MEMBER_KINDS = ("manager", "member")
DELIVERY_MILESTONE_STATUSES = ("open", "closed")
DELIVERY_TASK_STATUSES = ("todo", "in_progress", "in_review", "accepted")
DELIVERY_SCOPE_EVENT_KINDS = (
    "baseline_set", "task_committed", "task_uncommitted", "weight_changed", "task_removed", "reopened",
)
#: W4 reserves the repo link only; the GitHub connection itself is W7.
DELIVERY_REPO_PROVIDERS = ("github",)

#: Upper bound on a single leaf task's weight. Lower bound is the `> 0` in the
#: same CHECK. The cap is what keeps a project's committed-weight aggregate
#: (`delivery_scope_baselines.committed_weight`, a BigInteger) out of reach of
#: overflow no matter how many tasks a project carries.
DELIVERY_TASK_MAX_WEIGHT = 1000


#: W5: never reuse an integer primary key on SQLite. Without AUTOINCREMENT a
#: deleted row's id is handed to the next insert, so a stale `If-Match` lands on
#: the replacement row (Raphael, sigma-w4-gate §4). Carried by every delivery
#: table with an integer PK; SQLite-only DDL, so the PostgreSQL schema (where
#: sequences never reuse) is unchanged and needs no migration.
SQLITE_AUTOINCREMENT = {"sqlite_autoincrement": True}


def sql_in(column: str, values: tuple[str, ...]) -> str:
    """``column in ('a', 'b')`` — a valid SQL IN list at any arity.

    The ``f"status in {TUPLE}"`` shorthand the legacy tables above use renders a
    one-element tuple as ``('github',)``, whose trailing comma is a syntax error
    on PostgreSQL and SQLite alike, so every delivery vocabulary is rendered
    through this instead. The output is byte-identical to the tuple repr for
    two-or-more-element vocabularies.
    """
    rendered = ", ".join("'" + value.replace("'", "''") + "'" for value in values)
    return f"{column} in ({rendered})"


class User(TimestampMixin, Base):
    """A dashboard login account. Distinct from `Person` (a tracked team member):
    a User can sign in and is governed by a role; a Person never logs in."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint(f"role in {USER_ROLES}", name="ck_user_role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="viewer")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Temp passwords set this; the user is forced to pick a new one before using the app.
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthSession(Base):
    """A revocable server-side browser session (ADR 0003).

    Only hashes are stored: `token_hash` is the SHA-256 of the opaque cookie value
    and `csrf_hash` the SHA-256 of the session's CSRF token.
    """

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    csrf_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Person(TimestampMixin, Base):
    __tablename__ = "people"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    attendance_records: Mapped[list["AttendanceRecord"]] = relationship(back_populates="person")
    reports: Mapped[list["Report"]] = relationship(back_populates="person")


class AttendancePolicy(TimestampMixin, Base):
    __tablename__ = "attendance_policy"

    id: Mapped[int] = mapped_column(primary_key=True)
    shift_start_local: Mapped[str] = mapped_column(String(5), nullable=False, default="18:00")
    shift_end_local: Mapped[str] = mapped_column(String(5), nullable=False, default="03:00")
    grace_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    free_lates_per_week: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    week_start: Mapped[str] = mapped_column(String(16), nullable=False, default="monday")
    charge_amount_uzs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="UZS")


class AttendanceRecord(TimestampMixin, Base):
    __tablename__ = "attendance_records"
    __table_args__ = (
        UniqueConstraint("person_id", "shift_date", name="uq_attendance_person_shift"),
        CheckConstraint(f"status in {ATTENDANCE_STATUSES}", name="ck_attendance_status"),
        CheckConstraint(f"chase_state in {CHASE_STATES}", name="ck_chase_state"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"), nullable=False, index=True)
    shift_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    check_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    minutes_late: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chase_state: Mapped[str] = mapped_column(String(24), nullable=False, default="none")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    person: Mapped[Person] = relationship(back_populates="attendance_records")


class Report(TimestampMixin, Base):
    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint("person_id", "report_date", name="uq_report_person_date"),
        CheckConstraint("rating is null or (rating >= 0 and rating <= 100)", name="ck_report_rating"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"), nullable=False, index=True)
    report_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    extras: Mapped[str | None] = mapped_column(Text, nullable=True)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    missing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source_topic: Mapped[str | None] = mapped_column(String(80), nullable=True)

    person: Mapped[Person] = relationship(back_populates="reports")


class Assignment(TimestampMixin, Base):
    __tablename__ = "assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"), nullable=False, index=True)
    assignment: Mapped[str] = mapped_column(Text, nullable=False)
    source_topic: Mapped[str] = mapped_column(String(80), nullable=False)
    since_date: Mapped[date] = mapped_column(Date, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Goal(TimestampMixin, Base):
    __tablename__ = "goals"
    __table_args__ = (
        CheckConstraint(f"status in {GOAL_STATUSES}", name="ck_goal_status"),
        CheckConstraint("progress_percent >= 0 and progress_percent <= 100", name="ck_goal_progress"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    owner_person_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"), nullable=True)
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("project_topics.topic_id"), nullable=True)
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    progress_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_update_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_nudge_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    logs: Mapped[list["GoalLog"]] = relationship(back_populates="goal", cascade="all, delete-orphan")


class GoalLog(TimestampMixin, Base):
    __tablename__ = "goal_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id"), nullable=False, index=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    goal: Mapped[Goal] = relationship(back_populates="logs")


class ProjectTopic(TimestampMixin, Base):
    __tablename__ = "project_topics"

    topic_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    title: Mapped[str | None] = mapped_column(String(180), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class ProjectCondition(TimestampMixin, Base):
    __tablename__ = "project_conditions"

    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("project_topics.topic_id"), unique=True, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # JSON array of tasks: [{"text": str, "done": bool}, ...]. Legacy rows store ["str", ...]
    # and are coerced to tasks on read (see services._parse_tasks).
    open_items_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")


class ProjectLog(TimestampMixin, Base):
    __tablename__ = "project_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("project_topics.topic_id"), nullable=False, index=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)


class Evaluation(TimestampMixin, Base):
    __tablename__ = "evaluations"
    __table_args__ = (
        UniqueConstraint("person_id", "period_start", "period_end", name="uq_eval_person_period"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"), nullable=False, index=True)
    period_start: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    grade: Mapped[str] = mapped_column(String(24), nullable=False)
    what: Mapped[str] = mapped_column(Text, nullable=False, default="")
    how: Mapped[str] = mapped_column(Text, nullable=False, default="")
    why: Mapped[str] = mapped_column(Text, nullable=False, default="")
    composite_score: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Feedback(TimestampMixin, Base):
    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"), nullable=False, index=True)
    feedback_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Structured override for the composite grade: -1, 0, or +1 band.
    grade_adjustment: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class SheetSyncRun(TimestampMixin, Base):
    __tablename__ = "sheet_sync_runs"
    __table_args__ = (CheckConstraint(f"status in {SYNC_STATUSES}", name="ck_sheet_sync_status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sync_type: Mapped[str] = mapped_column(String(32), nullable=False, default="attendance")
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class AuditLog(Base):
    """Append-only audit trail. W4 extends it rather than replacing it: `actor`
    keeps carrying the username string exactly as before, and the two nullable
    columns below add a numeric actor and a project scope so "every audit event
    for this project" is an indexed query. Both are nullable with no default, so
    every pre-W4 row stays valid."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], ondelete="SET NULL", name="fk_audit_logs_actor_user_id",
        ),
        ForeignKeyConstraint(
            ["project_id"], ["delivery_projects.id"], ondelete="SET NULL", name="fk_audit_logs_project_id",
        ),
        Index("ix_audit_logs_project_created", "project_id", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # 120 = `UserCreate.username`'s own limit, and 125 = `"user:"` plus such a username,
    # which is what the `/users` writes record as the resource. Narrower columns made a
    # 116-character username a 500 on PostgreSQL (`StringDataRightTruncation`, which is
    # not an `IntegrityError`, so nothing classified it); `0006_audit_log_widths` widens
    # them on an existing database.
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    resource: Mapped[str] = mapped_column(String(125), nullable=False)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Deleting the account or the project leaves the audit row in place with the
    # reference nulled: the trail outlives both (`actor` still names the user).
    actor_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class BackgroundJob(TimestampMixin, Base):
    __tablename__ = "background_jobs"
    __table_args__ = (
        CheckConstraint("status in ('pending', 'running', 'succeeded', 'failed')", name="ck_background_job_status"),
        CheckConstraint("attempts >= 0", name="ck_background_job_attempts"),
        CheckConstraint("max_attempts >= 1", name="ck_background_job_max_attempts"),
        Index("ix_background_jobs_status_run_after", "status", "run_after"),
        Index("ix_background_jobs_lease_expires_at", "lease_expires_at"),
        Index(
            "uq_background_jobs_active_dedup", "job_type", "dedup_key", unique=True,
            sqlite_where=text("dedup_key IS NOT NULL AND status IN ('pending', 'running')"),
            postgresql_where=text("dedup_key IS NOT NULL AND status IN ('pending', 'running')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    dedup_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    lease_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_run_id: Mapped[int | None] = mapped_column(ForeignKey("sheet_sync_runs.id", ondelete="SET NULL"), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# --------------------------------------------------------------------------- #
# W4 delivery core.
#
# Two facts shape every FK below (see the schema contract, §2.0):
#
# (a) Users are hard-deleted — `DELETE /api/v1/users/{user_id}` really removes
#     the row — so delivery cannot assume accounts are only ever deactivated.
#     Historical person references therefore carry ON DELETE RESTRICT: who
#     accepted what must not be erasable or silently re-pointed.
# (b) SQLite does not enforce foreign keys in this app, so every constraint
#     here is documentation plus a PostgreSQL backstop. The service layer is the
#     primary guard and the only one that behaves identically on both engines.
#     UNIQUE, NOT NULL and CHECK *are* enforced on both.
# --------------------------------------------------------------------------- #


class DeliveryProject(TimestampMixin, Base):
    """A delivery project. The `delivery_` prefix is deliberate: W4 does not
    touch the legacy `project_topics` / `project_conditions` / `project_logs`
    family, and the prefix is what keeps the two from being confused."""

    __tablename__ = "delivery_projects"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_delivery_project_slug"),
        CheckConstraint(sql_in("status", DELIVERY_PROJECT_STATUSES), name="ck_delivery_project_status"),
        CheckConstraint("version >= 1", name="ck_delivery_project_version"),
        CheckConstraint("write_seq >= 0", name="ck_delivery_project_write_seq"),
        # `(status = 'archived') = (archived_at IS NOT NULL)`, written out
        # longhand because SQLite has no boolean equality over NULL-able tests.
        CheckConstraint(
            "(status <> 'archived' AND archived_at IS NULL)"
            " OR (status = 'archived' AND archived_at IS NOT NULL)",
            name="ck_delivery_project_archived_at",
        ),
        Index("ix_delivery_projects_status", "status"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    #: Stable URL key. `uq_delivery_project_slug` is a unique *index* on both
    #: engines, which is also what makes slug lookups indexed.
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(180), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="active", server_default="active"
    )
    created_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Client-visible optimistic-concurrency token, carried in `ETag`/`If-Match`.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    #: Internal project write lock. Bumped by *every* write anywhere in the
    #: project, so it is never serialized in a response, never accepted in a
    #: request and never in OpenAPI — exposing it would make every client's
    #: `If-Match` stale constantly. It is a lock, not a concurrency token.
    write_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class DeliveryProjectMember(TimestampMixin, Base):
    """One membership row per person per project. Membership is an assignment on
    a project, never an account role: it never changes `users.role`.

    "Only admin/manager accounts may hold manager" spans two tables, so no CHECK
    can express it; authorization resolves manager authority against the live
    `users` row instead, which makes a stale `kind='manager'` a data-hygiene
    issue rather than a security hole."""

    __tablename__ = "delivery_project_members"
    __table_args__ = (
        # Also what makes "add member" idempotent at the DB level, independent of
        # the idempotency store. Leading `project_id` indexes the FK as well.
        UniqueConstraint("project_id", "user_id", name="uq_delivery_member_project_user"),
        CheckConstraint(sql_in("kind", DELIVERY_MEMBER_KINDS), name="ck_delivery_member_kind"),
        CheckConstraint("version >= 1", name="ck_delivery_member_version"),
        # Drives "projects I can see"; leading `user_id` indexes that FK.
        Index("ix_delivery_members_user_project", "user_id", "project_id"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="CASCADE"), nullable=False
    )
    #: CASCADE is the PostgreSQL backstop only; `delete_user` deletes these rows
    #: explicitly so a reused SQLite id inherits no membership.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="member", server_default="member"
    )
    added_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class DeliveryMilestone(TimestampMixin, Base):
    __tablename__ = "delivery_milestones"
    __table_args__ = (
        UniqueConstraint("project_id", "title", name="uq_delivery_milestone_project_title"),
        # Exists *only* so `delivery_tasks` can carry a composite FK: both
        # engines require a unique index on the referenced column pair.
        UniqueConstraint("id", "project_id", name="uq_delivery_milestone_id_project"),
        CheckConstraint(sql_in("status", DELIVERY_MILESTONE_STATUSES), name="ck_delivery_milestone_status"),
        CheckConstraint("version >= 1", name="ck_delivery_milestone_version"),
        Index("ix_delivery_milestones_project_order", "project_id", "sort_order", "id"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="open", server_default="open"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class DeliveryTask(TimestampMixin, Base):
    """A leaf task. Every row is a leaf by construction in W4 — there is no
    nesting — so the fixed leaf weights in the progress aggregate need no tree
    walk. If nesting is ever added, weight must stay on leaves only."""

    __tablename__ = "delivery_tasks"
    __table_args__ = (
        # Milestone containment as a database invariant on PostgreSQL: a task's
        # milestone must belong to the task's project, and a non-empty milestone
        # cannot be deleted. Enforces nothing on SQLite, so the service layer
        # checks containment and emptiness itself on both engines.
        ForeignKeyConstraint(
            ["milestone_id", "project_id"],
            ["delivery_milestones.id", "delivery_milestones.project_id"],
            ondelete="RESTRICT",
            name="fk_delivery_task_milestone",
        ),
        CheckConstraint(sql_in("status", DELIVERY_TASK_STATUSES), name="ck_delivery_task_status"),
        CheckConstraint(
            f"weight > 0 AND weight <= {DELIVERY_TASK_MAX_WEIGHT}", name="ck_delivery_task_weight"
        ),
        CheckConstraint("version >= 1", name="ck_delivery_task_version"),
        CheckConstraint("reopen_count >= 0", name="ck_delivery_task_reopen_count"),
        # A reviewable task always names its submitter.
        CheckConstraint(
            "status not in ('in_review', 'accepted')"
            " or (submitted_by_user_id is not null and submitted_at is not null)",
            name="ck_delivery_task_submitted_fields",
        ),
        # Acceptance fields exist iff accepted; reopen clears them.
        CheckConstraint(
            "(status <> 'accepted' and accepted_by_user_id is null and accepted_at is null)"
            " or (status = 'accepted' and accepted_by_user_id is not null and accepted_at is not null)",
            name="ck_delivery_task_accepted_fields",
        ),
        # DB backstop for "the submitter cannot accept": no code path, present or
        # future, can persist a self-accepted row. Written without
        # `IS DISTINCT FROM`, which SQLite lacks.
        CheckConstraint(
            "accepted_by_user_id is null or submitted_by_user_id is null"
            " or accepted_by_user_id <> submitted_by_user_id",
            name="ck_delivery_task_no_self_accept",
        ),
        # Serves the whole progress aggregate from one index.
        Index("ix_delivery_tasks_project_committed_status", "project_id", "committed", "status"),
        Index("ix_delivery_tasks_project_milestone", "project_id", "milestone_id"),
        # "My work" and the object-level assignment check.
        Index("ix_delivery_tasks_assignee_status", "assignee_user_id", "status"),
        # The review queue.
        Index("ix_delivery_tasks_project_status", "project_id", "status"),
        # The cross-project reviews queue, ordered oldest-waiting-first. Partial:
        # `in_review` is a small slice of a large table, so the index stays small
        # and only a submit or an accept pays to maintain it.
        Index(
            "ix_delivery_tasks_review_queue",
            "submitted_at",
            "id",
            sqlite_where=text("status = 'in_review'"),
            postgresql_where=text("status = 'in_review'"),
        ),
        # The same queue under its `submitted_by_user_id` filter — the submitter picker
        # the route builds from `_submitters` exists to set it. Without this index that
        # filter is a *filter*, not a lookup: the queue index is walked in submitted_at
        # order and the non-matching rows are discarded, which is four of the route's
        # eight statements re-reading the whole `in_review` slice. Measured at 10k
        # in_review over 200 projects (`receipts/w5-combined/review-index-plans.md`):
        # PG17 1,470 -> 226 shared buffers and 19.6 -> 14.2 ms per request, SQLite
        # 5.1 -> 0.16 ms on the filtered count. A `(project_id, submitted_at, id)`
        # partial index was measured beside it and rejected — see the same receipt.
        Index(
            "ix_delivery_tasks_review_queue_submitter",
            "submitted_by_user_id",
            "submitted_at",
            "id",
            sqlite_where=text("status = 'in_review'"),
            postgresql_where=text("status = 'in_review'"),
        ),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="CASCADE"), nullable=False
    )
    milestone_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    #: Fixed once committed: a committed task's weight cannot move without a
    #: scope event, because the progress denominator is built from it.
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    committed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    assignee_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="todo", server_default="todo"
    )
    submitted_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Denormalized counter; the history of record is `delivery_scope_events`.
    reopen_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class DeliveryScopeBaseline(Base):
    """Append-only: what the project committed to, at each re-baseline. Rows are
    never rewritten, so "what did we originally commit to" survives every
    re-baseline. The current baseline is MAX(sequence) for the project."""

    __tablename__ = "delivery_scope_baselines"
    __table_args__ = (
        # Also the concurrency guard on re-baselining: two concurrent baseline
        # writes collide here rather than in a lock.
        UniqueConstraint("project_id", "sequence", name="uq_delivery_baseline_project_sequence"),
        CheckConstraint("sequence >= 1", name="ck_delivery_baseline_sequence"),
        CheckConstraint("committed_weight >= 0", name="ck_delivery_baseline_committed_weight"),
        CheckConstraint("committed_task_count >= 0", name="ck_delivery_baseline_task_count"),
        Index("ix_delivery_baselines_project_sequence", "project_id", "sequence"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="CASCADE"), nullable=False
    )
    #: 1 = the original baseline.
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    #: BigInteger: a project's committed weight is a sum over tasks, and enough
    #: individually valid Integer weights overflow an Integer total.
    committed_weight: Mapped[int] = mapped_column(BigInteger, nullable=False)
    committed_task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    #: JSON array of committed task ids at snapshot time.
    task_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]", server_default="[]")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    created_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # No `updated_at` and no `version`: rows never change.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class DeliveryScopeEvent(Base):
    """Append-only scope-change *and* reopen history in one table: both answer
    "why does the denominator or the numerator differ from the baseline", and
    splitting them would make the activity read two queries.

    Every row is written in the same transaction as the effect it describes."""

    __tablename__ = "delivery_scope_events"
    __table_args__ = (
        CheckConstraint(sql_in("kind", DELIVERY_SCOPE_EVENT_KINDS), name="ck_delivery_scope_event_kind"),
        CheckConstraint(
            "committed_weight_after >= 0", name="ck_delivery_scope_event_committed_weight_after"
        ),
        # The activity feed and the progress counters; leading `project_id`
        # indexes that FK too.
        Index("ix_delivery_scope_events_project_created", "project_id", "created_at", "id"),
        Index("ix_delivery_scope_events_task", "task_id"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="CASCADE"), nullable=False
    )
    #: SET NULL, not CASCADE: the history outlives a deleted uncommitted task.
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_tasks.id", ondelete="SET NULL"), nullable=True
    )
    #: Snapshot, so a SET NULL row is still readable.
    task_title: Mapped[str | None] = mapped_column(String(240), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    from_weight: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_weight: Mapped[int | None] = mapped_column(Integer, nullable=True)
    from_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    #: Running denominator, so history reads without replaying every event.
    #: BigInteger for the same reason as the baseline aggregate.
    committed_weight_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Required non-empty by the API for `reopened` and `task_uncommitted`.
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class DeliveryRepoLink(TimestampMixin, Base):
    """One repo reserved to one project, keyed on the provider's immutable id.
    The pair of unique constraints *is* the reservation — no application-side
    "check then insert" race. W4 reserves only; the connection is W7."""

    __tablename__ = "delivery_repo_links"
    __table_args__ = (
        UniqueConstraint("project_id", name="uq_delivery_repo_link_project"),
        UniqueConstraint("provider", "provider_repo_id", name="uq_delivery_repo_link_provider_repo"),
        CheckConstraint(sql_in("provider", DELIVERY_REPO_PROVIDERS), name="ck_delivery_repo_link_provider"),
        CheckConstraint("version >= 1", name="ck_delivery_repo_link_version"),
        CheckConstraint("length(trim(provider_repo_id)) > 0", name="ck_delivery_repo_link_id_nonblank"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    #: The provider's immutable id, stored as text — GitHub node ids are strings,
    #: not ints. Immutable: re-pointing a project is DELETE then POST.
    provider_repo_id: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Display only, may go stale, never a key.
    provider_repo_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reserved_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class IdempotencyRecord(Base):
    """Append-only `Idempotency-Key` store for every `/api/v1/platform` write,
    not just delivery — hence `platform_` rather than `delivery_`.

    The stored body is the exact `{data, meta, error}` envelope that was
    returned, inserted in the same transaction as the effect it receipts."""

    __tablename__ = "platform_idempotency_keys"
    __table_args__ = (
        # Keys are scoped per account, so one user's key choice can never collide
        # with or replay another's.
        UniqueConstraint("user_id", "key", name="uq_platform_idempotency_user_key"),
        CheckConstraint("length(trim(key)) > 0", name="ck_platform_idempotency_key_nonblank"),
        CheckConstraint(
            "response_status >= 100 and response_status <= 599",
            name="ck_platform_idempotency_response_status",
        ),
        # For a later reaper job. W4 does not reap; retention is deferred.
        Index("ix_platform_idempotency_created_at", "created_at"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    #: CASCADE is the PostgreSQL backstop only; `delete_user` deletes these rows
    #: explicitly so a reused SQLite id cannot replay a stranger's key.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The matched route *template*, e.g. `/api/v1/platform/projects/{project_id}/tasks`.
    route: Mapped[str] = mapped_column(String(200), nullable=False)
    #: SHA-256 hex over canonicalized (method, route template, path params, sorted JSON body).
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


# --------------------------------------------------------------------------- #
# W5 project icons. Kept beside the model below rather than with the W4
# vocabularies at the top of the file so the whole feature is one append.
# --------------------------------------------------------------------------- #

#: The pipeline re-encodes every accepted upload, so exactly one type is storable.
DELIVERY_ICON_CONTENT_TYPES = ("image/png",)

#: Both stored sides are bounded by the pipeline's fit box.
DELIVERY_ICON_MAX_SIDE = 256


class DeliveryProjectIcon(TimestampMixin, Base):
    """W5: one project icon, stored inline as a re-encoded PNG.

    `project_id` is the primary key, so one row per project is structural: an
    upload is an insert-or-replace rather than an append, and `version` counts
    the replacements so a client can tell a new icon from a cached one. `data`
    is the output of `backend.app.icons.normalize_icon` only — never a caller's
    bytes.
    """

    __tablename__ = "delivery_project_icons"
    __table_args__ = (
        CheckConstraint(sql_in("content_type", DELIVERY_ICON_CONTENT_TYPES), name="ck_delivery_project_icon_content_type"),
        CheckConstraint(
            f"width >= 1 AND width <= {DELIVERY_ICON_MAX_SIDE}",
            name="ck_delivery_project_icon_width",
        ),
        CheckConstraint(
            f"height >= 1 AND height <= {DELIVERY_ICON_MAX_SIDE}",
            name="ck_delivery_project_icon_height",
        ),
        CheckConstraint("byte_size > 0", name="ck_delivery_project_icon_byte_size"),
        CheckConstraint("version >= 1", name="ck_delivery_project_icon_version"),
        CheckConstraint("length(sha256) = 64", name="ck_delivery_project_icon_sha256_length"),
        # "Which icons did this user upload", and the only FK here without a
        # leading-column index of its own.
        Index("ix_delivery_project_icons_uploaded_by", "uploaded_by_user_id"),
    )

    #: The PK itself — no surrogate id, so "one icon per project" needs no
    #: separate UNIQUE, and the PK index covers the FK.
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
        nullable=False,
    )
    #: Always `image/png`: the pipeline re-encodes every accepted input.
    content_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="image/png", server_default="image/png"
    )
    #: BYTEA on PostgreSQL, BLOB on SQLite.
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    #: Hex SHA-256 of `data`, i.e. of the re-encoded PNG, not of the upload.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 1 on first upload, +1 per replacement.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    #: RESTRICT, not CASCADE: deleting an account must not silently drop a
    #: project's icon. `delete_user` reassigns or refuses, as it does elsewhere.
    uploaded_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )


# --------------------------------------------------------------------------- #
# W6 documents (plan §3): one mutable table and three append-only ones. Kept as
# one append at the end of the file, like W5's icons above.
#
# No current-revision pointer and no `kind` column: the latest revision is the
# highest `revision_no`, which removes a mutable pointer and every race on it.
# --------------------------------------------------------------------------- #

#: The four *stored* types (plan §4.1). Six types are *declared* on upload; every
#: image family re-encodes to PNG and JPEG/WebP are never stored, so the database
#: vocabulary is narrower than the API's on purpose.
DELIVERY_DOCUMENT_CONTENT_TYPES = ("text/plain", "text/markdown", "application/pdf", "image/png")

#: Stored *and* published as these words, so no mapping layer exists (plan §3).
DELIVERY_DOCUMENT_DECISIONS = ("approved", "rejected")


class DeliveryDocument(TimestampMixin, Base):
    """W6: the only mutable document table — and only in four columns.

    `version` is the client-visible `ETag`/`If-Match` token, bumped by every
    write to the aggregate, exactly as `delivery_projects.version` is. The
    trigger below is what makes "only four columns change" a database property
    rather than a convention: `id`, `project_id`, `created_by_user_id` and
    `created_at` are refused, and a DELETE is refused outright.
    """

    __tablename__ = "delivery_documents"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_delivery_document_version"),
        # The default list filters archived out and orders on a total order
        # ending in `id`. Leading `project_id` indexes that FK as well.
        Index("ix_delivery_documents_project_archived_id", "project_id", "archived_at", "id"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    #: RESTRICT, not CASCADE: a cascade *is* a DELETE, which the append-only
    #: triggers abort, so a cascade would only turn a clean refusal into one.
    project_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_projects.id", ondelete="RESTRICT"), nullable=False
    )
    #: Free text, deliberately **not** unique.
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    #: Users are hard-deleted, so history references must not be erasable.
    created_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    #: The soft archive flag; null = active.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class DeliveryDocumentRevision(Base):
    """W6: append-only. One row per uploaded or restored revision of a document.

    `revision_no` is monotonic per document from 1; the latest revision is
    `MAX(revision_no)`, so there is nothing to update when a new one lands.
    Precedent for the shape: `DeliveryScopeBaseline` above.
    """

    __tablename__ = "delivery_document_revisions"
    __table_args__ = (
        # Also the concurrency backstop: two writers that read the same
        # MAX(revision_no) collide here rather than forking the sequence.
        UniqueConstraint(
            "document_id", "revision_no", name="uq_delivery_document_revision_number"
        ),
        CheckConstraint("revision_no >= 1", name="ck_delivery_document_revision_no"),
        CheckConstraint(
            sql_in("content_type", DELIVERY_DOCUMENT_CONTENT_TYPES),
            name="ck_delivery_document_revision_content_type",
        ),
        CheckConstraint("size_bytes > 0", name="ck_delivery_document_revision_size_bytes"),
        Index("ix_delivery_document_revisions_document", "document_id", "revision_no"),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_documents.id", ondelete="RESTRICT"), nullable=False
    )
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    #: One of the four *stored* types; an uploaded JPEG reads back `image/png`.
    content_type: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Of the stored bytes, after any re-encode.
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Hex SHA-256 of the stored bytes, likewise.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The final *stored* name from `validate_upload`, never a caller's raw one.
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    #: Set only by a restore; null on an uploaded revision.
    restored_from_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_document_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    created_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # No `updated_at` and no `version`: rows never change.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class DeliveryDocumentRevisionContent(Base):
    """W6: append-only. The stored bytes, in the database, as icons already are.

    `revision_id` is the primary key rather than a `UniqueConstraint`, so the
    one-to-one adds no new UNIQUE (plan §10) and the PK index covers the FK.
    Split out of the revision row so list and history reads never pull content.
    """

    __tablename__ = "delivery_document_revision_contents"

    #: The PK itself — no surrogate id, hence no AUTOINCREMENT: there is no
    #: sequence to reuse a value from.
    revision_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_document_revisions.id", ondelete="RESTRICT"),
        primary_key=True,
        autoincrement=False,
        nullable=False,
    )
    #: BYTEA on PostgreSQL, BLOB on SQLite.
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class DeliveryDocumentApproval(Base):
    """W6: append-only. One decision, about one *revision*, never "the document".

    Supersession is derived, never stored: a decision is current while its
    revision is the highest `revision_no`, so nothing is rewritten when a new
    revision lands — which is what keeps all three tables append-only. A
    decision is not reversible; a reversal is a new revision.
    """

    __tablename__ = "delivery_document_approvals"
    __table_args__ = (
        # One decision per revision; a second is 409 REVISION_ALREADY_DECIDED.
        UniqueConstraint("revision_id", name="uq_delivery_document_approval_revision"),
        CheckConstraint(
            sql_in("decision", DELIVERY_DOCUMENT_DECISIONS),
            name="ck_delivery_document_approval_decision",
        ),
        # "Every decision on this document" joins through the revisions index;
        # leading `revision_id` indexes that FK too.
        Index(
            "ix_delivery_document_approvals_revision_created",
            "revision_id", "created_at", "id",
        ),
        SQLITE_AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    revision_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_document_revisions.id", ondelete="RESTRICT"), nullable=False
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    #: Required non-empty for `rejected` — at the API, which is the only layer
    #: that knows the decision and the note arrived in the same request.
    note: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


# --------------------------------------------------------------------------- #
# W6 §3.4: append-only enforced by the database, on both engines.
#
# SQLite gets its schema from `Base.metadata.create_all` and never from Alembic
# (`migrations/env.py` refuses any non-PostgreSQL URL), so the SQLite half of the
# triggers rides `create_all` through an `after_create` listener below and the
# PostgreSQL half lives in `0007_delivery_documents`. The *messages* are the
# contract both halves meet, so a test can assert one wording per statement
# rather than "something raised"; `0007` repeats them with the same note.
# --------------------------------------------------------------------------- #

#: What the three append-only tables say. PostgreSQL builds the same sentence
#: from `TG_TABLE_NAME` and `TG_OP`; SQLite has no such variables, so each of its
#: six triggers spells its own.
APPEND_ONLY_MESSAGE = "{table} is append-only: {operation} is refused"

#: What `delivery_documents` says. The allowed list is the plan's, in its order.
DOCUMENT_UPDATE_MESSAGE = (
    "delivery_documents allows changes to version, title, archived_at and updated_at only"
)
DOCUMENT_DELETE_MESSAGE = "delivery_documents rows are never deleted"

#: The append-only tables, in dependency order.
APPEND_ONLY_TABLES = (
    "delivery_document_revisions",
    "delivery_document_revision_contents",
    "delivery_document_approvals",
)

#: The columns a `delivery_documents` UPDATE may not touch. Everything else —
#: `version`, `title`, `archived_at`, `updated_at` — is allowed.
DOCUMENT_IMMUTABLE_COLUMNS = ("id", "project_id", "created_by_user_id", "created_at")

#: All four tables, parents before children.
DOCUMENT_TABLES = ("delivery_documents", *APPEND_ONLY_TABLES)

#: PostgreSQL-only, and here rather than only in `0007_delivery_documents` for
#: the reason the three messages above are here: the *name* of the TRUNCATE
#: guard is read by `backend/tests/_pg_helper.py` as well, so one address beats
#: three. SQLite has no TRUNCATE at all, so there is no SQLite half to write.
DOCUMENT_TRUNCATE_TRIGGER = "trg_{table}_no_truncate"
DOCUMENT_TRUNCATE_MESSAGE = "{table} is never truncated"


def sqlite_unique_message(table: str, columns: tuple[str, ...]) -> str:
    """SQLite's own wording for a UNIQUE violation on ``table(columns)``.

    Reproduced rather than paraphrased because it is a handoff: §10 pins these
    exact sentences and `concurrency._INTEGRITY_CONFLICTS` maps a losing insert
    to a 409 by matching the column list in them. The guard below has to raise
    the *same* sentence SQLite would have raised, because a BEFORE INSERT
    trigger runs before the UNIQUE index is consulted and therefore speaks in
    its place for an ordinary duplicate as well as for a REPLACE.
    """
    return "UNIQUE constraint failed: " + ", ".join(f"{table}.{column}" for column in columns)


#: table -> the keys a REPLACE could resolve a conflict on, primary key first.
#: Exactly the keys the four tables actually have: a PK each, plus the two
#: UNIQUEs §10 calls the complete list of new ones. `restored_from_revision_id`
#: and the rest are indexed, not unique, so no REPLACE can land on them.
DOCUMENT_CONFLICT_KEYS: dict[str, tuple[tuple[str, ...], ...]] = {
    "delivery_documents": (("id",),),
    "delivery_document_revisions": (("id",), ("document_id", "revision_no")),
    "delivery_document_revision_contents": (("revision_id",),),
    "delivery_document_approvals": (("id",), ("revision_id",)),
}


def _sqlite_no_replace_trigger(table: str) -> str:
    """One BEFORE INSERT trigger refusing every spelling of REPLACE on `table`.

    ``INSERT OR REPLACE`` (and its ``REPLACE INTO`` shorthand) resolves a
    conflict by *deleting* the conflicting row and inserting over it, and that
    delete is not a DELETE statement: it fires no DELETE trigger unless
    ``PRAGMA recursive_triggers`` is on. A pragma is per-connection and so no
    part of the schema — a raw ``sqlite3`` connection, a second engine or a
    ``.dump``/restore would each arrive with it off — which is why the refusal
    is a trigger instead. ``bc-notes/replace.txt`` records all twelve spellings
    walking past the eight append-only triggers before this existed.

    A ``BEFORE INSERT`` trigger runs *before* conflict resolution, so aborting
    here stops the implicit delete rather than observing it. The cost is that it
    also speaks for an ordinary duplicate insert, which is why each branch
    raises :func:`sqlite_unique_message` verbatim: the wording §10 pins is the
    wording either path produces.

    ``NEW.id IS NOT NULL`` is what keeps ordinary ORM inserts working — an
    autoincrement insert leaves the primary key NULL in a BEFORE INSERT trigger,
    and a NULL key conflicts with nothing. The EXISTS behind it is one index
    lookup per key per insert; these tables are written once per upload.
    """
    checks = []
    for columns in DOCUMENT_CONFLICT_KEYS[table]:
        not_null = " AND ".join(f"NEW.{column} IS NOT NULL" for column in columns)
        matches = " AND ".join(f"{column} = NEW.{column}" for column in columns)
        checks.append(
            f" SELECT CASE WHEN {not_null}"
            f" AND EXISTS (SELECT 1 FROM {table} WHERE {matches})"
            f" THEN RAISE(ABORT, '{sqlite_unique_message(table, columns)}') END;"
        )
    return (
        f"CREATE TRIGGER trg_{table}_no_replace"
        f" BEFORE INSERT ON {table}"
        " FOR EACH ROW BEGIN"
        + "".join(checks)
        + " END"
    )


def _sqlite_append_only_triggers(table: str) -> tuple[str, ...]:
    """SQLite refuses UPDATE and DELETE on `table` with two `RAISE(ABORT)` triggers.

    Two, not one: a SQLite trigger fires on exactly one event, so the
    ``BEFORE UPDATE OR DELETE`` the PostgreSQL side writes as a single trigger is
    two here. The names carry the event for the same reason.
    """
    return tuple(
        f"CREATE TRIGGER trg_{table}_no_{operation.lower()}"
        f" BEFORE {operation} ON {table}"
        " FOR EACH ROW BEGIN"
        f" SELECT RAISE(ABORT, '{APPEND_ONLY_MESSAGE.format(table=table, operation=operation)}');"
        " END"
        for operation in ("UPDATE", "DELETE")
    )


def _sqlite_document_triggers() -> tuple[str, ...]:
    """SQLite's restricted-update and no-delete triggers for `delivery_documents`.

    ``IS NOT`` rather than ``<>``: the comparison has to be NULL-safe, because
    ``NULL <> NULL`` is NULL and a trigger whose ``WHEN`` evaluates to NULL does
    not fire. None of the four columns is nullable today, so this is about the
    comparison being right rather than about a value that exists — but a column
    that becomes nullable later must not quietly open a hole.
    """
    changed = " OR ".join(
        f"NEW.{column} IS NOT OLD.{column}" for column in DOCUMENT_IMMUTABLE_COLUMNS
    )
    update_guard = (
        "CREATE TRIGGER trg_delivery_documents_update_guard"
        " BEFORE UPDATE ON delivery_documents"
        f" FOR EACH ROW WHEN {changed} BEGIN"
        f" SELECT RAISE(ABORT, '{DOCUMENT_UPDATE_MESSAGE}');"
        " END"
    )
    delete_guard = (
        "CREATE TRIGGER trg_delivery_documents_delete_guard"
        " BEFORE DELETE ON delivery_documents"
        " FOR EACH ROW BEGIN"
        f" SELECT RAISE(ABORT, '{DOCUMENT_DELETE_MESSAGE}');"
        " END"
    )
    return (update_guard, delete_guard)


#: table name -> the SQLite trigger DDL created right after that table is.
#: Three per append-only table and three for `delivery_documents`: the two
#: event-specific guards above plus the one REPLACE guard every table needs.
SQLITE_DOCUMENT_TRIGGERS: dict[str, tuple[str, ...]] = {
    "delivery_documents": (
        *_sqlite_document_triggers(),
        _sqlite_no_replace_trigger("delivery_documents"),
    ),
    **{
        table: (*_sqlite_append_only_triggers(table), _sqlite_no_replace_trigger(table))
        for table in APPEND_ONLY_TABLES
    },
}


@event.listens_for(DeliveryDocument.__table__, "after_create")
@event.listens_for(DeliveryDocumentRevision.__table__, "after_create")
@event.listens_for(DeliveryDocumentRevisionContent.__table__, "after_create")
@event.listens_for(DeliveryDocumentApproval.__table__, "after_create")
def _create_sqlite_document_triggers(target, connection, **kw) -> None:
    """Install one table's §3.4 triggers, on SQLite only, as it is created.

    ``after_create`` and not ``after_create`` on the metadata as a whole: a
    trigger can only follow the table it guards, and `create_all` is
    ``CREATE TABLE IF NOT EXISTS`` per table, so an existing table fires no event
    and a second `create_all` therefore re-creates no trigger.

    `execute_if(dialect="sqlite")` is what keeps this off PostgreSQL, where the
    same guarantees come from `0007_delivery_documents` instead. The DDL is
    built from module constants above and never from input.
    """
    for statement in SQLITE_DOCUMENT_TRIGGERS[target.name]:
        DDL(statement).execute_if(dialect="sqlite")(target, connection, **kw)
