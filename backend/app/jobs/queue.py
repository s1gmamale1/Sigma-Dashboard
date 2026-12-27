"""Transactional queue primitives. Callers commit; no helper commits unrelated work.

Claims must be committed before starting external work. Workers need distinct IDs
for each process lifetime. Delivery is at least once: an expired lease can be
reclaimed, and completion/failure is fenced by owner and lease expiry. Work that
can outlive its lease renews it (:func:`renew_lease`) instead of claiming a lease
sized for its worst case.

Every fence is a conditional UPDATE on the job row, never a read followed by a
write: the UPDATE matches owner plus unexpired lease and holds the row lock until
the caller commits, so whatever else that transaction wrote lands only while the
lease is still this worker's.

The clock a fence compares against is read *after* the row lock is held
(:func:`_lock_job_row`), never before. Reading it first and then blocking — on a
pool checkout, or on another transaction's lock — is how an expired lease gets
resurrected: the UPDATE eventually runs, but against a ``now`` from before the
expiry it is supposed to detect.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import utc_now
from ..models import BackgroundJob


class LeaseLostError(ValueError):
    """The job is no longer running under this worker's unexpired lease."""


def enqueue_job(
    db: Session, *, job_type: str, dedup_key: str | None = None,
    payload: dict | None = None, run_after: datetime | None = None, max_attempts: int = 5,
) -> tuple[BackgroundJob, bool]:
    active = select(BackgroundJob).where(
        BackgroundJob.job_type == job_type, BackgroundJob.dedup_key == dedup_key,
        BackgroundJob.status.in_(("pending", "running")),
    ).execution_options(populate_existing=True)
    if dedup_key is not None:
        existing = db.scalar(active)
        if existing is not None:
            return existing, False
    job = BackgroundJob(
        job_type=job_type, dedup_key=dedup_key, payload_json=json.dumps(payload or {}),
        run_after=run_after or utc_now(), max_attempts=max_attempts,
    )
    if db.get_bind().dialect.name == "sqlite":
        # sqlite3's legacy transaction mode does not BEGIN for SELECT/SAVEPOINT.
        # Ensure releasing this savepoint cannot commit the caller's outer work.
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN")
    try:
        # Roll back only the insert on a concurrent unique-index conflict.
        with db.begin_nested():
            db.add(job)
            db.flush()
    except IntegrityError:
        if dedup_key is not None:
            existing = db.scalar(active)
            if existing is not None:
                return existing, False
        raise
    return job, True


def _eligible(now: datetime):
    return or_(
        and_(BackgroundJob.status == "pending", BackgroundJob.run_after <= now),
        and_(BackgroundJob.status == "running", BackgroundJob.lease_expires_at <= now),
    )


def _updated(db: Session, statement) -> BackgroundJob | None:
    return db.scalar(statement.returning(BackgroundJob).execution_options(
        synchronize_session=False, populate_existing=True,
    ))


def claim_next_job(
    db: Session, *, worker_id: str, job_types: list[str] | None = None,
    lease_seconds: float = 300, now: datetime | None = None,
) -> BackgroundJob | None:
    if not worker_id or len(worker_id) > 120 or lease_seconds <= 0:
        raise ValueError("A worker ID (1–120 characters) and positive lease are required")
    now = now or utc_now()
    eligible = _eligible(now)
    candidate = select(BackgroundJob.id).where(eligible)
    if job_types is not None:
        candidate = candidate.where(BackgroundJob.job_type.in_(job_types))
    candidate = candidate.order_by(BackgroundJob.created_at, BackgroundJob.id).limit(1)
    if db.get_bind().dialect.name == "postgresql":
        candidate = candidate.with_for_update(skip_locked=True)
    # SQLite chooses and conditionally updates in ONE statement, under its write
    # lock. No read-then-write window; PostgreSQL skips rows held by other workers.
    while True:
        job = _updated(db, update(BackgroundJob).where(
            BackgroundJob.id == candidate.scalar_subquery(), eligible,
        ).values(
            status="running", attempts=BackgroundJob.attempts + 1,
            lease_owner=worker_id, lease_expires_at=now + timedelta(seconds=lease_seconds),
            started_at=now, finished_at=None,
        ))
        if job is None:
            return None
        if job.attempts <= job.max_attempts:
            return job
        # A crash on the final attempt must not allow endless stale-lease retries.
        _updated(db, update(BackgroundJob).where(BackgroundJob.id == job.id).values(
            status="failed", attempts=job.max_attempts, lease_owner=None,
            lease_expires_at=None, finished_at=now, last_error="Final attempt lease expired",
        ))


