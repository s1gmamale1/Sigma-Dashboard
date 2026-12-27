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

Idempotent, and strictly so: a rerun on a database this script seeded is an
exact no-op (+0 created, nothing updated). There are only three outcomes —
seed a fresh database, no-op on an already-seeded one, or abort. See `seed`.

Ownership is established by **provenance**, not by the slug and not by the
person's fields. A slug is a natural key the *app* also mints
(`get_or_create_person`, the Viper ingest path), so a real person can end up
owning `sample-person-02` — and matching `display_name`, `active` and
`sort_order` does not rule that out, because the app can assign all three
identically. The W2 review proved it: a person created through
`get_or_create_person` with matching fields collected 3 synthetic attendance
rows. So before anything is written, a database that already holds any seed slug
must hold *all* of them, each matching the seed person field for field, each
carrying this script's exact deterministic synthetic attendance, report and goal
rows, and carrying nothing else. Anything short of that is a collision and
aborts the run before the first insert.

This script does NOT create the schema. Run `alembic -c backend/alembic.ini
upgrade head` first.
"""

import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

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

# `?password=…` / `&sslpassword=…` as written, before unquoting. libpq reads
# these keywords, so a URL can carry a credential with an empty userinfo.
_RAW_QUERY_SECRET_RE = re.compile(r"[?&](?:password|sslpassword)=([^&#]+)", re.IGNORECASE)

#: Query parameter names whose value is a credential.
_SECRET_QUERY_KEYS = ("password", "sslpassword")

#: Query parameter names that override the database named by the URL path.
#: libpq honours `dbname` over the path and `service` reads host, port and
#: dbname out of `pg_service.conf`, so either one would seed a database other
#: than the one validated here.
_OVERRIDING_QUERY_KEYS = ("dbname", "service")


def _normalize(url: str) -> str:
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def _remember_secret(url: str) -> None:
    """Harvest every credential `url` carries, parsable or not.

    Both spellings are kept: the raw substring (what an echoing message would
    print) and the decoded value (what a driver reports back). The regexes run
    even when `make_url` fails, which is the case that matters most — an
    unparsable URL is the one whose text tends to end up in an exception.
    """
    from sqlalchemy.engine import make_url

    for secret in _RAW_PASSWORD_RE.findall(url):
        _SECRETS.add(secret)
    for secret in _RAW_QUERY_SECRET_RE.findall(url):
        _SECRETS.add(secret)
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 — unparsable; the regexes above are all we get
        return
    values = [parsed.password]
    for key, value in parsed.query.items():
        if key.lower() in _SECRET_QUERY_KEYS:
            values.extend(value if isinstance(value, tuple) else [value])
    for value in values:
        if value:
            _SECRETS.add(str(value))


def _secret_forms(secret: str) -> set[str]:
    """Every spelling of ``secret`` a foreign message could print.

    ``str.replace`` only catches the literal value, and a credential does not
    always reach stderr literally. SQLAlchemy renders a rejected ``?port=`` value
    through ``repr``, so a password containing a newline arrives as the two
    characters ``\\n`` and survives a literal replace — that is the W2 round-2
    finding. ``repr(secret)[1:-1]`` is exactly that escaped spelling with the
    surrounding quotes stripped; the percent-encoded forms cover a message that
    echoed the raw URL text instead of the decoded value.
    """
    forms = {secret, repr(secret)[1:-1], quote(secret, safe=""), quote_plus(secret)}
    return {form for form in forms if form}


def _fail(message: str) -> None:
    """Clear error, nonzero exit, no fallback.

    Every message goes out through here, and every message is scrubbed of the
    passwords seen while resolving the target — in the literal, escaped and
    percent-encoded spellings. ``from None`` keeps the original exception off the
    chain, so a leaky ``__context__`` cannot be printed either.

    Scrubbing is defence in depth, not the primary defence: the boundaries that
    are known to hold a connection string (``create_engine`` at import time, the
    first statement) report only the exception's class name and quote none of the
    driver's own text — a denylist over somebody else's string loses to whatever
    escaping that side invents.
    """
    forms = {form for secret in _SECRETS for form in _secret_forms(secret)}
    # Longest first: a short secret that is a substring of a longer one must not
    # chop the longer one into unrecognisable pieces.
    for form in sorted(forms, key=len, reverse=True):
        message = message.replace(form, "***")
    print(f"seed_sample: {message}", file=sys.stderr)
    raise SystemExit(2) from None


#: Appended wherever a driver's own message is dropped on the floor.
_WITHHELD_HINT = (
    " The driver's own message is withheld in full because it can embed the"
    " connection string — SQLAlchemy quotes a rejected query parameter through"
    " repr(), so a password spelled in ?port= would arrive escaped and outlive"
    " any redaction. Check the URL's driver, host, port and query parameters by"
    " hand; a non-integer ?port= or a dialect argument the driver rejects is the"
    " usual cause."
)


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
    overriding = sorted({k for k in parsed.query if k.lower() in _OVERRIDING_QUERY_KEYS})
    if overriding:
        _fail(
            f"{ENV_VAR} carries the query parameter(s) {', '.join(overriding)},"
            " which override the database named by the URL itself (libpq honours"
            " ?dbname= over the URL path, and ?service= reads host, port and"
            " dbname out of pg_service.conf). The database checked above would"
            " then not be the database seeded — name the target in the URL path"
            " instead."
        )
    # Normalized by prefix swap, not by re-rendering the parsed URL: whatever
    # quoting the operator wrote is handed to the driver byte for byte.
    os.environ[ENV_VAR] = _normalize(url)


_require_postgres_url()

# Imported after _require_postgres_url() on purpose — see its docstring. The
# import *builds an engine* (`backend.app.db` calls `create_engine` at module
# scope), so it sits inside the same scrubbing boundary as everything else that
# touches the URL: `create_engine` can raise with the connection string in its
# message, and `_fail` is the only path that is guaranteed to redact it.
# (scripts/create_user.py does the same sys.path-then-import dance.)
try:
    from sqlalchemy import func, select
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import Session

    from backend.app.db import engine
    from backend.app.models import AttendanceRecord, Goal, Person, Report
except SystemExit:
    raise
except Exception as exc:  # noqa: BLE001 — an import-time engine error must be withheld
    _fail(f"could not initialise the database engine: {type(exc).__name__}.{_WITHHELD_HINT}")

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


#: Statuses that mean the person never checked in, so there is no instant to
#: record. Kept as a name because both the writer and the provenance check must
#: agree on it exactly.
NO_CHECK_IN_STATUSES = ("no_show", "absent", "off_day")

#: The one person who gets the synthetic report and owns the synthetic goal.
REPORT_SLUG = "sample-person-01"
REPORT_DATE = SHIFT_DATES[-1]
GOAL_SLUG = "sample-goal-01"


def _utc(day: date) -> datetime:
    """``check_in_at`` / ``check_out_at`` are ``DateTime(timezone=True)``, so seed
    them with explicit UTC instants: a naive value would be read back as whatever
    the server's TimeZone happens to be, which is exactly the ambiguity the
    tz-aware columns exist to remove."""
    return datetime(day.year, day.month, day.day, 18, 0, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# The synthetic dataset, declared once.
#
# Every builder below is used twice: to WRITE the rows on a fresh database, and
# to PROVE that rows already present are the ones this script wrote. Declaring
# them once is what makes the second use meaningful — a provenance check built
# from a second, hand-copied description of the dataset would drift away from
# the writer and start accepting rows the writer never produced.
# --------------------------------------------------------------------------- #


def _expected_person(display_name: str, sort_order: int) -> dict[str, Any]:
    return {"display_name": display_name, "active": True, "sort_order": sort_order}


def _expected_attendance(slug: str) -> dict[date, dict[str, Any]]:
    """The 3 synthetic attendance rows for ``slug``, keyed by shift date."""
    rows: dict[date, dict[str, Any]] = {}
    for shift_date, (status, minutes_late, chase_state) in zip(
        SHIFT_DATES, ATTENDANCE_PATTERN[slug]
    ):
        check_in = (
            None
            if status in NO_CHECK_IN_STATUSES
            else _utc(shift_date) + timedelta(minutes=minutes_late)
        )
        rows[shift_date] = {
            "check_in_at": check_in,
            "check_out_at": None if check_in is None else check_in + timedelta(hours=9),
            "status": status,
            "minutes_late": minutes_late,
            "chase_state": chase_state,
            "notes": f"{LABEL} — not a real shift",
        }
    return rows


def _expected_reports(slug: str) -> dict[date, dict[str, Any]]:
    """The synthetic report rows for ``slug`` — one for -01, none for anyone else."""
    if slug != REPORT_SLUG:
        return {}
    return {
        REPORT_DATE: {
            "summary": f"{LABEL}: placeholder daily report body.",
            "extras": None,
            "rating": 72,
            "missing": False,
            "source_topic": None,
        }
    }


def _expected_goals(slug: str) -> dict[str, dict[str, Any]]:
    """The synthetic goals owned by ``slug``, keyed by goal slug."""
    if slug != REPORT_SLUG:
        return {}
    return {
        GOAL_SLUG: {
            "title": f"Sample Goal 01 ({LABEL})",
            # Left unset: linking a topic would require project_topics rows
            # that the app's own bootstrap owns.
            "topic_id": None,
            "deadline": REPORT_DATE + timedelta(days=30),
            "status": "active",
            "progress_percent": 40,
        }
    }


class SeedCollisionError(RuntimeError):
    """A seed slug is held by rows this script cannot prove it created.

    Raised before the first insert, so the transaction it aborts has nothing in
    it to roll back.
    """


def _as_utc(value: Any) -> Any:
    """Make a datetime comparable across dialects.

    The seed writes aware UTC. PostgreSQL ``timestamptz`` hands that straight
    back; SQLite has no time zones and hands back a *naive* value holding the
    same UTC wall clock, so a naive value read out of the database is read as
    UTC. Anything that is not a datetime is returned untouched.
    """
    if not isinstance(value, datetime):
        return value
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(
        timezone.utc
    )


def _mismatched(row: Any, expected: dict[str, Any]) -> list[str]:
    """Which of ``expected``'s columns differ on ``row``.

    Only the *names* are returned, never the values: the whole point of these
    checks is that the row may belong to a real person, and the message goes to
    stderr and into CI logs. The slug and date are enough to find the row.
    """
    return [
        name
        for name, value in expected.items()
        if _as_utc(getattr(row, name)) != _as_utc(value)
    ]


def _compare_rows(label: str, actual: dict[Any, Any], expected: dict[Any, Any]) -> list[str]:
    """Demand that ``actual`` is exactly ``expected``: no missing, no extra, no drift.

    Missing keys are named — they are this script's own hard-coded seed dates
    and slugs. Extra keys are only *counted*: an attendance date or report date
    that this script never wrote is data about whoever really owns the row.
    """
    problems: list[str] = []
    missing = sorted(set(expected) - set(actual), key=str)
    extra = sorted(set(actual) - set(expected), key=str)
    if missing:
        problems.append(
            f"{label}: {len(missing)} seed row(s) missing"
            f" ({', '.join(str(k) for k in missing)})"
        )
    if extra:
        problems.append(f"{label}: {len(extra)} row(s) present that this script never creates")
    for key in sorted(set(actual) & set(expected), key=str):
        drifted = _mismatched(actual[key], expected[key])
        if drifted:
            problems.append(f"{label} {key}: {', '.join(drifted)} differ(s) from the seed row")
    return problems


def _provenance_problems(db: Session, people: dict[str, Person]) -> list[str]:
    """Prove that every seed person carries this script's own synthetic rows.

    Matching ``display_name``, ``active`` and ``sort_order`` is **not** proof of
    provenance: `get_or_create_person` (the Viper ingest path) mints the same
    slug, and on a database where it happened to assign the same ``sort_order``
    the three fields match a real person exactly. That is how the W2 review got
    3 synthetic attendance rows attached to a person the app had created.

    What *is* proof is the whole deterministic footprint: every expected
    attendance, report and goal row present, with every field matching, and
    **nothing else** hanging off the person. A person with zero seed rows (just
    created by the app) fails on the missing rows; a real person with their own
    attendance fails on the extra ones.
    """
    problems: list[str] = []
    for slug, _display_name, _sort_order in PEOPLE:
        person = people[slug]
        problems += _compare_rows(
            f"{slug} attendance",
            {
                row.shift_date: row
                for row in db.scalars(
                    select(AttendanceRecord).where(AttendanceRecord.person_id == person.id)
                )
            },
            _expected_attendance(slug),
        )
        problems += _compare_rows(
            f"{slug} report",
            {
                row.report_date: row
                for row in db.scalars(select(Report).where(Report.person_id == person.id))
            },
            _expected_reports(slug),
        )
        problems += _compare_rows(
            f"{slug} goal",
            {
                row.slug: row
                for row in db.scalars(select(Goal).where(Goal.owner_person_id == person.id))
            },
            _expected_goals(slug),
        )
    return problems


def seed(db: Session) -> dict[str, int]:
    """Create the synthetic dataset, or prove it is already there. Returns a
    per-entity count of rows created.

    Exactly three outcomes, and no fourth:

    * **Fresh database** — none of the seed slugs exist: every synthetic person,
      attendance row, report and goal is inserted.
    * **Already seeded** — every seed slug exists, every person matches the seed
      row field for field, and every person carries this script's exact
      synthetic attendance/report/goal rows and nothing else: an exact no-op,
      ``+0`` created.
    * **Collision** — anything in between: :class:`SeedCollisionError` is raised
      before the first ``db.add()``, so nothing at all is written.

    There is deliberately no "fill in the missing bits" path. A half-present
    cohort is not something this script can produce — it writes the whole
    dataset in one transaction — so a half-present cohort means something else
    created those rows.
    """
    created = {"people": 0, "attendance": 0, "reports": 0, "goals": 0}

    # Pass 1 — proof, no writes. Every check runs before the first db.add(), so
    # an abort cannot leave a partial cohort behind.
    people: dict[str, Person] = {}
    collisions: list[str] = []
    for slug, display_name, sort_order in PEOPLE:
        person = db.scalar(select(Person).where(Person.slug == slug))
        if person is None:
            continue
        people[slug] = person
        mismatched = _mismatched(person, _expected_person(display_name, sort_order))
        if mismatched:
            differs = "differs" if len(mismatched) == 1 else "differ"
            collisions.append(f"{slug} ({', '.join(mismatched)} {differs})")

    if people and len(people) < len(PEOPLE):
        absent = [slug for slug, _, _ in PEOPLE if slug not in people]
        collisions.append(
            f"only {len(people)} of {len(PEOPLE)} seed slug(s) exist, so the cohort"
            " was not created by this script, which writes all of them in one"
            f" transaction (absent: {', '.join(absent)})"
        )
    elif people:
        # Every slug is present and every person row matches. Still not proof —
        # see _provenance_problems.
        collisions += _provenance_problems(db, people)

    if not people and db.scalar(select(Goal).where(Goal.slug == GOAL_SLUG)) is not None:
        collisions.append(
            f"the goal slug {GOAL_SLUG} is taken while no seed person exists, so it"
            " belongs to something other than this script"
        )

    if collisions:
        raise SeedCollisionError(
            f"refusing to seed: {len(collisions)} problem(s) prove the seed slugs are"
            f" not held by this script's own rows — {'; '.join(collisions)}."
            f" Attaching {LABEL} to a real person would write fake attendance,"
            " reports and goals against their record. Nothing was written."
            " Rename or remove the conflicting rows, or seed a different"
            " database."
        )

    if people:
        # Complete, field-for-field, provenance-verified cohort: nothing to do.
        return created

    # Pass 2 — writes. Reached only on a database where no seed slug exists at
    # all, so every row below is an insert and none can land on a foreign row.
    for slug, display_name, sort_order in PEOPLE:
        person = Person(slug=slug, display_name=display_name, active=True, sort_order=sort_order)
        db.add(person)
        created["people"] += 1
        people[slug] = person
    # Flush so the new people have ids for the foreign keys below.
    db.flush()

    for slug, _display_name, _sort_order in PEOPLE:
        person = people[slug]
        for shift_date, values in _expected_attendance(slug).items():
            db.add(AttendanceRecord(person_id=person.id, shift_date=shift_date, **values))
            created["attendance"] += 1

        for report_date, values in _expected_reports(slug).items():
            db.add(Report(person_id=person.id, report_date=report_date, **values))
            created["reports"] += 1

        for goal_slug, values in _expected_goals(slug).items():
            db.add(Goal(slug=goal_slug, owner_person_id=person.id, **values))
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
        # Driver and SQLAlchemy errors can quote the connection string, and
        # scrubbing one is a denylist that loses to repr-escaping — so none of
        # the driver's text is quoted. `_fail` drops the exception chain too.
        _fail(f"database error: {type(exc).__name__}.{_WITHHELD_HINT}")

    print(f"seeded {LABEL} (every row is fake; safe to delete)")
    for entity, count in created.items():
        print(f"  {entity:<11} +{count} created, {totals[entity]} total")
    if not any(created.values()):
        print("  nothing to do — sample data already present (rerun is a no-op)")
    print("  users       +0 created — the admin comes from SIGMA_ADMIN_* on first API start")


if __name__ == "__main__":
    main()
