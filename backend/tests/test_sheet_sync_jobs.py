"""Queue behavior on db_engine (SQLite or the migrated PostgreSQL fixture).

Only Google I/O is mocked; importer, audit persistence and queue use the real DB.
"""
import asyncio
import json
import logging
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from threading import Barrier, Event

import pytest
from fastapi.testclient import TestClient
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import MetaData, String, create_engine, delete, event, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import attendance_sheet, services
from backend.app.config import Settings
from backend.app.db import Base
from backend.app.jobs import sheet_sync
from backend.app.jobs.queue import LeaseLostError, claim_next_job, complete_job, enqueue_job, fail_job
from backend.app.jobs.sheet_sync import enqueue_attendance_import, process_next_sheet_sync_job
from backend.app.models import AttendanceRecord, BackgroundJob, Person, SheetSyncRun
from backend.app.redaction import (
    IMPORT_FAILED,
    INVALID_TIMEZONE,
    UNCONFIGURED,
    controlled_failure,
    failure_message,
)
from backend.tests.conftest import assert_envelope, user_headers

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)
RUN_FIELDS = {"id", "sync_type", "status", "started_at", "finished_at", "error_message", "created_at", "updated_at"}
API_RUN_FIELDS = {"id", "status", "started_at", "finished_at", "error_message"}


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@pytest.fixture
def db(db_engine):
    with Session(db_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def settings():
    return Settings(_env_file=None, sheet_sync_interval_minutes=1, google_credentials_path=None)


def test_enqueue_dedup_and_reenqueue_after_success(db):
    job, created = enqueue_job(db, job_type="test", dedup_key="same", payload={"x": 1}, run_after=NOW)
    assert created and json.loads(job.payload_json) == {"x": 1}
    assert job.status == "pending" and job.attempts == 0 and job.max_attempts == 5
    same, created = enqueue_job(db, job_type="test", dedup_key="same")
    assert not created and same.id == job.id
    claim_next_job(db, worker_id="one", now=NOW)
    same, created = enqueue_job(db, job_type="test", dedup_key="same")
    assert not created and same.id == job.id
    complete_job(db, job.id, worker_id="one", now=NOW)
    new, created = enqueue_job(db, job_type="test", dedup_key="same")
    assert created and new.id != job.id
    assert new.payload_json == "{}"


@pytest.mark.parametrize("status", ["pending", "running"])
def test_database_enforces_partial_unique_index(db, status):
    db.add(BackgroundJob(job_type="test", dedup_key="key", status=status, run_after=NOW))
    db.commit()
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(BackgroundJob(job_type="test", dedup_key="key", run_after=NOW))
            db.flush()
    # NULL keys, different types and terminal history do not conflict.
    for state in ("succeeded", "failed"):
        db.add(BackgroundJob(job_type="test", dedup_key="key", status=state, run_after=NOW))
    for _ in range(2):
        enqueue_job(db, job_type="test")
    enqueue_job(db, job_type="other", dedup_key="key")
    db.commit()


def test_enqueue_unique_race_preserves_outer_transaction(db, monkeypatch):
    existing, _ = enqueue_job(db, job_type="test", dedup_key="race")
    db.commit()
    pending = Person(slug="outer", display_name="Outer transaction")
    db.add(pending)
    scalar = db.scalar
    calls = 0

    def missed_first_read(statement, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None  # Simulate another transaction committing after our read.
        return scalar(statement, *args, **kwargs)

    monkeypatch.setattr(db, "scalar", missed_first_read)
    duplicate, created = enqueue_job(db, job_type="test", dedup_key="race")
    assert not created and duplicate.id == existing.id
    db.commit()
    assert db.get(Person, pending.id) is not None


@pytest.mark.parametrize("field,value,name", [
    ("status", "invalid", "ck_background_job_status"),
    ("attempts", -1, "ck_background_job_attempts"),
    ("max_attempts", 0, "ck_background_job_max_attempts"),
])
def test_named_checks(db, field, value, name):
    job = BackgroundJob(job_type="test", run_after=NOW, **{field: value})
    with pytest.raises(IntegrityError) as caught:
        with db.begin_nested():
            db.add(job)
            db.flush()
    if db.get_bind().dialect.name == "postgresql":
        assert caught.value.orig.sqlstate == "23514"
        assert caught.value.orig.diag.constraint_name == name
    else:
        assert name in str(caught.value.orig)


def test_lease_exclusivity_takeover_and_owner_fencing(db, db_engine):
    job, _ = enqueue_job(db, job_type="test", run_after=NOW)
    db.commit()
    first = claim_next_job(db, worker_id="first", now=NOW, lease_seconds=10)
    db.commit()
    assert first.id == job.id and first.attempts == 1
    with Session(db_engine) as second:
        assert claim_next_job(second, worker_id="second", now=NOW) is None
        stolen = claim_next_job(second, worker_id="second", now=NOW + timedelta(seconds=10))
        assert stolen.id == job.id and stolen.attempts == 2
        second.commit()
    for operation in (complete_job, fail_job):
        kwargs = {"error_message": "old worker"} if operation is fail_job else {}
        with pytest.raises(LeaseLostError):
            operation(db, job.id, worker_id="first", now=NOW + timedelta(seconds=11), **kwargs)
        db.rollback()
    done = complete_job(db, job.id, worker_id="second", now=NOW + timedelta(seconds=11))
    assert done.status == "succeeded" and done.lease_owner is None and done.lease_expires_at is None
    db.commit()
    with pytest.raises(LeaseLostError):
        complete_job(db, job.id, worker_id="second", now=NOW + timedelta(seconds=11))


@pytest.mark.parametrize("operation", [complete_job, fail_job])
def test_expired_lease_cannot_finish_even_without_takeover(db, operation):
    job, _ = enqueue_job(db, job_type="test", run_after=NOW)
    claim_next_job(db, worker_id="one", now=NOW, lease_seconds=10)
    kwargs = {"error_message": "late"} if operation is fail_job else {}
    with pytest.raises(LeaseLostError):
        operation(db, job.id, worker_id="one", now=NOW + timedelta(seconds=10), **kwargs)


def test_retry_backoff_and_terminal_failure(db):
    job, _ = enqueue_job(db, job_type="test", run_after=NOW, max_attempts=6)
    now = NOW
    for attempt, multiplier in enumerate([1, 2, 4, 8, 8, None], start=1):
        claimed = claim_next_job(db, worker_id="worker", now=now)
        assert claimed.id == job.id and claimed.attempts == attempt
        failed = fail_job(db, job.id, worker_id="worker", error_message="synthetic failure", now=now)
        assert failed.lease_owner is None and failed.lease_expires_at is None
        assert failed.last_error == "synthetic failure"
        if multiplier is not None:
            assert failed.status == "pending" and failed.finished_at is None
            assert utc(failed.run_after) == now + timedelta(seconds=60 * multiplier)
            assert claim_next_job(db, worker_id="worker", now=now) is None
            now = utc(failed.run_after)
        else:
            assert failed.status == "failed" and utc(failed.finished_at) == now
            assert claim_next_job(db, worker_id="worker", now=now + timedelta(days=1)) is None


def test_final_attempt_crash_is_terminal_and_next_job_runs(db):
    exhausted, _ = enqueue_job(db, job_type="test", run_after=NOW, max_attempts=1)
    claim_next_job(db, worker_id="crashed", lease_seconds=1, now=NOW)
    next_job, _ = enqueue_job(db, job_type="test", run_after=NOW)
    claimed = claim_next_job(db, worker_id="next", now=NOW + timedelta(seconds=1))
    assert claimed.id == next_job.id
    db.refresh(exhausted)
    assert exhausted.status == "failed" and exhausted.attempts == 1


def test_due_order_and_type_filter(db):
    enqueue_job(db, job_type="other", run_after=NOW)
    enqueue_job(db, job_type="test", run_after=NOW + timedelta(days=1))
    first, _ = enqueue_job(db, job_type="test", run_after=NOW)
    enqueue_job(db, job_type="test", run_after=NOW)
    assert claim_next_job(db, worker_id="one", job_types=[], now=NOW) is None
    assert claim_next_job(db, worker_id="one", job_types=["test"], now=NOW).id == first.id


def test_concurrent_claims_have_only_one_winner(db_engine, tmp_path):
    # StaticPool's one SQLite connection cannot represent concurrent transactions.
    engine = db_engine
    if engine.dialect.name == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path / 'queue.db'}", connect_args={"timeout": 10})
        Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            enqueue_job(session, job_type="test", run_after=NOW)
            session.commit()
        barrier = Barrier(2)

        def claim(worker):
            with Session(engine) as session:
                barrier.wait(timeout=10)
                job = claim_next_job(session, worker_id=worker, now=NOW)
                result = job.id if job else None
                session.commit()
                return result

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(claim, ["one", "two"]))
        assert sum(result is not None for result in results) == 1
    finally:
        if engine is not db_engine:
            engine.dispose()


