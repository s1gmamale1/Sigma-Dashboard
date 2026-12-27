"""Attendance import execution and a restart-safe periodic scheduler."""
from __future__ import annotations

import asyncio
import logging
import math
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.engine import Connection, Engine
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
#: Where the doubling stops. The ceiling above is applied to the *result*, which
#: is too late: ``consecutive_errors`` is unbounded, and ``POLL_SECONDS * 2 ** n``
#: raises ``OverflowError`` converting the integer power to a float once ``n``
#: passes 1024 — about 17 hours of outage — killing the loop the backoff exists
#: to protect. Capping the exponent first keeps every delay a real float, and
#: this value already overshoots the ceiling so the delays themselves are
#: identical.
MAX_POLL_BACKOFF_EXPONENT = max(
    0, math.ceil(math.log2(max(1.0, MAX_POLL_BACKOFF_SECONDS / POLL_SECONDS))),
)
#: Ceiling on how long any one renewal statement may wait: for SQLite's write
#: lock, for a PostgreSQL row lock, for the server at all. Without it a renewal
#: blocks without end and :func:`lease_heartbeat` can only hope its thread returns.
RENEWAL_OP_TIMEOUT_SECONDS = 5.0
#: How many times the heartbeat escalates (join, then cancel) before giving up.
RENEWAL_STOP_ATTEMPTS = 3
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


def _bound_renewal_waits(connection: Connection, seconds: float) -> None:
    """Make every statement on the heartbeat's connection give up after ``seconds``.

    A renewal has to take the job row's write lock, and the import it is renewing
    for holds locks of its own, so blocking is normal and *unbounded* blocking is
    the problem: a thread inside a driver call is not watching its stop event, so
    an unbounded wait is a thread that outlives the block that owns it.

    This, not :func:`_cancel_inflight`, is what actually bounds a lock wait on
    SQLite: ``sqlite3.Connection.interrupt`` does not break out of the busy
    handler, so a ``BEGIN IMMEDIATE`` waiting on another writer runs to its
    ``busy_timeout`` and nothing else can shorten it. Hence the timeout is set
    before the thread starts rather than relied on at shutdown.

    Both settings outlive the transaction that applies them — the ``SET``\\ s are
    committed below, and SQLite's ``busy_timeout`` is a property of the
    connection itself — so this must only ever run on a connection that will not
    be handed to another borrower: see :func:`_heartbeat_connection`, which pairs
    every such connection with :func:`_discard`.
    """
    milliseconds = max(1, int(seconds * 1000))
    dialect = connection.dialect.name
    if dialect == "sqlite":
        connection.exec_driver_sql(f"PRAGMA busy_timeout = {milliseconds}")
    elif dialect == "postgresql":
        connection.exec_driver_sql(f"SET lock_timeout = {milliseconds}")
        connection.exec_driver_sql(f"SET statement_timeout = {milliseconds}")
    # Commit rather than rollback: on PostgreSQL these settings are transactional,
    # and SQLAlchemy has already opened a transaction around them.
    connection.commit()


def _discard(connection: Connection) -> None:
    """Close the heartbeat's connection instead of returning it to the pool.

    The bounds :func:`_bound_renewal_waits` applies are connection settings that
    survive the transaction that set them, so a heartbeat connection handed back
    to the pool gives the next borrower — an unrelated request — the renewal's
    statement timeout, or SQLite's much shorter busy timeout. ``detach`` makes
    ``close`` close the driver connection rather than recycle it, and frees the
    pool slot for a clean one, so no setting can escape.

    Detaching only here, rather than at checkout, is deliberate: a detached
    ``Connection`` reports ``driver_connection`` as ``None``, and the queue's
    SQLite path reads it to tell whether a transaction is already open.
    """
    try:
        connection.detach()
    except Exception:  # noqa: BLE001 — already invalidated: nothing to hand back.
        logger.warning("attendance sheet lease renewal connection could not be detached")
    connection.close()


def _heartbeat_connection(engine: Engine, op_timeout: float) -> Connection:
    """Check out a connection with bounded waits, or hand it back unused."""
    connection = engine.connect()
    try:
        _bound_renewal_waits(connection, op_timeout)
    except Exception:
        # Possibly half-bounded (PostgreSQL sets two), so discard it rather than
        # pool it: the point of this helper is that no such setting travels.
        _discard(connection)
        raise
    return connection


