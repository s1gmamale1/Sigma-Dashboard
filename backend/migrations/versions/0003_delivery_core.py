"""W4 delivery core: projects, membership, milestones, leaf tasks, scope
baseline and history, repo-link reservation, platform idempotency store, and
the two-column extension of the existing audit trail.

One revision rather than several on purpose: a split would allow a partial
upgrade that leaves delivery writes unable to audit, which is worse than a
larger single revision.

This project's Alembic environment is PostgreSQL-only (``backend/migrations/
env.py`` refuses any other URL), so the operations below are plain ALTERs with
no batch mode. Existing SQLite files are upgraded by the explicit, opt-in
``python -m backend.app.db upgrade-sqlite <path>`` command instead — never
automatically on boot.
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_delivery_core"
down_revision = "0002_background_jobs"
branch_labels = None
depends_on = None

# Vocabularies are rendered here exactly as backend/app/models.py renders them
# (``sql_in``), so a CHECK cannot mean one thing in Python and another in the
# database. Note the single-value provider list: ``('github')``, not the
# ``('github',)`` a Python tuple repr would produce.
_PROJECT_STATUSES = "status in ('active', 'archived')"
_MEMBER_KINDS = "kind in ('manager', 'member')"
_MILESTONE_STATUSES = "status in ('open', 'closed')"
_TASK_STATUSES = "status in ('todo', 'in_progress', 'in_review', 'accepted')"
_SCOPE_EVENT_KINDS = (
    "kind in ('baseline_set', 'task_committed', 'task_uncommitted',"
    " 'weight_changed', 'task_removed', 'reopened')"
)
_REPO_PROVIDERS = "provider in ('github')"

#: The two columns W4 adds to the **existing** ``audit_logs`` table, with the
#: named ON DELETE SET NULL foreign keys that make them joinable. Both are
#: nullable with no server default, so every pre-W4 row stays valid.
_AUDIT_COLUMNS = (
    ("actor_user_id", "fk_audit_logs_actor_user_id", "users"),
    ("project_id", "fk_audit_logs_project_id", "delivery_projects"),
)


def upgrade() -> None:
    op.create_table(
        "delivery_projects",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("name", sa.String(180), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("write_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_PROJECT_STATUSES, name="ck_delivery_project_status"),
        sa.CheckConstraint("version >= 1", name="ck_delivery_project_version"),
        sa.CheckConstraint("write_seq >= 0", name="ck_delivery_project_write_seq"),
        sa.CheckConstraint(
            "(status <> 'archived' AND archived_at IS NULL)"
            " OR (status = 'archived' AND archived_at IS NOT NULL)",
            name="ck_delivery_project_archived_at",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug", name="uq_delivery_project_slug"),
    )
    op.create_index("ix_delivery_projects_status", "delivery_projects", ["status"])

    op.create_table(
        "delivery_project_members",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False, server_default="member"),
        sa.Column("added_by_user_id", sa.Integer(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_MEMBER_KINDS, name="ck_delivery_member_kind"),
        sa.CheckConstraint("version >= 1", name="ck_delivery_member_version"),
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["added_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "user_id", name="uq_delivery_member_project_user"),
    )
    op.create_index(
        "ix_delivery_members_user_project", "delivery_project_members", ["user_id", "project_id"]
    )

    op.create_table(
        "delivery_milestones",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(180), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(24), nullable=False, server_default="open"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_MILESTONE_STATUSES, name="ck_delivery_milestone_status"),
        sa.CheckConstraint("version >= 1", name="ck_delivery_milestone_version"),
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "title", name="uq_delivery_milestone_project_title"),
        # Referenced by fk_delivery_task_milestone below; the composite FK cannot
        # resolve without a unique index on exactly this column pair.
        sa.UniqueConstraint("id", "project_id", name="uq_delivery_milestone_id_project"),
    )
    op.create_index(
        "ix_delivery_milestones_project_order",
        "delivery_milestones",
        ["project_id", "sort_order", "id"],
    )

    op.create_table(
        "delivery_tasks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("milestone_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("committed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("assignee_user_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="todo"),
        sa.Column("submitted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopen_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_TASK_STATUSES, name="ck_delivery_task_status"),
        sa.CheckConstraint("weight > 0 AND weight <= 1000", name="ck_delivery_task_weight"),
        sa.CheckConstraint("version >= 1", name="ck_delivery_task_version"),
        sa.CheckConstraint("reopen_count >= 0", name="ck_delivery_task_reopen_count"),
        sa.CheckConstraint(
            "status not in ('in_review', 'accepted')"
            " or (submitted_by_user_id is not null and submitted_at is not null)",
            name="ck_delivery_task_submitted_fields",
        ),
        sa.CheckConstraint(
            "(status <> 'accepted' and accepted_by_user_id is null and accepted_at is null)"
            " or (status = 'accepted' and accepted_by_user_id is not null and accepted_at is not null)",
            name="ck_delivery_task_accepted_fields",
        ),
        sa.CheckConstraint(
            "accepted_by_user_id is null or submitted_by_user_id is null"
            " or accepted_by_user_id <> submitted_by_user_id",
            name="ck_delivery_task_no_self_accept",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["milestone_id", "project_id"],
            ["delivery_milestones.id", "delivery_milestones.project_id"],
            ondelete="RESTRICT",
            name="fk_delivery_task_milestone",
        ),
        sa.ForeignKeyConstraint(["assignee_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["submitted_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["accepted_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_delivery_tasks_project_committed_status",
        "delivery_tasks",
        ["project_id", "committed", "status"],
    )
    op.create_index(
        "ix_delivery_tasks_project_milestone", "delivery_tasks", ["project_id", "milestone_id"]
    )
    op.create_index(
        "ix_delivery_tasks_assignee_status", "delivery_tasks", ["assignee_user_id", "status"]
    )
    op.create_index("ix_delivery_tasks_project_status", "delivery_tasks", ["project_id", "status"])

    op.create_table(
        "delivery_scope_baselines",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        # BigInteger: a sum over task weights, which an Integer total cannot hold
        # once a project carries enough individually valid weights.
        sa.Column("committed_weight", sa.BigInteger(), nullable=False),
        sa.Column("committed_task_count", sa.Integer(), nullable=False),
        sa.Column("task_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence >= 1", name="ck_delivery_baseline_sequence"),
        sa.CheckConstraint("committed_weight >= 0", name="ck_delivery_baseline_committed_weight"),
        sa.CheckConstraint(
            "committed_task_count >= 0", name="ck_delivery_baseline_committed_task_count"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "sequence", name="uq_delivery_baseline_project_sequence"),
    )
    op.create_index(
        "ix_delivery_baselines_project_sequence",
        "delivery_scope_baselines",
        ["project_id", "sequence"],
    )

    op.create_table(
        "delivery_scope_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("task_title", sa.String(240), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=False),
        sa.Column("from_weight", sa.Integer(), nullable=True),
        sa.Column("to_weight", sa.Integer(), nullable=True),
        sa.Column("from_status", sa.String(24), nullable=True),
        sa.Column("to_status", sa.String(24), nullable=True),
        sa.Column("committed_weight_after", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_SCOPE_EVENT_KINDS, name="ck_delivery_scope_event_kind"),
        sa.CheckConstraint(
            "committed_weight_after >= 0", name="ck_delivery_scope_event_committed_weight_after"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["delivery_tasks.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_delivery_scope_events_project_created",
        "delivery_scope_events",
        ["project_id", "created_at", "id"],
    )
    op.create_index("ix_delivery_scope_events_task", "delivery_scope_events", ["task_id"])

    op.create_table(
        "delivery_repo_links",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("provider_repo_id", sa.String(64), nullable=False),
        sa.Column("provider_repo_name", sa.String(200), nullable=True),
        sa.Column("reserved_by_user_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_REPO_PROVIDERS, name="ck_delivery_repo_link_provider"),
        sa.CheckConstraint("version >= 1", name="ck_delivery_repo_link_version"),
        sa.CheckConstraint(
            "length(trim(provider_repo_id)) > 0", name="ck_delivery_repo_link_id_nonblank"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reserved_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", name="uq_delivery_repo_link_project"),
        sa.UniqueConstraint(
            "provider", "provider_repo_id", name="uq_delivery_repo_link_provider_repo"
        ),
    )

    op.create_table(
        "platform_idempotency_keys",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("route", sa.String(200), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column("response_body_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(trim(key)) > 0", name="ck_platform_idempotency_key_nonblank"),
        sa.CheckConstraint(
            "response_status >= 100 and response_status <= 599",
            name="ck_platform_idempotency_response_status",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "key", name="uq_platform_idempotency_user_key"),
    )
    op.create_index(
        "ix_platform_idempotency_created_at", "platform_idempotency_keys", ["created_at"]
    )

    # The audit extension comes last: fk_audit_logs_project_id references
    # delivery_projects, which has to exist first. Pure ADD COLUMNs — existing
    # audit rows are neither rewritten nor revalidated.
    for column, fk_name, referred in _AUDIT_COLUMNS:
        op.add_column("audit_logs", sa.Column(column, sa.Integer(), nullable=True))
        op.create_foreign_key(
            fk_name, "audit_logs", referred, [column], ["id"], ondelete="SET NULL"
        )
    op.create_index(
        "ix_audit_logs_project_created", "audit_logs", ["project_id", "created_at", "id"]
    )


def downgrade() -> None:
    # Unwind the audit extension first, in the reverse order: the index depends
    # on project_id, and project_id's FK depends on delivery_projects, which the
    # table drops below remove. Existing audit rows survive untouched — only the
    # two added columns go.
    op.drop_index("ix_audit_logs_project_created", table_name="audit_logs")
    for column, fk_name, _referred in reversed(_AUDIT_COLUMNS):
        op.drop_constraint(fk_name, "audit_logs", type_="foreignkey")
        op.drop_column("audit_logs", column)

    # Then children before parents, so no drop trips a surviving reference.
    op.drop_table("platform_idempotency_keys")
    op.drop_table("delivery_repo_links")
    op.drop_table("delivery_scope_events")
    op.drop_table("delivery_scope_baselines")
    op.drop_table("delivery_tasks")
    op.drop_table("delivery_milestones")
    op.drop_table("delivery_project_members")
    op.drop_table("delivery_projects")