def test_postgres_skips_locked_oldest_job(db, db_engine):
    if db_engine.dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED is PostgreSQL-specific")
    first, _ = enqueue_job(db, job_type="test", run_after=NOW)
    second, _ = enqueue_job(db, job_type="test", run_after=NOW)
    db.commit()
    with Session(db_engine) as locker:
        locker.scalar(select(BackgroundJob).where(BackgroundJob.id == first.id).with_for_update())
        assert claim_next_job(db, worker_id="worker", now=NOW).id == second.id
        db.commit()


def attendance_snapshot(db):
    # Generated row IDs and audit wall clocks differ by execution, not sheet semantics.
    excluded = {"id", "created_at", "updated_at"}
    return [
        {c.name: getattr(row, c.name) for c in AttendanceRecord.__table__.columns if c.name not in excluded}
        for row in db.scalars(select(AttendanceRecord).order_by(AttendanceRecord.person_id, AttendanceRecord.shift_date))
    ]


def run_snapshot(run):
    assert set(SheetSyncRun.__table__.columns.keys()) == RUN_FIELDS
    return {
        name: (type(getattr(run, name)).__name__ if name in {"id", "created_at", "updated_at"} else getattr(run, name))
        for name in RUN_FIELDS
    }


@pytest.mark.parametrize("fetch_fails", [False, True])
def test_direct_import_and_queued_replay_parity(db, settings, monkeypatch, fetch_fails):
    rows = [
        attendance_sheet.SheetAttendanceRow("alpha", "Alpha", date(2026, 6, 1), "18:00", "03:00", "On time"),
        attendance_sheet.SheetAttendanceRow("alpha", "Alpha", date(2026, 6, 2), "18:20", "", "15+ Late"),
        attendance_sheet.SheetAttendanceRow("beta", "Beta", date(2026, 6, 1), "", "", "Absent"),
    ]

    def fetch(_):
        if fetch_fails:
            raise RuntimeError("Synthetic sheet failure")
        return rows

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fetch)
    monkeypatch.setattr(attendance_sheet, "utc_now", lambda: NOW)
    direct = attendance_sheet.import_attendance_sheet(settings, db)
    db.refresh(direct)
    expected_rows, expected_run = attendance_snapshot(db), run_snapshot(direct)
    db.execute(delete(AttendanceRecord))
    db.commit()
    job, _ = enqueue_attendance_import(db, run_after=NOW)
    db.commit()
    processed, run = process_next_sheet_sync_job(db, settings, worker_id="replay", now=NOW)
    db.refresh(run)
    assert processed.id == job.id and processed.result_run_id == run.id
    assert processed.status == ("pending" if fetch_fails else "succeeded")
    assert attendance_snapshot(db) == expected_rows
    assert run_snapshot(run) == expected_run
    assert run.id != direct.id


