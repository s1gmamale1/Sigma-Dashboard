"""W2 hardening: credential leaks, seed slug collisions, and the Alembic boot guard.

Four independent failure modes from the W1 and W2 gate reviews, each one a thing
that *silently succeeded* before:

1. A bad ``SIGMA_DATABASE_URL`` printed its own password. Every error path in
   ``backend/migrations/env.py`` and ``scripts/seed_sample.py`` is driven with a
   URL containing ``SUPERSECRET123`` and the string must not come back out — in
   the exception message, on stdout, or on stderr. The password is carried in
   ``userinfo``, in ``?password=`` (a documented libpq keyword, so an empty
   userinfo proves nothing) and in ``?port=``, which is where a driver echoes it
   back verbatim. A PostgreSQL URL that names no database is also refused here:
   it would connect to the server's default database instead of failing. So is
   one carrying ``?dbname=`` or ``?service=``, which redirect the connection
   away from the database that was just validated.

2. ``seed_sample.py`` looked its people up by slug and reused whatever it found,
   so a real person holding ``sample-person-02`` collected synthetic
   attendance, a synthetic report and a synthetic goal. Matching
   ``display_name``/``active``/``sort_order`` is not proof of ownership: the
   app's own ``get_or_create_person`` mints the same slug and can assign all
   three identically, which is how the W2 review attached 3 synthetic rows to a
   person the app had created.

3. ``init_db()`` called ``create_all``, which happily built a models-shaped
   schema on a virgin PostgreSQL database, outside Alembic's version tracking
   entirely. The guard now also refuses a database stamped at something that is
   not the head of ``backend/migrations``.

4. ``backend/tests/_pg_helper.py`` — the fixtures' own URL guards. They CREATE,
   migrate, TRUNCATE and DROP a database, so the URL checks and the
   ``SELECT current_database()`` proof are themselves load-bearing.

No PostgreSQL server is needed for the default run. (1) is refused before
anything connects, (2)/(3) run against throwaway SQLite files — for (3) the
engine's dialect name is overridden to ``postgresql``, which is the only thing
``init_db()`` branches on, so the guard is exercised with a real database behind
it — and (4) registers ``current_database`` as a SQLite UDF so the real
comparison code runs. The server-backed version of (4) runs under
``SIGMA_TEST_PG_URL``.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from types import ModuleType
from unittest import mock
from urllib.parse import quote_plus

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.app import (
    bootstrap,
    models,  # noqa: F401  — registers the tables on Base.metadata
    services,
)
from backend.app.db import Base
from backend.app.models import AttendancePolicy, AttendanceRecord, Goal, Person, Report, User
from backend.tests import _pg_helper as pg_helper

SECRET = "SUPERSECRET123"
REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "backend" / "alembic.ini"
SEED_SCRIPT = REPO_ROOT / "scripts" / "seed_sample.py"

# Never connected to: every case below is refused while resolving the URL, and
# the seed-collision tests hand `seed()` their own SQLite session.
UNUSED_PG_URL = "postgresql+psycopg://postgres@127.0.0.1:1/sigma_never_connected"

# Each case is (url, expected phrase in the error). The password is embedded in
# every one of them that can carry a password, because the assertion that
# matters is the same for all of them: SECRET must not come back out.
BAD_URLS = [
    pytest.param(f"postgresql://user:{SECRET}@localhost:5432", "names no database", id="no-dbname"),
    pytest.param(
        f"postgresql://user:{SECRET}@localhost:5432/", "names no database", id="trailing-slash"
    ),
    pytest.param(
        "postgresql://postgres@/?host=/tmp&port=55432", "names no database", id="socket-empty-db"
    ),
    pytest.param(
        f"postgresql//user:{SECRET}@localhost:5432/sigma", "not a parsable", id="missing-colon"
    ),
    pytest.param(f"user:{SECRET}@localhost:5432/sigma", "not a parsable", id="no-scheme"),
    pytest.param(
        f"mysql://user:{SECRET}@localhost:3306/sigma", "must be a PostgreSQL URL", id="non-pg"
    ),
    # `make_url` raises ValueError on a non-integer port in the authority, which
    # is a different code path from a malformed scheme and used to be unhandled.
    pytest.param(
        f"postgresql://user:{SECRET}@localhost:not-a-port/sigma", "not a parsable", id="bad-port"
    ),
    # libpq honours `dbname` over the URL path and reads host/port/dbname out of
    # the `pg_service.conf` section `service` names, so either one validates one
    # database and then migrates or seeds another.
    pytest.param(
        f"postgresql://user:{SECRET}@localhost:5432/sigma?dbname=other",
        "override the database named by the URL itself",
        id="dbname-override",
    ),
    pytest.param(
        f"postgresql://user:{SECRET}@localhost:5432/sigma?service=foo",
        "override the database named by the URL itself",
        id="service-override",
    ),
]

#: URLs that *parse* and pass every check above, and that the psycopg dialect
#: then rejects while `create_engine` builds the engine — with the offending
#: value in the message. The second case puts the password in `?port=`, so the
#: driver echoes the credential itself and the scrub becomes observable: it is
#: the regression test for harvesting `?password=` out of the query string,
#: which is the only place that secret appears.
DIALECT_REJECTED_URLS = [
    pytest.param(f"postgresql://user:{SECRET}@localhost/sigma?port=BAD", id="port-BAD"),
    pytest.param(
        f"postgresql://postgres@/sigma?host=/tmp&port={SECRET}&password={SECRET}",
        id="port-is-the-query-password",
    ),
]


# --------------------------------------------------------------------------- #
# 1a. migrations/env.py
#
# env.py cannot be imported — importing it *runs* a migration — so it is driven
# the way alembic drives it, through `upgrade`. Every case here must be refused
# before a connection is opened, so no server is involved.
# --------------------------------------------------------------------------- #


@pytest.fixture
def isolated_cwd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """Run from an empty directory so a developer's own `.env` cannot be picked
    up as the fallback URL (`alembic.ini` and `prepend_sys_path` are absolute)."""
    monkeypatch.chdir(tmp_path)
    yield tmp_path


@pytest.mark.parametrize("url, expected", BAD_URLS)
def test_env_refuses_bad_url_without_leaking_the_password(
    url: str, expected: str, monkeypatch: pytest.MonkeyPatch, isolated_cwd: Path
) -> None:
    __tracebackhide__ = True
    monkeypatch.setenv("SIGMA_DATABASE_URL", url)

    with pytest.raises(CommandError) as err:
        alembic_command.upgrade(Config(str(ALEMBIC_INI)), "head")

    message = str(err.value)
    assert expected in message
    assert SECRET not in message
    assert url not in message


@pytest.mark.parametrize("url, _expected", BAD_URLS)
def test_env_bad_url_leaks_nothing_through_the_whole_traceback(
    url: str, _expected: str, monkeypatch: pytest.MonkeyPatch, isolated_cwd: Path
) -> None:
    """The message is not the only thing printed. Alembic chains exceptions and
    tracebacks render `__cause__`/`__context__`, so a scrubbed message in front
    of an unscrubbed ArgumentError would still put the password on the console.
    Walk the whole chain."""
    __tracebackhide__ = True
    import traceback

    monkeypatch.setenv("SIGMA_DATABASE_URL", url)

    with pytest.raises(CommandError) as err:
        alembic_command.upgrade(Config(str(ALEMBIC_INI)), "head")

    rendered = "".join(
        traceback.format_exception(type(err.value), err.value, err.value.__traceback__)
    )
    assert SECRET not in rendered


def test_env_accepts_a_socket_url_that_does_name_a_database(
    monkeypatch: pytest.MonkeyPatch, isolated_cwd: Path
) -> None:
    """The no-database check keys off `parsed.database`, which is empty for both
    `…@/?host=/tmp` and `…@/sigma?host=/tmp` on a careless read. Pin that the
    documented socket form is *not* caught by it: it must get past URL
    resolution and fail later, on the connection."""
    monkeypatch.setenv(
        "SIGMA_DATABASE_URL",
        f"postgresql://postgres:{SECRET}@/sigma?host=/tmp&port=1",
    )

    with pytest.raises(CommandError) as err:
        alembic_command.upgrade(Config(str(ALEMBIC_INI)), "head")

    message = str(err.value)
    assert "names no database" not in message
    assert "could not connect to the database" in message
    # ...and the driver's own connection error is scrubbed on the way out.
    assert SECRET not in message


@pytest.mark.parametrize("url", DIALECT_REJECTED_URLS)
def test_env_scrubs_a_url_the_dialect_rejects(
    url: str, monkeypatch: pytest.MonkeyPatch, isolated_cwd: Path
) -> None:
    """Past URL validation the engine is still built, and a non-integer `?port=`
    dies inside the psycopg dialect quoting the value.

    Which of env.py's two engine boundaries catches it depends on whether
    `backend.app.db` has already been imported in this process — it builds an
    engine at *import* time, so a cold process fails on the models import and a
    warm one (this suite, which imports `backend.app.db` at module scope) fails
    in `engine_from_config`. Both are wrapped; the message must be scrubbed
    either way.
    """
    __tracebackhide__ = True
    monkeypatch.setenv("SIGMA_DATABASE_URL", url)

    with pytest.raises(CommandError) as err:
        alembic_command.upgrade(Config(str(ALEMBIC_INI)), "head")

    message = str(err.value)
    assert "SIGMA_DATABASE_URL" in message and "ArgumentError" in message
    assert ("could not build an engine" in message) or (
        "could not initialise the application models" in message
    )
    assert SECRET not in message
    assert url not in message


def test_env_withholds_the_driver_message_for_a_query_string_password(
    monkeypatch: pytest.MonkeyPatch, isolated_cwd: Path
) -> None:
    """With the password *only* in ``?password=`` and ``?port=`` set to the same
    value, the dialect's own message is ``Received non-integer port arguments:
    ('<password>',)``.

    That used to be scrubbed to ``('***',)``, and asserted as such. W2 round 2
    showed why scrubbing is not enough: the dialect formats the value through
    ``repr``, so a password containing a newline arrives escaped and walks past a
    literal replace. The driver's text is now dropped whole — none of it appears,
    scrubbed or otherwise; only the exception class name survives.
    """
    monkeypatch.setenv(
        "SIGMA_DATABASE_URL",
        f"postgresql://postgres@/sigma?host=/tmp&port={SECRET}&password={SECRET}",
    )

    with pytest.raises(CommandError) as err:
        alembic_command.upgrade(Config(str(ALEMBIC_INI)), "head")

    message = str(err.value)
    assert "ArgumentError" in message
    assert "withheld in full" in message
    assert "Received non-integer port arguments" not in message  # not even scrubbed
    assert SECRET not in message


def test_env_conflicting_target_message_carries_no_credentials(
    monkeypatch: pytest.MonkeyPatch, isolated_cwd: Path
) -> None:
    monkeypatch.setenv("SIGMA_DATABASE_URL", f"postgresql://user:{SECRET}@localhost/ambient_db")
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", f"postgresql://user:{SECRET}@localhost/configured_db")

    with pytest.raises(CommandError) as err:
        alembic_command.upgrade(cfg, "head")

    message = str(err.value)
    assert "conflicting database configuration" in message
    assert SECRET not in message


# --------------------------------------------------------------------------- #
# 1b. scripts/seed_sample.py
#
# Run as the script it is, in a subprocess, because the thing under test
# includes what lands on stderr and the exit code.
# --------------------------------------------------------------------------- #


def _run_seed(url: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    __tracebackhide__ = True
    env = {**os.environ, "SIGMA_DATABASE_URL": url}
    return subprocess.run(
        [sys.executable, str(SEED_SCRIPT)],
        cwd=str(cwd),  # empty dir: hides any `.env` from the fallback lookup
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # a nonzero exit is the thing under test
    )


@pytest.mark.parametrize("url, expected", BAD_URLS)
def test_seed_refuses_bad_url_without_leaking_the_password(
    url: str, expected: str, tmp_path: Path
) -> None:
    __tracebackhide__ = True
    result = _run_seed(url, tmp_path)

    assert result.returncode == 2, result.stderr
    assert expected in result.stderr
    output = result.stdout + result.stderr
    assert SECRET not in output
    assert url not in output


def test_seed_refuses_an_unset_url(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "SIGMA_DATABASE_URL"}
    result = subprocess.run(
        [sys.executable, str(SEED_SCRIPT)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # a nonzero exit is the thing under test
    )

    assert result.returncode == 2
    assert "is not set" in result.stderr


@pytest.mark.parametrize("url", DIALECT_REJECTED_URLS)
def test_seed_scrubs_a_url_the_dialect_rejects(url: str, tmp_path: Path) -> None:
    """Same boundary as env.py: `backend.app.db` builds the engine at import
    time, and `?port=BAD` kills that import with the value in the message."""
    __tracebackhide__ = True
    result = _run_seed(url, tmp_path)

    assert result.returncode == 2, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "could not initialise the database engine" in result.stderr
    assert SECRET not in output
    assert url not in output
    assert "Traceback" not in output


def test_seed_withholds_the_driver_message_for_a_query_string_password(tmp_path: Path) -> None:
    """Same boundary as `test_env_withholds_the_driver_message_for_a_query_string_password`:
    the dialect's `Received non-integer port arguments: ('<password>',)` is
    dropped whole rather than scrubbed, because it is `repr`-formatted and a
    scrub cannot keep up with that."""
    result = _run_seed(
        f"postgresql://postgres@/sigma?host=/tmp&port={SECRET}&password={SECRET}", tmp_path
    )

    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert "ArgumentError" in result.stderr and "withheld in full" in result.stderr
    assert "Received non-integer port arguments" not in output
    assert SECRET not in output


def test_seed_connection_failure_is_scrubbed(tmp_path: Path) -> None:
    """Past URL resolution, the password lives in the engine — and a refused
    connection is reported by psycopg, which did not write these messages."""
    result = _run_seed(f"postgresql://postgres:{SECRET}@127.0.0.1:1/sigma", tmp_path)

    assert result.returncode == 2, result.stderr
    output = result.stdout + result.stderr
    assert "database error" in result.stderr
    assert SECRET not in output


# --------------------------------------------------------------------------- #
# 1c. The escaped-password leak (W2 round 2)
#
# Every scrub above is a denylist over text somebody else wrote, and this is the
# input that beats one: a password containing a **newline**, percent-encoded
# into the URL, supplied in `userinfo` *and* in `?password=` *and* in `?port=`.
# SQLAlchemy rejects the non-integer `?port=` with the value formatted through
# `repr`, so the newline reaches the message as the two characters `\n` — the
# escaped spelling, which `str.replace(password, "***")` does not match.
#
# The fix is not a better denylist. At a boundary that is *known* to be holding
# a connection string, the foreign text is withheld whole. These three run as
# subprocesses because stdout, stderr and the exit code are the thing under
# test, and because a cold process also exercises the import-time `create_engine`
# in `backend.app.db` (this suite has it imported already, so an in-process run
# fails at a different boundary).
# --------------------------------------------------------------------------- #

RECONCILE_SCRIPT = REPO_ROOT / "scripts" / "reconcile_legacy.py"

#: A synthetic password with a newline in it. Nothing's real credential — the
#: point is purely that `repr("…\n…")` differs from the literal string.
NEWLINE_SECRET = "CANARYNEWLINE\nLEAK456"

#: What `repr` turns it into: `CANARYNEWLINE\\nLEAK456`, the spelling that used
#: to survive redaction.
ESCAPED_NEWLINE_SECRET = repr(NEWLINE_SECRET)[1:-1]

#: Carried three ways at once — `userinfo`, `?password=` and `?port=`. The
#: `?port=` is what makes the driver echo it; the others are what a scrub was
#: supposed to have harvested.
NEWLINE_SECRET_URL = (
    f"postgresql://postgres:{quote_plus(NEWLINE_SECRET)}@/sigma"
    f"?host=/tmp&port={quote_plus(NEWLINE_SECRET)}&password={quote_plus(NEWLINE_SECRET)}"
)


def _assert_no_canary(result: subprocess.CompletedProcess[str]) -> None:
    """Neither spelling of the canary, on either stream."""
    output = result.stdout + result.stderr
    assert ESCAPED_NEWLINE_SECRET != NEWLINE_SECRET  # precondition: they differ
    assert NEWLINE_SECRET not in output, "raw password leaked"
    assert ESCAPED_NEWLINE_SECRET not in output, "repr-escaped password leaked"
    # The `%0A` spelling is what an echoed raw URL would carry.
    assert quote_plus(NEWLINE_SECRET) not in output, "percent-encoded password leaked"
    assert "CANARYNEWLINE" not in output, "any part of the password leaked"


def test_env_withholds_an_escaped_newline_password(tmp_path: Path) -> None:
    """`alembic upgrade head` in a cold subprocess, exactly as a developer runs
    it, with the newline password in userinfo, `?password=` and `?port=`."""
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), "upgrade", "head"],
        cwd=str(tmp_path),  # empty dir: hides any `.env` from the fallback lookup
        env={**os.environ, "SIGMA_DATABASE_URL": NEWLINE_SECRET_URL},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # a nonzero exit is the thing under test
    )

    assert result.returncode != 0, result.stdout + result.stderr
    assert "ArgumentError" in result.stderr
    _assert_no_canary(result)


def test_seed_withholds_an_escaped_newline_password(tmp_path: Path) -> None:
    result = _run_seed(NEWLINE_SECRET_URL, tmp_path)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "could not initialise the database engine" in result.stderr
    _assert_no_canary(result)


def test_reconcile_withholds_an_escaped_newline_password(tmp_path: Path) -> None:
    """`reconcile_legacy.py` fails the same way and at the same boundary: it
    resolves `SIGMA_DATABASE_URL` and imports `backend.app.db`, which builds the
    engine at module scope, before `main()` ever sees an argument."""
    result = subprocess.run(
        [sys.executable, str(RECONCILE_SCRIPT), "--sqlite", str(tmp_path / "absent.db")],
        cwd=str(tmp_path),
        env={**os.environ, "SIGMA_DATABASE_URL": NEWLINE_SECRET_URL},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # a nonzero exit is the thing under test
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "could not initialise the database layer" in result.stderr
    _assert_no_canary(result)


# The matching unit test for the redaction *helper* (the defence-in-depth
# denylist, fed the exact `repr`-escaped message SQLAlchemy writes) lives in
# `test_reconcile_legacy.py`, which already has that module loaded.


# --------------------------------------------------------------------------- #
# 2. Seed slug collisions + idempotency
# --------------------------------------------------------------------------- #


def _load_seed_module() -> ModuleType:
    """Import `scripts/seed_sample.py` as a module.

    It validates `SIGMA_DATABASE_URL` at import time and exits if it is missing,
    so a PostgreSQL URL is supplied for the duration of the import only. Nothing
    connects: `backend.app.db` is already imported (this file imports it above),
    so no new engine is built, and `seed()` is handed its own Session anyway.
    """
    spec = importlib.util.spec_from_file_location("sigma_seed_sample_under_test", SEED_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, {"SIGMA_DATABASE_URL": UNUSED_PG_URL}):
        spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def seed_module() -> ModuleType:
    return _load_seed_module()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    """A throwaway SQLite database with the full model schema."""
    engine = create_engine(f"sqlite:///{tmp_path / 'seed.db'}")
    Base.metadata.create_all(bind=engine)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def _counts(db: Session) -> dict[str, int]:
    return {
        "people": db.scalar(select(func.count()).select_from(Person)),
        "attendance": db.scalar(select(func.count()).select_from(AttendanceRecord)),
        "reports": db.scalar(select(func.count()).select_from(Report)),
        "goals": db.scalar(select(func.count()).select_from(Goal)),
        "users": db.scalar(select(func.count()).select_from(User)),
    }


@pytest.mark.parametrize(
    "overrides, expected_field",
    [
        pytest.param({"display_name": "Jane Q. Real"}, "display_name", id="real-name"),
        pytest.param({"active": False}, "active", id="deactivated"),
        pytest.param({"sort_order": 3}, "sort_order", id="app-assigned-sort-order"),
    ],
)
def test_seed_refuses_a_slug_held_by_someone_else(
    seed_module: ModuleType, db: Session, overrides: dict[str, object], expected_field: str
) -> None:
    """`sample-person-02` is already taken by a row the seed did not create.

    The old code reused it and hung 3 attendance records, a report (only for
    -01) and a goal off whoever that was.
    """
    row = {"slug": "sample-person-02", "display_name": "Sample Person 02", "active": True,
           "sort_order": 20, **overrides}
    db.add(Person(**row))
    db.commit()

    with pytest.raises(seed_module.SeedCollisionError) as err:
        seed_module.seed(db)
    db.rollback()

    message = str(err.value)
    assert "sample-person-02" in message
    assert expected_field in message
    # The row may be a real person: the message names fields, never values.
    assert "Jane Q. Real" not in message

    assert _counts(db) == {"people": 1, "attendance": 0, "reports": 0, "goals": 0, "users": 0}


def test_seed_refuses_before_creating_any_of_the_other_people(
    seed_module: ModuleType, db: Session
) -> None:
    """The collision is on the *second* slug, so a check-as-you-go loop would
    already have inserted sample-person-01 before noticing. Nothing at all may
    be written."""
    db.add(Person(slug="sample-person-02", display_name="Jane Q. Real", active=True, sort_order=3))
    db.commit()

    with pytest.raises(seed_module.SeedCollisionError):
        seed_module.seed(db)
    db.rollback()

    assert db.scalar(select(Person).where(Person.slug == "sample-person-01")) is None
    assert _counts(db)["people"] == 1


def _app_created_person(db: Session, slug: str, display_name: str, sort_order: int) -> Person:
    """Create `slug` the way the app's own ingest path does.

    `services.get_or_create_person` (the sheet importer and, before W1's
    `require_known_person` split, the Viper write path) assigns
    `max(sort_order) + 1`, so a filler row pins the value it lands on; the filler
    is removed again, leaving a person whose `display_name`, `active` and
    `sort_order` are indistinguishable from the seed's own.
    """
    filler = Person(
        slug=f"filler-for-{slug}", display_name="Filler", active=True, sort_order=sort_order - 1
    )
    db.add(filler)
    db.flush()
    person = services.get_or_create_person(db, slug, display_name)
    db.delete(filler)
    db.flush()
    assert (person.display_name, person.active, person.sort_order) == (
        display_name,
        True,
        sort_order,
    )
    return person


def test_seed_refuses_a_cohort_the_app_created_with_matching_fields(
    seed_module: ModuleType, db: Session
) -> None:
    """The W2 review's finding, end to end.

    Every seed slug exists, and every person matches the seed row field for
    field — so the slug check and the field check both pass and the cohort-size
    check does too. The old code called that "already seeded" and hung 3
    synthetic attendance rows, a report and a goal off people the *app* had
    created. Only the provenance check (the full deterministic footprint) sees
    it, and it must see it before the first insert.
    """
    for slug, display_name, sort_order in seed_module.PEOPLE:
        _app_created_person(db, slug, display_name, sort_order)
    db.commit()
    assert _counts(db) == {"people": 4, "attendance": 0, "reports": 0, "goals": 0, "users": 0}

    with pytest.raises(seed_module.SeedCollisionError) as err:
        seed_module.seed(db)
    db.rollback()

    message = str(err.value)
    # Rejected on the missing synthetic footprint, not on the person fields.
    assert "attendance" in message and "seed row(s) missing" in message
    assert "differs" not in message and "differ(s)" not in message
    assert "sample-person-01" in message
    # Nothing was written: no synthetic attendance attached to anyone.
    assert _counts(db) == {"people": 4, "attendance": 0, "reports": 0, "goals": 0, "users": 0}


def test_seed_refuses_a_cohort_carrying_rows_it_never_wrote(
    seed_module: ModuleType, db: Session
) -> None:
    """The mirror image: a complete, correct seed cohort that also carries one
    attendance row the script never writes. Extra rows are data about whoever
    really owns the person, so they are counted — never echoed — and they abort
    the run just as a missing row does."""
    seed_module.seed(db)
    db.commit()
    before = _counts(db)
    person = db.scalar(select(Person).where(Person.slug == "sample-person-01"))
    db.add(
        AttendanceRecord(
            person_id=person.id,
            shift_date=date(2001, 1, 1),
            status="on_time",
            minutes_late=0,
            chase_state="none",
        )
    )
    db.commit()

    with pytest.raises(seed_module.SeedCollisionError) as err:
        seed_module.seed(db)
    db.rollback()

    message = str(err.value)
    assert "1 row(s) present that this script never creates" in message
    assert "2001-01-01" not in message  # the extra row is counted, not described
    assert _counts(db)["attendance"] == before["attendance"] + 1


def test_seed_creates_the_documented_dataset_and_no_users(
    seed_module: ModuleType, db: Session
) -> None:
    created = seed_module.seed(db)
    db.commit()

    assert created == {"people": 4, "attendance": 12, "reports": 1, "goals": 1}
    assert _counts(db) == {"people": 4, "attendance": 12, "reports": 1, "goals": 1, "users": 0}


def test_seed_rerun_on_a_cleanly_seeded_db_is_a_no_op(
    seed_module: ModuleType, db: Session
) -> None:
    """The collision check must recognise the seed's *own* rows: if it did not,
    a second run would abort instead of being idempotent."""
    seed_module.seed(db)
    db.commit()
    before = _counts(db)

    again = seed_module.seed(db)
    db.commit()

    assert again == {"people": 0, "attendance": 0, "reports": 0, "goals": 0}
    assert _counts(db) == before


# --------------------------------------------------------------------------- #
# 3. init_db()'s Alembic guard
# --------------------------------------------------------------------------- #


@pytest.fixture
def create_all_spy(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Record every `Base.metadata.create_all` call instead of running it."""
    calls: list[object] = []

    def _record(*args: object, **kwargs: object) -> None:
        calls.append(kwargs.get("bind") or (args[0] if args else None))

    monkeypatch.setattr(Base.metadata, "create_all", _record)
    return calls


