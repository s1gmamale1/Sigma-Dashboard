"""W4 carry-forwards from the W3 review of the jobs/reconciliation lane.

Five regressions, each failing before its fix:

1. **Expired-lease fencing.** A worker whose lease was taken over mid-fetch used
   to commit its stale attendance rows and a ``SheetSyncRun`` before being told
   the lease was gone. Both the success and the failure path are pinned here, on
   SQLite and — with ``SIGMA_TEST_PG_URL`` set — on PostgreSQL 17.
2. **Lease renewal.** ``renew_lease`` extends a lease for its current owner only,
   and the sheet-sync worker renews while a long import runs.
3. **Lossy reconciliation normalization.** Bytes and text that render the same,
   and an invalid boolean read through a ``Boolean`` column, used to reconcile
   clean.
4. (``ruff --select F401`` on the two touched test files; no test needed.)
5. **Loop backoff.** Consecutive worker-loop errors back off, bounded, and reset.

And three more the review of *this* lane found, which are the same three bugs one
layer down — a fence that waited is a fence with a stale clock, a heartbeat that
was merely asked to stop is a heartbeat still running, and a bound applied after
the arithmetic is no bound at all:

6. **A fence reads its clock after it stops waiting**, not before: neither pool
   exhaustion nor lock contention can resurrect an expired lease.
7. **Heartbeat shutdown is real**: an in-flight renewal is discarded rather than
   committed, every renewal statement is bounded, and the thread is gone before
   the block returns.
8. **The backoff exponent is capped before it is raised**, so an outage past
   1,025 ticks backs off instead of overflowing and killing the loop.

Only the Google fetch and the clock are mocked. The importer, the audit writes
and the queue all run against the real database.

    pytest backend/tests/test_w4_don_carryforwards.py -q
    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests/test_w4_don_carryforwards.py -q
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from backend.app import attendance_sheet
from backend.app.attendance_sheet import SheetAttendanceRow
from backend.app.config import Settings
from backend.app.db import Base, utc_now
from backend.app.jobs import sheet_sync
from backend.app.jobs.queue import (
    LeaseLostError,
    claim_next_job,
    enqueue_job,
    renew_lease,
)
from backend.app.jobs.sheet_sync import enqueue_attendance_import, process_next_sheet_sync_job
from backend.app.models import AttendanceRecord, BackgroundJob, SheetSyncRun
from backend.app.redaction import IMPORT_FAILED
from backend.tests._pg_helper import engine_for, pg_url_from_env

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)
SHIFT = date(2026, 6, 1)
#: Long enough that a hung fetch is the only way a test can wait on the clock,
#: short enough that nothing hangs the suite if an assertion stops being true.
WAIT_SECONDS = 10.0
#: A lease short enough to expire while a fence is held still, and long enough
#: that starting the thread which will be held still is not itself the race.
LEASE_RACE_SECONDS = 0.5


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _settle(predicate, *, what: str) -> None:
    """Wait for another thread to get somewhere, without a fixed sleep."""
    __tracebackhide__ = True
    deadline = monotonic() + WAIT_SECONDS
    while not predicate() and monotonic() < deadline:
        sleep(0.005)
    assert predicate(), what


@pytest.fixture
def db(db_engine: Engine) -> Iterator[Session]:
    with Session(db_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, sheet_sync_interval_minutes=1, google_credentials_path=None)


@pytest.fixture
def race_engine(db_engine: Engine, tmp_path: Path) -> Iterator[Engine]:
    """An engine whose sessions really do get separate connections.

    Two workers racing over one job cannot be represented on the default SQLite
    fixture: ``StaticPool`` hands every session the same in-memory connection, so
    the "rival" would share the stalled worker's transaction. SQLite therefore
    runs against a file here. The PostgreSQL fixture engine already pools one
    connection per session, so it is used as-is.
    """
    if db_engine.dialect.name != "sqlite":
        yield db_engine
        return
    engine = create_engine(f"sqlite:///{tmp_path / 'w4-race.db'}", connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def single_connection_engine(db_engine: Engine, tmp_path: Path) -> Iterator[Engine]:
    """An engine whose pool holds exactly one connection.

    Pool exhaustion is the one wait a fence cannot time out or cancel its way out
    of — it has not reached the driver yet — which makes it both the sharpest
    version of the bug and the cleanest way to hold a fence still for longer than
    the lease it is about to check. PostgreSQL gets a second engine on the same
    throwaway database rather than a second database.
    """
    if db_engine.dialect.name == "sqlite":
        engine = create_engine(
            f"sqlite:///{tmp_path / 'w4-pool.db'}",
            connect_args={"timeout": 10}, pool_size=1, max_overflow=0,
        )
        Base.metadata.create_all(engine)
    else:
        engine = engine_for(
            db_engine.url, "could not build a single-connection test engine",
            pool_size=1, max_overflow=0,
        )
    try:
        yield engine
    finally:
        engine.dispose()


def _enqueue(engine: Engine) -> int:
    with Session(engine, expire_on_commit=False) as session:
        job, created = enqueue_attendance_import(session, run_after=NOW)
        session.commit()
        assert created
        return job.id


def _rows(engine: Engine, entity):
    with Session(engine) as session:
        return list(session.scalars(select(entity)))


# --------------------------------------------------------------------------- #
# 1. A worker that lost its lease commits nothing
# --------------------------------------------------------------------------- #


def test_taken_over_worker_commits_neither_attendance_nor_run(race_engine, settings, monkeypatch):
    """The W3 review's repro, exactly.

    Worker A claims a 300s lease and stalls fetching an old ``No Show``. At +301s
    worker B reclaims the expired lease, imports the newer ``On time`` and
    completes. A then resumes — and must commit nothing: not the stale
    ``no_show`` row, not a ``SheetSyncRun``, not a job result. The old code
    committed the attendance row and the audit row and only *then* discovered the
    lease was gone, so the dashboard ended up showing the stale status.
    """
    job_id = _enqueue(race_engine)
    stale = [SheetAttendanceRow("alpha", "Alpha", SHIFT, "", "", "No Show")]
    fresh = [SheetAttendanceRow("alpha", "Alpha", SHIFT, "18:00", "", "On time")]
    takeover: list[tuple[int, str]] = []

    def stalled_fetch(_):
        # A's lease expires while this "fetch" is in flight. B does a whole cycle
        # on its own session before A gets its rows back.
        monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: fresh)
        with Session(race_engine, expire_on_commit=False) as rival:
            job, run = process_next_sheet_sync_job(
                rival, settings, worker_id="b", now=NOW + timedelta(seconds=301),
            )
            takeover.append((run.id, job.status))
        return stale

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", stalled_fetch)
    with Session(race_engine, expire_on_commit=False) as stalled:
        with pytest.raises(LeaseLostError):
            process_next_sheet_sync_job(
                stalled, settings, worker_id="a", lease_seconds=300, now=NOW,
            )
        stalled.rollback()

    winning_run_id, winning_status = takeover[0]
    assert winning_status == "succeeded"

    record, = _rows(race_engine, AttendanceRecord)
    assert record.status == "on_time"          # B's import, not A's "No Show"
    assert record.check_in_at is not None
    run, = _rows(race_engine, SheetSyncRun)    # A wrote no audit row at all
    assert run.id == winning_run_id and run.status == "success"
    with Session(race_engine) as session:
        job = session.get(BackgroundJob, job_id)
        assert job.status == "succeeded" and job.result_run_id == winning_run_id
        assert job.lease_owner is None and job.lease_expires_at is None


def test_taken_over_worker_records_no_failed_run(race_engine, settings, monkeypatch):
    """Same takeover, but A's fetch *fails* after losing the lease.

    A failed run is an audit statement ("this import ran and did not work"), and a
    worker whose result was discarded did not run an import anybody is waiting on.
    It must not leave one behind, and it must not reschedule the job it no longer
    owns — B already succeeded.
    """
    job_id = _enqueue(race_engine)
    takeover: list[str] = []

    def stalled_then_failing_fetch(_):
        monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
        with Session(race_engine, expire_on_commit=False) as rival:
            job, _run = process_next_sheet_sync_job(
                rival, settings, worker_id="b", now=NOW + timedelta(seconds=301),
            )
            takeover.append(job.status)
        raise RuntimeError("Synthetic sheet failure after the lease was lost")

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", stalled_then_failing_fetch)
    with Session(race_engine, expire_on_commit=False) as stalled:
        with pytest.raises(LeaseLostError):
            process_next_sheet_sync_job(
                stalled, settings, worker_id="a", lease_seconds=300, now=NOW,
            )
        stalled.rollback()

    assert takeover == ["succeeded"]
    run, = _rows(race_engine, SheetSyncRun)
    assert run.status == "success"  # B's only; no failed run from A
    with Session(race_engine) as session:
        job = session.get(BackgroundJob, job_id)
        assert job.status == "succeeded" and job.attempts == 2
        assert job.last_error is None


def test_direct_import_still_never_raises_and_still_commits(db, settings, monkeypatch):
    """The fence is opt-in: the endpoint path passes none and is unchanged."""
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [
        SheetAttendanceRow("alpha", "Alpha", SHIFT, "18:00", "", "On time"),
    ])
    run = attendance_sheet.import_attendance_sheet(settings, db)
    assert run.status == "success" and run.id is not None

    def boom(_):
        raise RuntimeError("Synthetic sheet failure")

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", boom)
    failed = attendance_sheet.import_attendance_sheet(settings, db)
    assert failed.status == "failed" and failed.id is not None


def test_direct_import_records_a_lease_error_instead_of_raising(db, settings, monkeypatch):
    """"Never raises" has to hold for *every* exception on the unfenced path.

    ``LeaseLostError`` used to be re-raised whether or not the call had passed a
    fence, so an endpoint import whose fetch or apply raised one — it is a plain
    ``ValueError`` subclass — broke the contract the endpoint relies on. With no
    fence there is no lease to lose, so such an error is simply a failure, and is
    recorded as one with a controlled message.
    """
    def lose_the_lease(_):
        raise LeaseLostError("Lease lost for job 1")

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lose_the_lease)
    run = attendance_sheet.import_attendance_sheet(settings, db)
    assert run.status == "failed" and run.id is not None
    assert run.error_message == IMPORT_FAILED  # no raw exception text

    # A fenced caller still gets the refusal, and still commits nothing.
    def fence(_session, _run):
        raise LeaseLostError("Lease lost for job 1")

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
    with pytest.raises(LeaseLostError):
        attendance_sheet.import_attendance_sheet(settings, db, fence=fence)
    db.rollback()
    assert len(_rows(db.get_bind(), SheetSyncRun)) == 1  # only the recorded failure


def test_failed_run_recorder_keeps_the_contract_without_a_fence(db, settings, monkeypatch):
    """The same distinction in the last-resort recorder.

    If the fenced commit of the *failed* run refuses, a fenced caller must hear
    about it; an unfenced one must still get a failed run back rather than an
    exception, exactly as it does for a database error there.
    """
    def refuse(*_args, **_kwargs):
        raise LeaseLostError("Lease lost for job 1")

    monkeypatch.setattr(attendance_sheet, "_commit_fenced", refuse)
    run = attendance_sheet._record_failed_run(db, NOW, IMPORT_FAILED)
    assert run.status == "failed" and run.id is None  # unpersisted, but returned
    with pytest.raises(LeaseLostError):
        attendance_sheet._record_failed_run(db, NOW, IMPORT_FAILED, fence=lambda *_: None)


# --------------------------------------------------------------------------- #
# 2. Lease renewal
# --------------------------------------------------------------------------- #


def test_renew_lease_extends_for_the_owner_and_refuses_everyone_else(db):
    job, _ = enqueue_job(db, job_type="test", run_after=NOW)
    claim_next_job(db, worker_id="owner", now=NOW, lease_seconds=10)
    renewed = renew_lease(
        db, job.id, worker_id="owner", lease_seconds=30, now=NOW + timedelta(seconds=5),
    )
    assert utc(renewed.lease_expires_at) == NOW + timedelta(seconds=35)
    assert renewed.status == "running" and renewed.attempts == 1

    with pytest.raises(LeaseLostError):  # not this worker's lease
        renew_lease(db, job.id, worker_id="rival", now=NOW + timedelta(seconds=5))
    with pytest.raises(LeaseLostError):  # already expired: reclaimable, not renewable
        renew_lease(db, job.id, worker_id="owner", now=NOW + timedelta(seconds=35))
    with pytest.raises(ValueError):
        renew_lease(db, job.id, worker_id="owner", lease_seconds=0, now=NOW)
    assert utc(db.get(BackgroundJob, job.id).lease_expires_at) == NOW + timedelta(seconds=35)


def test_renew_lease_refuses_after_a_takeover(db):
    job, _ = enqueue_job(db, job_type="test", run_after=NOW)
    claim_next_job(db, worker_id="owner", now=NOW, lease_seconds=10)
    stolen = claim_next_job(db, worker_id="rival", now=NOW + timedelta(seconds=10))
    assert stolen.id == job.id and stolen.lease_owner == "rival"
    with pytest.raises(LeaseLostError):
        renew_lease(db, job.id, worker_id="owner", now=NOW + timedelta(seconds=11))
    assert db.get(BackgroundJob, job.id).lease_owner == "rival"


def _claim(engine: Engine, worker_id: str, *, lease_seconds: float) -> tuple[int, datetime]:
    with Session(engine, expire_on_commit=False) as session:
        job, _ = enqueue_job(session, job_type="test", run_after=utc_now())
        claimed = claim_next_job(session, worker_id=worker_id, lease_seconds=lease_seconds)
        session.commit()
        return claimed.id, utc(claimed.lease_expires_at)


def test_lease_heartbeat_renews_on_its_own_session_and_leaves_no_thread(race_engine):
    job_id, claimed_until = _claim(race_engine, "owner", lease_seconds=300)
    name = f"sheet-sync-lease-{job_id}"
    with sheet_sync.lease_heartbeat(
        race_engine, job_id=job_id, worker_id="owner", lease_seconds=300, interval=0.01,
    ) as renewals:
        _settle(lambda: bool(renewals), what="the heartbeat never renewed the lease")
    assert not any(thread.name == name for thread in threading.enumerate())
    with Session(race_engine) as session:
        assert utc(session.get(BackgroundJob, job_id).lease_expires_at) > claimed_until
    # Stopped with the block: the count cannot grow once the thread has joined.
    settled = len(renewals)
    sleep(0.05)
    assert len(renewals) == settled


def test_lease_heartbeat_refuses_a_shared_connection_pool(db_engine, monkeypatch, caplog):
    """A pool that hands every session the same connection cannot carry a renewal.

    Renewing there would write into the import's own open transaction from
    another thread. Skipping only risks the job being reclaimed; the default
    in-memory SQLite fixture is exactly such a pool, which is why this is a guard
    rather than a comment.
    """
    if db_engine.dialect.name != "sqlite":
        pytest.skip("only the in-memory SQLite fixture pools a single connection")
    monkeypatch.setattr(sheet_sync.logger, "disabled", False)
    monkeypatch.setattr(sheet_sync.logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        with sheet_sync.lease_heartbeat(
            db_engine, job_id=1, worker_id="owner", lease_seconds=300, interval=0.01,
        ) as renewals:
            sleep(0.05)
            assert renewals == []
    assert not any(thread.name == "sheet-sync-lease-1" for thread in threading.enumerate())
    assert "needs a pool that is not shared" in caplog.text


def test_lease_heartbeat_stops_for_good_once_the_lease_is_lost(race_engine, monkeypatch, caplog):
    job_id, _ = _claim(race_engine, "owner", lease_seconds=1)
    with Session(race_engine, expire_on_commit=False) as rival:
        stolen = claim_next_job(rival, worker_id="rival", now=utc_now() + timedelta(seconds=1))
        rival.commit()
        stolen_until = utc(stolen.lease_expires_at)

    name = f"sheet-sync-lease-{job_id}"
    monkeypatch.setattr(sheet_sync.logger, "disabled", False)
    monkeypatch.setattr(sheet_sync.logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        with sheet_sync.lease_heartbeat(
            race_engine, job_id=job_id, worker_id="owner", lease_seconds=300, interval=0.01,
        ) as renewals:
            _settle(
                lambda: not any(thread.name == name for thread in threading.enumerate()),
                what="the heartbeat kept beating after the lease was taken over",
            )
    assert renewals == []
    assert "is gone; stopping renewal" in caplog.text
    with Session(race_engine) as session:
        job = session.get(BackgroundJob, job_id)
        assert job.lease_owner == "rival" and utc(job.lease_expires_at) == stolen_until


def test_import_renews_its_lease_while_the_fetch_runs(race_engine, settings, monkeypatch):
    """A fetch slower than the lease keeps the job, instead of losing it."""
    job_id = _enqueue(race_engine)
    beats: list[list[int]] = []
    observed: list[datetime] = []

    @contextmanager
    def heartbeat(**kwargs):
        with sheet_sync.lease_heartbeat(race_engine, interval=0.01, **kwargs) as renewals:
            beats.append(renewals)
            yield renewals

    def slow_fetch(_):
        _settle(lambda: bool(beats and beats[0]), what="the worker did not renew its lease")
        with Session(race_engine) as observer:
            observed.append(utc(observer.get(BackgroundJob, job_id).lease_expires_at))
        return []

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", slow_fetch)
    claimed_until: list[datetime] = []
    real_claim = sheet_sync.claim_next_job

    def remember_claim(*args, **kwargs):
        job = real_claim(*args, **kwargs)
        claimed_until.append(utc(job.lease_expires_at))
        return job

    monkeypatch.setattr(sheet_sync, "claim_next_job", remember_claim)
    with Session(race_engine, expire_on_commit=False) as worker:
        job, run = process_next_sheet_sync_job(
            worker, settings, worker_id="renewing", lease_seconds=300, heartbeat=heartbeat,
        )
    assert run.status == "success" and job.status == "succeeded"
    assert observed[0] > claimed_until[0]  # the lease really moved, mid-import
    assert job.id == job_id


def _renew_in_thread(engine: Engine, job_id: int, *, worker_id: str = "owner"):
    """Renew from another thread; report only whether the lease held."""
    outcome: list[str] = []

    def renew() -> None:
        with Session(engine) as session:
            try:
                renew_lease(session, job_id, worker_id=worker_id, lease_seconds=300)
                session.commit()
                outcome.append("renewed")
            except LeaseLostError:
                session.rollback()
                outcome.append("lost")
            except Exception as exc:  # noqa: BLE001 — a surprise must not read as a pass
                session.rollback()
                outcome.append(type(exc).__name__)

    return threading.Thread(target=renew, name=f"w4-renew-{job_id}", daemon=True), outcome


@contextmanager
def _job_row_lock_held(engine: Engine, job_id: int) -> Iterator[None]:
    """Hold the job row's write lock on another connection until the block exits."""
    with Session(engine) as holder:
        if engine.dialect.name == "postgresql":
            holder.execute(
                select(BackgroundJob.id).where(BackgroundJob.id == job_id).with_for_update()
            )
        else:  # SQLite takes the whole database's write lock, not the row's.
            holder.connection().exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            holder.rollback()