def test_runner_retries_persist_a_run_per_attempt(db, settings, monkeypatch):
    def fetch(_):
        raise RuntimeError("Synthetic failure")

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fetch)
    enqueue_attendance_import(db, run_after=NOW)
    db.commit()
    now = NOW
    run_ids = []
    for multiplier in [1, 2, 4, 8, None]:
        job, run = process_next_sheet_sync_job(db, settings, worker_id="runner", now=now)
        assert run.status == "failed" and job.result_run_id == run.id
        run_ids.append(run.id)
        if multiplier:
            assert utc(job.run_after) == now + timedelta(seconds=60 * multiplier)
            now = utc(job.run_after)
        else:
            assert job.status == "failed"
    assert len(set(run_ids)) == 5


@pytest.mark.parametrize("path", ["/api/v1/sheets/sync/attendance", "/api/v1/attendance/import-sheet"])
def test_existing_route_envelope_and_run_contract(viper_client, db_engine, monkeypatch, path):
    client, config = viper_client
    monkeypatch.setattr(services, "get_settings", lambda: config)
    # Prefer uvicorn[standard]'s event loop where installed. The sandbox's
    # selector-loop cross-thread wakeups can stall Starlette's blocking portal.
    transport = TestClient(client.app, backend_options={"use_uvloop": importlib.util.find_spec("uvloop") is not None})
    try:
        response = transport.post(path, headers=user_headers(config, "admin"))
    finally:
        transport.close()
    body = assert_envelope(response, 200)
    assert set(body["data"]) == API_RUN_FIELDS
    with Session(db_engine) as session:
        run = session.get(SheetSyncRun, body["data"]["id"])
        assert run is not None and set(run.__table__.columns.keys()) == RUN_FIELDS
        assert body["data"]["status"] == run.status
        assert body["data"]["error_message"] == run.error_message
        for field in ("started_at", "finished_at"):
            assert utc(datetime.fromisoformat(body["data"][field].replace("Z", "+00:00"))) == utc(getattr(run, field))
        assert list(session.scalars(select(BackgroundJob))) == []


def test_periodic_schedule_is_deduped_and_survives_restart(db, settings, monkeypatch):
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
    sheet_sync._enqueue_periodic(db, settings, NOW)
    sheet_sync._enqueue_periodic(db, settings, NOW)
    assert len(list(db.scalars(select(BackgroundJob)))) == 1
    process_next_sheet_sync_job(db, settings, worker_id="one", now=NOW)
    sheet_sync._enqueue_periodic(db, settings, NOW + timedelta(seconds=1))
    pending = db.scalar(select(BackgroundJob).where(BackgroundJob.status == "pending"))
    assert utc(pending.run_after) == NOW + timedelta(seconds=60)
    assert process_next_sheet_sync_job(db, settings, worker_id="two", now=NOW + timedelta(seconds=59)) is None