def _owned(job_id: int, worker_id: str, now: datetime):
    return and_(
        BackgroundJob.id == job_id, BackgroundJob.status == "running",
        BackgroundJob.lease_owner == worker_id, BackgroundJob.lease_expires_at > now,
    )


def _lock_job_row(db: Session, job_id: int) -> None:
    """Take this transaction's write lock on the job row, before the clock is read.

    Every wait a fence can hit happens here: checking a connection out of the
    pool, and acquiring the lock itself. Once this returns, the row cannot change
    until the caller commits, so a ``now`` read next is still accurate when the
    conditional UPDATE runs — whereas a ``now`` read first and then blocked for a
    lease-length can say "unexpired" about a lease that expired while waiting.

    An expired-lease *claim* needs none of this: a stale ``now`` there only makes
    ``_eligible`` stricter, so it under-claims rather than over-claims.
    """
    dialect = db.get_bind().dialect.name
    connection = db.connection()  # The pool checkout, where a wait can start.
    if dialect == "postgresql":
        db.execute(select(BackgroundJob.id).where(BackgroundJob.id == job_id).with_for_update())
    elif dialect == "sqlite":
        # Session autobegin does not imply sqlite3 has begun a real transaction.
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            # Upgrade a deferred transaction without discarding caller work.
            # This also safely retains an existing write lock; no rows change.
            connection.exec_driver_sql("UPDATE background_jobs SET id = id WHERE 0")


def renew_lease(
    db: Session, job_id: int, *, worker_id: str, lease_seconds: float = 300,
    now: datetime | None = None,
) -> BackgroundJob:
    """Extend a still-valid lease, for its current owner only.

    One conditional UPDATE under the same ownership predicate the terminal
    operations use, so a worker whose lease already expired or was taken over
    cannot resurrect its claim — it is told the lease is gone instead. Long work
    renews instead of claiming a lease long enough to cover its worst case.

    This is the fence most exposed to a stale clock, because a heartbeat renews
    from another thread and can be made to wait arbitrarily long for a connection
    or for the import's own lock. Hence :func:`_lock_job_row` first, and the
    clock only once nothing can block any more.
    """
    if lease_seconds <= 0:
        raise ValueError("A positive lease is required")
    _lock_job_row(db, job_id)
    now = now or utc_now()
    job = _updated(db, update(BackgroundJob).where(_owned(job_id, worker_id, now)).values(
        lease_expires_at=now + timedelta(seconds=lease_seconds),
    ))
    if job is None:
        raise LeaseLostError(f"Lease lost for job {job_id}")
    return job


def complete_job(
    db: Session, job_id: int, *, worker_id: str, result_run_id: int | None = None,
    now: datetime | None = None,
) -> BackgroundJob:
    _lock_job_row(db, job_id)
    now = now or utc_now()
    job = _updated(db, update(BackgroundJob).where(_owned(job_id, worker_id, now)).values(
        status="succeeded", lease_owner=None, lease_expires_at=None, finished_at=now,
        result_run_id=result_run_id, last_error=None,
    ))
    if job is None:
        raise LeaseLostError(f"Lease lost for job {job_id}")
    return job


def fail_job(
    db: Session, job_id: int, *, worker_id: str, error_message: str,
    base_backoff_seconds: float = 60.0, max_backoff_multiplier: int = 8,
    now: datetime | None = None, result_run_id: int | None = None,
) -> BackgroundJob:
    if base_backoff_seconds < 0 or max_backoff_multiplier < 1:
        raise ValueError("Backoff must be nonnegative with a multiplier of at least one")
    _lock_job_row(db, job_id)
    now = now or utc_now()
    owned = _owned(job_id, worker_id, now)
    job = db.scalar(select(BackgroundJob).where(owned).execution_options(populate_existing=True))
    if job is None:
        raise LeaseLostError(f"Lease lost for job {job_id}")
    retry = job.attempts < job.max_attempts
    delay = base_backoff_seconds * min(2 ** min(max(0, job.attempts - 1), 3), max_backoff_multiplier)
    values = dict(
        status="pending" if retry else "failed", lease_owner=None, lease_expires_at=None,
        last_error=error_message, finished_at=None if retry else now,
        run_after=now + timedelta(seconds=delay) if retry else job.run_after,
    )
    if result_run_id is not None:
        values["result_run_id"] = result_run_id
    # Recheck ownership atomically; the preceding SELECT alone is not a fence.
    result = _updated(db, update(BackgroundJob).where(
        owned, BackgroundJob.attempts == job.attempts,
    ).values(**values))
    if result is None:
        raise LeaseLostError(f"Lease lost for job {job_id}")
    return result
