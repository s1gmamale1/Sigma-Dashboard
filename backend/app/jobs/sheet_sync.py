"""Attendance import execution and a restart-safe periodic scheduler."""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import SingletonThreadPool, StaticPool

from .. import db as app_db
from ..attendance_sheet import import_attendance_sheet
from ..config import Settings
from ..db import utc_now
from ..models import BackgroundJob, SheetSyncRun
from ..redaction import UNEXPECTED, controlled_failure
from .queue import LeaseLostError, claim_next_job, complete_job, enqueue_job, fail_job, renew_lease

JOB_TYPE_ATTENDANCE_IMPORT = "attendance_sheet_import"
PERIODIC_DEDUP_KEY = "periodic-attendance-import"
# Fixed signed bigint, shared by every scheduler and periodic completion transaction.
PERIODIC_LOCK_KEY = 0x5349474D4153594E
#: Poll interval when there is nothing due, and the first delay after a loop error.
POLL_SECONDS = 5.0
#: Ceiling for the consecutive-error backoff: a long DB outage polls once a
#: minute instead of twelve times, and recovery is still noticed within a minute.
MAX_POLL_BACKOFF_SECONDS = 60.0
logger = logging.getLogger("uvicorn.error")


def _lock_periodic(db: Session) -> None:
    """Serialize terminal history + enqueue with completion until commit/rollback."""
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PERIODIC_LOCK_KEY})
    elif dialect == "sqlite":
        connection = db.connection()
        # Session autobegin does not imply sqlite3 has begun a real transaction.
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            # Upgrade a deferred transaction without discarding caller work.
            # This also safely retains an existing write lock; no rows change.
            connection.exec_driver_sql("UPDATE background_jobs SET id = id WHERE 0")


def enqueue_attendance_import(
    db: Session, *, dedup_key: str | None = PERIODIC_DEDUP_KEY,
    run_after: datetime | None = None,
) -> tuple[BackgroundJob, bool]:
    return enqueue_job(db, job_type=JOB_TYPE_ATTENDANCE_IMPORT, dedup_key=dedup_key, run_after=run_after)


@contextmanager
def lease_heartbeat(
    engine: Engine, *, job_id: int, worker_id: str, lease_seconds: float,
    interval: float | None = None, join_seconds: float = 30.0,
) -> Iterator[list[int]]:
    """Renew this worker's lease on its own session while its import runs.

    Its own session because the worker's session is mid-import: a renewal there
    would either join the import's transaction (and commit nothing until the
    import does, which is far too late) or break it. The thread sleeps on an
    Event rather than ``time.sleep`` so exiting the block stops it at once
    instead of after the current interval, and it stops for good the moment the
    lease is gone — a worker that was taken over must never re-extend its claim.

    Yields one entry per committed renewal, which is what makes a thread whose
    whole job is a side effect observable without waiting out a real lease.
    """
    renewals: list[int] = []
    if isinstance(engine.pool, (SingletonThreadPool, StaticPool)):
        # "Its own session" is only true if the pool gives it its own connection.
        # These two hand every session the same one, so the renewal would run
        # inside the import's open transaction from another thread. Not renewing
        # only risks a reclaim; writing there would corrupt the import itself.
        logger.warning("attendance sheet lease renewal needs a pool that is not shared; skipped")
        yield renewals
        return
    stop = threading.Event()
    period = interval if interval is not None else max(1.0, lease_seconds / 3.0)

    def beat() -> None:
        while not stop.wait(period):
            try:
                with Session(engine) as session:
                    renew_lease(session, job_id, worker_id=worker_id, lease_seconds=lease_seconds)
                    session.commit()
            except LeaseLostError:
                logger.warning("attendance sheet lease for job %s is gone; stopping renewal", job_id)
                return
            except Exception:  # A blip must not end the import; the next beat retries.
                logger.warning("attendance sheet lease renewal failed for job %s", job_id)
                continue
            renewals.append(job_id)

    thread = threading.Thread(target=beat, name=f"sheet-sync-lease-{job_id}", daemon=True)
    thread.start()
    try:
        yield renewals
    finally:
        stop.set()
        thread.join(timeout=join_seconds)
        if thread.is_alive():  # pragma: no cover - only a wedged driver call gets here
            logger.warning("attendance sheet lease renewal for job %s did not stop", job_id)