@pytest.mark.parametrize("enabled,credentials", [(False, "unused"), (True, None)])
def test_worker_honors_disabled_configuration(settings, monkeypatch, enabled, credentials):
    settings.sheet_sync_enabled = enabled
    settings.google_credentials_path = credentials
    monkeypatch.setattr(sheet_sync, "_worker_tick", lambda *_: pytest.fail("disabled worker ran"))
    asyncio.run(sheet_sync.run_attendance_sync_worker(settings))


def test_worker_drains_then_polls_and_survives_error(settings, monkeypatch):
    settings.google_credentials_path = "synthetic-unused-path"
    outcomes = iter([True, RuntimeError("synthetic outage"), False])
    sleeps = []

    def tick(*_):
        value = next(outcomes)
        if isinstance(value, Exception):
            raise value
        return value

    async def to_thread(fn, *args):
        return fn(*args)

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(sheet_sync, "_worker_tick", tick)
    monkeypatch.setattr(sheet_sync.asyncio, "to_thread", to_thread)
    monkeypatch.setattr(sheet_sync.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(sheet_sync.run_attendance_sync_worker(settings, worker_id="test"))
    assert sleeps == [5.0, 5.0]


def test_schema_matches_model_and_result_fk(db_engine):
    with db_engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    indexes = {i["name"]: i for i in inspect(db_engine).get_indexes("background_jobs")}
    assert indexes["uq_background_jobs_active_dedup"]["unique"]
    assert indexes["ix_background_jobs_status_run_after"]["column_names"] == ["status", "run_after"]
    assert indexes["ix_background_jobs_lease_expires_at"]["column_names"] == ["lease_expires_at"]
    fk, = inspect(db_engine).get_foreign_keys("background_jobs")
    assert fk["options"]["ondelete"] == "SET NULL"


def test_enqueue_obeys_outer_rollback(db, db_engine):
    enqueue_job(db, job_type="rollback")
    db.rollback()
    with Session(db_engine) as observer:
        assert observer.scalar(select(BackgroundJob)) is None


def test_concurrent_enqueues_deduplicate(db_engine, tmp_path):
    engine = db_engine
    if engine.dialect.name == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path / 'enqueue.db'}", connect_args={"timeout": 10})
        Base.metadata.create_all(engine)
    try:
        barrier = Barrier(2)

        def enqueue(_):
            with Session(engine) as session:
                barrier.wait(timeout=10)
                job, created = enqueue_job(session, job_type="race", dedup_key="same")
                result = job.id, created
                session.commit()
                return result

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(enqueue, range(2)))
        assert results[0][0] == results[1][0]
        assert sorted(created for _, created in results) == [False, True]
    finally:
        if engine is not db_engine:
            engine.dispose()


def test_periodic_terminal_failure_keeps_capped_backoff_until_success(db, settings, monkeypatch):
    def fail_fetch(_):
        raise RuntimeError("Synthetic outage")

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fail_fetch)
    previous, _ = enqueue_attendance_import(db, run_after=NOW)
    previous.status = "failed"
    previous.attempts = 5
    previous.finished_at = NOW
    db.commit()
    sheet_sync._enqueue_periodic(db, settings, NOW)
    now = NOW + timedelta(seconds=480)
    job, _ = process_next_sheet_sync_job(db, settings, worker_id="one", now=now)
    assert job.attempts == 1 and utc(job.run_after) == now + timedelta(seconds=480)
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
    now = utc(job.run_after)
    job, _ = process_next_sheet_sync_job(db, settings, worker_id="one", now=now)
    assert job.status == "succeeded"
    sheet_sync._enqueue_periodic(db, settings, now)
    next_job = db.scalar(select(BackgroundJob).where(BackgroundJob.status == "pending"))
    assert utc(next_job.run_after) == now + timedelta(seconds=60)


# W4 added eight `delivery_` / `platform_` tables and two `audit_logs` columns in
# `0003_delivery_core`, which — unlike 0001 and 0002 — cannot be replayed on
# SQLite at all: it adds foreign keys to a table that already exists, and
# SQLite's ALTER TABLE has no ADD CONSTRAINT. An existing SQLite file is upgraded
# by the explicit `python -m backend.app.db upgrade-sqlite <path>` command
# instead (see backend/tests/test_w4_delivery_schema.py). So this round trip
# compares against the *pre-W4* half of the models and says so, rather than
# quietly widening to a schema these two revisions never claimed to build.
#: `delivery_project_icons` is W5 (`0004_project_icons`) and the four
#: `delivery_document*` tables are W6 (`0007_delivery_documents`), not W4, but they
#: are in this set for the same reason: these two revisions never claimed to build
#: them. The name has outlived its wave; what it means is "every table the models
#: carry that `0001` and `0002` do not create".
_W4_TABLES = frozenset({
    "delivery_projects", "delivery_project_members", "delivery_milestones",
    "delivery_tasks", "delivery_scope_baselines", "delivery_scope_events",
    "delivery_repo_links", "platform_idempotency_keys",
    "delivery_project_icons",
    "delivery_documents", "delivery_document_revisions",
    "delivery_document_revision_contents", "delivery_document_approvals",
})
_W4_AUDIT_COLUMNS = frozenset({"actor_user_id", "project_id"})


