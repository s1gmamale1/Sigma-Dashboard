"""W6 documents: one mutable table, three append-only ones, and the triggers that say so.

Four new tables and nothing else — no column is added to, and no constraint is altered
on, anything an earlier revision built — so the upgrade cannot rewrite or revalidate an
existing delivery row and the downgrade is a plain drop of what this revision made.

Every foreign key here is ``ON DELETE RESTRICT``, including the two that point at
``delivery_projects``, where the rest of the delivery schema cascades. That is a
consequence of the triggers rather than a preference: a cascade *is* a DELETE, which the
append-only triggers abort, so a cascade would only turn a clean referential refusal into
a trigger abort halfway through someone else's statement.

**The triggers are the point of this revision.** Code-only enforcement is not acceptable
(plan §3.4), so ``UPDATE`` and ``DELETE`` are refused by the database:

* ``delivery_document_revisions``, ``delivery_document_revision_contents`` and
  ``delivery_document_approvals`` share one PL/pgSQL function, which builds its message
  out of ``TG_TABLE_NAME`` and ``TG_OP`` so three tables and two operations need one
  definition and still name themselves accurately;
* all four tables carry a ``BEFORE TRUNCATE ... FOR EACH STATEMENT`` trigger, because
  ``TRUNCATE`` empties a table without firing a single row trigger and would otherwise
  walk straight past everything else here;
* ``delivery_documents`` is restricted rather than frozen: its ``BEFORE UPDATE`` function
  allows ``version``, ``title``, ``archived_at`` and ``updated_at`` and refuses any change
  to ``id``, ``project_id``, ``created_by_user_id`` or ``created_at`` (``IS DISTINCT
  FROM``, so the comparison stays NULL-safe if one of them ever becomes nullable), and its
  ``BEFORE DELETE`` function refuses every row.

The wordings below are repeated from ``backend/app/models.py``, which carries the SQLite
half of the same guarantees (SQLite gets its schema from ``Base.metadata.create_all``, not
from Alembic). They are repeated rather than imported for the reason ``0004`` repeats its
CHECK expressions: a migration that imports the application's models stops describing the
schema as of this revision. ``backend/tests/test_w6_documents_schema.py`` asserts the two
halves agree, which is what keeps the duplication honest.

Nothing here reads from the database, so ``alembic upgrade 0007 --sql`` emits the whole
revision as a static script, as does the downgrade.

Like every other revision here this runs on PostgreSQL only
(``backend/migrations/env.py`` refuses any other URL).
"""
import sqlalchemy as sa
from alembic import op

revision = "0007_delivery_documents"
down_revision = "0006_audit_log_widths"
branch_labels = None
depends_on = None

# Rendered exactly as backend/app/models.py renders them, so a CHECK cannot mean one thing
# in Python and another in the database.
_CONTENT_TYPES = (
    "content_type in ('text/plain', 'text/markdown', 'application/pdf', 'image/png')"
)
_DECISIONS = "decision in ('approved', 'rejected')"

#: The three append-only tables, in dependency order — which is also the order
#: ``upgrade()`` creates them in and the reverse of the order ``downgrade()`` drops them.
_APPEND_ONLY_TABLES = (
    "delivery_document_revisions",
    "delivery_document_revision_contents",
    "delivery_document_approvals",
)

#: Columns a ``delivery_documents`` UPDATE may not touch.
_IMMUTABLE_DOCUMENT_COLUMNS = ("id", "project_id", "created_by_user_id", "created_at")

#: All four tables, parents before children — the order ``upgrade()`` creates
#: them in. Only the TRUNCATE guard covers all four: ``delivery_documents`` is
#: restricted rather than append-only, but it is no more truncatable for that.
_DOCUMENT_TABLES = ("delivery_documents", *_APPEND_ONLY_TABLES)