def _lease_heartbeat(**kwargs: object):
    """The worker's default renewal: a session of its own on the app engine.

    ``app_db.engine`` is read here rather than captured, so a test (or anything
    else) that repoints the module-level engine is honoured.
    """
    return lease_heartbeat(app_db.engine, **kwargs)  # type: ignore[arg-type]


def process_next_sheet_sync_job(
    db: Session, settings: Settings, *, worker_id: str,
    lease_seconds: float = 300, now: datetime | None = None,
    heartbeat: Callable[..., object] | None = None,
) -> tuple[BackgroundJob, SheetSyncRun] | None:
    """Commit a claim before fetching; retain the importer's exact audit contract.

    This is at-least-once execution, not a transaction spanning Google Sheets and
    the database — the fetch cannot be rolled back. What *is* transactional is
    everything on this side of it: the importer writes the attendance rows and
    the audit row, and finishes the job, in one transaction fenced by the lease
    (see ``attendance_sheet._commit_fenced``). So a worker whose lease expired
    mid-fetch and was taken over commits nothing at all, and raises
    :class:`LeaseLostError` rather than overwriting the winner's import.

    ``heartbeat`` is a context-manager factory called with ``job_id``,
    ``worker_id`` and ``lease_seconds``; :func:`_lease_heartbeat` is the worker's
    own. Passing none simply means the lease is not renewed.
    """
    job = claim_next_job(
        db, worker_id=worker_id, job_types=[JOB_TYPE_ATTENDANCE_IMPORT],
        lease_seconds=lease_seconds, now=now,
    )
    db.commit()
    if job is None:
        return None
    job_id = job.id
    periodic = job.dedup_key == PERIODIC_DEDUP_KEY
    # Terminal retries form a new periodic job. Keep the previous series' 8x
    # delay until a success, instead of resetting a persistent outage to 1x.
    previous_failed = False
    if periodic:
        previous = db.scalar(select(BackgroundJob.status).where(
            BackgroundJob.job_type == JOB_TYPE_ATTENDANCE_IMPORT,
            BackgroundJob.dedup_key == PERIODIC_DEDUP_KEY,
            BackgroundJob.id < job_id,
            BackgroundJob.status.in_(("succeeded", "failed")),
        ).order_by(BackgroundJob.id.desc()).limit(1))
        previous_failed = previous == "failed"
    started = now or utc_now()
    finished: list[BackgroundJob] = []

    def finish(session: Session, run: SheetSyncRun) -> None:
        """The fence: prove the lease, and finish the job, before the run commits."""
        if run.status != "success":
            run.error_message = controlled_failure(run.error_message)
        if periodic:
            # Held until this transaction ends, so a scheduler reading terminal
            # history cannot miss the completion that is about to land.
            _lock_periodic(session)
        moment = now or utc_now()
        if run.status == "success":
            finished.append(complete_job(
                session, job_id, worker_id=worker_id, result_run_id=run.id, now=moment,
            ))
        else:
            finished.append(fail_job(
                session, job_id, worker_id=worker_id,
                error_message=run.error_message or "Sheet import failed", result_run_id=run.id,
                base_backoff_seconds=max(60.0, settings.sheet_sync_interval_minutes * 60) * (8 if previous_failed else 1),
                max_backoff_multiplier=1 if previous_failed else 8, now=moment,
            ))

    renewing = nullcontext() if heartbeat is None else heartbeat(
        job_id=job_id, worker_id=worker_id, lease_seconds=lease_seconds,
    )
    with renewing:
        try:
            run = import_attendance_sheet(settings, db, fence=finish)
        except LeaseLostError:  # Nothing of this attempt was committed; say so.
            db.rollback()
            raise
        except Exception:  # Settings/other failures outside the importer's own catch.
            db.rollback()
            run = SheetSyncRun(
                sync_type="attendance_import", status="failed", started_at=started,
                finished_at=now or utc_now(), error_message=UNEXPECTED,
            )
    # An unpersisted run means the fenced transaction did not commit, which rolled
    # back the job update the fence had made inside it. It did not happen.
    if run.id is None:
        finished.clear()
    if not finished:
        # The fence never took effect: the importer raised, or its best-effort
        # audit write failed and returned an unpersisted run. Retry that write and
        # finish the job together, still fenced; if the DB is still down, the
        # lease recovers the job for the next worker.
        if run.status != "success":
            run.error_message = controlled_failure(run.error_message)
        try:
            if run.id is None:
                db.add(run)
                db.flush()
            finish(db, run)
            db.commit()
        except LeaseLostError:
            db.rollback()
            raise
    return finished[0], run


