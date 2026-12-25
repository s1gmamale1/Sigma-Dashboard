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

The URL must also name a database: `postgresql://user@host:5432` with no
`/dbname` connects to the server's *default* database, which is as much of an
accident as seeding a forgotten target. Rejected before anything is imported.

No error here ever contains the URL — a connection string carries a password,
and this script's output lands in CI logs. Messages quote the parsed driver name
and nothing else; see `_fail`.

Idempotent: every row is looked up by its natural key (person slug, goal slug,
or the unique (person, date) pair) before insert, so running it twice changes
nothing and creates no duplicates.

Matching a person by slug alone is not enough, though. A slug is a natural key
the *app* also mints (`services.ensure_person`, the Viper ingest), so a real
person can end up owning `sample-person-02`. Attaching synthetic attendance,
reports and goals to that row would write fake records against a real human, so
every seed slug already present is first checked against the exact row this
script would have created, and a mismatch aborts the whole run before the first
insert. See `seed`.

This script does NOT create the schema. Run `alembic -c backend/alembic.ini
upgrade head` first.
"""

import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENV_VAR = "SIGMA_DATABASE_URL"

# What SQLAlchemy needs, and the spellings that get rewritten to it.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")  # plain + Heroku-style alias

# Every password seen while resolving the target, in both its decoded form and
# exactly as it was spelled in the URL (a `%40` stays `%40` in anything that
# echoes the raw string). Used only to scrub it back out of foreign messages.
_SECRETS: set[str] = set()

# `scheme://user:password@host` — the password as written, before unquoting.
_RAW_PASSWORD_RE = re.compile(r"://[^/@]*?:([^@/]+)@")


def _normalize(url: str) -> str:
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def _remember_secret(url: str) -> None:
    from sqlalchemy.engine import make_url

    for secret in _RAW_PASSWORD_RE.findall(url):
        _SECRETS.add(secret)
    try:
        password = make_url(url).password
    except Exception:  # noqa: BLE001 — unparsable; the regex above is all we get
        return
    if password:
        _SECRETS.add(str(password))


def _fail(message: str) -> None:
    """Clear error, nonzero exit, no fallback.

    Every message goes out through here, and every message is scrubbed of the
    passwords seen while resolving the target — including the ones this module
    did not write (a psycopg connection error, say). ``from None`` keeps the
    original exception off the chain, so a leaky ``__context__`` cannot be
    printed either.
    """
    for secret in _SECRETS:
        message = message.replace(secret, "***")
    print(f"seed_sample: {message}", file=sys.stderr)
    raise SystemExit(2) from None


def _require_postgres_url() -> None:
    """Resolve an explicit PostgreSQL target and export the normalized form.

    Has to run before the app is imported: ``backend.app.db`` calls
    ``create_engine`` at import time from ``Settings``, which reads ``.env``, and
    this repo pins psycopg 3 (not psycopg2) — so a bare ``postgresql://`` scheme,
    which is what CI service blocks and compose files hand out, would raise
    during that import, before anything here could fix it up. Writing the
    normalized URL into the environment also makes it outrank ``.env`` in
    pydantic-settings' precedence order.

    Only the parsed *driver name* is ever echoed, never the URL itself.
    """
    from dotenv import dotenv_values  # a hard dependency of pydantic-settings
    from sqlalchemy.engine import make_url

    # ".env" is cwd-relative on purpose: that is exactly the file `Settings`
    # resolves, so this reads the same configuration the app would.
    url = os.environ.get(ENV_VAR) or dotenv_values(".env").get(ENV_VAR) or None
    if not url:
        _fail(
            f"{ENV_VAR} is not set. Point it at an explicit PostgreSQL URL"
            " (postgresql://… or postgresql+psycopg://…); there is no default and"
            " the app's sqlite fallback is never seeded."
        )
    _remember_secret(url)

    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 — see below
        # ArgumentError embeds the string it failed on, on some SQLAlchemy
        # versions. Nothing from it is re-raised, chained or echoed.
        _fail(
            f"{ENV_VAR} is not a parsable database URL. Its value is withheld"
            " from this message because it may contain a password; the expected"
            " form is postgresql+psycopg://user:password@host:port/dbname."
        )
    # get_backend_name() drops the driver: postgresql+psycopg -> postgresql.
    if parsed.get_backend_name() not in ("postgres", "postgresql"):
        _fail(
            f"{ENV_VAR} must be a PostgreSQL URL (postgresql:// ,"
            f" postgresql+psycopg:// or postgres://), not {parsed.drivername}://."
        )
    if not (parsed.database or "").strip():
        _fail(
            f"{ENV_VAR} names no database. A {parsed.drivername}:// URL with no"
            " /dbname connects to the server's default database, which is not"
            " something a seed script may pick by accident — name the database"
            " explicitly (…@host:5432/sigma, or …@/sigma?host=/tmp over a unix"
            " socket)."
        )
    # Normalized by prefix swap, not by re-rendering the parsed URL: whatever
    # quoting the operator wrote is handed to the driver byte for byte.
    os.environ[ENV_VAR] = _normalize(url)


_require_postgres_url()

# Imported after _require_postgres_url() on purpose — see its docstring.
# (scripts/create_user.py does the same sys.path-then-import dance.)
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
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


class SeedCollisionError(RuntimeError):
    """A row already owns a seed slug but is not this script's own synthetic row.

    Raised before the first insert, so the transaction it aborts has nothing in
    it to roll back.
    """


def _mismatched_fields(person: Person, display_name: str, sort_order: int) -> list[str]:
    """Which columns of ``person`` differ from the row the seed would create.

    Only the *names* are returned, never the values: the whole point of this
    check is that the row may belong to a real person, and this message goes to
    stderr and into CI logs. The slug is enough to find the row.

    All three non-key columns count. ``sort_order`` is included because nothing
    in the app ever updates it (``services.ensure_person`` assigns ``max + 1``
    at creation and no route writes it afterwards), so a seed slug carrying a
    different sort_order was created by something other than this script.
    """
    return [
        field
        for field, actual, expected in (
            ("display_name", person.display_name, display_name),
            ("active", person.active, True),
            ("sort_order", person.sort_order, sort_order),
        )
        if actual != expected
    ]


def seed(db: Session) -> dict[str, int]:
    """Insert anything missing. Returns a per-entity count of rows created.

    Raises :class:`SeedCollisionError` — having written nothing — if any seed
    slug is held by a row this script did not create.
    """
    created = {"people": 0, "attendance": 0, "reports": 0, "goals": 0}

    # Pass 1 — proof, no writes. Resolve every seed slug and require that
    # anything already holding one is byte-for-byte the row this script creates.
    # A slug is a key the app mints too, so `sample-person-02` can be a real
    # person; reusing that row (what this script used to do) would hang
    # synthetic attendance, a synthetic report and a synthetic goal off a real
    # human's record. Every slug is checked before the first db.add() so an
    # abort cannot leave a partial cohort behind.
    people: dict[str, Person] = {}
    collisions: list[str] = []
    for slug, display_name, sort_order in PEOPLE:
        person = db.scalar(select(Person).where(Person.slug == slug))
        if person is None:
            continue
        mismatched = _mismatched_fields(person, display_name, sort_order)
        if mismatched:
            differs = "differs" if len(mismatched) == 1 else "differ"
            collisions.append(f"{slug} ({', '.join(mismatched)} {differs})")
        else:
            people[slug] = person
    if collisions:
        raise SeedCollisionError(
            f"refusing to seed: {len(collisions)} slug(s) are already held by"
            f" row(s) this script did not create — {'; '.join(collisions)}."
            f" Attaching {LABEL} to a real person would write fake attendance,"
            " reports and goals against their record. Nothing was written."
            " Rename or remove the conflicting people, or seed a different"
            " database."
        )

    # Pass 2 — writes.
    for slug, display_name, sort_order in PEOPLE:
        if slug in people:
            continue
        person = Person(slug=slug, display_name=display_name, active=True, sort_order=sort_order)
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
    try:
        with Session(engine) as db:
            try:
                created = seed(db)
            except SeedCollisionError:
                # Nothing is pending (seed() checks before it adds); rolled back
                # explicitly anyway so "nothing was written" is not a claim that
                # depends on reading seed()'s internals.
                db.rollback()
                raise
            db.commit()
            totals = {
                "people": db.scalar(select(func.count()).select_from(Person)),
                "attendance": db.scalar(select(func.count()).select_from(AttendanceRecord)),
                "reports": db.scalar(select(func.count()).select_from(Report)),
                "goals": db.scalar(select(func.count()).select_from(Goal)),
            }
    except SeedCollisionError as exc:
        _fail(str(exc))
    except SQLAlchemyError as exc:
        # Driver and SQLAlchemy errors can quote the connection string; _fail
        # scrubs the password back out and drops the exception chain.
        _fail(f"database error: {type(exc).__name__}: {exc}")

    print(f"seeded {LABEL} (every row is fake; safe to delete)")
    for entity, count in created.items():
        print(f"  {entity:<11} +{count} created, {totals[entity]} total")
    if not any(created.values()):
        print("  nothing to do — sample data already present (rerun is a no-op)")
    print("  users       +0 created — the admin comes from SIGMA_ADMIN_* on first API start")


if __name__ == "__main__":
    main()