def test_renew_lease_rereads_the_clock_after_waiting_for_a_connection(single_connection_engine):
    """A renewal that waited out its own lease must not resurrect it.

    ``renew_lease`` used to read the clock on entry and only then go looking for
    a connection. Holding the pool's single connection past the lease's expiry
    left the renewal comparing a *valid* stored expiry against a ``now`` from
    before it — so the UPDATE matched and committed, and a job that was free for
    the next worker to reclaim was claimed by the old owner for another 300s.
    """
    engine = single_connection_engine
    job_id, claimed_until = _claim(engine, "owner", lease_seconds=LEASE_RACE_SECONDS)
    thread, outcome = _renew_in_thread(engine, job_id)
    with engine.connect():  # the pool's only connection, held past the expiry
        thread.start()
        _settle(lambda: utc_now() > claimed_until, what="the lease never expired")
    thread.join(WAIT_SECONDS)
    assert outcome == ["lost"]
    with Session(engine) as session:
        assert utc(session.get(BackgroundJob, job_id).lease_expires_at) == claimed_until


def test_renew_lease_rereads_the_clock_after_waiting_for_the_row_lock(race_engine):
    """The same staleness, reached through lock contention instead of the pool.

    This is the shape production actually hits: the import holds the write lock
    (SQLite) or the job row (PostgreSQL) while the heartbeat tries to renew.
    """
    job_id, claimed_until = _claim(race_engine, "owner", lease_seconds=LEASE_RACE_SECONDS)
    thread, outcome = _renew_in_thread(race_engine, job_id)
    with _job_row_lock_held(race_engine, job_id):
        thread.start()
        _settle(lambda: utc_now() > claimed_until, what="the lease never expired")
    thread.join(WAIT_SECONDS)
    assert outcome == ["lost"]
    with Session(race_engine) as session:
        assert utc(session.get(BackgroundJob, job_id).lease_expires_at) == claimed_until


