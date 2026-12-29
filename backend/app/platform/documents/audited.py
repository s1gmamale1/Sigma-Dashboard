"""The audited-read protocol (§7): a read that records a *prepared response*.

Downloads and exports are the only reads in the platform that write an audit row, so
the ordering is spelled out once here and both routes call it:

1. open a **snapshot read transaction** — PostgreSQL `SET TRANSACTION ISOLATION LEVEL
   REPEATABLE READ`, SQLite an explicit `BEGIN`, because `db.py` sets no
   `isolation_level` override and pysqlite's legacy mode does **not** start a driver
   transaction on a `SELECT`;
2. **re-resolve authorization from fresh database rows** — `expire_all()` and
   `populate_existing=True`. `SessionLocal` uses `expire_on_commit=False`, so a cached
   ORM object would satisfy the recheck with pre-revocation state; **no cached object
   may be used**;
3. assemble the whole response **before any header is sent**;
4. write the audit row **in its own short write transaction**, on SQLite taking the
   write lock as that transaction's *first* statement (`BEGIN IMMEDIATE`, the
   `jobs/queue.py:_lock_job_row` pattern) and never as an upgrade from the read;
5. if that write still fails, answer **503 `WRITE_CONFLICT_RETRY`** with
   `Retry-After: 1` and **send nothing**.

**Failures are not audited as events.** A refused or failed read writes no row, so the
audit table cannot be grown by somebody who cannot read anything.
"""

from __future__ import annotations

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ...auth import RequestCredential, recheck_credential
from ...models import DeliveryProject, User
from ...permissions import can_access_area
from ..delivery.concurrency import (
    DELIVERY_AREA,
    audit,
    is_write_contention,
    not_found,
    project_authority,
)
from . import limits


def begin_snapshot(db: Session) -> None:
    """Step 1. Idempotent from the caller's point of view: any open read is ended first.

    PostgreSQL needs the `SET` to be the first statement of its transaction, which it is
    because `rollback()` closed the previous one. SQLite needs a real driver transaction
    rather than SQLAlchemy's implicit one, which pysqlite does not start for a `SELECT`.
    """
    db.rollback()
    connection = db.connection()
    dialect = connection.dialect.name
    if dialect == "postgresql":
        connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    elif dialect == "sqlite" and not snapshot_open(db):
        connection.exec_driver_sql("BEGIN")


def snapshot_open(db: Session) -> bool:
    """Is a real **driver** transaction open on this session's connection?

    Exposed so the gate can assert the SQLite snapshot of step 1 exists rather than
    assuming it: SQLAlchemy's own "BEGIN (implicit)" is a no-op for pysqlite, so the
    only honest check is the driver's own flag.
    """
    connection = db.connection()
    driver_connection = connection.connection.driver_connection
    return bool(getattr(driver_connection, "in_transaction", False))


def authorize_fresh(
    db: Session,
    *,
    credential: RequestCredential,
    actor_id: int,
    project_id: int,
) -> tuple[User, DeliveryProject, str]:
    """Step 2. The same authorization a write re-resolves under its locks, from fresh rows.

    Deliberately *not* `authorize_attempt`: that function takes the route's own
    `route_authorize` callback and the write's `require_authority`, and a read has
    neither — every document read is "authority is not `none`" (§6). What it does share
    is the discipline: the credential is rechecked, the account must still exist and be
    active, its *live* role must still satisfy the area, and the project authority is
    re-resolved from the membership row. Any refusal is the generic 404, except the
    credential's own 401.
    """
    db.expire_all()
    recheck_credential(db, credential)
    actor = db.get(User, actor_id, populate_existing=True)
    if actor is None or not actor.active:
        raise not_found()
    if not can_access_area(actor.role, DELIVERY_AREA, write=False):
        raise not_found()
    project = db.get(DeliveryProject, project_id, populate_existing=True)
    if project is None:
        raise not_found()
    authority = project_authority(db, actor, project)
    if authority == "none":
        raise not_found()
    return actor, project, authority


def _take_write_lock(db: Session) -> None:
    """The audit transaction's **first** statement on SQLite, never an upgrade.

    A lock taken after a read cannot make the read true again, and on SQLite a lock
    *upgrade* `SQLITE_BUSY`s instead of queueing. PostgreSQL needs nothing here: the
    insert takes its own row lock and there is no engine-wide writer.
    """
    connection = db.connection()
    if connection.dialect.name != "sqlite":
        return
    if not snapshot_open(db):
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:  # pragma: no cover - the caller always commits the snapshot first
        connection.exec_driver_sql("UPDATE audit_logs SET id = id WHERE 0")


def record_read(
    db: Session,
    actor: User,
    *,
    action: str,
    resource: str,
    detail: dict,
    project_id: int,
) -> None:
    """Steps 4-5. One audit row, in its own transaction, or 503 and nothing is sent.

    The snapshot is committed first — read-only, so the commit releases it without
    writing anything — and only then is the write lock taken, as the first statement of
    a fresh transaction.

    `actor` is passed as the ORM row rather than as `(id, username)` so this writes the
    same row `concurrency.audit` writes everywhere else. One consequence is deliberate:
    a session that expires on commit re-reads the account here, so an account deleted in
    the window between the snapshot and the audit write raises, lands in the handler
    below, and the read answers **503 with nothing sent** — which is the right answer for
    "this read cannot be recorded", not a silent success.
    """
    db.commit()
    for attempt in range(1, limits.AUDIT_WRITE_ATTEMPTS + 1):
        try:
            _take_write_lock(db)
            audit(db, actor, action, resource, detail, project_id=project_id)
            db.commit()
            return
        except OperationalError as exc:
            db.rollback()
            if not is_write_contention(exc) or attempt == limits.AUDIT_WRITE_ATTEMPTS:
                raise limits.audit_write_failed() from exc
        except Exception as exc:  # noqa: BLE001 - every audit failure is the same answer
            db.rollback()
            raise limits.audit_write_failed() from exc
    raise limits.audit_write_failed()  # pragma: no cover - the loop always returns or raises


__all__ = ["authorize_fresh", "begin_snapshot", "record_read", "snapshot_open"]