def _is_pre_w4(object_, name, type_, reflected, compare_to):
    """Hide everything `0003_delivery_core` adds from `compare_metadata`."""
    if type_ == "table":
        return name not in _W4_TABLES
    owner = getattr(object_, "table", None)
    if owner is not None and owner.name in _W4_TABLES:
        return False
    if type_ == "column":
        return not (owner is not None and owner.name == "audit_logs" and name in _W4_AUDIT_COLUMNS)
    if type_ in ("index", "foreign_key_constraint", "unique_constraint"):
        touched = {column.name for column in getattr(object_, "columns", ())}
        return not (
            owner is not None and owner.name == "audit_logs" and touched & _W4_AUDIT_COLUMNS
        )
    return True


#: The widths `0001_baseline` gives these two `audit_logs` columns.
#: `0006_audit_log_widths` widens them to 120 and 125 so a 120-character username can be
#: audited, which makes the current models describe a schema *later* than the revisions
#: the roundtrip below stands at.
_PRE_0006_AUDIT_WIDTHS = {"actor": 80, "resource": 120}


def _metadata_before_0006() -> MetaData:
    """`Base.metadata` with only those two column widths wound back to pre-`0006`.

    A copy, so nothing in this process sees a mutated `Base.metadata`. Everything else —
    every other table, column, type, server default, index and constraint — is compared
    exactly as before, and the widths themselves are still compared, against the values
    the revisions under test actually create.

    The assertion keeps the copy from going stale: if the models ever stop being wider
    than these widths the copy would hide nothing, and this must fail rather than
    quietly become a comparison against `Base.metadata` by another name.
    """
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(metadata)
    for name, width in _PRE_0006_AUDIT_WIDTHS.items():
        live = Base.metadata.tables["audit_logs"].c[name].type
        assert isinstance(live, String) and (live.length or 0) > width, (
            f"audit_logs.{name} is no longer wider than varchar({width}), so this copy"
            " hides nothing — compare against Base.metadata directly again"
        )
        metadata.tables["audit_logs"].c[name].type = String(width)
    return metadata


def test_migration_roundtrip_without_sqlite_env_guard(tmp_path):
    # env.py intentionally permits only PostgreSQL. Exercise both migration
    # bodies directly on SQLite, including actual indexes and clean downgrade.
    from importlib import import_module
    from alembic.operations import Operations

    baseline = import_module("backend.migrations.versions.0001_baseline")
    jobs = import_module("backend.migrations.versions.0002_background_jobs")
    assert jobs.down_revision == baseline.revision
    # These two revisions predate `0006_audit_log_widths`, so the `audit_logs` widths
    # they create are the pre-0006 ones; everything else is compared against the models.
    expected_metadata = _metadata_before_0006()
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    try:
        with engine.begin() as conn:
            context = MigrationContext.configure(
                conn,
                opts={
                    "compare_type": True,
                    "compare_server_default": True,
                    "include_object": _is_pre_w4,
                },
            )
            with Operations.context(context):
                baseline.upgrade()
                jobs.upgrade()
                assert compare_metadata(context, expected_metadata) == []
                actual_checks = {c["name"]: c["sqltext"] for c in inspect(conn).get_check_constraints("background_jobs")}
                from sqlalchemy import CheckConstraint
                expected_checks = {c.name: str(c.sqltext) for c in BackgroundJob.__table__.constraints if isinstance(c, CheckConstraint)}
                assert actual_checks == expected_checks
                actual_indexes = {i["name"]: i for i in inspect(conn).get_indexes("background_jobs")}
                predicate = actual_indexes["uq_background_jobs_active_dedup"]["dialect_options"]["sqlite_where"]
                assert str(predicate) == "dedup_key IS NOT NULL AND status IN ('pending', 'running')"
                jobs.downgrade()
                assert "background_jobs" not in inspect(conn).get_table_names()
                assert "sheet_sync_runs" in inspect(conn).get_table_names()
                jobs.upgrade()
                assert compare_metadata(context, expected_metadata) == []
                jobs.downgrade()
                baseline.downgrade()
                assert inspect(conn).get_table_names() == []
    finally:
        engine.dispose()