# The three messages, worded exactly as `backend/app/models.py` words them for SQLite.
_APPEND_ONLY_MESSAGE = "% is append-only: % is refused"
_DOCUMENT_UPDATE_MESSAGE = (
    "delivery_documents allows changes to version, title, archived_at and updated_at only"
)
_DOCUMENT_DELETE_MESSAGE = "delivery_documents rows are never deleted"
#: ``DELETE`` is not the only way to empty a table: ``TRUNCATE`` removes every
#: row without firing a row trigger at all, so the append-only guarantee needs
#: its own statement-level refusal. Worded from ``TG_TABLE_NAME`` like the
#: append-only one, and repeated in ``backend/app/models.py`` for the same
#: reason the other three are — ``_pg_helper`` reads the trigger name from there.
_TRUNCATE_MESSAGE = "% is never truncated"

#: Dollar-quoting tag, namespaced to this revision like ``0006``'s.
_DOLLAR = "$sigma_0007$"

_APPEND_ONLY_FUNCTION = "delivery_document_append_only"
_DOCUMENT_UPDATE_FUNCTION = "delivery_document_update_guard"
_DOCUMENT_DELETE_FUNCTION = "delivery_document_delete_guard"
_TRUNCATE_FUNCTION = "delivery_document_truncate_guard"


def _refuse_function(name: str, body: str) -> str:
    """A ``BEFORE`` trigger function whose only job is to raise, or to allow and return."""
    return (
        f"CREATE FUNCTION {name}() RETURNS trigger AS {_DOLLAR}\n"
        "BEGIN\n"
        f"{body}\n"
        f"END{_DOLLAR} LANGUAGE plpgsql"
    )


