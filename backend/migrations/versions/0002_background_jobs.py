"""Durable background jobs with leases and active-job deduplication."""
from alembic import op
import sqlalchemy as sa

revision = "0002_background_jobs"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "background_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_type", sa.String(64), nullable=False),
        sa.Column("dedup_key", sa.String(160), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.String(120), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("result_run_id", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status in ('pending', 'running', 'succeeded', 'failed')", name="ck_background_job_status"),
        sa.CheckConstraint("attempts >= 0", name="ck_background_job_attempts"),
        sa.CheckConstraint("max_attempts >= 1", name="ck_background_job_max_attempts"),
        sa.ForeignKeyConstraint(["result_run_id"], ["sheet_sync_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_background_jobs_status_run_after", "background_jobs", ["status", "run_after"])
    op.create_index("ix_background_jobs_lease_expires_at", "background_jobs", ["lease_expires_at"])
    predicate = sa.text("dedup_key IS NOT NULL AND status IN ('pending', 'running')")
    op.create_index(
        "uq_background_jobs_active_dedup", "background_jobs", ["job_type", "dedup_key"],
        unique=True, sqlite_where=predicate, postgresql_where=predicate,
    )


def downgrade() -> None:
    op.drop_table("background_jobs")
