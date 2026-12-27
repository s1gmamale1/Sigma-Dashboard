"""W5 project icons: one inline, re-encoded PNG per delivery project.

A single new table and nothing else — no column is added to, and no constraint
is altered on, anything `0003_delivery_core` built, so the upgrade cannot
rewrite or revalidate an existing delivery row and the downgrade is a plain
drop. That is deliberate: icons are decoration, and a revision that can only
add and remove one table is a revision that can be rolled back under load.

Like every other revision here this runs on PostgreSQL only
(``backend/migrations/env.py`` refuses any other URL).
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_project_icons"
down_revision = "0003_delivery_core"
branch_labels = None
depends_on = None

# Rendered exactly as backend/app/models.py renders them, so a CHECK cannot mean
# one thing in Python and another in the database. The single-value content-type
# list is ``('image/png')``, not the ``('image/png',)`` a Python tuple repr gives.
_CONTENT_TYPES = "content_type in ('image/png')"
_MAX_SIDE = 256


def upgrade() -> None:
    op.create_table(
        "delivery_project_icons",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False, server_default="image/png"),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("uploaded_by_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_CONTENT_TYPES, name="ck_delivery_project_icon_content_type"),
        sa.CheckConstraint(
            f"width >= 1 AND width <= {_MAX_SIDE}", name="ck_delivery_project_icon_width"
        ),
        sa.CheckConstraint(
            f"height >= 1 AND height <= {_MAX_SIDE}", name="ck_delivery_project_icon_height"
        ),
        sa.CheckConstraint("byte_size > 0", name="ck_delivery_project_icon_byte_size"),
        sa.CheckConstraint("version >= 1", name="ck_delivery_project_icon_version"),
        sa.CheckConstraint(
            "length(sha256) = 64", name="ck_delivery_project_icon_sha256_length"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", name="uq_delivery_project_icon_project"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_delivery_project_icons_uploaded_by", "delivery_project_icons", ["uploaded_by_user_id"]
    )


def downgrade() -> None:
    # The index goes with the table; dropping it explicitly first keeps the
    # downgrade readable as the exact mirror of the upgrade.
    op.drop_index("ix_delivery_project_icons_uploaded_by", table_name="delivery_project_icons")
    op.drop_table("delivery_project_icons")
