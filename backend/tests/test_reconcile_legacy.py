"""Synthetic-fixture tests for `scripts/reconcile_legacy.py`.

**These are not a legacy rehearsal.** Every row here is fabricated in this file.
No real `dashboard.db`, no real attendance, no real person. ADR 0002 decision 2
(consolidate vs. adapter) and decision 9 (access to a legacy DB copy) are both
still pending Leo, so the reconciliation tool has only ever run against the
fixtures below and against a throwaway PostgreSQL database — never against real
legacy data. Product-truth: **Built, tested on synthetic data only**.

The default run needs no PostgreSQL server: both sides are SQLite files. That is
sound because the only thing PostgreSQL changes about the comparison is datetime
awareness, and the tool states that rule per side — the snapshot side reads a
naive datetime as local wall clock in `--shift-tz`, the target side reads one as
UTC, which is what `timestamptz` hands back anyway. The target fixture therefore
stores naive **UTC** where real PostgreSQL would store aware UTC; both
canonicalize identically (pinned directly in
`test_canonical_matches_naive_local_against_aware_utc`), and the aware path runs
for real in the `SIGMA_TEST_PG_URL` test at the bottom.

The headline case is the overnight shift: `shift_date=2026-06-15` with naive
snapshot `check_in_at=2026-06-15 18:30:00` and `check_out_at=2026-06-16
02:45:00` in `Asia/Riyadh` (UTC+3) must reconcile against UTC
`2026-06-15T15:30:00+00:00` / `2026-06-15T23:45:00+00:00` with `shift_date`
unchanged on both sides.

    pytest backend/tests/test_reconcile_legacy.py -q
    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests/test_reconcile_legacy.py -q   # + the live PG case
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from backend.app.db import Base
from backend.app import models  # noqa: F401  (registers the tables on Base.metadata)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "reconcile_legacy.py"
ALEMBIC_INI = REPO_ROOT / "backend" / "alembic.ini"
PG_URL_ENV = "SIGMA_TEST_PG_URL"


def _load_script():
    """`scripts/` is not a package, so load the CLI by path (same module object
    the subprocess tests execute)."""
    spec = importlib.util.spec_from_file_location("reconcile_legacy", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["reconcile_legacy"] = module
    spec.loader.exec_module(module)
    return module


rl = _load_script()

SHIFT_TZ = "Asia/Riyadh"  # UTC+3, no DST
RIYADH = ZoneInfo(SHIFT_TZ)

requires_pg = pytest.mark.skipif(
    not os.environ.get(PG_URL_ENV),
    reason=f"{PG_URL_ENV} is not set; live PostgreSQL reconciliation skipped",
)


# --------------------------------------------------------------------------- #
# Synthetic dataset — every value below is fabricated.
# --------------------------------------------------------------------------- #

TS = datetime(2026, 6, 15, 19, 0, 0)  # naive local "written at" stamp
SHIFT = date(2026, 6, 15)
NEXT_SHIFT = date(2026, 6, 16)


def _local(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, 0)


#: (id, person_id, shift_date, check_in_at, check_out_at, status, minutes_late,
#:  chase_state, notes) — rows 1, 2 and 4 cross the 18:00–03:00 boundary.
ATTENDANCE = [
    (1, 1, SHIFT, _local(2026, 6, 15, 18, 30), _local(2026, 6, 16, 2, 45), "on_time", 0, "none",
     "synthetic overnight shift"),
    (2, 2, SHIFT, _local(2026, 6, 15, 18, 47), _local(2026, 6, 16, 3, 0), "late_15", 47, "chased",
     None),
    (3, 3, SHIFT, None, None, "no_show", 0, "needs_chase", None),
    (4, 1, NEXT_SHIFT, _local(2026, 6, 16, 18, 0), _local(2026, 6, 17, 2, 0), "on_time", 0, "none",
     "second synthetic overnight shift"),
]
OVERNIGHT_IDS = (1, 2, 4)


def _dataset() -> dict[str, list[dict[str, Any]]]:
    """Every domain table, in parent-before-child order. Datetimes are naive
    **local** here; `_as_utc_rows` converts them for the target side."""
    stamps = {"created_at": TS, "updated_at": TS}
    return {
        "users": [
            dict(id=1, username="synthetic-admin", display_name="Synthetic Admin",
                 password_hash="not-a-real-hash", role="admin", active=True,
                 must_change_password=False, last_login_at=_local(2026, 6, 15, 18, 5), **stamps),
            dict(id=2, username="synthetic-viewer", display_name="Synthetic Viewer",
                 password_hash="not-a-real-hash", role="viewer", active=False,
                 must_change_password=True, last_login_at=None, **stamps),
        ],
        "people": [
            dict(id=1, slug="synthetic-person-01", display_name="Synthetic Person 01",
                 active=True, sort_order=10, **stamps),
            dict(id=2, slug="synthetic-person-02", display_name="Synthetic Person 02",
                 active=True, sort_order=20, **stamps),
            dict(id=3, slug="synthetic-person-03", display_name="Synthetic Person 03",
                 active=False, sort_order=30, **stamps),
        ],
        "attendance_policy": [
            dict(id=1, shift_start_local="18:00", shift_end_local="03:00", grace_minutes=15,
                 free_lates_per_week=1, week_start="monday", charge_amount_uzs=0, currency="UZS",
                 **stamps),
        ],
        "project_topics": [
            dict(topic_id="synthetic-topic-1", title="Synthetic Topic 1", active=True, **stamps),
        ],
        "attendance_records": [
            dict(id=rid, person_id=pid, shift_date=sd, check_in_at=cin, check_out_at=cout,
                 status=status, minutes_late=late, chase_state=chase, notes=notes, **stamps)
            for rid, pid, sd, cin, cout, status, late, chase, notes in ATTENDANCE
        ],
        "reports": [
            dict(id=1, person_id=1, report_date=SHIFT, summary="Synthetic report body.",
                 extras=None, rating=72, missing=False, source_topic="synthetic-topic-1", **stamps),
            dict(id=2, person_id=2, report_date=SHIFT, summary="Synthetic missing report.",
                 extras=None, rating=None, missing=True, source_topic=None, **stamps),
        ],
        "assignments": [
            dict(id=1, person_id=1, assignment="Synthetic assignment text.",
                 source_topic="synthetic-topic-1", since_date=SHIFT, active=True, **stamps),
        ],
        "goals": [
            dict(id=1, slug="synthetic-goal-01", title="Synthetic Goal 01", owner_person_id=1,
                 topic_id="synthetic-topic-1", deadline=date(2026, 7, 15), status="active",
                 progress_percent=40, last_update_at=_local(2026, 6, 15, 20, 0),
                 next_nudge_at=None, **stamps),
        ],
        "goal_logs": [
            dict(id=1, goal_id=1, body="Synthetic goal log entry.", **stamps),
        ],
        "project_conditions": [
            dict(id=1, topic_id="synthetic-topic-1", summary="Synthetic condition summary.",
                 last_activity_at=_local(2026, 6, 15, 21, 30), open_items_json="[]", **stamps),
        ],
        "project_logs": [
            dict(id=1, topic_id="synthetic-topic-1", body="Synthetic project log.", **stamps),
        ],
        "evaluations": [
            dict(id=1, person_id=1, period_start=date(2026, 6, 1), period_end=date(2026, 6, 7),
                 grade="Good", what="synthetic what", how="synthetic how", why="synthetic why",
                 composite_score=80, **stamps),
        ],
        "feedback": [
            dict(id=1, person_id=1, feedback_date=SHIFT, note="Synthetic feedback note.",
                 source=None, grade_adjustment=0, **stamps),
        ],
        "sheet_sync_runs": [
            dict(id=1, sync_type="attendance", status="success",
                 started_at=_local(2026, 6, 15, 18, 1), finished_at=_local(2026, 6, 15, 18, 2),
                 error_message=None, **stamps),
        ],
        "audit_logs": [
            dict(id=1, actor="synthetic-admin", action="synthetic.action", resource="people/1",
                 detail_json="{}", created_at=TS),
        ],
    }


def _to_utc_naive(value: datetime) -> datetime:
    """Local wall clock → the UTC wall clock PostgreSQL would return."""
    return value.replace(tzinfo=RIYADH).astimezone(timezone.utc).replace(tzinfo=None)


def _to_utc_aware(value: datetime) -> datetime:
    return value.replace(tzinfo=RIYADH).astimezone(timezone.utc)


def _as_utc_rows(
    rows: list[dict[str, Any]], *, aware: bool = False
) -> list[dict[str, Any]]:
    convert = _to_utc_aware if aware else _to_utc_naive
    # `datetime` subclasses `date`, so plain dates (shift_date, report_date…) are
    # untouched by the isinstance test below — they must stay calendar dates.
    return [
        {k: (convert(v) if isinstance(v, datetime) else v) for k, v in row.items()}
        for row in rows
    ]


def _populate(engine: Engine, *, utc: bool, aware: bool = False) -> None:
    with engine.begin() as conn:
        for table_name, rows in _dataset().items():
            table = Base.metadata.tables[table_name]
            conn.execute(table.insert(), _as_utc_rows(rows, aware=aware) if utc else rows)


def _sqlite_engine(path: Path) -> Engine:
    return create_engine(f"sqlite+pysqlite:///{path}")


# --------------------------------------------------------------------------- #
# Fixture pair: a "snapshot" (naive local) and a PostgreSQL stand-in (UTC)
# --------------------------------------------------------------------------- #


@dataclass
class Pair:
    snapshot_path: Path
    snapshot: Engine
    target: Engine

    def reconcile(self, **kwargs: Any):
        kwargs.setdefault("shift_tz", SHIFT_TZ)
        return rl.reconcile_databases(self.snapshot, self.target, **kwargs)

    def readonly_reconcile(self, **kwargs: Any):
        """Same run, but through the strictly read-only URL the CLI uses."""
        kwargs.setdefault("shift_tz", SHIFT_TZ)
        engine = create_engine(rl.sqlite_readonly_url(self.snapshot_path))
        try:
            return rl.reconcile_databases(engine, self.target, **kwargs)
        finally:
            engine.dispose()

    def update(self, side: str, table_name: str, pk: int | str, **values: Any) -> None:
        table = Base.metadata.tables[table_name]
        pk_col = list(table.primary_key.columns)[0]
        with getattr(self, side).begin() as conn:
            conn.execute(table.update().where(pk_col == pk).values(**values))

    def update_unchecked(self, side: str, table_name: str, pk: int | str, **values: Any) -> None:
        """Write a value the CHECK constraint forbids.

        Legacy SQLite really does hold values the current CHECK would reject —
        `off_day` had to be added by a hand-rolled table rebuild
        (`backend/app/bootstrap.py:13-45`) — so the tool has to cope with them.
        `PRAGMA ignore_check_constraints` reproduces that without hand-building a
        second schema; it is reset immediately so the pooled connection does not
        carry it into the next statement.
        """
        table = Base.metadata.tables[table_name]
        pk_col = list(table.primary_key.columns)[0]
        with getattr(self, side).begin() as conn:
            conn.exec_driver_sql("PRAGMA ignore_check_constraints = ON")
            try:
                conn.execute(table.update().where(pk_col == pk).values(**values))
            finally:
                conn.exec_driver_sql("PRAGMA ignore_check_constraints = OFF")

    def insert(self, side: str, table_name: str, **values: Any) -> None:
        table = Base.metadata.tables[table_name]
        with getattr(self, side).begin() as conn:
            conn.execute(table.insert().values(**values))

    def delete(self, side: str, table_name: str, pk: int | str) -> None:
        table = Base.metadata.tables[table_name]
        pk_col = list(table.primary_key.columns)[0]
        with getattr(self, side).begin() as conn:
            conn.execute(table.delete().where(pk_col == pk))


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[Pair]:
    snapshot_path = tmp_path / "dashboard-snapshot.db"
    target_path = tmp_path / "target.db"
    snapshot = _sqlite_engine(snapshot_path)
    target = _sqlite_engine(target_path)

    Base.metadata.create_all(snapshot)
    Base.metadata.create_all(target)
    # The legacy app predates ADR 0003 sessions, so a real snapshot has no
    # `auth_sessions` table at all. Drop it to exercise the PG-only skip path.
    with snapshot.begin() as conn:
        conn.exec_driver_sql("DROP TABLE auth_sessions")

    _populate(snapshot, utc=False)
    _populate(target, utc=True)
    try:
        yield Pair(snapshot_path, snapshot, target)
    finally:
        snapshot.dispose()
        target.dispose()


def _failed(report) -> set[str]:
    return report.failed_check_names


def _messages(report, check: str) -> str:
    return " | ".join(m for c in report.checks if c.check == check and not c.ok for m in c.errors)


# --------------------------------------------------------------------------- #
# Canonicalization: the naive-local vs aware-UTC rule itself
# --------------------------------------------------------------------------- #


def test_canonical_matches_naive_local_against_aware_utc() -> None:
    """The contract the whole tool rests on: a naive local snapshot value and an
    aware UTC target value canonicalize identically iff they are the same
    instant."""
    naive_local = _local(2026, 6, 15, 18, 30)
    aware_utc = datetime(2026, 6, 15, 15, 30, tzinfo=timezone.utc)

    assert rl.canonical(naive_local, RIYADH) == "2026-06-15T15:30:00.000000+00:00"
    assert rl.canonical(aware_utc, timezone.utc) == rl.canonical(naive_local, RIYADH)
    # Naive UTC on the target side (how the SQLite stand-in stores it) agrees too.
    assert rl.canonical(_to_utc_naive(naive_local), timezone.utc) == rl.canonical(
        naive_local, RIYADH
    )
    # One hour off is one hour off.
    assert rl.canonical(naive_local + timedelta(hours=1), RIYADH) != rl.canonical(
        aware_utc, timezone.utc
    )
    # Booleans and NULLs normalize across dialects (SQLite 0/1 vs PG true/false).
    assert rl.canonical(True, timezone.utc) == "true"
    assert rl.canonical(1, timezone.utc) == "1"
    assert rl.canonical(None, timezone.utc) == rl.NULL_TOKEN
    assert rl.display(rl.NULL_TOKEN) == "NULL"
    # A date stays a calendar date — shift_date must never become an instant.
    assert rl.canonical(SHIFT, RIYADH) == "2026-06-15"


# --------------------------------------------------------------------------- #
# 1. Clean match
# --------------------------------------------------------------------------- #


def test_clean_match_passes_every_check_category(pair: Pair) -> None:
    report = pair.reconcile()

    assert report.ok, report.errors()
    assert set(rl.CHECK_NAMES) == {c.check for c in report.checks}
    for name in rl.CHECK_NAMES:
        assert [c for c in report.checks if c.check == name], f"no {name} results"
    # 15 domain tables; auth_sessions is skipped as PG-only, not failed.
    assert len(report.tables) == 15
    assert set(report.skipped) == {"auth_sessions"}
    assert "pg only" in report.skipped["auth_sessions"]
    assert "attendance_records" in report.tables
    assert report.warnings() == []


def test_clean_match_exits_zero_through_the_library_entrypoint(pair: Pair) -> None:
    """Exit-code semantics, without needing a PostgreSQL URL for the CLI."""
    assert pair.reconcile().ok is True
    pair.update("target", "people", 2, display_name="Drifted Name")
    assert pair.reconcile().ok is False


def test_overnight_shift_rows_are_found_and_verified(pair: Pair) -> None:
    report = pair.reconcile()
    overnight = [c for c in report.checks if c.scope == "overnight_shifts"]

    assert len(overnight) == 1
    check = overnight[0]
    assert check.table == "attendance_records"
    assert check.ok, check.errors
    assert check.info["overnight_rows_found"] == len(OVERNIGHT_IDS)
    assert check.info["overnight_rows_compared"] == len(OVERNIGHT_IDS)
    assert check.info["shift_window_local"] == "18:00-03:00"


def test_overnight_shift_maps_to_the_documented_utc_instants(pair: Pair) -> None:
    """Pin the brief's example end to end: 18:30 local in, 02:45 next-day local
    out, `shift_date` unchanged."""
    table = Base.metadata.tables["attendance_records"]
    with pair.snapshot.connect() as conn:
        row = conn.execute(table.select().where(table.c.id == 1)).mappings().one()
    with pair.target.connect() as conn:
        target_row = conn.execute(table.select().where(table.c.id == 1)).mappings().one()

    assert row["check_in_at"] == datetime(2026, 6, 15, 18, 30)
    assert row["check_out_at"] == datetime(2026, 6, 16, 2, 45)
    assert rl.canonical(row["check_in_at"], RIYADH) == "2026-06-15T15:30:00.000000+00:00"
    assert rl.canonical(row["check_out_at"], RIYADH) == "2026-06-15T23:45:00.000000+00:00"
    # Check-out crossed midnight; shift_date stays the shift's start date on both sides.
    assert row["shift_date"] == SHIFT == target_row["shift_date"]
    assert row["check_out_at"].date() == NEXT_SHIFT
    assert pair.reconcile().ok


# --------------------------------------------------------------------------- #
# 2. Timezone handling failures
# --------------------------------------------------------------------------- #


def test_wrong_shift_timezone_fails_checksums_and_samples(pair: Pair) -> None:
    """Reading the snapshot as UTC instead of UTC+3 shifts every timestamp by
    three hours. Nothing else about the data changed, so the row counts, ids,
    FKs, nulls and distributions must all still pass — which is what makes the
    checksum/sample failure diagnostic."""
    report = pair.reconcile(shift_tz="UTC")

    assert report.ok is False
    assert {"table_checksums", "sampled_rows"} <= _failed(report)
    assert _failed(report) & {"row_counts", "primary_key_ids", "foreign_keys", "null_counts"} == set()
    assert "--shift-tz" in _messages(report, "sampled_rows")
    # Every table carrying a datetime drifts, not just attendance.
    drifted = {c.table for c in report.failed if c.check == "table_checksums"}
    assert {"attendance_records", "users", "people", "goals"} <= drifted


def test_off_by_three_hours_timestamp_is_caught(pair: Pair) -> None:
    """An importer that stored local wall clock into `timestamptz` without
    converting: the target row reads 18:30 UTC where it should read 15:30 UTC."""
    pair.update("target", "attendance_records", 1, check_in_at=_local(2026, 6, 15, 18, 30))

    report = pair.reconcile()

    assert report.ok is False
    assert {"table_checksums", "sampled_rows"} <= _failed(report)
    assert "check_in_at" in _messages(report, "sampled_rows")
    assert "2026-06-15T15:30:00.000000+00:00" in _messages(report, "sampled_rows")
    assert "2026-06-15T18:30:00.000000+00:00" in _messages(report, "sampled_rows")


# --------------------------------------------------------------------------- #
# 3. Structural discrepancies
# --------------------------------------------------------------------------- #


def test_row_count_mismatch_is_caught(pair: Pair) -> None:
    pair.insert(
        "target", "people", id=99, slug="synthetic-person-99",
        display_name="Synthetic Person 99", active=True, sort_order=99,
        created_at=_to_utc_naive(TS), updated_at=_to_utc_naive(TS),
    )

    report = pair.reconcile()

    assert report.ok is False
    assert "row_counts" in _failed(report)
    assert "+1 in pg" in _messages(report, "row_counts")


def test_missing_id_in_pg_is_caught(pair: Pair) -> None:
    pair.delete("target", "attendance_records", 3)

    report = pair.reconcile()

    assert report.ok is False
    assert {"row_counts", "primary_key_ids"} <= _failed(report)
    assert "missing in pg" in _messages(report, "primary_key_ids")


def test_extra_id_in_pg_is_caught(pair: Pair) -> None:
    pair.insert(
        "target", "goal_logs", id=777, goal_id=1, body="Extra synthetic log.",
        created_at=_to_utc_naive(TS), updated_at=_to_utc_naive(TS),
    )

    report = pair.reconcile()

    assert report.ok is False
    assert "primary_key_ids" in _failed(report)
    assert "not in the snapshot" in _messages(report, "primary_key_ids")
    assert "777" in _messages(report, "primary_key_ids")


def test_dangling_foreign_key_is_caught(pair: Pair) -> None:
    """SQLite runs with `PRAGMA foreign_keys` off, so a snapshot can hold an
    orphan the PostgreSQL schema would have refused."""
    pair.insert(
        "snapshot", "attendance_records", id=50, person_id=9999, shift_date=date(2026, 6, 20),
        check_in_at=None, check_out_at=None, status="absent", minutes_late=0,
        chase_state="none", notes=None, created_at=TS, updated_at=TS,
    )

    report = pair.reconcile()

    assert report.ok is False
    assert "foreign_keys" in _failed(report)
    messages = _messages(report, "foreign_keys")
    assert "sqlite:" in messages and "person_id -> people" in messages and "9999" in messages


def test_null_count_mismatch_is_caught(pair: Pair) -> None:
    pair.update("target", "attendance_records", 1, notes=None)

    report = pair.reconcile()

    assert report.ok is False
    assert "null_counts" in _failed(report)
    assert "notes: NULL count differs (sqlite=2 pg=3)" in _messages(report, "null_counts")


def test_invalid_status_value_is_caught(pair: Pair) -> None:
    """A status outside `ATTENDANCE_STATUSES` is reported as out-of-domain, with
    the CHECK that would have rejected it named."""
    pair.update_unchecked("snapshot", "attendance_records", 1, status="charged")

    report = pair.reconcile()

    assert report.ok is False
    assert "value_distributions" in _failed(report)
    messages = _messages(report, "value_distributions")
    assert "out-of-domain value charged" in messages
    assert "ck_attendance_status" in messages
    assert "distribution differs" in messages


def test_out_of_range_rating_is_caught(pair: Pair) -> None:
    """`reports.rating` is the 0–100 band from the W1 rescale (`ck_report_rating`)."""
    pair.update_unchecked("snapshot", "reports", 1, rating=400)

    report = pair.reconcile()

    assert report.ok is False
    assert "value_distributions" in _failed(report)
    messages = _messages(report, "value_distributions")
    assert "out-of-domain value 400" in messages and "expected 0–100" in messages


def test_value_drift_in_a_sampled_row_is_caught(pair: Pair) -> None:
    pair.update("target", "people", 2, display_name="Quietly Renamed")

    report = pair.reconcile()

    assert report.ok is False
    assert {"table_checksums", "sampled_rows"} <= _failed(report)
    assert "display_name" in _messages(report, "sampled_rows")
    assert "Quietly Renamed" in _messages(report, "sampled_rows")
    # The checksum names the offending id instead of only saying "differs".
    checksum = next(c for c in report.failed if c.check == "table_checksums")
    assert checksum.info["differing_ids"] == ["2"]


def test_sampling_is_deterministic_for_a_given_seed(pair: Pair) -> None:
    first = pair.reconcile(sample_size=2, sample_seed=4242)
    second = pair.reconcile(sample_size=2, sample_seed=4242)
    other = pair.reconcile(sample_size=2, sample_seed=9999)

    def ids(report) -> list[str]:
        return next(
            c.info["ids"]
            for c in report.checks
            if c.check == "sampled_rows" and c.table == "attendance_records" and not c.scope
        )

    assert ids(first) == ids(second)
    assert len(ids(first)) == 2
    assert {"1", "2", "3", "4"} >= set(ids(first)) and {"1", "2", "3", "4"} >= set(ids(other))


def test_include_auth_sessions_demands_the_table_on_both_sides(pair: Pair) -> None:
    """Opting in turns the documented skip into a hard requirement."""
    report = pair.reconcile(include_auth_sessions=True)

    assert report.ok is False
    assert "auth_sessions" in report.skipped
    assert "missing on: sqlite" in report.skipped["auth_sessions"]


# --------------------------------------------------------------------------- #
# 4. Read-only guarantee
# --------------------------------------------------------------------------- #


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_reconciliation_never_touches_the_snapshot_file(pair: Pair) -> None:
    """Hash, size, mtime and the absence of journal/WAL sidecars, before and
    after a full run through the `mode=ro` URL."""
    before_digest = _digest(pair.snapshot_path)
    before_stat = pair.snapshot_path.stat()
    sidecars_before = sorted(p.name for p in pair.snapshot_path.parent.iterdir())

    report = pair.readonly_reconcile()

    assert report.ok, report.errors()
    assert _digest(pair.snapshot_path) == before_digest
    after_stat = pair.snapshot_path.stat()
    assert after_stat.st_mtime_ns == before_stat.st_mtime_ns
    assert after_stat.st_size == before_stat.st_size
    assert sorted(p.name for p in pair.snapshot_path.parent.iterdir()) == sidecars_before
    for suffix in ("-journal", "-wal", "-shm"):
        assert not pair.snapshot_path.with_name(pair.snapshot_path.name + suffix).exists()


def test_readonly_url_refuses_writes(pair: Pair) -> None:
    """The `mode=ro` URL is the guarantee, not a convention: a write attempt
    fails at the SQLite layer."""
    engine = create_engine(rl.sqlite_readonly_url(pair.snapshot_path))
    try:
        with pytest.raises(Exception) as excinfo:
            with engine.begin() as conn:
                conn.execute(text("UPDATE people SET display_name = 'nope' WHERE id = 1"))
        assert "readonly" in str(excinfo.value).lower()
    finally:
        engine.dispose()
    assert "mode=ro" in rl.sqlite_readonly_url(pair.snapshot_path)


# --------------------------------------------------------------------------- #
# 5. CLI argument handling — no credential may ever reach the output
# --------------------------------------------------------------------------- #

SECRET = "p4ssw0rd-should-never-be-printed"
BAD_URLS = [
    pytest.param(f"mysql://admin:{SECRET}@db.internal:3306/sigma", id="wrong-scheme"),
    pytest.param(f"postgresql://admin:{SECRET}@db.internal:5432", id="no-database"),
    pytest.param(f"admin:{SECRET}@db.internal/sigma", id="no-scheme"),
    pytest.param(f"postgresql://admin:{SECRET}@db.internal:not-a-port/sigma", id="unparseable"),
]


@pytest.mark.parametrize("url", BAD_URLS)
def test_resolve_pg_url_rejects_without_leaking(url: str) -> None:
    with pytest.raises(rl.CliError) as excinfo:
        rl.resolve_pg_url(url)
    assert SECRET not in str(excinfo.value)
    assert "admin" not in str(excinfo.value)
    assert "db.internal" not in str(excinfo.value)


def test_resolve_pg_url_normalizes_to_psycopg() -> None:
    assert rl.resolve_pg_url("postgresql://localhost/sigma") == "postgresql+psycopg://localhost/sigma"
    assert rl.resolve_pg_url("postgres://localhost/sigma") == "postgresql+psycopg://localhost/sigma"
    assert (
        rl.resolve_pg_url("postgresql+psycopg://localhost/sigma")
        == "postgresql+psycopg://localhost/sigma"
    )


def _run_cli(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    environment = {k: v for k, v in os.environ.items() if k != "SIGMA_DATABASE_URL"}
    environment.update(env or {})
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        cwd=REPO_ROOT, env=environment, capture_output=True, text=True, timeout=300,
    )


@pytest.mark.parametrize("url", BAD_URLS)
def test_cli_rejects_bad_url_with_exit_2_and_no_credentials(pair: Pair, url: str) -> None:
    result = _run_cli("--sqlite", str(pair.snapshot_path), "--pg-url", url)

    assert result.returncode == 2, result.stderr
    combined = result.stdout + result.stderr
    assert SECRET not in combined
    assert "db.internal" not in combined
    assert "reconcile_legacy:" in result.stderr


def test_cli_rejects_a_missing_snapshot_and_a_bad_timezone(pair: Pair, tmp_path: Path) -> None:
    missing = _run_cli(
        "--sqlite", str(tmp_path / "nope.db"), "--pg-url", "postgresql://localhost/sigma"
    )
    assert missing.returncode == 2
    assert "snapshot not found" in missing.stderr

    bad_tz = _run_cli(
        "--sqlite", str(pair.snapshot_path),
        "--pg-url", "postgresql://localhost/sigma",
        "--shift-tz", "Mars/Olympus_Mons",
    )
    assert bad_tz.returncode == 2
    assert "not a known IANA time zone" in bad_tz.stderr


def test_cli_without_a_target_explains_itself(pair: Pair) -> None:
    result = _run_cli("--sqlite", str(pair.snapshot_path))
    assert result.returncode == 2
    assert "SIGMA_DATABASE_URL" in result.stderr


# --------------------------------------------------------------------------- #
# 6. Live PostgreSQL — skipped unless SIGMA_TEST_PG_URL is set
# --------------------------------------------------------------------------- #


@pytest.fixture
def throwaway_pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A uniquely-named database, migrated with `alembic upgrade head`, dropped
    afterwards.

    `SIGMA_TEST_PG_URL` is a maintenance connection, never the database under
    test: the URL it names is only connected to, so a stray env var cannot cost
    anyone their own database. Same contract as
    `backend/tests/test_alembic_baseline.py`.
    """
    from alembic import command as alembic_command
    from alembic.config import Config

    admin_url = make_url(rl._normalize_pg_url(os.environ[PG_URL_ENV]))
    db_name = f"sigma_reconcile_test_{uuid.uuid4().hex[:8]}"
    target = admin_url.set(database=db_name)
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        try:
            url = target.render_as_string(hide_password=False)
            monkeypatch.setenv("SIGMA_DATABASE_URL", url)
            alembic_command.upgrade(Config(str(ALEMBIC_INI)), "head")
            yield url
        finally:
            with admin_engine.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
    finally:
        admin_engine.dispose()


