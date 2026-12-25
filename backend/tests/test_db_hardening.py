"""W2 hardening: credential leaks, seed slug collisions, and the Alembic boot guard.

Three independent failure modes from the W1 gate review, each one a thing that
*silently succeeded* before:

1. A bad ``SIGMA_DATABASE_URL`` printed its own password. Every error path in
   ``backend/migrations/env.py`` and ``scripts/seed_sample.py`` is driven with a
   URL containing ``SUPERSECRET123`` and the string must not come back out — in
   the exception message, on stdout, or on stderr. A PostgreSQL URL that names
   no database is also refused here: it would connect to the server's default
   database instead of failing.

2. ``seed_sample.py`` looked its people up by slug and reused whatever it found,
   so a real person holding ``sample-person-02`` collected synthetic
   attendance, a synthetic report and a synthetic goal.

3. ``init_db()`` called ``create_all``, which happily built a models-shaped
   schema on a virgin PostgreSQL database — no named CHECKs, no ``ON DELETE``,
   no ``timestamptz``, and an empty ``alembic_version``.

No PostgreSQL server is needed. (1) is refused before anything connects, and
(2)/(3) run against throwaway SQLite files — for (3) the engine's dialect name
is overridden to ``postgresql``, which is the only thing ``init_db()`` branches
on, so the guard is exercised with a real database behind it.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session

from backend.app import (
    bootstrap,
    models,  # noqa: F401  — registers the tables on Base.metadata
)
from backend.app.db import Base
from backend.app.models import AttendancePolicy, AttendanceRecord, Goal, Person, Report, User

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


def test_seed_connection_failure_is_scrubbed(tmp_path: Path) -> None:
    """Past URL resolution, the password lives in the engine — and a refused
    connection is reported by psycopg, which did not write these messages."""
    result = _run_seed(f"postgresql://postgres:{SECRET}@127.0.0.1:1/sigma", tmp_path)

    assert result.returncode == 2, result.stderr
    output = result.stdout + result.stderr
    assert "database error" in result.stderr
    assert SECRET not in output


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
    _stamp(real_engine, "0001_baseline")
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