def test_heartbeat_shutdown_discards_an_in_flight_renewal(race_engine, monkeypatch):
    """Leaving the block must leave no thread, and no renewal behind it.

    The timed join used to merely *log* when it expired, so a renewal still
    waiting on the database outlived the context — and committed once it was
    released, extending the lease of work that had already stopped.
    """
    job_id, claimed_until = _claim(race_engine, "owner", lease_seconds=300)
    name = f"sheet-sync-lease-{job_id}"
    in_flight = threading.Event()
    release = threading.Event()
    real_renew = sheet_sync.renew_lease

    def slow_renew(session, *args, **kwargs):
        job = real_renew(session, *args, **kwargs)
        in_flight.set()
        release.wait(WAIT_SECONDS)  # still holding the row lock, uncommitted
        return job

    monkeypatch.setattr(sheet_sync, "renew_lease", slow_renew)
    with sheet_sync.lease_heartbeat(
        race_engine, job_id=job_id, worker_id="owner", lease_seconds=600,
        interval=0.01, join_seconds=WAIT_SECONDS,
    ) as renewals:
        assert in_flight.wait(WAIT_SECONDS), "the heartbeat never started a renewal"
        # Released only once the block is already exiting: that is the window the
        # review found, a renewal in flight when the context returned.
        threading.Timer(0.05, release.set).start()
    release.set()
    assert not any(thread.name == name for thread in threading.enumerate())
    assert renewals == []
    with Session(race_engine) as session:
        assert utc(session.get(BackgroundJob, job_id).lease_expires_at) == claimed_until


