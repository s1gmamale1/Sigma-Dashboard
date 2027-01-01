"""Synthetic-fixture tests for `scripts/reconcile_legacy.py`.

**These are not a legacy rehearsal.** Every row here is fabricated in this file.
No real `dashboard.db`, no real attendance, no real person. ADR 0002 decision 2
(consolidate vs. adapter) and decision 9 (access to a legacy DB copy) are both
still pending Leo, so the reconciliation tool has only ever run against the
fixtures below and against a throwaway PostgreSQL database — never against real
legacy data. Product-truth: **Built, tested on synthetic data only**.

The default run needs no PostgreSQL server: both sides are SQLite files. That is
sound because the only thing PostgreSQL changes about the comparison is datetime
awareness, and the tool states its naive-reading rule **per column** — see
`scripts/reconcile_legacy.py`'s `SHIFT_LOCAL_COLUMNS`. The target fixture
therefore stores naive **UTC** where real PostgreSQL would store aware UTC; both
canonicalize identically (pinned directly in
`test_canonical_matches_naive_local_against_aware_utc`), and the aware path runs
for real in the `SIGMA_TEST_PG_URL` test at the bottom.

Two timestamp provenances run side by side in these fixtures, because the legacy
app wrote on two different clocks and conflating them is a silent three-hour
error:

* **Shift-local** — `attendance_records.check_in_at` / `check_out_at`. The
  headline case is the overnight shift: `shift_date=2026-06-15` with naive
  snapshot `check_in_at=2026-06-15 18:30:00` and `check_out_at=2026-06-16
  02:45:00` in `Asia/Riyadh` (UTC+3) reconciles against UTC
  `2026-06-15T15:30:00+00:00` / `2026-06-15T23:45:00+00:00`, with `shift_date`
  unchanged on both sides.
* **UTC metadata** — `created_at`, `updated_at`, `last_login_at`, `started_at`,
  `finished_at`, `last_update_at`, `last_activity_at`. `backend/app/db.py:14`
  generates these with `datetime.now(timezone.utc)`, so naive `16:00` in the
  snapshot means `16:00+00:00` on PostgreSQL — **not** `13:00+00:00`. The
  fixtures store them unconverted on both sides, which is what makes
  `test_wrong_shift_timezone_only_drifts_the_shift_local_columns` meaningful: a
  wrong `--shift-tz` must move the shift times and nothing else.

    pytest backend/tests/test_reconcile_legacy.py -q
    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests/test_reconcile_legacy.py -q   # + the live PG case
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Column, String, create_engine, text
from sqlalchemy.engine import Engine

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

#: `created_at`/`updated_at` for every row — naive **UTC**, because that is what
#: `backend/app/db.py:utc_now()` wrote. 16:00 UTC is 19:00 Riyadh, half an hour
#: after the 15:30 UTC check-in below; the tool's module docstring pins this same
#: value as the worked metadata example.
TS = datetime(2026, 6, 15, 16, 0, 0)
SHIFT = date(2026, 6, 15)
NEXT_SHIFT = date(2026, 6, 16)

#: Mirrors `reconcile_legacy.SHIFT_LOCAL_COLUMNS`; pinned equal in
#: `test_fixture_provenance_matches_the_tools_shift_local_columns` so the two
#: cannot drift apart silently.
SHIFT_LOCAL_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("attendance_records", "check_in_at"),
        ("attendance_records", "check_out_at"),
    }
)


def _local(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    """A naive **shift-local** wall clock — only for `SHIFT_LOCAL_FIELDS`."""
    return datetime(y, m, d, hh, mm, 0)


def _utc(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    """A naive **UTC** wall clock — every application-metadata datetime column,
    because `backend/app/db.py:utc_now()` generates them as
    `datetime.now(timezone.utc)`. Identical to `_local` in construction; the
    names carry the provenance, which is the thing that is easy to get wrong."""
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
    """Every domain table, in parent-before-child order — exactly as the snapshot
    stores it.

    Metadata datetimes (`_utc`) are naive UTC and go to the target side
    **unconverted**; the two shift-local columns (`_local`) are naive wall clock
    in `--shift-tz` and are the only values `_as_utc_rows` moves.
    """
    stamps = {"created_at": TS, "updated_at": TS}
    return {
        "users": [
            dict(id=1, username="synthetic-admin", display_name="Synthetic Admin",
                 password_hash="not-a-real-hash", role="admin", active=True,
                 must_change_password=False, last_login_at=_utc(2026, 6, 15, 15, 5), **stamps),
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
                 progress_percent=40, last_update_at=_utc(2026, 6, 15, 17, 0),
                 next_nudge_at=None, **stamps),
        ],
        "goal_logs": [
            dict(id=1, goal_id=1, body="Synthetic goal log entry.", **stamps),
        ],
        "project_conditions": [
            dict(id=1, topic_id="synthetic-topic-1", summary="Synthetic condition summary.",
                 # Same 18:30 wall clock as `check_in_at`, different provenance:
                 # if the tool ever read metadata as shift-local this row drifts.
                 last_activity_at=_utc(2026, 6, 15, 18, 30), open_items_json="[]", **stamps),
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
                 started_at=_utc(2026, 6, 15, 15, 1), finished_at=_utc(2026, 6, 15, 15, 2),
                 error_message=None, **stamps),
        ],
        "audit_logs": [
            dict(id=1, actor="synthetic-admin", action="synthetic.action", resource="people/1",
                 detail_json="{}", created_at=TS),
        ],
    }


def _to_utc_naive(value: datetime) -> datetime:
    """Shift-local wall clock → the UTC wall clock PostgreSQL would return.

    Only valid for `SHIFT_LOCAL_FIELDS`; a metadata stamp is already UTC.
    """
    return value.replace(tzinfo=RIYADH).astimezone(timezone.utc).replace(tzinfo=None)


def _to_utc_aware(value: datetime) -> datetime:
    return value.replace(tzinfo=RIYADH).astimezone(timezone.utc)


def _as_utc_rows(
    table_name: str, rows: list[dict[str, Any]], *, aware: bool = False
) -> list[dict[str, Any]]:
    """The snapshot rows as the target side holds them.

    Only `SHIFT_LOCAL_FIELDS` move: those are wall clock in `Asia/Riyadh` in the
    snapshot and the same instant in UTC on the target. Every other datetime is
    already UTC in the snapshot (`utc_now()` wrote it), so it is carried over
    with its wall clock intact — converting it here would invent a three-hour
    offset that the tool, correctly, would then report as drift.

    ``aware=True`` is the real-PostgreSQL shape: same instants, tz-aware, so the
    driver stores them in ``timestamptz`` without depending on the session's
    ``TimeZone`` setting.
    """

    def convert(column: str, value: datetime) -> datetime:
        if (table_name, column) in SHIFT_LOCAL_FIELDS:
            return _to_utc_aware(value) if aware else _to_utc_naive(value)
        return value.replace(tzinfo=timezone.utc) if aware else value

    # `datetime` subclasses `date`, so plain dates (shift_date, report_date…) are
    # untouched by the isinstance test below — they must stay calendar dates.
    return [
        {k: (convert(k, v) if isinstance(v, datetime) else v) for k, v in row.items()}
        for row in rows
    ]


def _populate(engine: Engine, *, utc: bool, aware: bool = False) -> None:
    __tracebackhide__ = True
    with engine.begin() as conn:
        for table_name, rows in _dataset().items():
            table = Base.metadata.tables[table_name]
            conn.execute(
                table.insert(),
                _as_utc_rows(table_name, rows, aware=aware) if utc else rows,
            )


def _sqlite_engine(path: Path) -> Engine:
    return create_engine(f"sqlite+pysqlite:///{path}")


#: `audit_logs` as it stood before `0003_delivery_core`: the six original
#: columns, no delivery foreign keys, no `ix_audit_logs_project_created`.
#: SQLite refuses `DROP COLUMN` for a column a table constraint names, so the
#: snapshot's copy is dropped and rebuilt from this instead of altered.
PRE_W4_AUDIT_LOGS_DDL = """
CREATE TABLE audit_logs (
    id INTEGER NOT NULL,
    actor VARCHAR(80) NOT NULL,
    action VARCHAR(120) NOT NULL,
    resource VARCHAR(120) NOT NULL,
    detail_json TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id)
)
"""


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
    # A real snapshot predates every table in `PG_ONLY_TABLES` — ADR 0003
    # sessions, background jobs, the eight W4 delivery tables, W5's icons and
    # W6's four `delivery_document*` tables — and its
    # `audit_logs` still has only the six columns it had before 0003 added
    # `actor_user_id` and `project_id`. Make the snapshot genuinely pre-W4 so
    # both the PG-only skip path and the legacy-column projection are exercised.
    with snapshot.begin() as conn:
        for name in reversed(rl.PG_ONLY_TABLES):  # children before parents
            conn.exec_driver_sql(f"DROP TABLE {name}")
        conn.exec_driver_sql("DROP TABLE audit_logs")
        conn.exec_driver_sql(PRE_W4_AUDIT_LOGS_DDL)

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


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (("a\x1fb", "c"), ("a", "b\x1fc")),
        (("a\x1f", ""), ("a", "\x1f")),
        (("a\\\x1fb", "c"), ("a\\", "b\x1fc")),
        (("a\x1fb", "c"), (r"a\x1fb", "c")),
        (("a\\b", "c"), ("ab", "c")),
        (("a\\\\b", "c"), ("a\\b", "c")),
        (('["a","b"]', "c"), ("a", '["b","c"]')),
    ],
)
def test_row_hash_preserves_cell_boundaries_and_escapes(left, right) -> None:
    columns = [Column("first", String), Column("second", String)]
    # Hashing needs no connection: exercise the real Side serialization boundary.
    side = rl.Side("sqlite", None, RIYADH)
    assert side.row_hash("example", columns, left) != side.row_hash("example", columns, right)
    assert side.row_hash("example", columns, left) == side.row_hash("example", columns, left)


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


@pytest.mark.parametrize("fold", [0, 1])
@pytest.mark.parametrize(
    ("wall", "reason"),
    [(datetime(2026, 11, 1, 1, 30), "ambiguous"),
     (datetime(2026, 3, 8, 2, 30), "nonexistent")],
)
def test_naive_dst_transition_requires_offset_provenance(wall, reason, fold) -> None:
    side = rl.Side("sqlite", None, ZoneInfo("America/New_York"))
    # A SQLite naive datetime does not carry a reliable fold bit. Neither
    # default fold=0 nor an in-memory fold=1 may silently choose an instant.
    with pytest.raises(ValueError, match=reason):
        side.canon("attendance_records", "check_in_at", wall.replace(fold=fold))
    # Metadata with the identical wall clock is UTC, not an ambiguous local time.
    assert side.canon("attendance_records", "created_at", wall) == (
        wall.isoformat(timespec="microseconds") + "+00:00"
    )


@pytest.mark.parametrize(
    ("local", "utc"),
    [("2026-01-15T18:30:00", "2026-01-15T23:30:00+00:00"),
     ("2026-07-15T18:30:00", "2026-07-15T22:30:00+00:00"),
     ("2026-11-01T01:30:00-04:00", "2026-11-01T05:30:00+00:00"),
     ("2026-11-01T01:30:00-05:00", "2026-11-01T06:30:00+00:00")],
)
def test_mixed_offsets_preserve_shift_and_metadata_provenance(local, utc) -> None:
    left = rl.Side("sqlite", None, ZoneInfo("America/New_York"))
    right = rl.Side("pg", None, timezone.utc)
    table = Base.metadata.tables["attendance_records"]
    columns = [table.c.check_in_at, table.c.created_at]
    local_value = datetime.fromisoformat(local)
    utc_value = datetime.fromisoformat(utc)
    metadata = local_value.replace(tzinfo=None)
    source = [local_value, metadata]
    target = [utc_value, metadata.replace(tzinfo=timezone.utc)]
    expected = [utc_value.isoformat(timespec="microseconds"),
                metadata.isoformat(timespec="microseconds") + "+00:00"]
    assert left.canon_row(table.name, columns, source) == expected
    assert right.canon_row(table.name, columns, target) == expected
    assert left.row_hash(table.name, columns, source) == right.row_hash(table.name, columns, target)
    # Applying the shift offset to UTC metadata must cause a discrepancy.
    assert left.row_hash(table.name, columns, source) != right.row_hash(
        table.name, columns, [utc_value, utc_value]
    )


def test_explicit_dst_fold_offsets_are_distinct_instants() -> None:
    early = datetime.fromisoformat("2026-11-01T01:30:00-04:00")
    late = datetime.fromisoformat("2026-11-01T01:30:00-05:00")
    assert rl.canonical(early, RIYADH) == "2026-11-01T05:30:00.000000+00:00"
    assert rl.canonical(late, RIYADH) == "2026-11-01T06:30:00.000000+00:00"


def test_tzinfo_without_an_offset_uses_the_naive_provenance() -> None:
    class NoOffset(tzinfo):
        def utcoffset(self, dt):
            return None

    value = datetime(2026, 6, 15, 18, 30, tzinfo=NoOffset())
    assert rl.canonical(value, RIYADH) == "2026-06-15T15:30:00.000000+00:00"


@pytest.mark.parametrize("wall", [datetime(2026, 11, 1, 1, 30), datetime(2026, 3, 8, 2, 30)])
def test_reconciliation_refuses_naive_dst_even_without_sampling(pair: Pair, wall) -> None:
    pair.update("snapshot", "attendance_records", 1, check_in_at=wall)
    report = pair.reconcile(shift_tz="America/New_York", sample_size=0)
    assert not report.ok
    assert "sqlite attendance_records.check_in_at" in _messages(report, "table_checksums")
    assert "UTC offset provenance" in _messages(report, "table_checksums")


def test_cli_explains_missing_timestamp_provenance(
    pair: Pair, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    pair.update("snapshot", "attendance_records", 1, check_in_at=datetime(2026, 11, 1, 1, 30))
    # Exercise the CLI using the two real SQLite fixture databases, with the
    # target standing in for PG as elsewhere in this test file.
    monkeypatch.setattr(
        rl, "create_engine", lambda url: pair.snapshot if url.startswith("sqlite") else pair.target,
    )
    code = rl.main([
        "--sqlite", str(pair.snapshot_path), "--pg-url", "postgresql://localhost/sigma",
        "--shift-tz", "America/New_York",
    ])
    assert code == 1
    output = capsys.readouterr()
    assert "sqlite attendance_records.check_in_at" in output.out
    assert "ambiguous" in output.out and "UTC offset provenance" in output.out
    assert "RESULT: PASS" not in output.out


# --------------------------------------------------------------------------- #
# 1. Clean match
# --------------------------------------------------------------------------- #


def test_clean_match_passes_every_check_category(pair: Pair) -> None:
    report = pair.reconcile()

    assert report.ok, report.errors()
    assert set(rl.CHECK_NAMES) == {c.check for c in report.checks}
    for name in rl.CHECK_NAMES:
        assert [c for c in report.checks if c.check == name], f"no {name} results"
    # 15 domain tables; the PG-only ones are skipped with a reason, not failed —
    # including the eight W4 delivery tables, W5's `delivery_project_icons` and W6's
    # four `delivery_document*` tables that a pre-W4 snapshot cannot have.
    assert len(report.tables) == 15
    assert set(report.skipped) == set(rl.PG_ONLY_TABLES)
    assert len(rl.PG_ONLY_TABLES) == 15
    for name in rl.PG_ONLY_TABLES:
        assert "pg only" in report.skipped[name]
    assert "pg only" in report.skipped["auth_sessions"]
    assert "--include-auth-sessions" in report.skipped["auth_sessions"]
    assert "--include-auth-sessions" not in report.skipped["background_jobs"]
    assert "runtime" in report.skipped["background_jobs"]
    assert "unconditionally skipped" in report.skipped["background_jobs"]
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


def test_wrong_shift_timezone_only_drifts_the_shift_local_columns(pair: Pair) -> None:
    """Reading the snapshot as UTC instead of UTC+3 moves the two shift-local
    columns by three hours — and **nothing else**.

    This is the signature of a wrong `--shift-tz`, and the reason the per-column
    rule matters: `created_at` and friends are UTC on both sides, so only
    `attendance_records` may drift. Counts, ids, FKs and nulls still pass, which
    is what makes the checksum/sample failure diagnostic rather than noise.
    """
    report = pair.reconcile(shift_tz="UTC")

    assert report.ok is False
    assert {"table_checksums", "sampled_rows"} <= _failed(report)
    assert _failed(report) & {"row_counts", "primary_key_ids", "foreign_keys", "null_counts"} == set()
    assert "--shift-tz" in _messages(report, "sampled_rows")
    # Exactly one table drifts: the only one with shift-local columns.
    drifted = {c.table for c in report.failed if c.check == "table_checksums"}
    assert drifted == {"attendance_records"}
    assert {c.table for c in report.failed if c.check == "sampled_rows"} == {
        "attendance_records"
    }
    # And within it, only the two shift-local columns — not `created_at`.
    messages = _messages(report, "sampled_rows")
    assert "check_in_at" in messages and "check_out_at" in messages
    assert "created_at" not in messages and "updated_at" not in messages


def test_fixture_provenance_matches_the_tools_shift_local_columns() -> None:
    """The fixture decides which columns it writes shift-local; the tool decides
    which it reads shift-local. If those two sets ever diverge, every test in
    this file passes for the wrong reason — so pin them equal."""
    assert SHIFT_LOCAL_FIELDS == rl.SHIFT_LOCAL_COLUMNS
    assert rl.METADATA_NAIVE_TZ is timezone.utc


def test_utc_metadata_and_shift_local_attendance_reconcile_side_by_side(
    pair: Pair,
) -> None:
    """The split itself, read straight off both fixture files: a metadata column
    keeps its wall clock across the two sides while `check_in_at` moves by the
    UTC offset — and the run still passes."""
    attendance = Base.metadata.tables["attendance_records"]
    conditions = Base.metadata.tables["project_conditions"]

    def one(engine: Engine, table, pk: Any) -> Any:
        pk_col = list(table.primary_key.columns)[0]
        with engine.connect() as conn:
            return conn.execute(table.select().where(pk_col == pk)).mappings().one()

    snap_att = one(pair.snapshot, attendance, 1)
    tgt_att = one(pair.target, attendance, 1)
    snap_cond = one(pair.snapshot, conditions, 1)
    tgt_cond = one(pair.target, conditions, 1)

    # Shift-local: 18:30 Riyadh in the snapshot, 15:30 UTC on the target.
    assert snap_att["check_in_at"] == datetime(2026, 6, 15, 18, 30)
    assert tgt_att["check_in_at"] == datetime(2026, 6, 15, 15, 30)
    # UTC metadata: same wall clock on both sides, deliberately the same 18:30
    # that the shift column carries, so a mixed-up rule cannot hide here.
    assert snap_cond["last_activity_at"] == datetime(2026, 6, 15, 18, 30)
    assert tgt_cond["last_activity_at"] == datetime(2026, 6, 15, 18, 30)
    assert snap_att["created_at"] == tgt_att["created_at"] == TS

    assert pair.reconcile().ok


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
        created_at=TS, updated_at=TS,  # metadata: UTC on both sides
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
        created_at=TS, updated_at=TS,  # metadata: UTC on both sides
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


#: The two W4 audit columns, each with the table its FK points at and a parent
#: row the target can actually reference. Both are `TARGET_ONLY_COLUMNS`, so the
#: snapshot has neither the column nor (for `project_id`) the parent table, and
#: the FK is checked on the target side alone — which is precisely why each one
#: needs a valid case as well as an orphan: a check that skipped the target too
#: would pass the orphan silently.
AUDIT_TARGET_ONLY_FKS = {
    "actor_user_id": ("users", 1),
    "project_id": ("delivery_projects", 1),
}


def _add_delivery_project(pair: Pair) -> None:
    """A referable `delivery_projects` row, on the target only.

    `delivery_projects` is in `PG_ONLY_TABLES`, so the row is invisible to every
    other check; the snapshot does not have the table at all.
    """
    pair.insert(
        "target", "delivery_projects", id=1, slug="synthetic-delivery-01",
        name="Synthetic Delivery 01", description="", status="active",
        created_by_user_id=1, archived_at=None, version=1, write_seq=0,
        created_at=TS, updated_at=TS,  # metadata: UTC on both sides
    )


@pytest.mark.parametrize("column", sorted(AUDIT_TARGET_ONLY_FKS))
def test_valid_target_only_audit_reference_reconciles(pair: Pair, column: str) -> None:
    """A populated `actor_user_id`/`project_id` is not drift.

    The snapshot cannot carry either column, so the whole run must still pass
    with one set on the target: the projection keeps it out of the checksums,
    the null counts and the sampled rows, and the FK resolves.
    """
    _, parent_id = AUDIT_TARGET_ONLY_FKS[column]
    _add_delivery_project(pair)
    pair.update("target", "audit_logs", 1, **{column: parent_id})

    report = pair.reconcile()

    assert report.ok, _messages(report, "foreign_keys") or report.failed_check_names
    assert report.failed_check_names == set()


@pytest.mark.parametrize("column", sorted(AUDIT_TARGET_ONLY_FKS))
def test_orphan_target_only_audit_reference_is_caught(pair: Pair, column: str) -> None:
    """An orphaned one fails `foreign_keys`, on the target side, and only there.

    SQLite stands in for PostgreSQL here and runs with `PRAGMA foreign_keys` off,
    so the orphan can be written at all — on PG17 the constraint itself refuses
    it, which is the invariant this check exists to confirm before cutover.
    """
    parent, _ = AUDIT_TARGET_ONLY_FKS[column]
    _add_delivery_project(pair)
    pair.update("target", "audit_logs", 1, **{column: 9999})

    report = pair.reconcile()

    assert report.ok is False
    assert "foreign_keys" in _failed(report)
    messages = _messages(report, "foreign_keys")
    assert "pg:" in messages and f"{column} -> {parent}" in messages and "9999" in messages
    assert "sqlite:" not in messages  # the snapshot has no such column to check
    # The column is still projected out of every value comparison.
    assert _failed(report) == {"foreign_keys"}
    assert {c.table for c in report.failed} == {"audit_logs"}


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
    pytest.param(f"postgresql://admin:{SECRET}@db.internal:5432/sigma?dbname=other", id="dbname"),
    pytest.param(f"postgresql://admin:{SECRET}@db.internal:5432/sigma?service=foo", id="service"),
    # The old `_scheme()` leak in its purest form: no `://` anywhere, so
    # `url.split("://", 1)[0]` *is* the whole credential-bearing string.
    pytest.param(f"postgres-admin:{SECRET}@db.internal", id="no-scheme-separator"),
]


@pytest.mark.parametrize("url", BAD_URLS)
def test_resolve_pg_url_rejects_without_leaking(url: str) -> None:
    __tracebackhide__ = True
    with pytest.raises(rl.CliError) as excinfo:
        rl.resolve_pg_url(url)
    assert SECRET not in str(excinfo.value)
    assert "admin" not in str(excinfo.value)
    assert "db.internal" not in str(excinfo.value)


def test_resolve_pg_url_never_echoes_the_unparsed_scheme_prefix() -> None:
    """`_scheme()` returns everything before `://` — and on a URL with no `://`
    that is the entire string. `resolve_pg_url` used to format exactly that into
    `not {scheme}://`, which printed the password of
    `admin:hunter2@db.internal/sigma`. Nothing derived from the raw text may
    appear; only `parsed.drivername`, which SQLAlchemy has matched against
    `[\\w+]+` and which therefore cannot hold userinfo, a host or a query."""
    raw = f"postgres-admin:{SECRET}@db.internal/sigma"
    # Precondition: this really is the shape that defeats the old helper.
    assert rl._scheme(raw) == raw.lower()

    with pytest.raises(rl.CliError) as excinfo:
        rl.resolve_pg_url(raw)

    message = str(excinfo.value)
    assert SECRET not in message
    assert "postgres-admin" not in message and "db.internal" not in message
    assert "value withheld" in message.lower()


def test_query_string_passwords_are_harvested_and_scrubbed() -> None:
    """`?password=` is a documented libpq keyword, so a URL can carry a
    credential with empty userinfo. Anything this tool did not write (a driver
    message, a dialect error) is pushed through `_redact`, which can only scrub
    what `_remember_secret` harvested."""
    url = f"postgresql://postgres@/sigma?host=/tmp&port=5432&password={SECRET}"
    rl._remember_secret(url)

    assert rl._redact(f"connection failed: password={SECRET} rejected") == (
        "connection failed: password=*** rejected"
    )
    assert SECRET not in rl._redact(f"Received non-integer port arguments: ('{SECRET}',)")


def test_resolve_pg_url_normalizes_to_psycopg() -> None:
    assert rl.resolve_pg_url("postgresql://localhost/sigma") == "postgresql+psycopg://localhost/sigma"
    assert rl.resolve_pg_url("postgres://localhost/sigma") == "postgresql+psycopg://localhost/sigma"
    assert (
        rl.resolve_pg_url("postgresql+psycopg://localhost/sigma")
        == "postgresql+psycopg://localhost/sigma"
    )


def _run_cli(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    __tracebackhide__ = True
    environment = {k: v for k, v in os.environ.items() if k != "SIGMA_DATABASE_URL"}
    environment.update(env or {})
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        cwd=REPO_ROOT, env=environment, capture_output=True, text=True, timeout=300,
    )


@pytest.mark.parametrize("url", BAD_URLS)
def test_cli_rejects_bad_url_with_exit_2_and_no_credentials(pair: Pair, url: str) -> None:
    __tracebackhide__ = True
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


# A URL that *parses* but that the psycopg dialect then rejects: `?port=` is a
# query parameter, so `resolve_pg_url` sees a well-formed PostgreSQL URL naming
# a database and `create_engine` is the thing that dies — with the offending
# value in its message. Putting the password in `?port=` makes the leak visible.
BAD_PORT_URLS = [
    pytest.param(f"postgresql://admin:{SECRET}@db.internal/sigma?port=BAD", id="port-BAD"),
    pytest.param(
        f"postgresql://postgres@/sigma?host=/tmp&port={SECRET}&password={SECRET}",
        id="port-is-the-password",
    ),
]


@pytest.mark.parametrize("url", BAD_PORT_URLS)
def test_cli_rejects_a_dialect_rejected_url_without_leaking(pair: Pair, url: str) -> None:
    """`create_engine` used to run outside the redacting boundary, so this exact
    input printed `ArgumentError: Received non-integer port arguments:
    ('<password>',)` with a full traceback."""
    __tracebackhide__ = True
    result = _run_cli("--sqlite", str(pair.snapshot_path), "--pg-url", url)

    assert result.returncode == 2, result.stdout + result.stderr
    combined = result.stdout + result.stderr
    assert SECRET not in combined
    assert "db.internal" not in combined
    assert "Traceback" not in combined
    assert "could not build the database engines" in result.stderr


def test_cli_refuses_a_json_out_that_would_destroy_the_snapshot(pair: Pair) -> None:
    """`--json-out` is an unconditional overwrite and the snapshot is the one
    irreplaceable artefact in the procedure. Refused before a byte is read, so
    the file is byte-identical afterwards."""
    before = _digest(pair.snapshot_path)
    before_stat = pair.snapshot_path.stat()

    result = _run_cli(
        "--sqlite", str(pair.snapshot_path),
        "--pg-url", "postgresql://localhost/sigma",
        "--json-out", str(pair.snapshot_path),
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "points at the --sqlite snapshot itself" in result.stderr
    assert _digest(pair.snapshot_path) == before
    assert pair.snapshot_path.stat().st_size == before_stat.st_size
    assert pair.snapshot_path.stat().st_mtime_ns == before_stat.st_mtime_ns


def test_cli_refuses_a_json_out_aimed_at_the_snapshot_through_a_symlink(
    pair: Pair, tmp_path: Path
) -> None:
    """Same file, spelled differently. `resolve()` is what catches it."""
    link = tmp_path / "report-link.json"
    link.symlink_to(pair.snapshot_path)
    before = _digest(pair.snapshot_path)

    result = _run_cli(
        "--sqlite", str(pair.snapshot_path),
        "--pg-url", "postgresql://localhost/sigma",
        "--json-out", str(link),
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "points at the --sqlite snapshot itself" in result.stderr
    assert _digest(pair.snapshot_path) == before


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_cli_refuses_a_json_out_aimed_at_a_snapshot_sidecar(pair: Pair, suffix: str) -> None:
    sidecar = pair.snapshot_path.with_name(pair.snapshot_path.name + suffix)
    sidecar.write_bytes(b"not really a sidecar, but it is the path SQLite would use")
    before = sidecar.read_bytes()

    result = _run_cli(
        "--sqlite", str(pair.snapshot_path),
        "--pg-url", "postgresql://localhost/sigma",
        "--json-out", str(sidecar),
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert f"snapshot's {suffix} sidecar" in result.stderr
    assert sidecar.read_bytes() == before


def test_json_out_next_to_the_snapshot_is_allowed(pair: Pair, tmp_path: Path) -> None:
    """The guard must not be a blanket ban on the snapshot's directory — only
    the snapshot and its own sidecars are refused."""
    target = pair.snapshot_path.with_name(pair.snapshot_path.name + ".report.json")
    rl.check_json_out_target(str(target), pair.snapshot_path)  # does not raise
    rl.check_json_out_target(str(tmp_path / "elsewhere.json"), pair.snapshot_path)


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
@pytest.mark.parametrize("exists", [False, True])
@pytest.mark.parametrize("output_alias", ["direct", "symlink", "parent"])
def test_json_guard_resolves_snapshot_before_deriving_sidecars(
    tmp_path: Path, suffix: str, exists: bool, output_alias: str,
) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    snapshot = real_dir / "snapshot.db"
    snapshot.write_bytes(b"synthetic snapshot")
    snapshot_alias = tmp_path / "input-link.db"
    snapshot_alias.symlink_to(snapshot)
    sidecar = snapshot.with_name(snapshot.name + suffix)
    if exists:
        sidecar.write_bytes(b"synthetic sidecar")
    target = sidecar
    if output_alias == "symlink":
        target = tmp_path / "output-link.json"
        target.symlink_to(sidecar)  # Also exercises a dangling final link.
    elif output_alias == "parent":
        parent = tmp_path / "parent-link"
        parent.symlink_to(real_dir, target_is_directory=True)
        target = parent / sidecar.name
    with pytest.raises(rl.CliError, match="sidecar"):
        rl.check_json_out_target(str(target), snapshot_alias)
    assert snapshot.read_bytes() == b"synthetic snapshot"
    assert sidecar.exists() is exists
    if exists:
        assert sidecar.read_bytes() == b"synthetic sidecar"


@pytest.mark.parametrize("alias", ["direct", "symlink", "parent", "hardlink"])
def test_json_guard_refuses_existing_output(tmp_path: Path, alias: str) -> None:
    snapshot = tmp_path / "snapshot.db"
    snapshot.write_bytes(b"synthetic snapshot")
    real = tmp_path / "previous-report.json"
    real.write_bytes(b"previous report must survive")
    target = real
    if alias == "symlink":
        target = tmp_path / "report-link.json"
        target.symlink_to(real)
    elif alias == "parent":
        parent = tmp_path / "parent-link"
        parent.symlink_to(tmp_path, target_is_directory=True)
        target = parent / real.name
    elif alias == "hardlink":
        target = tmp_path / "report-hardlink.json"
        target.hardlink_to(real)
    with pytest.raises(rl.CliError, match="exists"):
        rl.check_json_out_target(str(target), snapshot)
    assert real.read_bytes() == b"previous report must survive"


def test_json_guard_refuses_dangling_output_link(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.db"
    snapshot.write_bytes(b"synthetic snapshot")
    absent = tmp_path / "absent.json"
    target = tmp_path / "report-link.json"
    target.symlink_to(absent)
    with pytest.raises(rl.CliError, match="symlink"):
        rl.check_json_out_target(str(target), snapshot)
    assert not absent.exists()
    assert target.is_symlink()


def test_json_guard_allows_new_output_under_symlinked_parent(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.db"
    snapshot.write_bytes(b"synthetic snapshot")
    parent = tmp_path / "parent-link"
    parent.symlink_to(tmp_path, target_is_directory=True)
    rl.check_json_out_target(str(parent / "new-report.json"), parent / snapshot.name)
    with pytest.raises(rl.CliError, match="snapshot itself"):
        rl.check_json_out_target(str(parent / snapshot.name), snapshot)


def test_json_guard_refuses_symlink_loop(tmp_path: Path) -> None:
    target = tmp_path / "loop"
    target.symlink_to(target)
    with pytest.raises(rl.CliError, match="resolve"):
        rl.check_json_out_target(str(target), tmp_path / "snapshot.db")


@pytest.mark.parametrize("link_stage", ["reconciliation", "open", "none"])
def test_cli_creates_report_without_overwriting_late_symlink(
    pair: Pair, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, link_stage: str,
) -> None:
    target = tmp_path / "report.json"
    protected = tmp_path / "existing.json"
    protected.write_bytes(b"existing content")
    report = pair.reconcile()

    def reconcile(*args, **kwargs):
        if link_stage == "reconciliation":
            target.symlink_to(protected)
        return report

    original_open = Path.open

    def open_with_late_link(path, *args, **kwargs):
        if path == target and link_stage == "open":
            target.symlink_to(protected)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_with_late_link)
    monkeypatch.setattr(
        rl, "create_engine", lambda url: pair.snapshot if url.startswith("sqlite") else pair.target,
    )
    monkeypatch.setattr(rl, "reconcile_databases", reconcile)
    code = rl.main([
        "--sqlite", str(pair.snapshot_path), "--pg-url", "postgresql://localhost/sigma",
        "--json-out", str(target),
    ])
    assert protected.read_bytes() == b"existing content"
    if link_stage == "none":
        assert code == 0
        assert json.loads(target.read_text()) == report.to_dict()
    else:
        assert code == 2
        assert "refusing" in capsys.readouterr().err.lower()


def test_sample_size_zero_samples_no_rows(pair: Pair) -> None:
    """`--sample-size 0` disables the row-by-row comparison and says so. The
    other six checks still run, so a structural discrepancy is still caught."""
    report = pair.reconcile(sample_size=0)

    assert report.ok, report.errors()
    sampled = [c for c in report.checks if c.check == "sampled_rows"]
    assert sampled, "sampled_rows must still be reported, with zero rows in it"
    assert all(c.info.get("ids", []) == [] for c in sampled if not c.scope)
    assert report.overnight_rows_compared == 0
    # Found is a separate fact from compared: the snapshot still holds them.
    assert report.overnight_rows_found == len(OVERNIGHT_IDS)
    assert "(sampling disabled)" in rl.render(report)

    # The drift a sample would have caught now slips past sampled_rows, but the
    # checksum does not depend on sampling and still fails the run.
    pair.update("target", "people", 2, display_name="Quietly Renamed")
    after = pair.reconcile(sample_size=0)
    assert after.ok is False
    assert "table_checksums" in _failed(after)
    assert "sampled_rows" not in _failed(after)


def test_text_output_reports_the_overnight_shift_count_on_a_pass(pair: Pair) -> None:
    """A PASS has to say whether the 18:00–03:00 boundary was exercised at all.
    A silent zero reads like a verified boundary and is not one."""
    text_output = rl.render(pair.reconcile())

    assert "RESULT: PASS" in text_output
    assert (
        f"overnight shifts: {len(OVERNIGHT_IDS)} found in the snapshot,"
        f" {len(OVERNIGHT_IDS)} compared (18:00-03:00 local)"
    ) in text_output
    # ...and the timestamp-provenance split is stated in the same header.
    assert "attendance_records.check_in_at" in text_output
    assert "attendance_records.check_out_at" in text_output
    assert "metadata" in text_output


def test_text_output_reports_a_zero_overnight_count_too(pair: Pair) -> None:
    """The counterpart: with no overnight row in the snapshot the line is still
    printed, reading 0 — that is the whole point of printing it on a PASS."""
    for row_id in OVERNIGHT_IDS:
        for side in ("snapshot", "target"):
            pair.delete(side, "attendance_records", row_id)

    report = pair.reconcile()

    assert report.ok, report.errors()
    assert "overnight shifts: 0 found in the snapshot, 0 compared" in rl.render(report)


# --------------------------------------------------------------------------- #
# 5b. Stored credentials never reach the report (W2 round 2)
#
# A password hash is still a credential: publishing `users.password_hash` into
# the text report *and* the JSON artefact hands an offline cracker everything it
# needs. The mismatch must still be caught — a hash that differs between the two
# databases is a real discrepancy — so this is specifically a test that the
# *value* is withheld while the *finding* survives.
# --------------------------------------------------------------------------- #

#: An obviously-fake digest, long enough to be unmistakable in any output.
HASH_CANARY = "canary-hash-0123456789abcdef-NOT-A-REAL-CREDENTIAL"


def _report_surfaces(report: Any) -> tuple[str, str]:
    """Both published forms of a report: the text render and the JSON artefact."""
    return rl.render(report), json.dumps(report.to_dict())


def test_a_mismatched_password_hash_fails_the_run_without_publishing_the_hash(
    pair: Pair,
) -> None:
    """`users.password_hash` differs between the two sides.

    The run must fail (sampled_rows catches it, and so does the checksum), and
    neither published surface may carry the value — not the text report, not the
    JSON. The row id and the field name are reported instead, which is everything
    an operator needs to go and look.
    """
    # `updated_at=TS` is passed explicitly because `TimestampMixin.onupdate`
    # would otherwise rewrite it and add a second, unrelated diff to the row.
    pair.update("target", "users", 1, password_hash=HASH_CANARY, updated_at=TS)

    report = pair.reconcile()
    text_output, json_output = _report_surfaces(report)

    assert report.ok is False
    assert "sampled_rows" in _failed(report)
    assert HASH_CANARY not in text_output, "the hash reached the text report"
    assert HASH_CANARY not in json_output, "the hash reached the JSON report"
    # ...and the finding is still legible: table, row id, field, redacted marker.
    assert "FAIL users" in text_output
    assert f"id=1 password_hash: sqlite={rl.REDACTED_TOKEN} pg={rl.REDACTED_TOKEN}" in text_output
    assert "credential column" in text_output
    # The *other* side's value is a credential too, and it is a fixture value —
    # pin that it is withheld as well, not just the one that was changed.
    assert "not-a-real-hash" not in text_output
    assert "not-a-real-hash" not in json_output


def test_a_mismatched_auth_session_hash_is_also_withheld(pair: Pair) -> None:
    """`auth_sessions.token_hash` / `csrf_hash`, the other credential columns.

    The legacy snapshot predates ADR 0003 sessions, so `pair` drops the table
    entirely and the default run skips it. Recreating it on both sides and
    passing `--include-auth-sessions` is what puts those columns under the same
    comparison as `users.password_hash`.
    """
    table = Base.metadata.tables["auth_sessions"]
    with pair.snapshot.begin() as conn:
        table.create(conn)
    snapshot_hash = "a" * 64
    rows = [
        dict(id=1, user_id=1, token_hash=snapshot_hash, csrf_hash="b" * 64,
             created_at=TS, expires_at=_utc(2026, 6, 16, 16, 0),
             last_used_at=_utc(2026, 6, 15, 16, 30), revoked_at=None),
    ]
    for side in (pair.snapshot, pair.target):
        with side.begin() as conn:
            conn.execute(table.insert(), rows)
    pair.update("target", "auth_sessions", 1, token_hash=HASH_CANARY)

    report = pair.reconcile(include_auth_sessions=True)
    text_output, json_output = _report_surfaces(report)

    assert report.ok is False
    assert HASH_CANARY not in text_output and HASH_CANARY not in json_output
    # The snapshot side's hash is a credential too, not just the changed one.
    assert snapshot_hash not in text_output and snapshot_hash not in json_output
    assert "FAIL auth_sessions" in text_output
    assert f"id=1 token_hash: sqlite={rl.REDACTED_TOKEN} pg={rl.REDACTED_TOKEN}" in text_output


def test_sensitive_columns_are_recognised_by_name_not_by_a_hand_list() -> None:
    """The rule is read off the column name so a future `*_hash` / `*_token`
    column is covered the day it is added.

    Booleans are the one exemption, and `users.must_change_password` is why:
    it matches `password` by name, has exactly two possible values, and its
    distribution is a useful signal rather than a secret.
    """
    users = Base.metadata.tables["users"]
    sessions = Base.metadata.tables["auth_sessions"]

    assert rl.sensitive_column_names(users) == {"password_hash"}
    assert rl.sensitive_column_names(sessions) == {"token_hash", "csrf_hash"}
    assert rl.is_sensitive_column(users.c.must_change_password) is False
    assert rl.is_sensitive_column(users.c.username) is False
    # ...and the credential columns are therefore never offered to the
    # distribution check, which prints every distinct value it finds.
    assert "password_hash" not in [c.name for c in rl._distribution_columns(users)]
    assert "must_change_password" in [c.name for c in rl._distribution_columns(users)]


def test_redaction_helper_covers_the_repr_escaped_spelling() -> None:
    """The defence-in-depth denylist, fed the exact message SQLAlchemy writes.

    A password containing a newline reaches a driver message through `repr`, as
    the two characters `\\n` — which is what defeated the literal
    `str.replace(password, "***")` in W2 round 2. The boundary now withholds
    foreign text entirely (see `test_db_hardening.py`'s `1c` section); this pins
    that the fallback would also have caught it.
    """
    secret = "CANARYNEWLINE\nLEAK456"
    escaped = repr(secret)[1:-1]
    assert escaped != secret  # precondition: the two spellings really differ
    url = f"postgresql://postgres:{secret}@/sigma?host=/tmp&port={secret}&password={secret}"

    previous = set(rl._SECRETS)
    try:
        rl._remember_secret(url)
        scrubbed = rl._redact(f"Received non-integer port arguments: ('{escaped}',)")
    finally:
        rl._SECRETS.clear()
        rl._SECRETS.update(previous)

    assert secret not in scrubbed
    assert escaped not in scrubbed
    assert "CANARYNEWLINE" not in scrubbed
    assert "***" in scrubbed


# --------------------------------------------------------------------------- #
# 6. Live PostgreSQL — skipped unless SIGMA_TEST_PG_URL is set
# --------------------------------------------------------------------------- #


@pytest.fixture
def throwaway_pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A uniquely-named database, migrated with `alembic upgrade head`, dropped
    afterwards.

    `SIGMA_TEST_PG_URL` is a maintenance connection, never the database under
    test: the URL it names is only connected to, so a stray env var cannot cost
    anyone their own database.

    This used to be a hand-rolled copy of `_pg_helper`'s dance, which is exactly
    how it drifted: `admin_url.set(database=...)` keeps the query string, so a
    maintenance URL carrying `?dbname=` would have pointed the `upgrade head` and
    the DROP straight back at the supplied database. Going through the shared
    entrypoint buys the URL validation (including the `?port=` check that keeps a
    credential out of a `create_engine` error), the override stripping, and the
    `SELECT current_database()` proof that the target really is the database just
    minted.
    """
    __tracebackhide__ = True
    from backend.tests._pg_helper import migrate_to_head, throwaway_database

    with throwaway_database(prefix="sigma_reconcile_test") as target:
        url = target.render_as_string(hide_password=False)
        monkeypatch.setenv("SIGMA_DATABASE_URL", url)
        migrate_to_head(target)
        yield url


@requires_pg
def test_cli_against_live_postgres(pair: Pair, throwaway_pg: str) -> None:
    """The real thing, on synthetic rows: aware `timestamptz` values on the
    PostgreSQL side, including the 18:00–03:00 overnight shift."""
    __tracebackhide__ = True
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
    __tracebackhide__ = True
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


def test_malformed_utf8_in_credential_columns_does_not_leak_in_text_or_json(
    tmp_path: Path,
) -> None:
    """Round 4 regression: SQLite decoding errors on credential columns must not
    publish stored bytes in rendered text or JSON reports."""
    canary = "CANARY_UTF8_CRED_9182"
    bad_bytes = canary.encode("ascii") + b"\xff\xfe"

    snap_path = tmp_path / "bad_utf8_snap.db"
    target_path = tmp_path / "bad_utf8_target.db"
    snap_eng = create_engine(f"sqlite:///{snap_path}")
    target_eng = create_engine(f"sqlite:///{target_path}")
    try:
        Base.metadata.create_all(snap_eng)
        Base.metadata.create_all(target_eng)
        _populate(snap_eng, utc=False, aware=False)
        _populate(target_eng, utc=True, aware=False)

        import sqlite3

        # Inject malformed UTF-8 bytes directly via raw sqlite3 into both
        # users.password_hash and auth_sessions.token_hash.
        raw_conn = sqlite3.connect(str(snap_path))
        try:
            raw_conn.execute(
                "UPDATE users SET password_hash = CAST(? AS TEXT)",
                (bad_bytes,),
            )
            raw_conn.execute(
                "INSERT INTO auth_sessions "
                "(id, user_id, token_hash, csrf_hash, created_at, expires_at, last_used_at, revoked_at) "
                "VALUES (1, 1, CAST(? AS TEXT), 'csrf', '2026-06-15 16:00:00', '2026-06-16 16:00:00', '2026-06-15 16:00:00', NULL)",
                (bad_bytes,),
            )
            raw_conn.commit()
        finally:
            raw_conn.close()

        ro_eng = create_engine(rl.sqlite_readonly_url(snap_path))
        try:
            report = rl.reconcile_databases(
                ro_eng, target_eng, shift_tz=SHIFT_TZ, include_auth_sessions=True
            )
        finally:
            ro_eng.dispose()
    finally:
        snap_eng.dispose()
        target_eng.dispose()

    assert report.ok is False
    text_out = rl.render(report)
    json_out = json.dumps(report.to_dict())
    assert canary not in text_out
    assert canary not in json_out
    failed_subjects = {c.subject for c in report.failed}
    assert "users" in failed_subjects
    assert "auth_sessions" in failed_subjects
    aborted = [
        c for c in report.failed
        if c.subject in ("users", "auth_sessions")
        and any("check aborted" in e for e in c.errors)
    ]
    assert {c.subject for c in aborted} == {"users", "auth_sessions"}
    for check in aborted:
        joined = " ".join(check.errors)
        assert check.subject in joined
        assert "details withheld" in joined