def _install_engine(monkeypatch: pytest.MonkeyPatch, path: Path, dialect: str):
    """Point `bootstrap.engine` at a throwaway SQLite file reporting `dialect`.

    `init_db()` branches on `engine.dialect.name` and nothing else, so renaming
    the dialect exercises the PostgreSQL path against a database that really
    exists — `inspect(...).has_table` and the `alembic_version` query both run
    for real. A file (not `:memory:`) because `init_db` opens more than one
    connection and in-memory SQLite gives each one its own empty database.
    """
    engine = create_engine(f"sqlite:///{path}")
    monkeypatch.setattr(engine.dialect, "name", dialect)
    monkeypatch.setattr(bootstrap, "engine", engine)
    return engine


def _stamp(engine, revision: str | None) -> None:
    """Create `alembic_version`, optionally with a revision row in it."""
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        if revision is not None:
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:r)"),
                         {"r": revision})


def test_init_db_on_postgres_refuses_a_database_with_no_alembic_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, create_all_spy: list[object]
) -> None:
    """A virgin PostgreSQL database. This is the W1 bug: `create_all` used to
    build the whole schema here and report success."""
    _install_engine(monkeypatch, tmp_path / "pg.db", "postgresql")

    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        bootstrap.init_db()

    assert create_all_spy == []