def test_heartbeat_stops_even_while_every_renewal_is_blocked(race_engine, monkeypatch, caplog):
    """A renewal blocked on the database must not be able to outlive the block.

    The lock is held for the whole context here, so every beat is a real blocked
    database operation rather than a mocked one. The heartbeat's own connection
    carries a bounded wait, which is what turns "blocked until someone else
    commits" into "gave up, logged, and checked the stop event again".
    """
    job_id, claimed_until = _claim(race_engine, "owner", lease_seconds=300)
    name = f"sheet-sync-lease-{job_id}"
    monkeypatch.setattr(sheet_sync.logger, "disabled", False)
    monkeypatch.setattr(sheet_sync.logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        with _job_row_lock_held(race_engine, job_id):
            with sheet_sync.lease_heartbeat(
                race_engine, job_id=job_id, worker_id="owner", lease_seconds=600,
                interval=0.01, op_timeout=0.1, join_seconds=WAIT_SECONDS,
            ) as renewals:
                _settle(
                    lambda: "lease renewal failed" in caplog.text,
                    what="the renewal never gave up on the lock it could not take",
                )
                leaving = monotonic()
            # The bound that matters is the heartbeat's own, not the engine's: a
            # renewal sharing the engine's connection would wait that engine's
            # whole timeout (10s here, and in production however long the import
            # holds its lock) before the stop event could reach it again.
            stopped_in = monotonic() - leaving
            assert not any(thread.name == name for thread in threading.enumerate())
    assert stopped_in < 2.0, f"the heartbeat took {stopped_in:.2f}s to stop"
    assert renewals == []
    with Session(race_engine) as session:
        assert utc(session.get(BackgroundJob, job_id).lease_expires_at) == claimed_until


def _timeouts(connection):
    """Read the renewal's waiting bounds back off the server."""
    if connection.dialect.name == "postgresql":
        return (
            connection.exec_driver_sql("SHOW lock_timeout").scalar(),
            connection.exec_driver_sql("SHOW statement_timeout").scalar(),
        )
    return connection.exec_driver_sql("PRAGMA busy_timeout").scalar()


def test_renewal_connection_is_bounded_and_never_reused(race_engine):
    """The bound is a real setting, and it must not escape onto anyone else.

    Both forms of it outlive the transaction that applies them: PostgreSQL
    commits a plain ``SET``, and SQLite's ``busy_timeout`` belongs to the
    connection. So a heartbeat connection returned to the pool hands the next
    borrower — an unrelated request — the renewal's timeout; the SQLite probe in
    the review watched 5,000 ms become 125 ms on the following checkout. The
    heartbeat's connection is therefore detached and discarded, never recycled.
    """
    job_id, _ = _claim(race_engine, "owner", lease_seconds=300)
    with race_engine.connect() as connection:
        baseline = _timeouts(connection)  # a connection that *does* go back to the pool

    heartbeat = sheet_sync._heartbeat_connection(race_engine, 0.25)
    try:
        bound = _timeouts(heartbeat)
    finally:
        sheet_sync._discard(heartbeat)
    expected = ("250ms", "250ms") if race_engine.dialect.name == "postgresql" else 250
    assert bound == expected and bound != baseline

    # And through the production path, which is where the leak was found.
    with sheet_sync.lease_heartbeat(
        race_engine, job_id=job_id, worker_id="owner", lease_seconds=300,
        interval=0.01, op_timeout=0.25,
    ) as renewals:
        _settle(lambda: bool(renewals), what="the heartbeat never renewed the lease")
    with race_engine.connect() as connection:
        assert _timeouts(connection) == baseline, "the renewal's timeout leaked into the pool"


@pytest.mark.parametrize("fail_at", ["construct", "start"])
def test_heartbeat_that_never_starts_its_thread_raises_and_opens_nothing(race_engine, monkeypatch, fail_at):
    """A thread that cannot be started must leave nothing behind, and must re-raise.

    The connection now belongs to the thread, so a failure before `beat` ever
    runs — `Thread(...)` itself, or a `start()` that cannot spawn one, which is
    exactly what a process out of threads does — has nothing to clean up: no
    connection was opened and no pool slot is held. What must still happen is the
    re-raise: a caller that believes it has a heartbeat and has none would hold a
    lease it stopped renewing.
    """
    job_id, _ = _claim(race_engine, "owner", lease_seconds=300)
    with race_engine.connect() as connection:
        baseline = _timeouts(connection)
    checked_out = race_engine.pool.checkedout()
    real_connection = sheet_sync._heartbeat_connection
    real_thread = threading.Thread
    opened: list = []

    def spy(engine, op_timeout):
        connection = real_connection(engine, op_timeout)
        opened.append(connection)
        return connection

    class _NoStartThread(real_thread):
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    def fake_thread(*args, **kwargs):
        # Only the heartbeat's own thread: patching `threading.Thread` is global,
        # and nothing else in this process should inherit the failure.
        if not str(kwargs.get("name", "")).startswith("sheet-sync-lease-"):
            return real_thread(*args, **kwargs)
        if fail_at == "construct":
            raise RuntimeError("can't start new thread")
        return _NoStartThread(*args, **kwargs)

    monkeypatch.setattr(sheet_sync, "_heartbeat_connection", spy)
    monkeypatch.setattr(threading, "Thread", fake_thread)

    with pytest.raises(RuntimeError, match="can't start new thread"):
        with sheet_sync.lease_heartbeat(
            race_engine, job_id=job_id, worker_id="owner", lease_seconds=300,
            interval=0.01, op_timeout=0.25,
        ):
            pytest.fail("the heartbeat yielded despite having no thread")

    monkeypatch.undo()
    assert opened == [], "a connection was checked out for a thread that never ran"
    assert race_engine.pool.checkedout() == checked_out, "a pool slot stayed checked out"
    assert not any(t.name == f"sheet-sync-lease-{job_id}" for t in threading.enumerate())
    # Nothing was recycled either: the next borrower gets a clean connection.
    with race_engine.connect() as fresh:
        assert _timeouts(fresh) == baseline, "the renewal's timeout leaked into the pool"


def test_heartbeat_start_that_raises_after_launching_still_stops_its_thread(race_engine, monkeypatch):
    """A raised `start()` does not prove the thread never ran.

    CPython launches the thread before waiting for startup confirmation, so an
    interruption during that wait raises out of `start()` with `beat` already
    running and its own connection already open. The review's probe reproduced
    exactly that: the old cleanup assumed the thread never reached `beat`,
    released both shares and closed a connection the paused renewal then resumed
    on. The handler must instead signal stop and leave the connection to its only
    owner, which discards it on the way out.

    `start()` here raises only once the thread has reached the point of having an
    open connection, so the interleaving under test is the dangerous one rather
    than a lucky early exit.
    """
    job_id, claimed_until = _claim(race_engine, "owner", lease_seconds=300)
    name = f"sheet-sync-lease-{job_id}"
    checked_out = race_engine.pool.checkedout()
    launched = threading.Event()
    real_connection = sheet_sync._heartbeat_connection
    real_thread = threading.Thread
    real_event = threading.Event
    events: list = []
    opened: list = []
    stop_events: list = []

    def recording_event():
        event = real_event()
        events.append(event)
        return event

    def spy(engine, op_timeout):
        connection = real_connection(engine, op_timeout)
        opened.append(connection)
        launched.set()
        return connection

    class _LateFailureThread(real_thread):
        def __init__(self, *args, **kwargs) -> None:
            # Before `Thread.__init__`, which creates an Event of its own: the
            # heartbeat's stop event is the last one made up to this point.
            self.stop_event = events[-1]
            stop_events.append(self.stop_event)
            super().__init__(*args, **kwargs)

        def start(self) -> None:
            super().start()  # the thread really does launch
            assert launched.wait(WAIT_SECONDS), "the heartbeat thread never opened a connection"
            assert not self.stop_event.is_set()
            raise RuntimeError("interrupted during thread startup")

    def fake_thread(*args, **kwargs):
        if not str(kwargs.get("name", "")).startswith("sheet-sync-lease-"):
            return real_thread(*args, **kwargs)
        return _LateFailureThread(*args, **kwargs)

    monkeypatch.setattr(sheet_sync, "_heartbeat_connection", spy)
    monkeypatch.setattr(threading, "Event", recording_event)
    monkeypatch.setattr(threading, "Thread", fake_thread)

    with pytest.raises(RuntimeError, match="interrupted during thread startup"):
        with sheet_sync.lease_heartbeat(
            # A period long enough that the thread is certainly waiting on the
            # stop event, not mid-renewal, when `start()` raises.
            race_engine, job_id=job_id, worker_id="owner", lease_seconds=300,
            interval=WAIT_SECONDS, op_timeout=0.25,
        ):
            pytest.fail("the heartbeat yielded despite a failed start")

    monkeypatch.undo()
    stop_event, = stop_events
    assert stop_event.is_set(), "the thread that launched anyway was never told to stop"
    connection, = opened
    _settle(
        lambda: not any(t.name == name for t in threading.enumerate()),
        what="the thread that launched anyway never exited",
    )
    _settle(lambda: connection.closed, what="the thread never discarded its own connection")
    assert race_engine.pool.checkedout() == checked_out, "a pool slot stayed checked out"
    with Session(race_engine) as session:
        assert utc(session.get(BackgroundJob, job_id).lease_expires_at) == claimed_until


def test_abandoned_heartbeat_releases_its_connection_when_it_finally_stops(
    race_engine, monkeypatch, caplog,
):
    """A join that expires must not abandon the connection, only defer it.

    This is the driver-ignores-everything case: the block sets the stop event,
    waits out its join, and the renewal is still running. It must not close the
    connection then — the thread may still write on it — and it does not have to,
    because the thread is its only owner and closes it on its way out. Before the
    fix the thread had no cleanup at all, so the connection stayed checked out
    for the life of the process and repeated failures could exhaust the pool.
    """
    job_id, claimed_until = _claim(race_engine, "owner", lease_seconds=300)
    name = f"sheet-sync-lease-{job_id}"
    in_flight = threading.Event()
    release = threading.Event()
    real_renew = sheet_sync.renew_lease
    real_connection = sheet_sync._heartbeat_connection
    opened: list = []

    def spy(engine, op_timeout):
        connection = real_connection(engine, op_timeout)
        opened.append(connection)
        return connection

    def stuck_renew(session, *args, **kwargs):
        job = real_renew(session, *args, **kwargs)
        in_flight.set()
        release.wait(WAIT_SECONDS)  # outlasts every join the block will attempt
        return job

    monkeypatch.setattr(sheet_sync, "_heartbeat_connection", spy)
    monkeypatch.setattr(sheet_sync, "renew_lease", stuck_renew)
    monkeypatch.setattr(sheet_sync.logger, "disabled", False)
    monkeypatch.setattr(sheet_sync.logger, "propagate", True)
    with caplog.at_level(logging.ERROR, logger="uvicorn.error"):
        with sheet_sync.lease_heartbeat(
            race_engine, job_id=job_id, worker_id="owner", lease_seconds=600,
            interval=0.01, op_timeout=0.1, join_seconds=0.02,
        ) as renewals:
            assert in_flight.wait(WAIT_SECONDS), "the heartbeat never started a renewal"
        connection, = opened
        # Still running, and still holding a connection this block must not touch.
        assert any(thread.name == name for thread in threading.enumerate())
        assert not connection.closed
        assert "did not stop" in caplog.text  # incomplete shutdown is surfaced

        release.set()
        _settle(
            lambda: not any(thread.name == name for thread in threading.enumerate()),
            what="the released renewal never finished",
        )
        _settle(lambda: connection.closed, what="the abandoned thread never closed its connection")

    assert renewals == []  # the renewal it was in the middle of was discarded
    with Session(race_engine) as session:
        assert utc(session.get(BackgroundJob, job_id).lease_expires_at) == claimed_until


def test_worker_tick_wires_its_own_renewal(db_engine, settings, monkeypatch):
    """The production worker renews: on the app engine, for the job it claimed."""
    captured: dict[str, object] = {}

    @contextmanager
    def spy(engine, **kwargs):
        captured.update(kwargs, engine=engine)
        yield []

    monkeypatch.setattr(sheet_sync, "lease_heartbeat", spy)
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
    assert sheet_sync._worker_tick(settings, "renewing-worker") is True
    with Session(db_engine) as session:
        job = session.scalar(select(BackgroundJob).order_by(BackgroundJob.id))
    assert captured == {
        "engine": db_engine, "job_id": job.id,
        "worker_id": "renewing-worker", "lease_seconds": 300,
    }


# --------------------------------------------------------------------------- #
# 5. Bounded loop backoff
# --------------------------------------------------------------------------- #


def test_worker_loop_backs_off_on_consecutive_errors_then_resets(settings, monkeypatch):
    """A DB outage used to be retried every 5 seconds for as long as it lasted."""
    settings.google_credentials_path = "synthetic-unused-path"
    outage = RuntimeError("synthetic outage")
    outcomes = iter([outage] * 6 + [False, outage, False])
    sleeps: list[float] = []

    def tick(*_):
        value = next(outcomes)
        if isinstance(value, Exception):
            raise value
        return value

    async def to_thread(fn, *args):
        return fn(*args)

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 9:
            raise asyncio.CancelledError

    monkeypatch.setattr(sheet_sync, "_worker_tick", tick)
    monkeypatch.setattr(sheet_sync.asyncio, "to_thread", to_thread)
    monkeypatch.setattr(sheet_sync.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(sheet_sync.run_attendance_sync_worker(settings, worker_id="backoff"))
    # 5·2ⁿ, capped at 60; a healthy tick resets it, so one blip never compounds.
    assert sleeps == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 5.0, 5.0, 5.0]
    assert sleeps[-1] == sheet_sync.POLL_SECONDS
    assert max(sleeps) == sheet_sync.MAX_POLL_BACKOFF_SECONDS


def test_worker_loop_backoff_survives_an_outage_past_a_thousand_ticks(settings, monkeypatch):
    """The capped delay was computed from an uncapped exponent.

    ``POLL_SECONDS * 2 ** (errors - 1)`` is an int power handed to a float
    multiply, so error 1025 — roughly 17 hours of a database outage at the capped
    one-minute cadence — raised ``OverflowError``. That is raised by the backoff
    arithmetic itself, outside the ``try`` that absorbs tick failures, so it ended
    the very loop the backoff exists to keep alive.
    """
    settings.google_credentials_path = "synthetic-unused-path"
    ticks = 1100  # past 1025, where the old expression overflowed
    sleeps: list[float] = []

    def tick(*_):
        raise RuntimeError("synthetic outage")

    async def to_thread(fn, *args):
        return fn(*args)

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == ticks:
            raise asyncio.CancelledError

    monkeypatch.setattr(sheet_sync, "_worker_tick", tick)
    monkeypatch.setattr(sheet_sync.asyncio, "to_thread", to_thread)
    monkeypatch.setattr(sheet_sync.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(sheet_sync.run_attendance_sync_worker(settings, worker_id="overflow"))
    assert len(sleeps) == ticks
    assert set(sleeps[5:]) == {sheet_sync.MAX_POLL_BACKOFF_SECONDS}
    # The cap is on the exponent, so it has to overshoot the delay ceiling for the
    # ceiling to stay the thing that decides the delay.
    assert (
        sheet_sync.POLL_SECONDS * 2 ** sheet_sync.MAX_POLL_BACKOFF_EXPONENT
        >= sheet_sync.MAX_POLL_BACKOFF_SECONDS
    )


# --------------------------------------------------------------------------- #
# 3. Reconciliation normalization is type-aware
# --------------------------------------------------------------------------- #

import scripts.reconcile_legacy as rl  # noqa: E402  (after backend.* so sys.path is set)

STAMP = datetime(2026, 6, 15, 16, 0)
PERSON = dict(
    id=1, slug="synthetic-person", display_name="Synthetic Person", active=True, sort_order=1,
)


def _insert_person(engine: Engine, *, aware: bool) -> None:
    stamp = STAMP.replace(tzinfo=timezone.utc) if aware else STAMP
    table = Base.metadata.tables["people"]
    with engine.begin() as conn:
        conn.execute(table.insert(), {**PERSON, "created_at": stamp, "updated_at": stamp})


@pytest.fixture
def reconcile_pair(tmp_path: Path) -> Iterator[tuple[Path, Engine]]:
    """A snapshot and a target holding the same single ``people`` row.

    Identical by construction, so any failure a test sees is the one it injected.
    The target is the real PostgreSQL server when ``SIGMA_TEST_PG_URL`` is set —
    which is where "SQLite stored something PostgreSQL's type system cannot hold"
    stops being a thought experiment.
    """
    from backend.tests._pg_helper import migrate_to_head, throwaway_database

    snapshot_path = tmp_path / "w4-snapshot.db"
    snapshot = create_engine(f"sqlite:///{snapshot_path}")
    Base.metadata.create_all(snapshot)
    _insert_person(snapshot, aware=False)
    snapshot.dispose()

    if pg_url_from_env() is None:
        target_path = tmp_path / "w4-target.db"
        target = create_engine(f"sqlite:///{target_path}")
        Base.metadata.create_all(target)
        _insert_person(target, aware=False)
        try:
            yield snapshot_path, target
        finally:
            target.dispose()
        return

    with throwaway_database(prefix="sigma_reconcile_test") as url:
        migrate_to_head(url)
        target = create_engine(url)
        try:
            _insert_person(target, aware=True)
            yield snapshot_path, target
        finally:
            target.dispose()


def _update_target(target: Engine, **values) -> None:
    """Change the target row without letting ``TimestampMixin`` move ``updated_at``.

    ``onupdate=utc_now`` fires on any ORM UPDATE (``backend/app/db.py``), which
    would make every one of these tests fail on a timestamp instead of on the
    value under test.
    """
    stamp = STAMP.replace(tzinfo=timezone.utc) if target.dialect.name == "postgresql" else STAMP
    with target.begin() as conn:
        conn.execute(
            Base.metadata.tables["people"].update().values(updated_at=stamp, **values)
        )


def _reconcile(snapshot_path: Path, target: Engine):
    engine = create_engine(rl.sqlite_readonly_url(snapshot_path))
    try:
        return rl.reconcile_databases(engine, target, shift_tz="Asia/Riyadh")
    finally:
        engine.dispose()


def _write_raw(snapshot_path: Path, statement: str, *params) -> None:
    """Write a value through raw sqlite3, bypassing every SQLAlchemy type."""
    conn = sqlite3.connect(str(snapshot_path))
    try:
        conn.execute(statement, params)
        conn.commit()
    finally:
        conn.close()


def test_reconcile_pair_is_clean_before_anything_is_injected(reconcile_pair):
    snapshot_path, target = reconcile_pair
    report = _reconcile(snapshot_path, target)
    assert report.ok, report.errors()


def test_stored_bytes_do_not_reconcile_against_their_own_hex_text(reconcile_pair):
    """``b'ab'`` and the text ``'0x6162'`` both rendered ``0x6162``.

    A text column holding a BLOB is exactly the shape a legacy SQLite file has
    after someone wrote bytes where text was meant, and it is a real difference
    from a target holding that hex *as text*. The old renderer erased it.
    """
    snapshot_path, target = reconcile_pair
    _write_raw(snapshot_path, "UPDATE people SET display_name = ?", b"ab")
    _update_target(target, display_name="0x6162")
    report = _reconcile(snapshot_path, target)
    assert report.ok is False
    assert {"table_checksums", "sampled_rows"} <= report.failed_check_names
    assert "display_name" in " ".join(report.errors())


def test_invalid_boolean_does_not_reconcile_against_true(reconcile_pair):
    """``active = 2`` read through a ``Boolean`` column became ``True``.

    SQLite does not enforce column types, so a legacy row can hold 2 in a boolean
    column; SQLAlchemy's Boolean result processor maps every nonzero integer to
    ``True``, which made it compare equal to PostgreSQL's ``true`` and reconcile
    clean. The stored value is now read raw and reported as the stray it is.
    """
    snapshot_path, target = reconcile_pair
    _write_raw(snapshot_path, "UPDATE people SET active = 2")
    report = _reconcile(snapshot_path, target)
    assert report.ok is False
    assert {"table_checksums", "sampled_rows", "value_distributions"} <= report.failed_check_names
    assert rl.NOT_A_BOOLEAN_TAG + "2" in " ".join(report.errors())


def test_valid_boolean_spellings_still_agree_across_dialects(reconcile_pair):
    """The fix must not break the equivalence it was carved out of: SQLite's
    stored 0/1 and PostgreSQL's false/true are the same two values."""
    snapshot_path, target = reconcile_pair
    _write_raw(snapshot_path, "UPDATE people SET active = 0")
    _update_target(target, active=False)
    report = _reconcile(snapshot_path, target)
    assert report.ok, report.errors()


@pytest.mark.parametrize(
    ("stored", "imitated"),
    [
        (b"ab", "0x6162"),
        (1, "1"),
        (True, "true"),
        (SHIFT, "2026-06-01"),
        (None, rl.NULL_TOKEN),
    ],
)
def test_text_never_canonicalizes_as_another_type(stored, imitated):
    """Every non-text rendering, pinned against the text that spells it."""
    assert rl.canonical(stored, timezone.utc) != rl.canonical(imitated, timezone.utc)
    # Round-trippable: the tag is a prefix, so the stored text is still readable,
    # and a value that already looks tagged is tagged again rather than merged.
    tagged = rl.canonical(imitated, timezone.utc)
    assert tagged == rl.TEXT_TAG + imitated
    assert rl.canonical(tagged, timezone.utc) == rl.TEXT_TAG + tagged


def test_ordinary_text_is_still_rendered_as_itself():
    """The report format depends on it: ids, slugs and statuses stay readable."""
    for value in ("synthetic-person", "on_time", "Synthetic Person", '{"a": 1}', "2026"):
        expected = rl.TEXT_TAG + value if value == "2026" else value
        assert rl.canonical(value, timezone.utc) == expected, value
    assert rl.canonical(42, timezone.utc) == "42"


@pytest.mark.parametrize("value,expected", [
    (0, "false"), (1, "true"), (False, "false"), (True, "true"),
    (2, rl.NOT_A_BOOLEAN_TAG + "2"), (-1, rl.NOT_A_BOOLEAN_TAG + "-1"),
    ("yes", rl.NOT_A_BOOLEAN_TAG + "yes"), (None, rl.NULL_TOKEN),
])
def test_boolean_column_rendering(value, expected):
    assert rl.canonical(value, timezone.utc, boolean=True) == expected
