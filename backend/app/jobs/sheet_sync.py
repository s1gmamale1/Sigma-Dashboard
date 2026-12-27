"""Attendance import execution and a restart-safe periodic scheduler."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import db as app_db
from ..attendance_sheet import import_attendance_sheet
from ..config import Settings
from ..db import utc_now
from ..models import BackgroundJob, SheetSyncRun
from ..redaction import redact_credentials
from .queue import claim_next_job, complete_job, enqueue_job, fail_job

JOB_TYPE_ATTENDANCE_IMPORT = "attendance_sheet_import"
PERIODIC_DEDUP_KEY = "periodic-attendance-import"
# Fixed signed bigint, shared by every scheduler and periodic completion transaction.
PERIODIC_LOCK_KEY = 0x5349474D4153594E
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


def process_next_sheet_sync_job(
    db: Session, settings: Settings, *, worker_id: str,
    lease_seconds: float = 300, now: datetime | None = None,
) -> tuple[BackgroundJob, SheetSyncRun] | None:
    """Commit a claim before fetching; retain the importer's exact audit contract.

    The importer commits its own work. This is at-least-once execution, not a
    transaction spanning Google Sheets and the database. A lease lost during
    import fences the job result, but cannot undo the already committed import.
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
    try:
        run = import_attendance_sheet(settings, db)
    except Exception:  # Settings/other failures outside the importer's own catch.
        db.rollback()
        run = SheetSyncRun(
            sync_type="attendance_import", status="failed", started_at=started,
            finished_at=now or utc_now(), error_message="Attendance import raised unexpectedly",
        )
    if run.status != "success" and run.error_message:
        run.error_message = redact_credentials(run.error_message)
    # The importer can return an unpersisted failure if its best-effort audit
    # write failed. Retry that write; if the DB is still down, the lease recovers.
    if run.id is None:
        db.add(run)
        db.commit()
    if periodic:
        _lock_periodic(db)
    finished = now or utc_now()
    if run.status == "success":
        job = complete_job(db, job_id, worker_id=worker_id, result_run_id=run.id, now=finished)
    else:
        job = fail_job(
            db, job_id, worker_id=worker_id, error_message=run.error_message or "Sheet import failed",
            result_run_id=run.id,
            base_backoff_seconds=max(60.0, settings.sheet_sync_interval_minutes * 60) * (8 if previous_failed else 1),
            max_backoff_multiplier=1 if previous_failed else 8, now=finished,
        )
    db.commit()
    return job, run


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
        result = process_next_sheet_sync_job(db, settings, worker_id=worker_id)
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
    while True:
        try:
            if await asyncio.to_thread(_worker_tick, settings, worker_id):
                continue
        except Exception:  # A DB outage must not kill the scheduler or echo credentials.
            logger.warning("attendance sheet worker tick failed; retrying")
        await asyncio.sleep(5.0)
