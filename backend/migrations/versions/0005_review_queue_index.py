"""W5 reviews queue: two partial indexes for the cross-project review page.

One index serves the page's order (`submitted_at, id`); the second serves the same
page under its `submitted_by_user_id` filter, which without it is a filter applied
while walking the first index rather than a lookup. The measurement that chose this
pair — and rejected a third on `(project_id, submitted_at, id)` — is
`receipts/w5-combined/review-index-plans.md`.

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
_REVIEW_QUEUE_SUBMITTER = "ix_delivery_tasks_review_queue_submitter"
_WHERE = "status = 'in_review'"


def upgrade() -> None:
    op.create_index(
        _REVIEW_QUEUE,
        "delivery_tasks",
        ["submitted_at", "id"],
        postgresql_where=sa.text(_WHERE),
    )
    op.create_index(
        _REVIEW_QUEUE_SUBMITTER,
        "delivery_tasks",
        ["submitted_by_user_id", "submitted_at", "id"],
        postgresql_where=sa.text(_WHERE),
    )


def downgrade() -> None:
    op.drop_index(_REVIEW_QUEUE_SUBMITTER, table_name="delivery_tasks")
    op.drop_index(_REVIEW_QUEUE, table_name="delivery_tasks")
