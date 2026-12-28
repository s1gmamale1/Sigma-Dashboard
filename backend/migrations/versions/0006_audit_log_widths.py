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

The downgrade narrows them back, and **refuses rather than truncates**. Narrowing with no
``USING`` clause is an *assignment* cast: PostgreSQL raises
``StringDataRightTruncation`` for a value whose excess is any ordinary character, but
silently discards excess **trailing spaces** — so ``'x' * 80 || ' '`` would come through
the ALTER as ``'x' * 80``, one character shorter, with no error anywhere. Each column is
therefore measured first and a single ``RuntimeError`` names both breaches with the longest
value's length, and nothing is altered when it refuses.

A measurement is only true while nobody can write, so the downgrade takes
``LOCK TABLE audit_logs IN ACCESS EXCLUSIVE MODE`` **before either scan**, in the same
transaction as both ALTERs (Alembic runs a migration in one transaction). Without it a
concurrent insert landing between the scan and the ALTER is exactly the trailing-space case
above: the scan never sees the row, and the ALTER silently shortens it. The ALTERs take
that same lock anyway, so this only moves the moment it is acquired — it adds no new
blocking beyond the length scans themselves.

Under ``--sql`` (``context.is_offline_mode()``) there is no connection to measure from, so
the downgrade emits the same three steps as one static script instead: the ``LOCK TABLE``,
a PL/pgSQL ``DO`` block that runs both scans and ``RAISE EXCEPTION``s with the same
wording, and then the two ALTERs, which the raise aborts the transaction before reaching.
The online path is unchanged.

Like every other revision here this runs on PostgreSQL only
(``backend/migrations/env.py`` refuses any other URL).
"""
from alembic import context, op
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


def _breach(column: str, longest: object, old_width: int) -> str:
    """One refusal line. `longest` is a number online and a `format()` placeholder offline."""
    return (
        f"{_TABLE}.{column} holds a value of {longest} characters,"
        f" which does not fit varchar({old_width})"
    )


#: Shared by both refusals so the online `RuntimeError` and the offline `RAISE EXCEPTION`
#: cannot drift in wording — the operator reading a `--sql` failure and the one reading a
#: live one are looking at the same sentence.
_REFUSAL = f"Cannot narrow {_TABLE}: stored audit entries would be truncated. "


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


_DOLLAR = "$sigma_0006$"


def _offline_downgrade() -> None:
    """The same guard as a static script: lock, then a DO block that refuses, then narrow.

    A ``--sql`` run has no connection to read a `max(length(...))` from, so the online
    path's measure-then-decide shape cannot be expressed in Python here — it has to be
    handed to the server as one statement that measures *and* decides. A PL/pgSQL ``DO``
    block does exactly that: it runs both scans, collects the same breach lines and
    ``RAISE EXCEPTION`` aborts the migration's transaction before either ALTER is
    reached, so nothing is narrowed and nothing is truncated.

    The ordering is the whole guarantee and is asserted by a test:

    1. ``LOCK TABLE ... IN ACCESS EXCLUSIVE MODE`` — before the scans, for the reason in
       the module docstring: a length measured while another session can still insert is
       not a measurement, and the trailing-space case is silent.
    2. the ``DO`` block — both scans and the refusal.
    3. the two ALTERs — reached only if the block did not raise.
    """
    op.execute(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE")
    checks = []
    for column, (_, old_width) in _WIDTHS.items():
        # Both the column name and the width are module constants above, never input.
        checks.append(
            f"    SELECT coalesce(max(length({column})), 0) INTO longest FROM {_TABLE};\n"
            f"    IF longest > {old_width} THEN\n"
            f"        breaches := breaches || format("
            f"'{_breach(column, '%s', old_width)}', longest);\n"
            f"    END IF;"
        )
    op.execute(
        f"DO {_DOLLAR}\n"
        "DECLARE\n"
        "    longest integer;\n"
        "    breaches text[] := ARRAY[]::text[];\n"
        "BEGIN\n"
        + "\n".join(checks)
        + "\n"
        # Every breach at once, as online: a downgrade that named one column and hid the
        # other would send the operator round the loop twice.
        "    IF array_length(breaches, 1) IS NOT NULL THEN\n"
        f"        RAISE EXCEPTION '{_REFUSAL}%', array_to_string(breaches, '; ');\n"
        "    END IF;\n"
        f"END{_DOLLAR}"
    )
    for column, (_, old_width) in _WIDTHS.items():
        _alter(column, old_width)


def downgrade() -> None:
    if context.is_offline_mode():
        # `--sql`: emit the guard instead of running it. The online path below is
        # unchanged and is still what a real downgrade takes.
        _offline_downgrade()
        return
    connection = op.get_bind()
    # Before either scan, and held to the end of the migration's transaction: a length
    # measured while another session can still insert is not a measurement. ACCESS
    # EXCLUSIVE is what the ALTERs below take regardless, so this only moves when it is
    # acquired, and it conflicts with every writer including a plain INSERT.
    connection.execute(sa.text(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE"))
    breaches = []
    for column, (_, old_width) in _WIDTHS.items():
        longest = connection.execute(
            # Both names are module constants above, never request input.
            sa.text(f"SELECT coalesce(max(length({column})), 0) FROM {_TABLE}")
        ).scalar_one()
        if longest > old_width:
            breaches.append(_breach(column, longest, old_width))
    if breaches:
        # Every breach at once, and nothing altered: a downgrade that narrowed one column
        # and then refused on the next would leave the schema between two revisions.
        raise RuntimeError(_REFUSAL + "; ".join(breaches))
    for column, (_, old_width) in _WIDTHS.items():
        _alter(column, old_width)
