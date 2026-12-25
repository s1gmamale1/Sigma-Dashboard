"""Seed a PostgreSQL database with clearly-labeled SYNTHETIC sample data.

For local development, migration smoke tests and CI only. Every row is fake by
construction — names are "Sample Person NN" and the attendance/report/goal
values are fixed literals chosen to exercise the UI. None of it is, or is
derived from, real attendance, progress or acceptance data.

The dataset is exactly 4 people, 12 attendance records, 1 report and 1 goal. It
creates **no user accounts**: `bootstrap.seed_users` only bootstraps the env
admin while the `users` table is empty, so seeding any account here would lock
the deployment out of its first admin. The admin comes from
`SIGMA_ADMIN_USERNAME` + `SIGMA_ADMIN_PASSWORD` on the first API start; extra
accounts come from `scripts/create_user.py` or the admin Users UI.

Usage:
    SIGMA_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/sigma_don \
        python scripts/seed_sample.py

The target database must be named explicitly as a PostgreSQL URL — there is no
fallback to the app's `sqlite:///./dashboard.db` default, so a forgotten env var
exits nonzero instead of quietly writing sample rows into a developer's SQLite
file. Mirrors `backend/migrations/env.py`.

Idempotent: every row is looked up by its natural key (person slug, goal slug,
or the unique (person, date) pair) before insert, so running it twice changes
nothing and creates no duplicates.

This script does NOT create the schema. Run `alembic -c backend/alembic.ini
upgrade head` first.
"""

import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENV_VAR = "SIGMA_DATABASE_URL"

# What SQLAlchemy needs, and the spellings that get rewritten to it.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")  # plain + Heroku-style alias


def _normalize(url: str) -> str:
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def _scheme(url: str) -> str:
    return url.split("://", 1)[0].lower()


def _is_postgres(url: str) -> bool:
    scheme = _scheme(url)
    return scheme in ("postgres", "postgresql") or scheme.startswith("postgresql+")


def _fail(message: str) -> None:
    """Clear error, nonzero exit, no fallback."""
    print(f"seed_sample: {message}", file=sys.stderr)
    raise SystemExit(2)


def _require_postgres_url() -> None:
    """Resolve an explicit PostgreSQL target and export the normalized form.

    Has to run before the app is imported: ``backend.app.db`` calls
    ``create_engine`` at import time from ``Settings``, which reads ``.env``, and
    this repo pins psycopg 3 (not psycopg2) — so a bare ``postgresql://`` scheme,
    which is what CI service blocks and compose files hand out, would raise
    during that import, before anything here could fix it up. Writing the
    normalized URL into the environment also makes it outrank ``.env`` in
    pydantic-settings' precedence order.

    Only the URL *scheme* is ever echoed, never the URL itself.
    """
    from dotenv import dotenv_values  # a hard dependency of pydantic-settings

    # ".env" is cwd-relative on purpose: that is exactly the file `Settings`
    # resolves, so this reads the same configuration the app would.
    url = os.environ.get(ENV_VAR) or dotenv_values(".env").get(ENV_VAR) or None
    if not url:
        _fail(
            f"{ENV_VAR} is not set. Point it at an explicit PostgreSQL URL"
            " (postgresql://… or postgresql+psycopg://…); there is no default and"
            " the app's sqlite fallback is never seeded."
        )
    if not _is_postgres(url):
        _fail(
            f"{ENV_VAR} must be a PostgreSQL URL (postgresql:// ,"
            f" postgresql+psycopg:// or postgres://), not {_scheme(url)}://."
        )
    os.environ[ENV_VAR] = _normalize(url)


_require_postgres_url()

# Imported after _require_postgres_url() on purpose — see its docstring.
# (scripts/create_user.py does the same sys.path-then-import dance.)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db import engine
from backend.app.models import AttendanceRecord, Goal, Person, Report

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


def _utc(day: date) -> datetime:
    """``check_in_at`` / ``check_out_at`` are ``DateTime(timezone=True)``, so seed
    them with explicit UTC instants: a naive value would be read back as whatever
    the server's TimeZone happens to be, which is exactly the ambiguity the
    tz-aware columns exist to remove."""
    return datetime(day.year, day.month, day.day, 18, 0, 0, tzinfo=timezone.utc)


def seed(db: Session) -> dict[str, int]:
    """Insert anything missing. Returns a per-entity count of rows created."""
    created = {"people": 0, "attendance": 0, "reports": 0, "goals": 0}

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
            check_in = None if status in ("no_show", "absent", "off_day") else _utc(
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
        }

    print(f"seeded {LABEL} (every row is fake; safe to delete)")
    for entity, count in created.items():
        print(f"  {entity:<11} +{count} created, {totals[entity]} total")
    if not any(created.values()):
        print("  nothing to do — sample data already present (rerun is a no-op)")
    print("  users       +0 created — the admin comes from SIGMA_ADMIN_* on first API start")


if __name__ == "__main__":
    main()