@requires_pg
def test_cli_against_live_postgres(pair: Pair, throwaway_pg: str) -> None:
    """The real thing, on synthetic rows: aware `timestamptz` values on the
    PostgreSQL side, including the 18:00–03:00 overnight shift."""
    pg_engine = create_engine(throwaway_pg)
    try:
        _populate(pg_engine, utc=True, aware=True)

        # Sanity: PostgreSQL really did return aware UTC for the overnight shift.
        table = Base.metadata.tables["attendance_records"]
        with pg_engine.connect() as conn:
            row = conn.execute(table.select().where(table.c.id == 1)).mappings().one()
        assert row["check_in_at"] == datetime(2026, 6, 15, 15, 30, tzinfo=timezone.utc)
        assert row["check_out_at"] == datetime(2026, 6, 15, 23, 45, tzinfo=timezone.utc)
        assert row["shift_date"] == SHIFT

        ok = _run_cli(
            "--sqlite", str(pair.snapshot_path), "--shift-tz", SHIFT_TZ,
            env={"SIGMA_DATABASE_URL": throwaway_pg},
        )
        assert ok.returncode == 0, ok.stdout + ok.stderr
        assert "RESULT: PASS" in ok.stdout
        assert "auth_sessions" in ok.stdout  # skipped-as-PG-only is reported, not hidden

        # Mutate exactly one field and the same command must fail.
        with pg_engine.begin() as conn:
            conn.execute(
                Base.metadata.tables["people"].update().where(
                    Base.metadata.tables["people"].c.id == 2
                ).values(display_name="Mutated On PG")
            )
        bad = _run_cli(
            "--sqlite", str(pair.snapshot_path), "--shift-tz", SHIFT_TZ,
            env={"SIGMA_DATABASE_URL": throwaway_pg},
        )
        assert bad.returncode == 1, bad.stdout + bad.stderr
        assert "RESULT: FAIL" in bad.stdout
        assert "Mutated On PG" in bad.stdout
    finally:
        pg_engine.dispose()


@requires_pg
def test_live_postgres_detects_a_wrong_shift_timezone(pair: Pair, throwaway_pg: str) -> None:
    pg_engine = create_engine(throwaway_pg)
    try:
        _populate(pg_engine, utc=True, aware=True)
        report = rl.reconcile_databases(
            create_engine(rl.sqlite_readonly_url(pair.snapshot_path)),
            pg_engine,
            shift_tz="Asia/Tashkent",  # UTC+5 instead of UTC+3
        )
        assert report.ok is False
        assert {"table_checksums", "sampled_rows"} <= report.failed_check_names
    finally:
        pg_engine.dispose()