def test_worker_tick_uses_database_queue(db_engine, settings, monkeypatch):
    monkeypatch.setattr(sheet_sync, "utc_now", lambda: NOW)
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
    # Fix all queue clocks so a completed tick cannot advance into its next slot.
    monkeypatch.setattr("backend.app.jobs.queue.utc_now", lambda: NOW)
    assert sheet_sync._worker_tick(settings, "tick-worker") is True
    assert sheet_sync._worker_tick(settings, "tick-worker") is False
    with Session(db_engine) as session:
        jobs = list(session.scalars(select(BackgroundJob).order_by(BackgroundJob.id)))
        assert [job.status for job in jobs] == ["succeeded", "pending"]
        assert session.get(SheetSyncRun, jobs[0].result_run_id).status == "success"


@pytest.mark.parametrize("enabled,credentials", [(True, "synthetic-unused-path"), (False, "unused"), (True, None)])
def test_lifespan_starts_and_cancels_only_enabled_worker(settings, monkeypatch, enabled, credentials):
    from backend.app import main

    settings.sheet_sync_enabled = enabled
    settings.google_credentials_path = credentials
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "validate_runtime_secrets", lambda _: None)
    monkeypatch.setattr(main, "init_db", lambda: None)
    observed = []

    async def worker(config):
        assert config is settings
        observed.append("started")
        try:
            await asyncio.Future()
        finally:
            observed.append("cancelled")

    monkeypatch.setattr(main, "run_attendance_sync_worker", worker)

    async def exercise():
        async with main.lifespan(main.app):
            await asyncio.sleep(0)

    asyncio.run(exercise())
    assert observed == (["started", "cancelled"] if enabled and credentials else [])


def test_import_result_cannot_overwrite_taken_over_lease(db, db_engine, settings, monkeypatch):
    real_import = attendance_sheet.import_attendance_sheet
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
    job, _ = enqueue_attendance_import(db, run_after=NOW)
    db.commit()

    def import_then_takeover(config, session, **_):
        # Deliberately drops the fence: this is the "importer already committed,
        # then the lease went" shape, which the caller's own retry must catch.
        run = real_import(config, session)
        with Session(db_engine) as rival:
            claimed = claim_next_job(rival, worker_id="rival", now=NOW + timedelta(seconds=1))
            assert claimed.id == job.id
            rival.commit()
        return run

    monkeypatch.setattr(sheet_sync, "import_attendance_sheet", import_then_takeover)
    with pytest.raises(LeaseLostError):
        process_next_sheet_sync_job(db, settings, worker_id="original", lease_seconds=1, now=NOW)
    db.rollback()
    db.refresh(job)
    assert job.status == "running" and job.lease_owner == "rival" and job.result_run_id is None
    assert len(list(db.scalars(select(SheetSyncRun)))) == 1


@pytest.mark.parametrize("failed,delay", [(False, 60), (True, 480)])
def test_periodic_scheduler_serializes_with_completion(db_engine, tmp_path, settings, monkeypatch, failed, delay):
    # Separate physical connections are essential: StaticPool cannot model this race.
    engine = db_engine
    if engine.dialect.name == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path / 'periodic.db'}", connect_args={"timeout": 10})
        Base.metadata.create_all(engine)
    completing, release_completion = Event(), Event()
    scheduling, scheduled = Event(), Event()
    operation = sheet_sync.fail_job if failed else sheet_sync.complete_job

    def pause_completion(*args, **kwargs):
        completing.set()
        assert release_completion.wait(10)
        return operation(*args, **kwargs)

    def observe_schedule(conn, cursor, statement, parameters, context, executemany):
        if context.execution_options.get("race_scheduler"):
            scheduling.set()

    def fetch(_):
        if failed:
            raise RuntimeError("Synthetic outage")
        return []

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fetch)
    monkeypatch.setattr(sheet_sync, "fail_job" if failed else "complete_job", pause_completion)
    event.listen(engine, "before_cursor_execute", observe_schedule)

    def complete():
        with Session(engine, expire_on_commit=False) as session:
            process_next_sheet_sync_job(session, settings, worker_id="racing", now=NOW)

    def schedule():
        with Session(engine) as session:
            session.connection(execution_options={"race_scheduler": True})
            try:
                sheet_sync._enqueue_periodic(session, settings, NOW)
            finally:
                scheduled.set()

    try:
        with Session(engine) as session:
            job, _ = enqueue_attendance_import(session, run_after=NOW)
            job.max_attempts = 1  # Failure is terminal, so the next series needs 8x cadence.
            session.commit()
        with ThreadPoolExecutor(max_workers=2) as executor:
            completion = executor.submit(complete)
            try:
                assert completing.wait(10)
                scheduler = executor.submit(schedule)
                assert scheduling.wait(10)
                # A scheduler must wait for the in-flight completion transaction.
                assert not scheduled.wait(0.3)
            finally:
                release_completion.set()
            completion.result(timeout=10)
            scheduler.result(timeout=10)
        with Session(engine) as session:
            terminal = session.scalar(select(BackgroundJob).where(BackgroundJob.status.in_(("succeeded", "failed"))))
            pending = session.scalar(select(BackgroundJob).where(BackgroundJob.status == "pending"))
            assert pending is not None
            assert utc(pending.run_after) >= utc(terminal.finished_at) + timedelta(seconds=delay)
    finally:
        event.remove(engine, "before_cursor_execute", observe_schedule)
        if engine is not db_engine:
            engine.dispose()