def _enqueue_periodic(db: Session, settings: Settings, now: datetime) -> None:
    _lock_periodic(db)
    active = db.scalar(select(BackgroundJob.id).where(
        BackgroundJob.job_type == JOB_TYPE_ATTENDANCE_IMPORT,
        BackgroundJob.dedup_key == PERIODIC_DEDUP_KEY,
        BackgroundJob.status.in_(("pending", "running")),
    ).limit(1))
    if active is not None:
        db.commit()  # Release the transaction lock on the no-op path too.
        return
    # Terminal history preserves the cadence through restarts and across workers.
    latest = db.scalar(select(BackgroundJob).where(
        BackgroundJob.job_type == JOB_TYPE_ATTENDANCE_IMPORT,
        BackgroundJob.dedup_key == PERIODIC_DEDUP_KEY,
        BackgroundJob.status.in_(("succeeded", "failed")),
    ).order_by(BackgroundJob.finished_at.desc(), BackgroundJob.id.desc()).limit(1))
    due = now
    if latest is not None:
        finished = latest.finished_at
        if finished.tzinfo is None:  # SQLite stores UTC without an offset.
            finished = finished.replace(tzinfo=timezone.utc)
        multiplier = 8 if latest.status == "failed" else 1
        due = finished + timedelta(seconds=max(60.0, settings.sheet_sync_interval_minutes * 60) * multiplier)
    enqueue_attendance_import(db, run_after=due)
    db.commit()


def _worker_tick(settings: Settings, worker_id: str) -> bool:
    with Session(app_db.engine, expire_on_commit=False) as db:
        _enqueue_periodic(db, settings, utc_now())
        result = process_next_sheet_sync_job(
            db, settings, worker_id=worker_id, heartbeat=_lease_heartbeat,
        )
        if result is None:
            return False
        job, run = result
        logger.info("attendance sheet job %s: %s", job.id, run.status)
        return True


async def run_attendance_sync_worker(settings: Settings, *, worker_id: str | None = None) -> None:
    """Enqueue one deduped periodic job and drain due jobs without blocking ASGI."""
    if not settings.sheet_sync_enabled or not settings.google_credentials_path:
        return
    worker_id = worker_id or f"attendance-{uuid4().hex}"
    # Consecutive *errors* only. A tick that drained a job or found nothing due is
    # a healthy tick and resets the delay, so scheduling is unchanged except while
    # the database itself is unreachable.
    consecutive_errors = 0
    while True:
        try:
            if await asyncio.to_thread(_worker_tick, settings, worker_id):
                consecutive_errors = 0
                continue
            consecutive_errors = 0
        except Exception:  # A DB outage must not kill the scheduler or echo credentials.
            consecutive_errors += 1
            logger.warning("attendance sheet worker tick failed; retrying")
        delay = min(
            POLL_SECONDS * 2 ** max(0, consecutive_errors - 1), MAX_POLL_BACKOFF_SECONDS,
        )
        await asyncio.sleep(delay)
