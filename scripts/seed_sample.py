"""Seed a database with clearly-labeled SYNTHETIC sample data.

For local development, migration smoke tests and CI only. Every row is fake by
construction — names are "Sample Person NN", the login is
``sample.viewer@example.invalid``, and the attendance/report/goal values are
fixed literals chosen to exercise the UI. None of it is, or is derived from,
real attendance, progress or acceptance data.

Usage:
    SIGMA_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/sigma_don \
        python scripts/seed_sample.py

Idempotent: every row is looked up by its natural key (person slug, goal slug,
username, or the unique (person, date) pair) before insert, so running it twice
changes nothing and creates no duplicates. The viewer's password is generated
fresh on first insert, hashed with the app's bcrypt helper, and never printed or
stored anywhere in plaintext — nobody is meant to log in as it; reset it with
``scripts/create_user.py`` if you need to.

This script does NOT create the schema. Run `alembic -c backend/alembic.ini
upgrade head` first.
"""

import os
import secrets
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _normalize_database_url() -> None:
    """Steer a bare ``postgresql://`` URL to psycopg 3 before the app's engine is
    built. ``backend.app.db`` calls ``create_engine`` at import time, and this
    repo pins psycopg 3 (not psycopg2), so a bare scheme — which is what CI
    service blocks and compose files hand out — would raise on import, before
    this script could do anything about it. Mirrors ``migrations/env.py``.
    """
    url = os.environ.get("SIGMA_DATABASE_URL")
    if not url:
        return
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            os.environ["SIGMA_DATABASE_URL"] = "postgresql+psycopg://" + url[len(prefix) :]
            return


_normalize_database_url()

# Imported after _normalize_database_url() on purpose — see its docstring.
# (scripts/create_user.py does the same sys.path-then-import dance.)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth import hash_password
from backend.app.db import engine
from backend.app.models import AttendanceRecord, Goal, Person, Report, User

LABEL = "synthetic sample data"

# Fixed, obviously-synthetic people. Deterministic so a rerun resolves to the
# same rows instead of appending a second cohort.
PEOPLE = [
    ("sample-person-01", "Sample Person 01", 10),
    ("sample-person-02", "Sample Person 02", 20),
    ("sample-person-03", "Sample Person 03", 30),
    ("sample-person-04", "Sample Person 04", 40),
]

# Three fixed shift dates in the past. Hard-coded rather than relative to today
# so repeated runs (and runs on different days) produce an identical dataset.
SHIFT_DATES = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]

# (status, minutes_late, chase_state) per person slug per shift date — picked to
# cover each rendering path in the attendance views, not to describe anyone.
ATTENDANCE_PATTERN = {
    "sample-person-01": [("on_time", 0, "none"), ("on_time", 0, "none"), ("late", 7, "none")],
    "sample-person-02": [("late_15", 22, "chased"), ("on_time", 0, "none"), ("off_day", 0, "none")],
    "sample-person-03": [("no_show", 0, "needs_chase"), ("absent", 0, "resolved"), ("on_time", 0, "none")],
    "sample-person-04": [("on_time", 0, "none"), ("late", 4, "none"), ("on_time", 0, "none")],
}

SAMPLE_USERNAME = "sample.viewer@example.invalid"


def _utc_naive(day: date) -> datetime:
    """TimestampMixin columns are naive UTC; the tz-aware check-in columns are
    seeded from the same wall clock for simplicity."""
    return datetime(day.year, day.month, day.day, 18, 0, 0)


def seed(db: Session) -> dict[str, int]:
    """Insert anything missing. Returns a per-entity count of rows created."""
    created = {"people": 0, "attendance": 0, "reports": 0, "goals": 0, "users": 0}

    people: dict[str, Person] = {}
    for slug, display_name, sort_order in PEOPLE:
        person = db.scalar(select(Person).where(Person.slug == slug))
        if person is None:
            person = Person(
                slug=slug, display_name=display_name, active=True, sort_order=sort_order
            )
            db.add(person)
            created["people"] += 1
        people[slug] = person
    # Flush so the new people have ids for the foreign keys below.
    db.flush()

    for slug, rows in ATTENDANCE_PATTERN.items():
        person = people[slug]
        for shift_date, (status, minutes_late, chase_state) in zip(SHIFT_DATES, rows):
            existing = db.scalar(
                select(AttendanceRecord).where(
                    AttendanceRecord.person_id == person.id,
                    AttendanceRecord.shift_date == shift_date,
                )
            )
            if existing is not None:
                continue
            check_in = None if status in ("no_show", "absent", "off_day") else _utc_naive(
                shift_date
            ) + timedelta(minutes=minutes_late)
            db.add(
                AttendanceRecord(
                    person_id=person.id,
                    shift_date=shift_date,
                    check_in_at=check_in,
                    check_out_at=None if check_in is None else check_in + timedelta(hours=9),
                    status=status,
                    minutes_late=minutes_late,
                    chase_state=chase_state,
                    notes=f"{LABEL} — not a real shift",
                )
            )
            created["attendance"] += 1

    report_person = people["sample-person-01"]
    report_date = SHIFT_DATES[-1]
    if db.scalar(
        select(Report).where(
            Report.person_id == report_person.id, Report.report_date == report_date
        )
    ) is None:
        db.add(
            Report(
                person_id=report_person.id,
                report_date=report_date,
                summary=f"{LABEL}: placeholder daily report body.",
                extras=None,
                rating=72,
                missing=False,
                source_topic=None,
            )
        )
        created["reports"] += 1

    goal_slug = "sample-goal-01"
    if db.scalar(select(Goal).where(Goal.slug == goal_slug)) is None:
        db.add(
            Goal(
                slug=goal_slug,
                title=f"Sample Goal 01 ({LABEL})",
                owner_person_id=report_person.id,
                # Left unset: linking a topic would require project_topics rows
                # that the app's own bootstrap owns.
                topic_id=None,
                deadline=SHIFT_DATES[-1] + timedelta(days=30),
                status="active",
                progress_percent=40,
            )
        )
        created["goals"] += 1

    if db.scalar(select(User).where(User.username == SAMPLE_USERNAME)) is None:
        # Random every time it is created, hashed immediately, never surfaced.
        # The account exists so the UI has a non-admin session to render, not so
        # anyone can sign in as it.
        throwaway = secrets.token_urlsafe(24)
        db.add(
            User(
                username=SAMPLE_USERNAME,
                display_name="Sample Viewer",
                password_hash=hash_password(throwaway),
                role="viewer",
                active=True,
                must_change_password=True,
            )
        )
        del throwaway
        created["users"] += 1

    return created


def main() -> None:
    with Session(engine) as db:
        created = seed(db)
        db.commit()
        totals = {
            "people": db.scalar(select(func.count()).select_from(Person)),
            "attendance": db.scalar(select(func.count()).select_from(AttendanceRecord)),
            "reports": db.scalar(select(func.count()).select_from(Report)),
            "goals": db.scalar(select(func.count()).select_from(Goal)),
            "users": db.scalar(select(func.count()).select_from(User)),
        }

    print(f"seeded {LABEL} (every row is fake; safe to delete)")
    for entity, count in created.items():
        print(f"  {entity:<11} +{count} created, {totals[entity]} total")
    if not any(created.values()):
        print("  nothing to do — sample data already present (rerun is a no-op)")


if __name__ == "__main__":
    main()