def test_init_db_on_postgres_refuses_an_empty_alembic_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, create_all_spy: list[object]
) -> None:
    """`alembic_version` exists but holds no revision — a downgraded or
    half-initialised database, just as unmigrated as no table at all."""
    engine = _install_engine(monkeypatch, tmp_path / "pg.db", "postgresql")
    _stamp(engine, None)

    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        bootstrap.init_db()

    assert create_all_spy == []


def test_init_db_on_postgres_seeds_without_create_all_once_stamped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "pg.db"
    # Stand in for `alembic upgrade head`: build the schema, then stamp it.
    real_engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(bind=real_engine)
    _stamp(real_engine, next(iter(bootstrap.expected_heads())))
    real_engine.dispose()

    calls: list[object] = []
    monkeypatch.setattr(Base.metadata, "create_all", lambda *a, **k: calls.append(k))
    engine = _install_engine(monkeypatch, path, "postgresql")

    bootstrap.init_db()

    assert calls == [], "create_all must never run on a non-SQLite database"
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(AttendancePolicy)) == 1


def test_init_db_on_sqlite_still_creates_the_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The legacy SQLite path is unchanged: no Alembic, schema from create_all."""
    engine = _install_engine(monkeypatch, tmp_path / "legacy.db", "sqlite")

    bootstrap.init_db()

    tables = set(inspect(engine).get_table_names())
    assert {"people", "attendance_records", "reports", "goals", "users"} <= tables
    assert "alembic_version" not in tables
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(AttendancePolicy)) == 1


def test_expected_heads_is_the_head_of_the_shipped_migrations() -> None:
    """`bootstrap` anchors `alembic.ini` to its own file, not to the working
    directory, because the API is started from the repo root, from `backend/`
    and from a container's WORKDIR alike. Pin that the anchored path finds the
    same scripts `backend/alembic.ini` does — the guard below is only as good as
    this answer, and hard-coding a revision here would make the test lie the day
    a migration is added."""
    heads = bootstrap.expected_heads()

    assert heads, "backend/migrations is shipped, so the head must be readable"
    assert heads == set(ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_heads())


def test_init_db_on_postgres_refuses_a_stamp_that_is_not_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, create_all_spy: list[object]
) -> None:
    """`alembic_version` exists *and* holds a revision — both of the earlier
    checks pass — but the revision is not the head of `backend/migrations`. A
    database migrated to an older revision, or stamped by hand, is missing
    everything the later migrations add, so booting on it is the same silent
    wrongness as booting on a `create_all` schema."""
    engine = _install_engine(monkeypatch, tmp_path / "pg.db", "postgresql")
    _stamp(engine, "not_the_head")

    with pytest.raises(RuntimeError) as err:
        bootstrap.init_db()

    message = str(err.value)
    assert "alembic upgrade head" in message
    # Revision identifiers are not secrets, and naming both sides is the whole
    # diagnostic value of the message.
    assert "not_the_head" in message
    assert str(sorted(bootstrap.expected_heads() or [])) in message
    assert create_all_spy == []


def test_init_db_on_postgres_refuses_a_partial_multi_head_stamp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, create_all_spy: list[object]
) -> None:
    """`alembic_version` can hold more than one row (a branched history). The
    head set is compared as a set, so an extra stray revision alongside the real
    head is refused rather than averaged out by a `LIMIT 1`."""
    engine = _install_engine(monkeypatch, tmp_path / "pg.db", "postgresql")
    heads = sorted(bootstrap.expected_heads() or [])
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        for revision in [*heads, "a_stray_branch"]:
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:r)"), {"r": revision}
            )

    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        bootstrap.init_db()

    assert create_all_spy == []


def test_expected_heads_is_none_when_the_migrations_are_not_shipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A deployment that installs only `backend/app` cannot answer "what is the
    head?", and `expected_heads()` says so rather than guessing."""
    monkeypatch.setattr(bootstrap, "_ALEMBIC_INI", tmp_path / "alembic.ini")

    assert bootstrap.expected_heads() is None