@pytest.mark.parametrize("transaction", ["autobegin", "deferred", "write"])
def test_periodic_schedule_preserves_existing_transaction(db, settings, transaction):
    if transaction == "deferred" and db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN")
    else:
        db.scalar(select(BackgroundJob.id))  # SQLAlchemy autobegin, not necessarily a SQLite BEGIN.
    unrelated = BackgroundJob(job_type="unrelated", run_after=NOW)
    db.add(unrelated)
    if transaction == "write":
        db.flush()
    sheet_sync._enqueue_periodic(db, settings, NOW)
    assert db.get(BackgroundJob, unrelated.id) is not None
    assert len(list(db.scalars(select(BackgroundJob)))) == 2


def test_worker_redacts_credentials_when_failed_audit_cannot_persist(db, settings, monkeypatch, caplog):
    # All credential canaries below are synthetic, never runtime credentials.
    secrets = ["SyntheticPass123", "synthetic-bearer-999", "synthetic-query-999"]
    message = ("postgresql://admin:" + secrets[0] + "@db.invalid/sigma?token=" + secrets[2]
               + " Authorization: Bearer " + secrets[1])

    def fetch(_):
        raise RuntimeError(message)

    commit = db.commit
    failed_audit = False

    def transient_audit_failure():
        # The audit row is flushed before the lease fence runs, so it is already
        # persistent (not `db.new`) by the time this commit is reached.
        nonlocal failed_audit
        held = list(db.new) + list(db.identity_map.values())
        if not failed_audit and any(isinstance(row, SheetSyncRun) for row in held):
            failed_audit = True
            raise RuntimeError("Synthetic audit write failure")
        return commit()

    enqueue_attendance_import(db, run_after=NOW)
    db.commit()
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fetch)
    monkeypatch.setattr(db, "commit", transient_audit_failure)
    monkeypatch.setattr(attendance_sheet.logger, "disabled", False)
    monkeypatch.setattr(attendance_sheet.logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        job, run = process_next_sheet_sync_job(db, settings, worker_id="redaction", now=NOW)
    assert failed_audit and run.id is not None and job.status == "pending"
    assert any("could not persist failed SheetSyncRun" in record.getMessage() for record in caplog.records)
    for secret in secrets:
        assert secret not in caplog.text
        assert all(secret not in str(record.__dict__) for record in caplog.records)
        assert secret not in job.last_error
        assert secret not in run.error_message


@pytest.mark.parametrize("message,secret", [
    ("https://name:synthetic-url@host.invalid/path", "synthetic-url"),
    ("password=synthetic-password", "synthetic-password"),
    ("passwd='synthetic passwd'", "synthetic passwd"),
    ('"secret": "synthetic secret"', "synthetic secret"),
    ("?token=synthetic-token&other=ok", "synthetic-token"),
    ("API_KEY=synthetic-key", "synthetic-key"),
    ("Authorization: Bearer synthetic-bearer", "synthetic-bearer"),
    ("Authorization: Basic c3ludGhldGlj", "c3ludGhldGlj"),
    ("postgresql://admin:syn?thetic@db.invalid/sigma", "syn?thetic"),
    ("postgresql://admin:syn/thetic@db.invalid/sigma", "syn/thetic"),
    ("Google API error 403 syn-suffix", "syn-suffix"),
])
def test_worker_redacts_error_at_boundary(db, settings, monkeypatch, message, secret):
    # Simulate an importer returning an unsanitized failure, independently of audit logging.
    monkeypatch.setattr(sheet_sync, "import_attendance_sheet", lambda *_, **__: SheetSyncRun(
        sync_type="attendance_import", status="failed", started_at=NOW,
        finished_at=NOW, error_message=message,
    ))
    enqueue_attendance_import(db, run_after=NOW)
    db.commit()
    job, run = process_next_sheet_sync_job(db, settings, worker_id="boundary", now=NOW)
    assert secret not in job.last_error and secret not in run.error_message
    assert job.last_error == run.error_message == IMPORT_FAILED
    assert controlled_failure(job.last_error) == job.last_error


@pytest.mark.parametrize("password", ["syn?thetic", "syn/thetic"])
def test_import_withholds_unescaped_url_passwords(db, settings, monkeypatch, caplog, password):
    def fetch(_):
        raise RuntimeError(f"could not connect to postgresql://admin:{password}@db.invalid/sigma")

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fetch)
    run = attendance_sheet.import_attendance_sheet(settings, db)
    assert run.status == "failed" and run.error_message == IMPORT_FAILED

    def broken_commit():
        raise RuntimeError("Synthetic audit write failure")

    monkeypatch.setattr(db, "commit", broken_commit)
    monkeypatch.setattr(attendance_sheet.logger, "disabled", False)
    monkeypatch.setattr(attendance_sheet.logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        unpersisted = attendance_sheet._record_failed_run(db, NOW, f"postgresql://admin:{password}@db.invalid/sigma")
    assert unpersisted.id is None and unpersisted.error_message == IMPORT_FAILED
    assert "could not persist failed SheetSyncRun" in caplog.text
    assert password not in caplog.text


def test_known_configuration_failure_keeps_its_message():
    assert failure_message(attendance_sheet.GoogleSheetError(UNCONFIGURED)) == UNCONFIGURED


BAD_TIMEZONE = "Not/AZone"


def _persisted_run(engine, run_id):
    with Session(engine) as session:
        return session.get(SheetSyncRun, run_id)


def test_import_records_failed_run_for_unknown_timezone(db, db_engine, settings, monkeypatch):
    # Regression: ZoneInfo() ran before the try block, so an unknown SIGMA_TIMEZONE
    # raised out of the importer and recorded no SheetSyncRun at all.
    fetched = False

    def fetch(_):
        nonlocal fetched
        fetched = True
        return []

    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fetch)
    bad_tz = settings.model_copy(update={"timezone": BAD_TIMEZONE})
    run = attendance_sheet.import_attendance_sheet(bad_tz, db)
    assert not fetched  # The timezone fails before any Google call.
    assert run.status == "failed" and run.id is not None
    assert run.error_message == INVALID_TIMEZONE and BAD_TIMEZONE not in run.error_message
    persisted = _persisted_run(db_engine, run.id)
    assert persisted is not None and persisted.status == "failed"
    assert persisted.error_message == INVALID_TIMEZONE