def _cancel_inflight(connection: Connection, timeout: float) -> None:
    """Abort the statement the heartbeat is running, from this thread.

    An escalation, not the primary bound — :func:`_bound_renewal_waits` is that.
    It covers the case a timeout does not: a statement the server is *executing*
    rather than waiting to start, which on PostgreSQL ``statement_timeout``
    bounds only as generously as it is set. ``sqlite3.Connection.interrupt`` and
    psycopg's cancel are both documented as callable from another thread, which
    is the only way to reach a thread already inside a driver call: it is not
    checking the stop event, so setting the event changes nothing for it.

    ``timeout`` is passed to ``cancel_safe``, which opens its own connection to
    the server and waits 30 seconds by default: this runs on the shutdown path,
    where a blocking cancel is the problem it was called to solve.
    """
    try:
        raw = connection.connection.driver_connection
    except Exception:  # noqa: BLE001 — already closed by the thread: nothing in flight.
        return
    for name in ("cancel_safe", "cancel", "interrupt"):
        method = getattr(raw, name, None)
        if not callable(method):
            continue
        try:
            method(timeout=timeout) if name == "cancel_safe" else method()
        except Exception:  # noqa: BLE001 — best effort; the join below reports failure.
            logger.warning("attendance sheet lease renewal could not be cancelled")
        return


