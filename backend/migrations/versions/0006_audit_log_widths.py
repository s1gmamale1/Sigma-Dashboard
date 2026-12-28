"""Widen `audit_logs.actor` and `audit_logs.resource` so a long username can be audited.

`UserCreate.username` allows 120 characters and the `/users` writes record the actor as
that username and the resource as ``"user:" + username``, while the columns were
``varchar(80)`` and ``varchar(120)``. On PostgreSQL the overflow raised
``StringDataRightTruncation`` — a ``DataError``, not an ``IntegrityError``, so no handler
classified it and `POST /api/v1/users` answered a bare 500 for any username of 116
characters or more. The new widths are exactly what those two values need: 120 for the
username, 125 for ``"user:"`` plus a 120-character username.

Widening a ``varchar`` is a catalogue-only change on PostgreSQL: no rewrite, no
revalidation, and every stored value stays byte-identical.

The downgrade narrows them back, and **refuses rather than truncates**: a value that no
longer fits the old width would be silently cut by the ``USING`` cast PostgreSQL needs, so
each column is measured first and a single ``RuntimeError`` names both breaches with the
longest value's length. Nothing is altered when it refuses.

Like every other revision here this runs on PostgreSQL only
(``backend/migrations/env.py`` refuses any other URL).
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_audit_log_widths"
down_revision = "0005_review_queue_index"
branch_labels = None
depends_on = None

_TABLE = "audit_logs"
#: column -> (new width, the width `0001_baseline` created it with).
_WIDTHS: dict[str, tuple[int, int]] = {
    "actor": (120, 80),
    "resource": (125, 120),
}


def _alter(column: str, length: int) -> None:
    op.alter_column(
        _TABLE,
        column,
        existing_type=sa.String(),
        type_=sa.String(length=length),
        existing_nullable=False,
    )


def upgrade() -> None:
    for column, (new_width, _) in _WIDTHS.items():
        _alter(column, new_width)


def downgrade() -> None:
    connection = op.get_bind()
    breaches = []
    for column, (_, old_width) in _WIDTHS.items():
        longest = connection.execute(
            # Both names are module constants above, never request input.
            sa.text(f"SELECT coalesce(max(length({column})), 0) FROM {_TABLE}")
        ).scalar_one()
        if longest > old_width:
            breaches.append(
                f"{_TABLE}.{column}: longest stored value is {longest} characters,"
                f" which does not fit varchar({old_width})"
            )
    if breaches:
        # Every breach at once, and nothing altered: a downgrade that narrowed one column
        # and then refused on the next would leave the schema between two revisions.
        raise RuntimeError(
            "Refusing to narrow audit_logs without truncating stored audit entries. "
            + "; ".join(breaches)
        )
    for column, (_, old_width) in _WIDTHS.items():
        _alter(column, old_width)