def upgrade() -> None:
    op.create_table(
        "delivery_documents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_delivery_document_version"),
        # RESTRICT, not the CASCADE the rest of the delivery schema uses: see the
        # module docstring.
        sa.ForeignKeyConstraint(["project_id"], ["delivery_projects.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_delivery_documents_project_archived_id",
        "delivery_documents",
        ["project_id", "archived_at", "id"],
    )

    op.create_table(
        "delivery_document_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(80), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("restored_from_revision_id", sa.Integer(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision_no >= 1", name="ck_delivery_document_revision_no"),
        sa.CheckConstraint(_CONTENT_TYPES, name="ck_delivery_document_revision_content_type"),
        sa.CheckConstraint("size_bytes > 0", name="ck_delivery_document_revision_size_bytes"),
        sa.ForeignKeyConstraint(
            ["document_id"], ["delivery_documents.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["restored_from_revision_id"],
            ["delivery_document_revisions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "document_id", "revision_no", name="uq_delivery_document_revision_number"
        ),
    )
    op.create_index(
        "ix_delivery_document_revisions_document",
        "delivery_document_revisions",
        ["document_id", "revision_no"],
    )

    op.create_table(
        "delivery_document_revision_contents",
        sa.Column("revision_id", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["revision_id"], ["delivery_document_revisions.id"], ondelete="RESTRICT"
        ),
        # `revision_id` is the PK, so one content row per revision needs no extra UNIQUE.
        sa.PrimaryKeyConstraint("revision_id"),
    )

    op.create_table(
        "delivery_document_approvals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("revision_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_DECISIONS, name="ck_delivery_document_approval_decision"),
        sa.ForeignKeyConstraint(
            ["revision_id"], ["delivery_document_revisions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("revision_id", name="uq_delivery_document_approval_revision"),
    )
    op.create_index(
        "ix_delivery_document_approvals_revision_created",
        "delivery_document_approvals",
        ["revision_id", "created_at", "id"],
    )

    # One function for the three append-only tables. `TG_TABLE_NAME` and `TG_OP` are what
    # let a single definition name the table and the operation it just refused, so the
    # message a caller sees is the same sentence SQLite's six triggers spell by hand.
    op.execute(
        _refuse_function(
            _APPEND_ONLY_FUNCTION,
            f"    RAISE EXCEPTION '{_APPEND_ONLY_MESSAGE}', TG_TABLE_NAME, TG_OP;",
        )
    )
    for table in _APPEND_ONLY_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only"
            f" BEFORE UPDATE OR DELETE ON {table}"
            f" FOR EACH ROW EXECUTE FUNCTION {_APPEND_ONLY_FUNCTION}()"
        )

    # `delivery_documents` is restricted, not frozen. `IS DISTINCT FROM` keeps the
    # comparison NULL-safe: `NULL <> NULL` is NULL, and an `IF NULL THEN` does not fire.
    changed = "\n       OR ".join(
        f"NEW.{column} IS DISTINCT FROM OLD.{column}"
        for column in _IMMUTABLE_DOCUMENT_COLUMNS
    )
    op.execute(
        _refuse_function(
            _DOCUMENT_UPDATE_FUNCTION,
            f"    IF {changed} THEN\n"
            f"        RAISE EXCEPTION '{_DOCUMENT_UPDATE_MESSAGE}';\n"
            "    END IF;\n"
            # A BEFORE ... FOR EACH ROW function that returns NULL silently drops the
            # row's update, so the allowed path has to return NEW explicitly.
            "    RETURN NEW;",
        )
    )
    op.execute(
        _refuse_function(
            _DOCUMENT_DELETE_FUNCTION,
            f"    RAISE EXCEPTION '{_DOCUMENT_DELETE_MESSAGE}';",
        )
    )
    op.execute(
        "CREATE TRIGGER trg_delivery_documents_update_guard"
        " BEFORE UPDATE ON delivery_documents"
        f" FOR EACH ROW EXECUTE FUNCTION {_DOCUMENT_UPDATE_FUNCTION}()"
    )
    op.execute(
        "CREATE TRIGGER trg_delivery_documents_delete_guard"
        " BEFORE DELETE ON delivery_documents"
        f" FOR EACH ROW EXECUTE FUNCTION {_DOCUMENT_DELETE_FUNCTION}()"
    )

    # And the statement-level refusal, on all four tables. `TRUNCATE` fires no
    # row trigger, so none of the guards above sees it; `FOR EACH STATEMENT` is
    # the only form a TRUNCATE trigger takes. The refusal is unconditional and
    # covers `TRUNCATE ... CASCADE` reaching these tables from a parent as well,
    # since a cascaded truncate fires each table's own trigger.
    op.execute(
        _refuse_function(
            _TRUNCATE_FUNCTION,
            f"    RAISE EXCEPTION '{_TRUNCATE_MESSAGE}', TG_TABLE_NAME;",
        )
    )
    for table in _DOCUMENT_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_no_truncate"
            f" BEFORE TRUNCATE ON {table}"
            f" FOR EACH STATEMENT EXECUTE FUNCTION {_TRUNCATE_FUNCTION}()"
        )


def downgrade() -> None:
    # Triggers, then the functions they call, then the indexes, then the tables — the
    # exact mirror of the upgrade. The triggers and indexes would go with their tables
    # anyway; the *functions* would not, and a leftover `delivery_document_append_only`
    # is what makes a second `upgrade` fail on `CREATE FUNCTION`. Dropping everything by
    # name also keeps the downgrade readable as the reverse of the upgrade.
    for table in reversed(_DOCUMENT_TABLES):
        op.execute(f"DROP TRIGGER trg_{table}_no_truncate ON {table}")
    op.execute("DROP TRIGGER trg_delivery_documents_delete_guard ON delivery_documents")
    op.execute("DROP TRIGGER trg_delivery_documents_update_guard ON delivery_documents")
    for table in reversed(_APPEND_ONLY_TABLES):
        op.execute(f"DROP TRIGGER trg_{table}_append_only ON {table}")
    for function in (
        _TRUNCATE_FUNCTION,
        _DOCUMENT_DELETE_FUNCTION,
        _DOCUMENT_UPDATE_FUNCTION,
        _APPEND_ONLY_FUNCTION,
    ):
        op.execute(f"DROP FUNCTION {function}()")

    op.drop_index(
        "ix_delivery_document_approvals_revision_created",
        table_name="delivery_document_approvals",
    )
    op.drop_table("delivery_document_approvals")
    op.drop_table("delivery_document_revision_contents")
    op.drop_index(
        "ix_delivery_document_revisions_document", table_name="delivery_document_revisions"
    )
    op.drop_table("delivery_document_revisions")
    op.drop_index(
        "ix_delivery_documents_project_archived_id", table_name="delivery_documents"
    )
    op.drop_table("delivery_documents")