@contextmanager
def lease_heartbeat(
    engine: Engine, *, job_id: int, worker_id: str, lease_seconds: float,
    interval: float | None = None, join_seconds: float = 30.0,
    op_timeout: float = RENEWAL_OP_TIMEOUT_SECONDS,
) -> Iterator[list[int]]:
    """Renew this worker's lease on its own connection while its import runs.

    Its own connection because the worker's session is mid-import: a renewal
    there would either join the import's transaction (and commit nothing until
    the import does, which is far too late) or break it. The connection is
    checked out *here*, in the caller's thread, and handed to the beat thread:
    a heartbeat that checked out per beat could be blocked by pool exhaustion,
    which is the one wait no statement timeout and no cancellation can reach.

    Three things keep the thread from outliving this block, in order: the thread
    sleeps on an Event rather than ``time.sleep`` so exiting stops it at once
    instead of after the current interval, every statement on that connection is
    bounded (:func:`_bound_renewal_waits`) so a beat caught mid-renewal returns
    within a known time, and a thread still inside a driver call has that call
    cancelled (:func:`_cancel_inflight`) before each further join. A renewal
    that was in flight when the block exited is rolled back rather than
    committed: extending a lease for work that has already stopped only delays
    the next worker's reclaim. It also stops for good the moment the lease is
    gone — a worker that was taken over must never re-extend its claim.

    Should all of that still fail — a driver that honours neither its timeout nor
    a cancel — the block reports it and leaves the connection to the thread.
    Closing it here while that thread may still write on it is the one outcome
    worse than waiting, so both sides hand it off instead: whichever finishes
    with the connection last closes it (``_release``), so the cleanup happens
    even when shutdown does not complete, and never happens early.

    Yields one entry per committed renewal, which is what makes a thread whose
    whole job is a side effect observable without waiting out a real lease.
    """
    renewals: list[int] = []
    if isinstance(engine.pool, (SingletonThreadPool, StaticPool)):
        # "Its own connection" is only true if the pool gives it one. These two
        # hand every session the same one, so the renewal would run inside the
        # import's open transaction from another thread. Not renewing only risks
        # a reclaim; writing there would corrupt the import itself.
        logger.warning("attendance sheet lease renewal needs a pool that is not shared; skipped")
        yield renewals
        return
    connection: Connection | None = None
    try:
        connection = _heartbeat_connection(engine, op_timeout)
    except Exception:  # noqa: BLE001 — an unbounded renewal is worse than none.
        logger.warning("attendance sheet lease renewal has no bounded connection; skipped")
    if connection is None:
        yield renewals
        return
    # Two users of one connection: this block (which cancels in-flight statements
    # on it) and the beat thread (which runs them). Each releases its share once
    # it is finished with the connection; the second release closes it. Under the
    # lock, so neither a double close nor — the actual bug — a connection nobody
    # closes is reachable, whichever order the two finish in.
    handoff = threading.Lock()
    users = 2

    def _release() -> None:
        nonlocal users
        with handoff:
            users -= 1
            last = users == 0
        if last:
            _discard(connection)

    def beat() -> None:
        try:
            while not stop.wait(period):
                try:
                    with Session(bind=connection) as session:
                        renew_lease(
                            session, job_id, worker_id=worker_id, lease_seconds=lease_seconds,
                        )
                        if stop.is_set():
                            session.rollback()
                            return
                        session.commit()
                except LeaseLostError:
                    logger.warning(
                        "attendance sheet lease for job %s is gone; stopping renewal", job_id,
                    )
                    return
                except Exception:  # A blip must not end the import; the next beat retries.
                    logger.warning("attendance sheet lease renewal failed for job %s", job_id)
                    continue
                renewals.append(job_id)
        finally:
            # Unconditional: this thread may be the last to finish with the
            # connection (when the block below gave up waiting for it), and then
            # nothing else is left to close it.
            _release()

    # Everything from here to a running thread is inside the try: until `beat` is
    # actually running there is nobody to release the thread's share, so any
    # failure here — `Event()`, a bad `interval`, `Thread(...)`, or a
    # `start()` that cannot spawn a thread — would otherwise strand the
    # connection checked out for the life of the process, with its renewal
    # timeouts still set, and the caller would never learn it has no heartbeat.
    # `stop` and `period` are read by `beat` only once it runs, which is after
    # they are bound.
    try:
        stop = threading.Event()
        period = interval if interval is not None else max(1.0, lease_seconds / 3.0)
        thread = threading.Thread(target=beat, name=f"sheet-sync-lease-{job_id}", daemon=True)
        thread.start()
    except BaseException:
        # Drop both shares: the thread never reached `beat`, so its `finally`
        # will never run. Going through `_release` rather than `_discard`
        # directly keeps the close single and lock-guarded — a thread that did
        # somehow begin and release later takes `users` below zero and closes
        # nothing, instead of closing a connection twice.
        _release()
        _release()
        raise
    try:
        yield renewals
    finally:
        stop.set()
        for _ in range(RENEWAL_STOP_ATTEMPTS):
            thread.join(timeout=join_seconds)
            if not thread.is_alive():
                break
            # Safe while this block still holds its share: the thread's own
            # release cannot close the connection out from under this call.
            _cancel_inflight(connection, op_timeout)
        if thread.is_alive():
            # A driver that ignored both its timeout and a cancel. Say so — the
            # import's result is still correct, but a renewal is still running
            # and its lease may move again before it stops.
            logger.error(
                "attendance sheet lease renewal for job %s did not stop; "
                "its connection is closed when it does", job_id,
            )
        _release()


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
        # ``now`` is passed through rather than resolved here: with none given,
        # the queue primitive reads the clock itself, after it holds the job
        # row's lock. Resolving it now would be one more place a fence compares
        # against a timestamp from before it finished waiting.
        if run.status == "success":
            finished.append(complete_job(
                session, job_id, worker_id=worker_id, result_run_id=run.id, now=now,
            ))
        else:
            finished.append(fail_job(
                session, job_id, worker_id=worker_id,
                error_message=run.error_message or "Sheet import failed", result_run_id=run.id,
                base_backoff_seconds=max(60.0, settings.sheet_sync_interval_minutes * 60) * (8 if previous_failed else 1),
                max_backoff_multiplier=1 if previous_failed else 8, now=now,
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
        # The exponent is capped before it is raised, not the delay after: an
        # outage long enough to count past 1024 errors would otherwise overflow
        # the float multiply and take the loop down (see MAX_POLL_BACKOFF_EXPONENT).
        exponent = min(max(0, consecutive_errors - 1), MAX_POLL_BACKOFF_EXPONENT)
        delay = min(POLL_SECONDS * 2 ** exponent, MAX_POLL_BACKOFF_SECONDS)
        await asyncio.sleep(delay)
