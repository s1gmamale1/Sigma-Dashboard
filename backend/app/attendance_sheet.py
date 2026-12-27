"""Import the wide-format HR attendance tab (`Sigma Attendnace`) into the dashboard.

Layout (per the HR Department sheet):
- Column A = Date (shift-start day).
- People occupy fixed 3-column blocks starting at column B: Arrival time / Out time / Status.
- Person names are on row 2; the data starts on row 4.

The Status column is authoritative — the dashboard mirrors the 5 HR values verbatim
(On time / Late / 15+ Late / No Show / Absent → on_time / late / late_15 / no_show / absent).
The Arrival time only sets `minutes_late` and the check-in display; there is no charge concept.
Chase state and notes are admin-owned and are never overwritten on re-sync.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .db import utc_now
from .google_sheets import (
    GoogleSheetError,
    _google_error_message,
    _parse_date,
    _quote_sheet_name,
    _service,
    _slug,
    resolve_spreadsheet_id,
)
from .jobs.queue import LeaseLostError
from .models import AttendanceRecord, SheetSyncRun
from .redaction import IMPORT_FAILED, controlled_failure, failure_message
from .services import (
    calculate_attendance_status,
    get_active_policy,
    get_or_create_person,
    shift_start_datetime,
)

logger = logging.getLogger("uvicorn.error")

PERSON_BLOCK_START = 1  # column B (0-indexed): first person's Arrival column
PERSON_BLOCK_WIDTH = 3  # Arrival, Out, Status
NAME_ROW_INDEX = 1      # row 2 (0-indexed) holds the person names
DATA_START_ROW = 4      # data begins on row 4 (1-indexed)


@dataclass
class SheetAttendanceRow:
    slug: str
    display_name: str
    shift_date: date
    arrival: str
    out: str
    status_text: str


def _parse_time(value: str) -> time | None:
    value = value.strip()
    if not value:
        return None
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p"):
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    return None


def _combine(day: date, value: str, tz: ZoneInfo) -> datetime | None:
    parsed = _parse_time(value)
    if parsed is None:
        return None
    return datetime.combine(day, parsed, tzinfo=tz)


def parse_attendance_grid(values: list[list[str]]) -> list[SheetAttendanceRow]:
    """Flatten the wide grid into one row per (person, day) that has any data."""
    rows: list[SheetAttendanceRow] = []
    if len(values) < DATA_START_ROW:
        return rows

    name_row = values[NAME_ROW_INDEX] if len(values) > NAME_ROW_INDEX else []
    blocks: list[tuple[int, str, str]] = []
    col = PERSON_BLOCK_START
    while col < len(name_row):
        name = str(name_row[col]).strip()
        if not name:
            break
        blocks.append((col, _slug(name), name))
        col += PERSON_BLOCK_WIDTH

    for raw in values[DATA_START_ROW - 1:]:
        if not raw:
            continue
        day = _parse_date(str(raw[0]).strip()) if raw and str(raw[0]).strip() else None
        if day is None:
            continue
        # Team-wide OFF DAY: Viper writes 'OFF DAY' in the first person's arrival
        # column (col B) and clears the rest of the row.
        if blocks:
            first_col = blocks[0][0]
            first_cell = str(raw[first_col]).strip() if first_col < len(raw) else ""
            other_cols = [
                c
                for col, _, _ in blocks
                for c in (col, col + 1, col + 2)
                if c != first_col
            ]
            others_blank = all(
                not (str(raw[c]).strip() if c < len(raw) else "") for c in other_cols
            )
            if _normalize_status(first_cell) == OFF_DAY_TEXT and others_blank:
                for col, slug, name in blocks:
                    rows.append(SheetAttendanceRow(slug, name, day, "OFF DAY", "", ""))
                continue
        for col, slug, name in blocks:
            arrival = str(raw[col]).strip() if col < len(raw) else ""
            out = str(raw[col + 1]).strip() if col + 1 < len(raw) else ""
            status_text = str(raw[col + 2]).strip() if col + 2 < len(raw) else ""
            if not arrival and not out and not status_text:
                continue
            rows.append(SheetAttendanceRow(slug, name, day, arrival, out, status_text))

    rows.sort(key=lambda row: row.shift_date)  # chronological → weekly-late counting is correct
    return rows


def _normalize_status(value: str) -> str:
    text = value.strip().lower().replace("-", " ")
    while "  " in text:
        text = text.replace("  ", " ")
    return text


OFF_DAY_TEXT = "off day"


def _is_off_day(arrival: str, status_text: str) -> bool:
    """Viper marks scheduled days off by writing the literal 'OFF DAY' into the
    arrival cell (per-person) or status cell; either marks the day off."""
    return _normalize_status(arrival) == OFF_DAY_TEXT or _normalize_status(status_text) == OFF_DAY_TEXT


def _minutes_late(db: Session, shift_date: date, check_in_at: datetime | None) -> int:
    if check_in_at is None:
        return 0
    start = shift_start_datetime(shift_date, get_active_policy(db))
    return max(0, int((check_in_at - start).total_seconds() // 60))


def classify_sheet_row(
    db: Session,
    shift_date: date,
    check_in_at: datetime | None,
    status_text: str,
) -> tuple[str, int] | None:
    """Map a sheet row to (status, minutes_late). The sheet Status column is authoritative
    (the 5 HR values); the arrival time only sets `minutes_late` and the check-in display.
    Returns None to skip an empty row."""
    status = _normalize_status(status_text)
    mins = _minutes_late(db, shift_date, check_in_at)
    if status in {"absent", "excused"}:
        return "absent", 0
    if status in {"no show", "no_show", "noshow"}:
        return "no_show", 0
    if status in {"on time", "on_time", "ontime", "in"}:
        return "on_time", mins
    if status in {"15+ late", "15 late", "15+late", "charged"}:
        return "late_15", mins
    if status == "late":
        return "late", mins
    # No recognizable status text → derive from the arrival time.
    if check_in_at is not None:
        return calculate_attendance_status(db, shift_date, check_in_at, None)
    return None


def _upsert_row(db: Session, row: SheetAttendanceRow, tz: ZoneInfo) -> bool:
    person = get_or_create_person(db, row.slug, row.display_name)
    if _is_off_day(row.arrival, row.status_text):
        # An OFF DAY upserts a real record so a stale no_show/late imported earlier
        # for this (person, date) is overwritten, never silently kept.
        check_in: datetime | None = None
        check_out: datetime | None = None
        status, minutes_late = "off_day", 0
    else:
        check_in = _combine(row.shift_date, row.arrival, tz)
        check_out = _combine(row.shift_date, row.out, tz)
        if check_in and check_out and check_out < check_in:
            check_out = check_out + timedelta(days=1)  # shift crosses midnight (out ~03:00)

        classified = classify_sheet_row(db, row.shift_date, check_in, row.status_text)
        if classified is None:
            return False
        status, minutes_late = classified

    record = db.scalar(
        select(AttendanceRecord).where(
            AttendanceRecord.person_id == person.id,
            AttendanceRecord.shift_date == row.shift_date,
        )
    )
    if record is None:
        record = AttendanceRecord(
            person_id=person.id, shift_date=row.shift_date, status=status, chase_state="none"
        )
        db.add(record)
    record.check_in_at = check_in
    record.check_out_at = check_out
    record.status = status
    record.minutes_late = minutes_late
    # chase_state and notes are admin-owned — intentionally not reset on re-sync.
    db.flush()
    return True


def apply_attendance_rows(db: Session, rows: list[SheetAttendanceRow], tz: ZoneInfo) -> int:
    return sum(1 for row in rows if _upsert_row(db, row, tz))


# Serializes the *DB-write half* of an attendance import so the interval auto-sync loop
# and the on-demand /attendance/import-sheet endpoint can't race on the (person, shift_date)
# upserts. Both callers run on worker threads (asyncio.to_thread / FastAPI's sync-endpoint
# threadpool), so a threading.Lock is the right primitive. The lock spans apply + commit
# (commit must be inside it, or two imports could still both insert the same row and collide
# at commit). The network fetch is deliberately *outside* the lock — each call builds its own
# client, so a slow/hung Google call can never hold the lock or starve the endpoint threadpool.
_import_lock = threading.Lock()


def _fetch_attendance_rows(settings: Settings) -> list[SheetAttendanceRow]:
    """Fetch + parse the attendance tab from Google Sheets. No DB writes, no lock."""
    if not settings.google_credentials_path:
        raise GoogleSheetError("SIGMA_GOOGLE_CREDENTIALS_PATH is not configured")
    spreadsheet_id = resolve_spreadsheet_id(settings)
    sheets = _service(settings, "sheets", "v4")
    cell_range = f"{_quote_sheet_name(settings.attendance_tab)}!A1:Z2000"
    try:
        response = (
            sheets.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=cell_range, majorDimension="ROWS")
            .execute()
        )
    except HttpError as exc:
        # Surface the same friendly message as the other sheet endpoints, not a raw HttpError repr.
        raise GoogleSheetError(_google_error_message(exc)) from exc
    values = [[str(cell) for cell in row] for row in response.get("values", [])]
    return parse_attendance_grid(values)


#: A caller-supplied ownership check, run inside the transaction that writes the
#: import. It is handed the session and the audit row (already flushed, so
#: ``run.id`` is set) and raises :class:`LeaseLostError` when the caller may no
#: longer write — see :func:`_commit_fenced`.
Fence = Callable[[Session, SheetSyncRun], None]


def _commit_fenced(db: Session, run: SheetSyncRun, fence: Fence | None) -> None:
    """Commit ``run``, the attendance rows and whatever ``fence`` writes, or none of it.

    A queued import runs under a lease that can expire mid-fetch and be taken
    over, and the taking-over worker may import *newer* data and finish first.
    The stale worker must then commit nothing at all — not the attendance rows it
    computed from the old fetch, and not a ``SheetSyncRun`` claiming it ran.

    Reading the job row and then committing is not a fence: the lease can be lost
    in between. So the ownership check is a conditional UPDATE on the job row,
    inside *this* transaction, which holds that row's lock until the commit
    below. The audit row is flushed first for two reasons: ``run.id`` becomes
    available to the fence, and on SQLite the flush is what takes the database's
    write lock, so the check happens with the writer already excluded rather than
    racing to acquire it.
    """
    db.add(run)
    db.flush()
    if fence is not None:
        fence(db, run)
    db.commit()


def _new_run(status: str, started: datetime, message: str) -> SheetSyncRun:
    return SheetSyncRun(
        sync_type="attendance_import",
        status=status,
        started_at=started,
        finished_at=utc_now(),
        error_message=message,
    )


def _record_failed_run(
    db: Session, started: datetime, message: str, *, fence: Fence | None = None
) -> SheetSyncRun:
    """Record a failed run under the lock (serialized with successful imports). Best-effort:
    if even this commit fails (e.g. SQLite write contention with an unrelated writer), roll
    back and return an unpersisted failed run rather than raise — the import contract is
    'never raises', so neither the auto-sync loop nor the endpoint can blow up on a failure.

    A ``fence`` that refuses is the one exception, and is re-raised: a worker that
    lost its lease must not leave a failed run behind either, or the audit trail
    gains a failure for an attempt whose result was discarded. That exception is
    for *fenced* callers only — see :func:`import_attendance_sheet`."""
    message = controlled_failure(message)
    try:
        db.rollback()  # drop any partial/aborted transaction from a failed apply or commit
        with _import_lock:
            run = _new_run("failed", started, message)
            _commit_fenced(db, run, fence)
            return run
    except Exception as exc:  # last resort; only a fenced refusal propagates
        if fence is not None and isinstance(exc, LeaseLostError):
            db.rollback()
            raise
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("attendance import: could not persist failed SheetSyncRun: %s", message)
        return _new_run("failed", started, message)


def import_attendance_sheet(
    settings: Settings, db: Session, *, fence: Fence | None = None
) -> SheetSyncRun:
    """Fetch + parse + apply the attendance tab; records (and commits) a `SheetSyncRun` either way.

    Never raises: a settings, fetch, apply, *or commit* failure is rolled back and recorded as a
    failed run. The Google fetch runs unsynchronized (per-call client); the DB apply + commit run
    under ``_import_lock`` so concurrent attendance imports can't race the (person, shift_date)
    upserts.

    ``fence`` is optional and the direct (non-queued) path passes none, so its
    contract is exactly the above. A queued caller passes one to tie this import
    to its job lease: see :func:`_commit_fenced`. A fence that refuses is the only
    thing this function propagates, and it propagates with nothing committed —
    and only for a call that *passed* a fence. An unfenced call has no lease to
    lose, so a :class:`LeaseLostError` reaching it came from somewhere else (it
    is a ``ValueError``, and anything in the fetch or apply may raise one) and is
    recorded as a failed run like every other failure. Never raises means never.
    """
    started = utc_now()
    try:
        # Inside the try: an unknown SIGMA_TIMEZONE is a recorded failed run, not a raise.
        tz = ZoneInfo(settings.timezone)
        rows = _fetch_attendance_rows(settings)
        with _import_lock:
            imported = apply_attendance_rows(db, rows, tz)
            run = _new_run(
                "success",
                started,
                f"imported {imported} of {len(rows)} rows from '{settings.attendance_tab}'",
            )
            _commit_fenced(db, run, fence)
            return run
    except Exception as exc:  # any fetch/apply/commit failure is recorded, never raised
        if fence is not None and isinstance(exc, LeaseLostError):
            # Not a failure to record, a result to discard: the rows this worker
            # computed are stale and another worker already imported newer ones.
            db.rollback()
            raise
        try:
            message = failure_message(exc)
        except Exception:  # noqa: BLE001 — classification must not break the never-raises contract
            message = IMPORT_FAILED
        return _record_failed_run(db, started, message, fence=fence)
