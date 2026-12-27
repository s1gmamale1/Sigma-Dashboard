"""W5 reviews queue: one partial index for the cross-project review page.

Index-only, so the upgrade cannot rewrite or revalidate a delivery row and the
downgrade is a plain drop. The predicate is the literal the route filters on
(`status = 'in_review'`), rendered exactly as `backend/app/models.py` renders it
so the index cannot mean one thing in Python and another in the database.

Like every other revision here this runs on PostgreSQL only
(``backend/migrations/env.py`` refuses any other URL).
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_review_queue_index"
down_revision = "0004_project_icons"
branch_labels = None
depends_on = None

_REVIEW_QUEUE = "ix_delivery_tasks_review_queue"
_WHERE = "status = 'in_review'"


def upgrade() -> None:
    op.create_index(
        _REVIEW_QUEUE,
        "delivery_tasks",
        ["submitted_at", "id"],
        postgresql_where=sa.text(_WHERE),
    )


def downgrade() -> None:
    op.drop_index(_REVIEW_QUEUE, table_name="delivery_tasks")