def test_init_db_falls_back_to_the_weaker_check_when_the_head_is_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With the migration scripts unavailable the head check is skipped — the
    guard must not refuse to boot over a question it cannot answer — but "some
    revision is stamped" still has to hold."""
    path = tmp_path / "pg.db"
    real_engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(bind=real_engine)
    _stamp(real_engine, "not_the_head")
    real_engine.dispose()

    monkeypatch.setattr(bootstrap, "expected_heads", lambda: None)
    calls: list[object] = []
    monkeypatch.setattr(Base.metadata, "create_all", lambda *a, **k: calls.append(k))
    _install_engine(monkeypatch, path, "postgresql")

    bootstrap.init_db()

    assert calls == [], "create_all must never run on a non-SQLite database"


# --------------------------------------------------------------------------- #
# 4. backend/tests/_pg_helper.py — the fixtures' own URL guards
#
# These run before any server is involved, so they are exercised here rather
# than in a PostgreSQL-only file. The two guards that ask the *server* which
# database it landed on are driven against SQLite with `current_database`
# registered as a UDF; the server-backed version is at the bottom.
# --------------------------------------------------------------------------- #

PG_HELPER_SECRET = "pg-helper-SUPERSECRET123"


@pytest.fixture
def pg_url_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pg_url_from_env` reads the ambient `SIGMA_TEST_PG_URL`; clear it so the
    cases below are not fighting whatever the run was started with."""
    monkeypatch.delenv(pg_helper.PG_URL_ENV, raising=False)


@pytest.mark.parametrize(
    "raw, expected",
    [
        pytest.param(
            f"postgresql://user:{PG_HELPER_SECRET}@localhost:5432/postgres?dbname=live",
            "dbname",
            id="dbname-override",
        ),
        pytest.param(
            f"postgresql://user:{PG_HELPER_SECRET}@localhost:5432/postgres?service=prod",
            "service",
            id="service-override",
        ),
    ],
)
def test_pg_helper_refuses_a_url_that_can_redirect_the_connection(
    raw: str, expected: str
) -> None:
    """`URL.set(database=...)` rewrites the path and *keeps the query string*,
    so a maintenance URL carrying `?dbname=live` yields a "throwaway" URL that
    libpq resolves back to `live` — and these fixtures CREATE, migrate, TRUNCATE
    and DROP what they are pointed at."""
    __tracebackhide__ = True
    with pytest.raises(pg_helper.PgFixtureError) as err:
        pg_helper.parse_url(raw)

    message = str(err.value)
    assert expected in message
    assert PG_HELPER_SECRET not in message
    assert "localhost" not in message and raw not in message
    assert "withheld" in message


@pytest.mark.parametrize(
    "raw, expected",
    [
        pytest.param("sqlite:///./throwaway.db", "must be a PostgreSQL URL", id="sqlite"),
        pytest.param(
            f"mysql://user:{PG_HELPER_SECRET}@localhost:3306/sigma",
            "must be a PostgreSQL URL",
            id="mysql",
        ),
        pytest.param(
            f"postgresql://user:{PG_HELPER_SECRET}@localhost:5432", "names no database", id="no-db"
        ),
        pytest.param(
            f"postgresql://user:{PG_HELPER_SECRET}@localhost:5432/", "names no database", id="empty-db"
        ),
        pytest.param(
            "postgresql://postgres@/?host=/tmp&port=55432", "names no database", id="socket-no-db"
        ),
    ],
)
def test_pg_helper_refuses_an_unusable_maintenance_url(raw: str, expected: str) -> None:
    """A SQLite URL cannot CREATE DATABASE at all, and a PostgreSQL URL with no
    `/dbname` connects to the server's default database — which is the one
    database these fixtures promise never to touch."""
    __tracebackhide__ = True
    with pytest.raises(pg_helper.PgFixtureError) as err:
        pg_helper.parse_url(raw)

    message = str(err.value)
    assert expected in message
    assert PG_HELPER_SECRET not in message
    assert "withheld" in message


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(f"postgresql://user:{PG_HELPER_SECRET}@localhost:not-a-port/db", id="bad-port"),
        pytest.param(f"postgresql//user:{PG_HELPER_SECRET}@localhost:5432/db", id="missing-colon"),
        pytest.param(f"user:{PG_HELPER_SECRET}@localhost:5432/db", id="no-scheme"),
    ],
)
def test_pg_helper_wraps_a_malformed_url_without_echoing_it(raw: str) -> None:
    """`ArgumentError` embeds the string it failed on, on some SQLAlchemy
    versions, so the original is neither re-raised nor chained — `from None`.
    A chained cause would be rendered right underneath by pytest."""
    __tracebackhide__ = True
    import traceback

    with pytest.raises(pg_helper.PgFixtureError) as err:
        pg_helper.parse_url(raw)

    assert "not a parsable database URL" in str(err.value)
    assert PG_HELPER_SECRET not in str(err.value)
    assert err.value.__cause__ is None
    assert err.value.__suppress_context__ is True
    rendered = "".join(
        traceback.format_exception(type(err.value), err.value, err.value.__traceback__)
    )
    assert PG_HELPER_SECRET not in rendered


def test_pg_helper_accepts_the_documented_socket_url(pg_url_env: None) -> None:
    """The form the runbook and CI use. `…@/postgres?host=/tmp` *does* name a
    database even though the authority looks empty."""
    url = pg_helper.parse_url("postgresql://postgres@/postgres?host=/tmp&port=55432")

    assert url.database == "postgres"
    assert url.drivername == "postgresql+psycopg"  # bare scheme steered to psycopg 3
    assert pg_helper.overriding_query_keys(url) == []


def test_pg_helper_safe_hides_the_password_and_withholds_other_query_keys() -> None:
    """`?password=` is a real libpq parameter, so only `host` and `port` — which
    make a unix-socket URL readable and cannot be credentials — are rendered.
    Everything else is reported as a count."""
    url = make_url(
        f"postgresql+psycopg://user:{PG_HELPER_SECRET}@/sigma"
        f"?host=/tmp&port=55432&password={PG_HELPER_SECRET}&sslmode=require"
    )

    rendered = pg_helper.safe(url)

    assert PG_HELPER_SECRET not in rendered
    assert "***" in rendered  # the userinfo password, hidden by SQLAlchemy
    assert "host=%2Ftmp" in rendered and "port=55432" in rendered  # URL-encoded by SQLAlchemy
    assert "[+2 query parameter(s) withheld]" in rendered
    assert "password" not in rendered and "sslmode" not in rendered


def test_pg_helper_reraise_withholds_the_whole_driver_message() -> None:
    """A driver message is not ours and may quote the credential in any spelling:
    decoded (what psycopg reports), percent-encoded (what an echoed raw URL
    carries) or `repr`-escaped (what `create_engine` prints for a rejected query
    parameter). `_reraise` used to scrub all three out of the quoted text; the
    escaped spelling is what showed that a denylist is the wrong shape, so it now
    quotes none of the text at all and chains nothing."""
    secret = "p@ss/w0rd#1"
    url = make_url(f"postgresql+psycopg://user:{quote_plus(secret)}@localhost:5432/sigma")
    assert url.password == secret  # precondition: SQLAlchemy decoded it
    assert quote_plus(secret) != secret  # ...and the two spellings really differ

    with pytest.raises(pg_helper.PgFixtureError) as err:
        pg_helper._reraise(
            "could not connect to the test database sigma_test_abcd1234",
            RuntimeError(f"password {secret} rejected; url had {quote_plus(secret)}"),
            url,
        )

    message = str(err.value)
    assert secret not in message and quote_plus(secret) not in message
    assert "url had" not in message  # the driver's text is gone, not laundered
    assert "***" in message  # the rendered URL still hides its password
    assert "RuntimeError" in message  # only the type survives
    assert err.value.__cause__ is None and err.value.__suppress_context__ is True


TRUNCATE_CANARY = "FAKE_TRUNCATE_CREDENTIAL_7381"
TRUNCATE_DRIVER_CANARY = "FAKE_UNREGISTERED_DRIVER_SECRET_4279"


def _truncate_failure_engine(stage: str):
    """Real SQLAlchemy transaction with injected failures; no PG connection.

    SQLite stands in for PG. Only the TRUNCATE statement on the commit-error
    path is replaced with SELECT 1, so it reaches the real transaction exit.
    The engine URL is a fabricated credential-bearing diagnostic input only.
    """
    engine = create_engine("sqlite://")
    engine.url = make_url(
        f"postgresql+psycopg://u:{TRUNCATE_CANARY}@localhost/sigma_test_probe"
        f"?password={TRUNCATE_CANARY}"
    )

    def fail():
        raise OperationalError(
            "probe statement", {},
            RuntimeError(engine.url.render_as_string(hide_password=False)
                         + " " + TRUNCATE_DRIVER_CANARY),
        )

    @event.listens_for(engine, "do_connect")
    def connect_error(*args):
        if stage == "connect":
            fail()

    @event.listens_for(engine, "connect")
    def register(dbapi_connection, record):
        dbapi_connection.create_function("current_database", 0, lambda: "sigma_test_probe")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def query_error(conn, cursor, statement, parameters, context, executemany):
        if stage == "identity" and statement == "SELECT current_database()":
            fail()
        if statement.startswith("TRUNCATE TABLE"):
            if stage == "truncate":
                fail()
            return "SELECT 1", parameters
        return statement, parameters

    @event.listens_for(engine, "commit")
    def commit_error(conn):
        if stage == "commit":
            fail()

    return engine


@pytest.mark.parametrize("stage", ["connect", "identity", "truncate", "commit"])
def test_truncate_all_withholds_execution_errors(stage: str) -> None:
    engine = _truncate_failure_engine(stage)
    try:
        with pytest.raises(pg_helper.PgFixtureError) as err:
            pg_helper.truncate_all(engine, "sigma_test_probe")
        assert "OperationalError" in str(err.value)
        assert TRUNCATE_CANARY not in str(err.value)
        assert TRUNCATE_DRIVER_CANARY not in str(err.value)
        assert err.value.__cause__ is None
        assert err.value.__suppress_context__ is True
    finally:
        engine.dispose()


@pytest.mark.parametrize("stage", ["connect", "identity", "truncate", "commit"])
def test_truncate_all_default_pytest_traceback_withholds_execution_errors(
    tmp_path: Path, stage: str,
) -> None:
    probe = tmp_path / "test_truncate_probe.py"
    probe.write_text(
        "import os\n"
        "from backend.tests.test_db_hardening import _truncate_failure_engine\n"
        "from backend.tests import _pg_helper\n"
        "def test_probe():\n"
        "    engine = _truncate_failure_engine(os.environ['PROBE_FAILURE_STAGE'])\n"
        "    try:\n"
        "        _pg_helper.truncate_all(engine, 'sigma_test_probe')\n"
        "    finally:\n"
        "        engine.dispose()\n",
        encoding="utf-8",
    )
    env = {**os.environ, "SIGMA_DATABASE_URL": "sqlite://", "SIGMA_TEST_PG_URL": "",
           "PYTHONPATH": str(REPO_ROOT), "PYTEST_ADDOPTS": "", "PROBE_FAILURE_STAGE": stage}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(probe), "-p", "no:cacheprovider"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "PgFixtureError:" in output
    assert "OperationalError" in output
    assert TRUNCATE_CANARY not in output
    assert TRUNCATE_DRIVER_CANARY not in output


def test_pg_helper_throwaway_target_strips_an_overriding_query_key() -> None:
    """`parse_url` already refuses such a URL; stripping here as well means a
    target built from a hand-made URL cannot carry the bypass back in."""
    admin = make_url("postgresql+psycopg://postgres@/postgres?host=/tmp&port=55432&dbname=live")

    target = pg_helper.throwaway_target(admin, "sigma_test_abcd1234")

    assert target.database == "sigma_test_abcd1234"
    assert "dbname" not in target.query
    assert target.query["host"] == "/tmp" and target.query["port"] == "55432"


def _answers_current_database(path: Path, name: str):
    """A SQLite engine that answers ``SELECT current_database()``.

    Both guards under test issue exactly that query and compare the answer to a
    name they minted. SQLite has no such function, so it is registered as a UDF
    — which keeps the real comparison, and the real message, under test with no
    server. The server-backed version is `test_pg_helper_proves_the_connected_*`.
    """
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def _register(dbapi_connection: object, _record: object) -> None:
        dbapi_connection.create_function("current_database", 0, lambda: name)  # type: ignore[attr-defined]

    return engine


def test_pg_helper_assert_connected_database_accepts_the_minted_name(tmp_path: Path) -> None:
    engine = _answers_current_database(tmp_path / "x.db", "sigma_test_abcd1234")
    try:
        with engine.connect() as conn:
            pg_helper.assert_connected_database(conn, "sigma_test_abcd1234")
    finally:
        engine.dispose()


def test_truncate_all_preserves_database_identity_refusal(tmp_path: Path) -> None:
    engine = _answers_current_database(tmp_path / "foreign.db", "sigma_test_someone_else")
    try:
        with pytest.raises(pg_helper.PgFixtureError, match="refusing to TRUNCATE") as err:
            pg_helper.truncate_all(engine, "sigma_test_probe")
        assert "this fixture minted" in str(err.value)
        assert "withheld" not in str(err.value)
    finally:
        engine.dispose()


def test_pg_helper_assert_connected_database_refuses_a_redirected_connection(
    tmp_path: Path,
) -> None:
    """The authority on which database a connection landed on is the server, not
    the URL: libpq resolves `?dbname=`, `?service=`, `PGDATABASE` and the path,
    and only it knows the answer."""
    engine = _answers_current_database(tmp_path / "x.db", "someones_own_database")
    try:
        with engine.connect() as conn:
            with pytest.raises(pg_helper.PgFixtureError) as err:
                pg_helper.assert_connected_database(conn, "sigma_test_abcd1234")
    finally:
        engine.dispose()

    message = str(err.value)
    # Database names are not credentials, so both sides are named.
    assert "someones_own_database" in message and "sigma_test_abcd1234" in message
    assert "Refusing to migrate or truncate it" in message


def test_pg_helper_require_throwaway_database_refuses_a_foreign_database(
    tmp_path: Path,
) -> None:
    """The last line of defence before `TRUNCATE`, independent of every URL
    check: whatever the URL said, the name the server reports must be one this
    module minted."""
    engine = _answers_current_database(tmp_path / "x.db", "postgres")
    try:
        with engine.begin() as conn:
            with pytest.raises(pg_helper.PgFixtureError) as err:
                pg_helper.require_throwaway_database(conn, "sigma_test_abcd1234")
    finally:
        engine.dispose()

    message = str(err.value)
    assert "refusing to TRUNCATE database 'postgres'" in message
    for prefix in pg_helper.THROWAWAY_PREFIXES:
        assert prefix in message


@pytest.mark.parametrize("prefix", pg_helper.THROWAWAY_PREFIXES)
def test_pg_helper_require_throwaway_database_accepts_every_minted_prefix(
    tmp_path: Path, prefix: str
) -> None:
    """Every fixture that mints a database uses one of these prefixes, so the
    check doubles as "is this a database we created?". A prefix that fell out of
    the tuple would turn its fixture's TRUNCATE into a hard error."""
    name = f"{prefix}abcd1234"
    engine = _answers_current_database(tmp_path / "x.db", name)
    try:
        with engine.begin() as conn:
            assert pg_helper.require_throwaway_database(conn, name) == name
    finally:
        engine.dispose()


def test_pg_helper_require_throwaway_database_refuses_a_same_prefix_stranger(
    tmp_path: Path,
) -> None:
    """A prefix match is necessary and **not** sufficient — the W2 round-2 Minor.

    `sigma_test_unrelated_existing` sitting on a developer's own server starts
    with a minted prefix and is not a database these fixtures created, so the
    old prefix-only guard would have TRUNCATEd it had a connection been
    redirected there. The guard now demands the exact name this session minted.
    """
    stranger = "sigma_test_unrelated_existing"
    assert stranger.startswith(pg_helper.THROWAWAY_PREFIXES)  # precondition
    engine = _answers_current_database(tmp_path / "x.db", stranger)
    try:
        with engine.begin() as conn:
            with pytest.raises(pg_helper.PgFixtureError) as err:
                pg_helper.require_throwaway_database(conn, "sigma_test_12345678")
    finally:
        engine.dispose()

    message = str(err.value)
    assert f"refusing to TRUNCATE database {stranger!r}" in message
    assert "sigma_test_12345678" in message
    assert "prefix check alone is not the guard" in message


def test_pg_helper_throwaway_database_refuses_an_unminted_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`throwaway_database(prefix=...)` is what lets `test_reconcile_legacy.py`
    share this entrypoint instead of hand-rolling the dance. Only the three
    prefixes the destructive guards recognise are accepted; anything else would
    mint a database no guard in this module would ever agree to touch."""
    monkeypatch.setenv(pg_helper.PG_URL_ENV, "postgresql://postgres@127.0.0.1:55432/postgres")

    with pytest.raises(pg_helper.PgFixtureError, match="not one of"):
        with pg_helper.throwaway_database(prefix="something_else"):
            pass  # pragma: no cover - the context manager never opens


@pg_helper.requires_pg
def test_pg_helper_proves_the_connected_database_against_a_real_server() -> None:
    """The same two guards, against PostgreSQL: `SELECT current_database()` has
    to come back as the name `throwaway_database()` minted, and the mismatch
    branch has to fire when it is compared to anything else."""
    __tracebackhide__ = True
    with pg_helper.throwaway_database() as url:
        assert url.database and url.database.startswith("sigma_test_")
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                assert (
                    conn.execute(text("SELECT current_database()")).scalar_one() == url.database
                )
                pg_helper.assert_connected_database(conn, url.database)
                assert pg_helper.require_throwaway_database(conn, url.database) == url.database
                with pytest.raises(pg_helper.PgFixtureError, match="not the throwaway"):
                    pg_helper.assert_connected_database(conn, "sigma_test_not_this_one")
        finally:
            engine.dispose()


def test_pg_helper_safe_and_parse_reject_uppercase_port() -> None:
    """Round 4 regression: case-insensitive ?PORT= validation in parse_url and safe()."""
    from sqlalchemy.engine import make_url
    from backend.tests import _pg_helper

    canary = "CANARY_UPPER_PORT_7741"
    raw = f"postgresql://u:{canary}@127.0.0.1:5432/postgres?PORT={canary}&password={canary}"
    with pytest.raises(_pg_helper.PgFixtureError) as exc_info:
        _pg_helper.parse_url(raw)
    assert canary not in str(exc_info.value)

    rendered = _pg_helper.safe(make_url(raw))
    assert canary not in rendered


def test_pg_helper_default_pytest_traceback_hides_credentials(tmp_path: Path) -> None:
    """Round 4 regression: default pytest output must not expose fixture URL
    credentials via traceback frames or argument displays."""
    canary = "CANARY_PYTEST_TB_8832"
    bad_url = f"postgresql://u:{canary}@127.0.0.1:5432/postgres?port={canary}&password={canary}"
    env = dict(os.environ)
    env["SIGMA_TEST_PG_URL"] = bad_url

    # (a) Actual test_sessions.py setup failure under default pytest formatting
    proc_a = subprocess.run(
        [sys.executable, "-m", "pytest", "backend/tests/test_sessions.py", "-x", "-p", "no:cacheprovider"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_a.returncode != 0
    assert canary not in proc_a.stdout
    assert canary not in proc_a.stderr

    # (b) Direct engine_for() failure under default pytest formatting
    probe_file = tmp_path / "test_engine_for_tb_probe.py"
    probe_file.write_text(
        "import os\n"
        "from sqlalchemy.engine import make_url\n"
        "from backend.tests import _pg_helper\n"
        "def test_probe() -> None:\n"
        "    url = make_url(os.environ['SIGMA_TEST_PG_URL'])\n"
        "    _pg_helper.engine_for(url, 'probe')\n",
        encoding="utf-8",
    )
    env_b = dict(env)
    env_b["SIGMA_TEST_PG_URL"] = bad_url.replace("postgresql://", "postgresql+psycopg://", 1)
    proc_b = subprocess.run(
        [sys.executable, "-m", "pytest", str(probe_file), "-p", "no:cacheprovider"],
        cwd=str(REPO_ROOT),
        env=env_b,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_b.returncode != 0
    assert canary not in proc_b.stdout
    assert canary not in proc_b.stderr


@pytest.mark.parametrize("failure_stage", ["make_engine", "truncate_all"])
def test_pg_fixture_default_pytest_traceback_hides_query_password(
    tmp_path: Path, failure_stage: str,
) -> None:
    """A valid URL must stay hidden when pg_engine/db_engine fail after validation."""
    canary = "CANARY_FIXTURE_QUERY_PASSWORD_5093"
    (tmp_path / "conftest.py").write_text(
        "import os\n"
        "import pytest\n"
        "from sqlalchemy import create_engine\n"
        "from backend.tests import conftest as fixtures, _pg_helper\n"
        "from backend.tests.conftest import pg_engine, db_engine\n"
        "\n"
        "@pytest.fixture(scope='session')\n"
        "def pg_test_url():\n"
        "    __tracebackhide__ = True\n"
        "    return _pg_helper.parse_url(os.environ['SIGMA_TEST_PG_URL'])\n"
        "\n"
        "def fail_make_engine(url):\n"
        "    __tracebackhide__ = True\n"
        "    if os.environ['PROBE_FAILURE_STAGE'] == 'make_engine':\n"
        "        raise _pg_helper.PgFixtureError('probe make_engine failure')\n"
        "    return create_engine(url)  # Construction only; never connect.\n"
        "\n"
        "def fail_truncate_all(engine, expected_db_name):\n"
        "    __tracebackhide__ = True\n"
        "    raise _pg_helper.PgFixtureError('probe truncate_all failure')\n"
        "\n"
        "fixtures.make_engine = fail_make_engine\n"
        "fixtures.truncate_all = fail_truncate_all\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe.py").write_text(
        "def test_probe(db_engine):\n"
        "    __tracebackhide__ = True\n"
        "    raise AssertionError('setup should have failed')\n",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "SIGMA_TEST_PG_URL": (
            "postgresql+psycopg://u@127.0.0.1:5432/sigma_test_probe"
            f"?password={canary}"
        ),
        "SIGMA_DATABASE_URL": "sqlite://",
        "PROBE_FAILURE_STAGE": failure_stage,
        "PYTHONPATH": str(REPO_ROOT),
        "PYTEST_ADDOPTS": "",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "test_probe.py", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "ERROR at setup of test_probe" in proc.stdout
    assert f"PgFixtureError: probe {failure_stage} failure" in proc.stdout
    assert canary not in proc.stdout
    assert canary not in proc.stderr
