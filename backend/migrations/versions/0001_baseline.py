"""baseline schema from the application models

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-25

The first migration: every table the app's models declare, written out
explicitly. It was produced by autogenerating against an empty PostgreSQL 17
database and then hand-reviewing the result, so it reflects
``backend/app/models.py`` — NOT a dump of the legacy SQLite file. Deviations
from the raw autogenerate output are limited to presentation: plain
``op.create_index`` instead of ``batch_alter_table`` wrappers (batch mode exists
for SQLite's inability to ALTER in place and does nothing for a fresh CREATE),
and tables emitted in foreign-key dependency order.

Conventions worth knowing before editing:

* ``created_at`` / ``updated_at`` come from ``db.TimestampMixin`` and are
  ``DateTime(timezone=True)`` (``timestamptz``), like every other datetime
  column. The mixin was made timezone-aware in W1 (2026-12-25, Leo's call) so
  the PostgreSQL baseline ships with no naive timestamps; ``utc_now`` already
  returns aware UTC, and the SQLite DDL is unchanged by the flag.
* CHECK constraints are spelled exactly as the models render them. SQLAlchemy
  interpolates the status tuples from ``models.py`` into SQL text, so the
  literal lists below must stay in step with ``ATTENDANCE_STATUSES`` and
  friends.
* ``project_conditions.topic_id`` carries an **unnamed** UNIQUE constraint; the
  model declares ``unique=True`` on the column, so PostgreSQL assigns
  ``project_conditions_topic_id_key``. Leaving it unnamed keeps this migration
  byte-compatible with ``Base.metadata.create_all``, which is what the legacy
  boot path still uses.

``downgrade()`` drops tables in reverse dependency order; PostgreSQL removes a
table's indexes and constraints with it, so they need no separate drops.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- root tables (no outgoing foreign keys) ---------------------------
    op.create_table(
        "people",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_people_slug"), "people", ["slug"], unique=True)

    op.create_table(
        "project_topics",
        sa.Column("topic_id", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=180), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("topic_id"),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=120), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("password_hash", sa.String(length=120), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("must_change_password", sa.Boolean(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role in ('admin', 'manager', 'viewer')", name="ck_user_role"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_users_username"), "users", ["username"], unique=True)

    # ADR 0003 server-side sessions (Leonardo, W1). Only hashes are stored; a
    # deleted user takes their sessions with them (ON DELETE CASCADE).
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("csrf_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_auth_sessions_token_hash"), "auth_sessions", ["token_hash"], unique=True)
    op.create_index(op.f("ix_auth_sessions_user_id"), "auth_sessions", ["user_id"], unique=False)
    op.create_index(op.f("ix_auth_sessions_expires_at"), "auth_sessions", ["expires_at"], unique=False)

    op.create_table(
        "attendance_policy",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("shift_start_local", sa.String(length=5), nullable=False),
        sa.Column("shift_end_local", sa.String(length=5), nullable=False),
        sa.Column("grace_minutes", sa.Integer(), nullable=False),
        sa.Column("free_lates_per_week", sa.Integer(), nullable=False),
        sa.Column("week_start", sa.String(length=16), nullable=False),
        sa.Column("charge_amount_uzs", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    # AuditLog deliberately does NOT use TimestampMixin: it declares its own
    # tz-aware created_at and has no updated_at (append-only).
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("actor", sa.String(length=80), nullable=False),
        sa.Column("action", sa.String(length=120), nullable=False),
        sa.Column("resource", sa.String(length=120), nullable=False),
        sa.Column("detail_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "sheet_sync_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sync_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status in ('success', 'failed')", name="ck_sheet_sync_status"),
        sa.PrimaryKeyConstraint("id"),
    )

    # --- person-scoped tables ---------------------------------------------
    op.create_table(
        "attendance_records",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("shift_date", sa.Date(), nullable=False),
        sa.Column("check_in_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("minutes_late", sa.Integer(), nullable=False),
        sa.Column("chase_state", sa.String(length=24), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "chase_state in ('none', 'needs_chase', 'chased', 'resolved')",
            name="ck_chase_state",
        ),
        sa.CheckConstraint(
            "status in ('on_time', 'late', 'late_15', 'no_show', 'absent', 'off_day')",
            name="ck_attendance_status",
        ),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("person_id", "shift_date", name="uq_attendance_person_shift"),
    )
    op.create_index(
        op.f("ix_attendance_records_person_id"), "attendance_records", ["person_id"], unique=False
    )
    op.create_index(
        op.f("ix_attendance_records_shift_date"), "attendance_records", ["shift_date"], unique=False
    )

    op.create_table(
        "reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("extras", sa.Text(), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("missing", sa.Boolean(), nullable=False),
        sa.Column("source_topic", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        # 0-100 percent since 2026-06-12; the legacy 1-4 band lives only in the
        # SQLite rebuild path in app/bootstrap.py.
        sa.CheckConstraint(
            "rating is null or (rating >= 0 and rating <= 100)", name="ck_report_rating"
        ),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("person_id", "report_date", name="uq_report_person_date"),
    )
    op.create_index(op.f("ix_reports_person_id"), "reports", ["person_id"], unique=False)
    op.create_index(op.f("ix_reports_report_date"), "reports", ["report_date"], unique=False)

    op.create_table(
        "assignments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("assignment", sa.Text(), nullable=False),
        sa.Column("source_topic", sa.String(length=80), nullable=False),
        sa.Column("since_date", sa.Date(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_assignments_person_id"), "assignments", ["person_id"], unique=False)

    op.create_table(
        "evaluations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("grade", sa.String(length=24), nullable=False),
        sa.Column("what", sa.Text(), nullable=False),
        sa.Column("how", sa.Text(), nullable=False),
        sa.Column("why", sa.Text(), nullable=False),
        sa.Column("composite_score", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "person_id", "period_start", "period_end", name="uq_eval_person_period"
        ),
    )
    op.create_index(
        op.f("ix_evaluations_period_start"), "evaluations", ["period_start"], unique=False
    )
    op.create_index(op.f("ix_evaluations_person_id"), "evaluations", ["person_id"], unique=False)

    op.create_table(
        "feedback",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("feedback_date", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=40), nullable=True),
        sa.Column("grade_adjustment", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_feedback_feedback_date"), "feedback", ["feedback_date"], unique=False)
    op.create_index(op.f("ix_feedback_person_id"), "feedback", ["person_id"], unique=False)

    # --- goals and topic-scoped tables -------------------------------------
    op.create_table(
        "goals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("title", sa.String(length=240), nullable=False),
        sa.Column("owner_person_id", sa.Integer(), nullable=True),
        sa.Column("topic_id", sa.String(length=80), nullable=True),
        sa.Column("deadline", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("progress_percent", sa.Integer(), nullable=False),
        sa.Column("last_update_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_nudge_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status in ('active', 'overdue', 'done', 'paused')", name="ck_goal_status"
        ),
        sa.CheckConstraint(
            "progress_percent >= 0 and progress_percent <= 100", name="ck_goal_progress"
        ),
        sa.ForeignKeyConstraint(["owner_person_id"], ["people.id"]),
        sa.ForeignKeyConstraint(["topic_id"], ["project_topics.topic_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_goals_slug"), "goals", ["slug"], unique=True)

    op.create_table(
        "goal_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("goal_id", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_goal_logs_goal_id"), "goal_logs", ["goal_id"], unique=False)

    op.create_table(
        "project_conditions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("topic_id", sa.String(length=80), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("open_items_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["topic_id"], ["project_topics.topic_id"]),
        sa.PrimaryKeyConstraint("id"),
        # Unnamed on purpose — see the module docstring.
        sa.UniqueConstraint("topic_id"),
    )

    op.create_table(
        "project_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("topic_id", sa.String(length=80), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["topic_id"], ["project_topics.topic_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_project_logs_topic_id"), "project_logs", ["topic_id"], unique=False)


def downgrade() -> None:
    # Reverse dependency order. Indexes, CHECKs and UNIQUEs are owned by their
    # table and disappear with it, so DROP TABLE is sufficient.
    for table in (
        "project_logs",
        "project_conditions",
        "goal_logs",
        "goals",
        "feedback",
        "evaluations",
        "assignments",
        "reports",
        "attendance_records",
        "sheet_sync_runs",
        "audit_logs",
        "attendance_policy",
        "auth_sessions",
        "users",
        "project_topics",
        "people",
    ):
        op.drop_table(table)