def test_queued_job_records_unknown_timezone(db, db_engine, settings, monkeypatch):
    monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda _: [])
    enqueue_attendance_import(db, run_after=NOW)
    db.commit()
    bad_tz = settings.model_copy(update={"timezone": BAD_TIMEZONE})
    job, run = process_next_sheet_sync_job(db, bad_tz, worker_id="bad-timezone", now=NOW)
    assert run.status == "failed" and run.error_message == INVALID_TIMEZONE
    assert job.status == "pending" and job.last_error == INVALID_TIMEZONE
    assert controlled_failure(job.last_error) == job.last_error
    assert BAD_TIMEZONE not in (job.last_error + run.error_message)
    persisted = _persisted_run(db_engine, run.id)
    assert persisted is not None and persisted.error_message == INVALID_TIMEZONE


def test_periodic_history_cannot_go_stale_before_enqueue(db_engine, tmp_path, settings, monkeypatch):
    engine = db_engine
    if engine.dialect.name == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path / 'history.db'}", connect_args={"timeout": 10})
        Base.metadata.create_all(engine)
    fetching, release_fetch = Event(), Event()
    enqueue = sheet_sync.enqueue_attendance_import

    def fetch(_):
        fetching.set()
        assert release_fetch.wait(10)
        return []

    def complete():
        with Session(engine, expire_on_commit=False) as session:
            process_next_sheet_sync_job(session, settings, worker_id="history-race", now=NOW)

    try:
        with Session(engine) as session:
            session.add(BackgroundJob(
                job_type=sheet_sync.JOB_TYPE_ATTENDANCE_IMPORT, dedup_key=sheet_sync.PERIODIC_DEDUP_KEY,
                status="succeeded", finished_at=NOW - timedelta(days=1), run_after=NOW - timedelta(days=1),
            ))
            session.commit()
            enqueue(session, run_after=NOW)
            session.commit()
        monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", fetch)
        with ThreadPoolExecutor(max_workers=1) as executor:
            completion = executor.submit(complete)

            def finish_between_history_and_enqueue(*args, **kwargs):
                # Regression: the old scheduler reads yesterday's history, then
                # another worker commits completion before the deduped insert.
                release_fetch.set()
                completion.result(timeout=10)
                return enqueue(*args, **kwargs)

            monkeypatch.setattr(sheet_sync, "enqueue_attendance_import", finish_between_history_and_enqueue)
            try:
                assert fetching.wait(10)
                with Session(engine) as session:
                    sheet_sync._enqueue_periodic(session, settings, NOW)
            finally:
                release_fetch.set()
            completion.result(timeout=10)
        with Session(engine) as session:
            # With an active job the fixed scheduler returns early. Its next
            # tick must use the newly committed completion, never old history.
            sheet_sync._enqueue_periodic(session, settings, NOW)
            pending = session.scalar(select(BackgroundJob).where(BackgroundJob.status == "pending"))
            assert utc(pending.run_after) >= NOW + timedelta(seconds=60)
    finally:
        if engine is not db_engine:
            engine.dispose()
