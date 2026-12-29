"""`scripts/seed_w5_e2e.py`: the synthetic seed for the W5 signed-in E2E run.

Runs on SQLite (a file under `tmp_path`, because the seed deliberately refuses an
in-memory target) and, when `SIGMA_TEST_PG_URL` is set, against the session's throwaway
PostgreSQL database at the Alembic head, through the usual `db_engine` fixture.

Few tests, on purpose. The refusals are cheap and need no seed; everything about the
fixture is asserted against as few seeded databases as possible, because seeding costs a
bcrypt hash plus ~70 real API writes and repeating it per assertion would dominate the
suite's runtime.

What is proved here:

- every refusal path exits nonzero and writes nothing at all — including an occupied
  SQLite file with a partial schema, whose table list must survive the refusal, and a
  `dashboard.db` reached through a symlink — directly, through a `..` segment behind a
  symlinked directory (where the path the dialect opens and the path `Path.resolve`
  reports are different files), and through a real symlink loop, all built with real
  symlinks under `tmp_path`;
- the freshness guard covers *every* mapped table, not a hand-written subset: a row in
  `background_jobs` or `reports` refuses, `audit_logs` refuses over anything but
  bootstrap's own single row, and a bootstrap-only database is still seedable;
- `SIGMA_E2E_PASSWORD` appears in neither stdout nor stderr;
- all six accounts sign in through the real platform login;
- the manifest's project and task ids are the ids the API serves;
- the three `complete` flags are exactly as specified, including 999/1000;
- the Reviews queue for the admin and for a manager: four rows, three member
  submissions and exactly one from `e2e_manager`, which cannot self-accept;
- the outsider sees no projects;
- `e2e_member` — a viewer with `member` authority — can update and submit its own
  seeded `in_progress` task, which is the work an E2E run drives;
- and a full create → scope → work → submit → accept flow still works on top of the
  seed, which is the thing an E2E run actually does.
"""

import importlib.util
import json
from collections.abc import Iterator
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session

from backend.app import ratelimit
from backend.app.auth import create_access_token
from backend.app.bootstrap import seed_db
from backend.app.config import Settings, get_settings
from backend.app.db import Base, get_db
from backend.app.main import create_app
from backend.app.models import (
    AttendanceRecord,
    AuditLog,
    AuthSession,
    BackgroundJob,
    DeliveryProject,
    Person,
    Report,
    User,
)

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/v1/platform/projects"
REVIEWS = "/api/v1/platform/reviews"

#: Synthetic, and long enough for the app's own 6-character minimum. Never a real one.
PASSWORD = "synthetic-e2e-seed-password"


def _load_script():
    """Import `scripts/seed_w5_e2e.py` by path: `scripts/` is not a package."""
    spec = importlib.util.spec_from_file_location(
        "sigma_seed_w5_e2e", ROOT / "scripts" / "seed_w5_e2e.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SCRIPT = _load_script()


@pytest.fixture
def target_url(tmp_path, db_engine, pg_test_url) -> str:
    """The URL the seed script is pointed at: the migrated throwaway PostgreSQL database
    when `SIGMA_TEST_PG_URL` is set, a fresh SQLite **file** otherwise.

    `db_engine` is requested for its side effect on PostgreSQL — it truncates the
    throwaway database before the test, which is what makes "a fresh database" true.
    """
    if pg_test_url is None:
        return f"sqlite:///{tmp_path / 'w5-e2e.db'}"
    return pg_test_url.render_as_string(hide_password=False)


def _settings() -> Settings:
    return Settings(
        _env_file=None, jwt_secret="synthetic-w5-e2e-seed-jwt-signing-key",
        viper_token="synthetic-w5-e2e-seed-ingest-key", database_url="sqlite://",
        sheet_sync_enabled=False, google_credentials_path=None, hq_control_creds_path="",
        session_cookie_secure=False, frontend_dist_path="/nonexistent-w5-e2e-frontend",
    )


def _run_seed(monkeypatch, capsys, url: str, *, password: str | None = PASSWORD) -> dict:
    """Run the script's `main()` in-process and return the parsed manifest."""
    monkeypatch.setenv(SCRIPT.URL_ENV, url)
    if password is None:
        monkeypatch.delenv(SCRIPT.PASSWORD_ENV, raising=False)
    else:
        monkeypatch.setenv(SCRIPT.PASSWORD_ENV, password)
    SCRIPT.main()
    captured = capsys.readouterr()
    # The one hard output rule: the account password never reaches a log.
    assert password is None or password not in captured.out
    assert password is None or password not in captured.err
    return json.loads(captured.out)


@pytest.fixture
def seeded(target_url, monkeypatch, capsys) -> Iterator[tuple[dict, TestClient, Session, Settings]]:
    """A seeded database plus a client that talks to the same rows the seed wrote."""
    manifest = _run_seed(monkeypatch, capsys, target_url)
    engine = create_engine(target_url)
    settings = _settings()
    application = create_app()
    with Session(engine) as db:
        application.dependency_overrides[get_db] = lambda: db
        application.dependency_overrides[get_settings] = lambda: settings
        ratelimit.reset()
        client = TestClient(application)  # No lifespan: never initialize the runtime DB.
        try:
            yield manifest, client, db, settings
        finally:
            client.close()
            application.dependency_overrides.clear()
    engine.dispose()


# --------------------------------------------------------------------------- #
# Request helpers. Bearer tokens are minted from the *stored* hash, exactly as
# `backend/tests/conftest.py:246` does, so a token this file makes is bound to the
# password revision the seed actually wrote.
# --------------------------------------------------------------------------- #


def auth(db, settings, username: str, *, key=None, if_match=None) -> dict:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None, username
    # `conftest.user_headers` mints the token from the *stored* hash, which is the point:
    # a token is bound to the password revision the seed wrote. Its second argument is
    # both `sub` and `role`, so the role is passed explicitly here.
    token, _ = create_access_token(
        settings, user.username, user.role, password_hash=user.password_hash
    )
    sent = {"Authorization": f"Bearer {token}"}
    if key is not None:
        sent["Idempotency-Key"] = key
    if if_match is not None:
        sent["If-Match"] = f'"{if_match}"'
    return sent


def data_of(response, expected: int = 200, *, code=None):
    assert response.status_code == expected, response.text
    body = response.json()
    if expected >= 300:
        assert body["data"] is None
        if code is not None:
            assert body["error"]["code"] == code, body["error"]
        return body["error"]
    assert body["error"] is None
    return body["data"]


# --------------------------------------------------------------------------- #
# Refusals.
# --------------------------------------------------------------------------- #


def _bad_targets(tmp_path) -> list[tuple[str, str | None, str | None]]:
    """(label, url, password) triples that must all be refused. The URL is `None` for
    "unset"; every file path lives under `tmp_path` so "nothing was written" is checkable."""
    return [
        ("url_unset", None, PASSWORD),
        ("url_blank", "   ", PASSWORD),
        ("sqlite_in_memory", "sqlite://", PASSWORD),
        ("sqlite_memory_literal", "sqlite:///:memory:", PASSWORD),
        ("sqlite_memory_query", f"sqlite:///{tmp_path / 'm.db'}?mode=memory", PASSWORD),
        ("sqlite_dashboard_db", f"sqlite:///{tmp_path / 'dashboard.db'}", PASSWORD),
        # URI mode, where the pysqlite dialect hands `url.database` to
        # `sqlite3.connect(..., uri=True)` verbatim and SQLite reads its own grammar out
        # of it. Both of these have a pathname that passes the two checks above while
        # naming something else entirely: the first is genuinely in-memory, the second
        # opens the app's own `dashboard.db` in the process's working directory.
        ("sqlite_uri_memory", "sqlite:///file::memory:?uri=true", PASSWORD),
        ("sqlite_uri_dashboard_db", "sqlite:///file:dashboard.db?uri=true", PASSWORD),
        ("sqlite_uri_plain_file", f"sqlite:///{tmp_path / 'uri.db'}?uri=true", PASSWORD),
        ("wrong_dialect", f"mysql+pymysql://user@localhost/{tmp_path.name}", PASSWORD),
        ("postgres_without_database", "postgresql+psycopg://postgres@127.0.0.1:55432", PASSWORD),
        ("postgres_dbname_override", "postgresql+psycopg://postgres@127.0.0.1:55432/a?dbname=b", PASSWORD),
        ("password_unset", f"sqlite:///{tmp_path / 'nopass.db'}", None),
        ("password_too_short", f"sqlite:///{tmp_path / 'short.db'}", "abc"),
        ("password_too_long", f"sqlite:///{tmp_path / 'long.db'}", "x" * 73),
    ]


def test_every_refusal_exits_nonzero_and_writes_nothing(tmp_path, monkeypatch, capsys):
    """Each refused target: `SystemExit(2)`, a message naming the variable, and not a
    single file created — the checks all run before any engine is built."""
    # So that a *relative* target (the URI-mode `file:dashboard.db`) would land inside
    # `tmp_path` too, and the "nothing was written" assertion below covers it.
    monkeypatch.chdir(tmp_path)
    for label, url, password in _bad_targets(tmp_path):
        if url is None:
            monkeypatch.delenv(SCRIPT.URL_ENV, raising=False)
        else:
            monkeypatch.setenv(SCRIPT.URL_ENV, url)
        if password is None:
            monkeypatch.delenv(SCRIPT.PASSWORD_ENV, raising=False)
        else:
            monkeypatch.setenv(SCRIPT.PASSWORD_ENV, password)

        with pytest.raises(SystemExit) as excinfo:
            SCRIPT.main()
        assert excinfo.value.code == 2, label

        captured = capsys.readouterr()
        assert captured.out == "", label  # no manifest on a refusal
        assert "seed_w5_e2e:" in captured.err, label
        if password not in (None, PASSWORD):
            assert password not in captured.err, label
        # Nothing at all was written: no SQLite file was even created.
        assert sorted(p.name for p in tmp_path.iterdir()) == [], label


def test_an_occupied_sqlite_file_is_refused_before_any_schema_is_created(
    tmp_path, monkeypatch, capsys
):
    """A populated SQLite file with only *part* of the schema must be refused with its
    table list intact.

    This is the ordering `create_all` gets wrong on its own: it is `CREATE TABLE IF NOT
    EXISTS` for every model, so run before the freshness guard it adds two dozen tables
    to someone's database and the refusal's own "Nothing was written" becomes false. Only
    `users` exists here, so a guard that checks the whole model list blindly would also
    have to survive the other tables being absent.
    """
    path = tmp_path / "occupied.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        User.__table__.create(bind=engine)
        with Session(engine) as db:
            db.add(
                User(
                    username="pre_existing_account",
                    display_name="Pre-existing (not seeded)",
                    role="admin",
                    password_hash="not-a-real-hash",
                    active=True,
                    must_change_password=False,
                )
            )
            db.commit()
        before = sorted(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert before == ["users"]

    monkeypatch.setenv(SCRIPT.URL_ENV, f"sqlite:///{path}")
    monkeypatch.setenv(SCRIPT.PASSWORD_ENV, PASSWORD)
    with pytest.raises(SystemExit) as excinfo:
        SCRIPT.main()
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "refusing to seed" in captured.err
    assert "users" in captured.err
    assert PASSWORD not in captured.err

    engine = create_engine(f"sqlite:///{path}")
    try:
        # No DDL ran: the file still has exactly the one table it came with.
        assert sorted(inspect(engine).get_table_names()) == before
        with Session(engine) as db:
            kept = db.scalars(select(User.username)).all()
            assert kept == ["pre_existing_account"]
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# `dashboard.db` behind a symlink. The name the URL spells and the file pysqlite
# opens are only the same thing when no link is involved, so both are checked.
# --------------------------------------------------------------------------- #


def _refuse(monkeypatch, capsys, url: str) -> str:
    """Run the script against `url`, assert it refused, and return its stderr."""
    monkeypatch.setenv(SCRIPT.URL_ENV, url)
    monkeypatch.setenv(SCRIPT.PASSWORD_ENV, PASSWORD)
    with pytest.raises(SystemExit) as excinfo:
        SCRIPT.main()
    assert excinfo.value.code != 0
    captured = capsys.readouterr()
    assert captured.out == ""  # no manifest on a refusal
    assert PASSWORD not in captured.err
    assert "seed_w5_e2e:" in captured.err
    return captured.err


def test_a_symlink_to_dashboard_db_is_refused_and_leaves_it_byte_identical(
    tmp_path, monkeypatch, capsys
):
    """`e2e.db -> dashboard.db` passes a check on the spelled name and opens the app's
    own database anyway, so the resolved name is checked too.

    The target here is a real `dashboard.db` carrying the app's schema — what a developer
    running the app locally has — and it must come out of the refusal byte for byte.
    """
    real = tmp_path / "dashboard.db"
    engine = create_engine(f"sqlite:///{real}")
    try:
        Base.metadata.create_all(bind=engine)
    finally:
        engine.dispose()
    before = real.read_bytes()
    assert before  # a real file, not a zero-byte placeholder

    link = tmp_path / "e2e.db"
    link.symlink_to(real)

    err = _refuse(monkeypatch, capsys, f"sqlite:///{link}")
    assert "dashboard.db" in err
    # The refusal names the forbidden *basename* and nothing else: a SQLite URL is still
    # a URL and may carry a query, so the path it was given is never echoed.
    assert str(link) not in err
    assert real.read_bytes() == before


def test_a_dangling_symlink_to_dashboard_db_is_refused_without_creating_it(
    tmp_path, monkeypatch, capsys
):
    """The same link, with nothing on the other end yet.

    This is the case that would otherwise *create* `dashboard.db`: pysqlite's default
    `mode=rwc` follows the link and makes the target. `realpath` reads the link without
    requiring the target to exist, so the refusal still lands first.
    """
    link = tmp_path / "e2e.db"
    link.symlink_to(tmp_path / "dashboard.db")
    assert not (tmp_path / "dashboard.db").exists()

    err = _refuse(monkeypatch, capsys, f"sqlite:///{link}")
    assert "dashboard.db" in err
    assert not (tmp_path / "dashboard.db").exists()
    # Nothing but the link itself: no database file was created on either name.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["e2e.db"]


def _dotdot_layout(tmp_path) -> tuple[Path, Path]:
    """`r/link -> real/sub` (a symlinked *directory*) plus an `r/e2e.db` symlink.

    Returns `(r, protected)`. The URL built over `r/link/../e2e.db` is the bypass: the
    dialect's `abspath` collapses `link/..` lexically and lands back in `r/`, where the
    link to `dashboard.db` is, while `Path.resolve` follows `link` first and lands in
    `real/`, where nothing of that name exists.
    """
    r = tmp_path / "r"
    r.mkdir()
    (tmp_path / "real" / "sub").mkdir(parents=True)
    (r / "link").symlink_to(tmp_path / "real" / "sub", target_is_directory=True)
    (r / "e2e.db").symlink_to(r / "dashboard.db")
    return r, r / "dashboard.db"


def test_dashboard_db_reached_through_dotdot_past_a_symlinked_dir_is_refused(
    tmp_path, monkeypatch, capsys
):
    """A `..` segment behind a symlinked directory must not walk past the refusal.

    `os.path.abspath` — which is what the pysqlite dialect opens — is purely lexical, so
    it deletes `link/..` *before* the kernel follows a single link; `Path.resolve` does
    the two together and ends up somewhere else entirely. Checking the resolved spelling
    therefore guarded a path that was never opened: this URL passed the guard and the
    seed wrote through `r/e2e.db` into the app's own `dashboard.db`.
    """
    r, protected = _dotdot_layout(tmp_path)
    engine = create_engine(f"sqlite:///{protected}")
    try:
        Base.metadata.create_all(bind=engine)
    finally:
        engine.dispose()
    before = protected.read_bytes()
    assert before

    err = _refuse(monkeypatch, capsys, f"sqlite:///{r / 'link' / '..' / 'e2e.db'}")
    assert "dashboard.db" in err
    assert str(r) not in err  # the path it was given is never echoed
    # Byte for byte: no schema added, no row written, no journal left behind.
    assert protected.read_bytes() == before
    assert sorted(p.name for p in r.iterdir()) == ["dashboard.db", "e2e.db", "link"]
    assert sorted(p.name for p in (tmp_path / "real").iterdir()) == ["sub"]
    assert sorted(p.name for p in (tmp_path / "real" / "sub").iterdir()) == []


def test_a_dangling_dotdot_symlink_to_dashboard_db_is_refused_without_creating_it(
    tmp_path, monkeypatch, capsys
):
    """The same shape with nothing on the other end of the link.

    The one that actually creates the file: `mode=rwc` follows `r/e2e.db` and makes
    `r/dashboard.db`, so the refusal has to land before the first connection.
    """
    r, protected = _dotdot_layout(tmp_path)
    assert not protected.exists()

    err = _refuse(monkeypatch, capsys, f"sqlite:///{r / 'link' / '..' / 'e2e.db'}")
    assert "dashboard.db" in err
    assert not protected.exists()
    assert sorted(p.name for p in r.iterdir()) == ["e2e.db", "link"]
    assert sorted(p.name for p in (tmp_path / "real" / "sub").iterdir()) == []


def test_a_legitimate_path_through_a_symlinked_dir_and_dotdot_still_seeds(
    tmp_path, monkeypatch, capsys
):
    """The flip side of the fix: `link/../ok.db` is an ordinary target and must work.

    The same shape as the two refusals above, minus the link to `dashboard.db` — so the
    fix has to leave it seedable rather than refuse every path with a `..` in it. The
    decoy `real/dashboard.db` sits on the branch `Path.resolve` would have walked and is
    asserted untouched: that branch is not where the data goes.
    """
    r = tmp_path / "r"
    r.mkdir()
    (tmp_path / "real" / "sub").mkdir(parents=True)
    (r / "link").symlink_to(tmp_path / "real" / "sub", target_is_directory=True)
    # A `dashboard.db` on the *resolved* branch, which is not the branch pysqlite opens.
    (tmp_path / "real" / "dashboard.db").write_bytes(b"")

    manifest = _run_seed(monkeypatch, capsys, f"sqlite:///{r / 'link' / '..' / 'ok.db'}")
    assert manifest["label"] == SCRIPT.LABEL
    # The seed landed on the lexically-collapsed path, which is what pysqlite opens.
    assert (r / "ok.db").is_file()
    assert (r / "ok.db").stat().st_size > 0
    assert not (tmp_path / "real" / "sub" / "ok.db").exists()
    assert (tmp_path / "real" / "dashboard.db").read_bytes() == b""


def test_a_real_symlink_loop_is_refused_cleanly_without_echoing_the_path(
    tmp_path, monkeypatch, capsys
):
    """A genuine `e2e.db -> e2e-alt.db -> e2e.db` loop, built with real symlinks.

    CPython's non-strict `realpath` does not raise on a loop — it gives the unresolved
    path back — so the name guard passes and the driver is what hits `ELOOP`. Either way
    the run must end in the script's own refusal: nonzero exit, no manifest, no file
    created, and neither the path nor the driver's message on stderr (a SQLite URL may
    carry a query, and SQLAlchemy quotes rejected values through `repr`).
    """
    link = tmp_path / "e2e.db"
    other = tmp_path / "e2e-alt.db"
    link.symlink_to(other)
    other.symlink_to(link)

    err = _refuse(monkeypatch, capsys, f"sqlite:///{link}")
    assert str(tmp_path) not in err
    assert "unable to open database file" not in err
    assert "OperationalError" in err or "cannot be resolved" in err
    # Only the two links; no database was created on either name.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["e2e-alt.db", "e2e.db"]
    assert link.is_symlink() and not link.is_file()


@pytest.mark.parametrize("directory", ["plain", "with?question"])
def test_the_accepted_sqlite_url_names_the_path_the_guard_checked(
    tmp_path, monkeypatch, directory
):
    """`resolve_target` hands back the guarded absolute path, so the engine cannot
    re-derive a different one — unless pinning it would corrupt the URL.

    `URL.render_as_string` writes the database into the URL *unquoted*, so an absolute
    path containing `?` parses back out truncated at that character. The URL is left as
    written in that case, which is just as safe: pysqlite's own `abspath` starts from the
    same working directory the guard did.
    """
    work = tmp_path / directory
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv(SCRIPT.URL_ENV, "sqlite:///./e2e.db")

    url, backend = SCRIPT.resolve_target()
    assert backend == "sqlite"
    if "?" in directory:
        assert url == "sqlite:///./e2e.db"  # untouched; the round trip would have lied
    else:
        assert url == f"sqlite:///{work / 'e2e.db'}"
    # The claim that matters, either way: the file the dialect would hand to
    # `sqlite3.connect` is the absolute path the guard checked.
    from sqlalchemy.dialects.sqlite import pysqlite
    from sqlalchemy.engine import make_url

    opened, _opts = pysqlite.dialect().create_connect_args(make_url(url))
    assert opened == [str(work / "e2e.db")]


# --------------------------------------------------------------------------- #
# The freshness guard covers every mapped table.
# --------------------------------------------------------------------------- #


def _audit_row(**overrides) -> AuditLog:
    """An `audit_logs` row; bootstrap's own unless `overrides` say otherwise."""
    fields = {
        "actor": "system",
        "action": "bootstrap",
        "resource": "database",
        "detail_json": '{"seeded": true}',
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    return AuditLog(**{**fields, **overrides})


def _occupied_db(path: Path, *rows) -> None:
    """A SQLite file with the whole current schema and `rows` already committed to it."""
    engine = create_engine(f"sqlite:///{path}")
    try:
        Base.metadata.create_all(bind=engine)
        with Session(engine) as db:
            db.add_all(rows)
            db.commit()
    finally:
        engine.dispose()


def test_every_mapped_table_is_guarded():
    """The guard list is `Base.metadata.sorted_tables` minus the pure-bootstrap pair, so
    a model added later is guarded the day it is declared.

    The hand-written list this replaces covered 13 of the 26 mapped tables, and the
    thirteen it missed included `audit_logs`, `background_jobs` and `reports` — a
    database holding any of those was seeded on top of. The explicit names below are the
    regression: they must stay guarded whatever else the schema grows.
    """
    guarded = {table.name for table in SCRIPT._guarded_tables()}
    allowed = set(SCRIPT._PURE_BOOTSTRAP_TABLES)

    # Exactly two tables are exempt, and they are the two `bootstrap.seed_db` fills
    # wholesale. `audit_logs` is bootstrap's third and is *not* exempt — see below.
    assert allowed == {"attendance_policy", "project_topics"}
    assert guarded | allowed == set(Base.metadata.tables)
    assert guarded & allowed == set()
    assert SCRIPT._AUDIT_TABLE == "audit_logs"
    assert SCRIPT._AUDIT_TABLE in guarded

    # The tables the old hand-written list forgot.
    assert {
        "assignments", "audit_logs", "background_jobs", "evaluations", "feedback",
        "goal_logs", "goals", "project_conditions", "project_logs", "reports",
        "sheet_sync_runs",
    } <= guarded
    # …and the ones it had, still there.
    assert {
        "users", "people", "attendance_records", "auth_sessions",
        "platform_idempotency_keys", "delivery_projects", "delivery_project_members",
        "delivery_milestones", "delivery_tasks", "delivery_scope_baselines",
        "delivery_scope_events", "delivery_repo_links", "delivery_project_icons",
    } <= guarded


def test_audit_logs_is_guarded_except_for_bootstraps_single_row(
    tmp_path, monkeypatch, capsys
):
    """`audit_logs` holds a real deployment's history, so it is guarded — but bootstrap's
    own row has to stay allowed, or no database the API ever started against is seedable.

    One row, and that row: a trail with no bootstrap row at all, a bootstrap row with
    history beside it, and two bootstrap-shaped rows are all refusals.
    """
    cases = {
        # Somebody's audit trail, with no bootstrap row in it at all.
        "non_bootstrap": [
            _audit_row(
                actor="real.admin", action="user.create", resource="user:someone",
                detail_json='{"role": "admin"}',
            )
        ],
        # Bootstrap's row is there and is not alone; the second row is history.
        "second_row": [
            _audit_row(),
            _audit_row(actor="real.admin", action="auth.login", resource="session"),
        ],
        # Two copies of bootstrap's own row are still more than the one allowed.
        "two_bootstrap_rows": [_audit_row(), _audit_row()],
    }
    for label, rows in cases.items():
        path = tmp_path / f"{label}.db"
        _occupied_db(path, *rows)
        err = _refuse(monkeypatch, capsys, f"sqlite:///{path}")
        assert "refusing to seed" in err, label
        # Named precisely and alone: `audit_logs` is the only occupied table here.
        assert "rows in audit_logs." in err, label


def test_a_row_in_a_table_the_seed_never_writes_is_still_a_refusal(
    tmp_path, monkeypatch, capsys
):
    """`background_jobs` and `reports` are nothing to do with the E2E fixture, which is
    exactly why a row in either one means the target is somebody's database rather than a
    throwaway. Both were missing from the hand-written guard list."""
    cases = {
        "background_jobs": BackgroundJob(job_type="sheet_sync", payload_json="{}"),
        # `person_id` points at no `people` row on purpose — SQLite leaves foreign keys
        # off here — so `reports` is the only occupied table and the message says so.
        "reports": Report(
            person_id=1, report_date=date(2026, 1, 2), summary="pre-existing (not seeded)"
        ),
    }
    for table_name, row in cases.items():
        path = tmp_path / f"{table_name}.db"
        _occupied_db(path, row)
        err = _refuse(monkeypatch, capsys, f"sqlite:///{path}")
        assert "refusing to seed" in err, table_name
        assert f"rows in {table_name}." in err, table_name


def test_a_partial_schema_holding_only_unseeded_tables_is_refused_before_any_ddl(
    tmp_path, monkeypatch, capsys
):
    """The ordering bug and the coverage bug in one file.

    `audit_logs`, `background_jobs` and `reports` exist and `audit_logs` holds history;
    the other 23 tables do not exist at all. The guard has to notice through a partial
    schema *and* fire before `create_all` adds the missing two dozen tables, or the
    refusal's own "Nothing was written" is false.
    """
    path = tmp_path / "partial.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        for table in (AuditLog.__table__, BackgroundJob.__table__, Report.__table__):
            table.create(bind=engine)
        with Session(engine) as db:
            db.add(
                _audit_row(
                    actor="real.admin", action="user.delete", resource="user:someone",
                    detail_json='{"kept": "for the trail"}',
                )
            )
            db.commit()
        before = sorted(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert before == ["audit_logs", "background_jobs", "reports"]

    err = _refuse(monkeypatch, capsys, f"sqlite:///{path}")
    assert "refusing to seed" in err
    assert "rows in audit_logs." in err

    engine = create_engine(f"sqlite:///{path}")
    try:
        # Zero DDL: the file still has exactly the three tables it came with.
        assert sorted(inspect(engine).get_table_names()) == before
        with Session(engine) as db:
            kept = db.scalars(select(AuditLog.action)).all()
            assert kept == ["user.delete"]  # and zero writes
    finally:
        engine.dispose()


def test_an_audit_logs_too_old_to_identify_is_treated_as_occupied(
    tmp_path, monkeypatch, capsys
):
    """A pre-W4 `audit_logs` missing the columns that tell bootstrap's row apart.

    The single-row allowance is a comparison against four columns; when the table on disk
    does not carry them the comparison cannot be made, and a row that cannot be
    identified as bootstrap's is not assumed to be bootstrap's.
    """
    path = tmp_path / "legacy-audit.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE audit_logs ("
                    " id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,"
                    " created_at TEXT NOT NULL)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO audit_logs (actor, action, created_at)"
                    " VALUES ('system', 'bootstrap', '2020-01-01T00:00:00Z')"
                )
            )
        before = sorted(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert before == ["audit_logs"]

    err = _refuse(monkeypatch, capsys, f"sqlite:///{path}")
    # The occupancy refusal, not the "pre-W4 schema" one: the guard runs first and the
    # table is occupied as far as it can tell.
    assert "rows in audit_logs." in err

    engine = create_engine(f"sqlite:///{path}")
    try:
        assert sorted(inspect(engine).get_table_names()) == before
    finally:
        engine.dispose()


def test_a_bootstrap_only_database_is_still_seedable(tmp_path, monkeypatch, capsys):
    """`bootstrap.seed_db` has already run and the seed must still accept the result.

    This is the half of the guard that is easy to break while widening it: `audit_logs` is
    guarded now, and a guard that simply required it empty would refuse every database the
    API has ever started against. The run here goes all the way through, so the
    acceptance is the real thing and not just the guard's opinion.
    """
    path = tmp_path / "bootstrapped.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        Base.metadata.create_all(bind=engine)
        with Session(engine) as db:
            seed_db(db)
            db.commit()
            # Exactly what the allowance is for: the policy row, the LMS topics and one
            # audit row.
            assert db.scalar(select(func.count()).select_from(AuditLog)) == 1
            topics = Base.metadata.tables["project_topics"]
            assert db.scalar(select(func.count()).select_from(topics)) > 0
    finally:
        engine.dispose()

    manifest = _run_seed(monkeypatch, capsys, f"sqlite:///{path}")
    assert sorted(manifest["users"]) == [
        "e2e_admin", "e2e_manager", "e2e_manager2", "e2e_member", "e2e_member2",
        "e2e_outsider",
    ]
    assert "e2e-atlas" in manifest["projects"]

    engine = create_engine(f"sqlite:///{path}")
    try:
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(User)) == len(manifest["users"])
    finally:
        engine.dispose()


def test_a_second_run_refuses_and_leaves_the_first_seed_untouched(
    target_url, monkeypatch, capsys
):
    manifest = _run_seed(monkeypatch, capsys, target_url)
    engine = create_engine(target_url)
    try:
        with Session(engine) as db:
            before = db.scalar(select(func.count()).select_from(User))

        with pytest.raises(SystemExit) as excinfo:
            SCRIPT.main()
        assert excinfo.value.code == 2
        err = capsys.readouterr().err
        assert "refusing to seed" in err
        assert "Nothing was written" in err
        assert PASSWORD not in err

        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(User)) == before
            # The ids the first run published are still the ids that exist.
            for slug, project_id in manifest["projects"].items():
                project = db.get(DeliveryProject, project_id)
                assert project is not None and project.slug == slug
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# The seeded fixture.
# --------------------------------------------------------------------------- #


def test_the_seed_is_what_the_e2e_run_needs(seeded):
    manifest, client, db, settings = seeded

    # ---- accounts ---------------------------------------------------------- #
    expected_roles = {
        "e2e_admin": "admin", "e2e_manager": "manager", "e2e_manager2": "manager",
        "e2e_member": "viewer", "e2e_member2": "viewer", "e2e_outsider": "viewer",
    }
    assert {k: v["role"] for k, v in manifest["users"].items()} == expected_roles
    for username, role in expected_roles.items():
        user = db.scalar(select(User).where(User.username == username))
        assert user is not None and user.role == role
        assert user.active and not user.must_change_password
        assert user.id == manifest["users"][username]["id"]
        assert "E2E" in user.display_name  # clearly synthetic in any screenshot

    # The seed is bearer-only, so it must have left no server-side session behind.
    assert db.scalar(select(func.count()).select_from(AuthSession)) == 0

    # ---- every account signs in through the real platform login ------------ #
    for username in expected_roles:
        ratelimit.reset()
        body = data_of(
            client.post(
                "/api/v1/platform/auth/login",
                json={"username": username, "password": PASSWORD},
            )
        )
        assert body["username"] == username
        assert body["must_change_password"] is False
        assert body["role"] == expected_roles[username]
        data_of(client.post("/api/v1/platform/auth/logout", headers={"X-CSRF-Token": body["csrf_token"]}))
        client.cookies.clear()

    # ---- the manifest ids are the API's ids -------------------------------- #
    admin = auth(db, settings, "e2e_admin")
    for slug, project_id in manifest["projects"].items():
        project = data_of(client.get(f"{PREFIX}/{project_id}", headers=admin))
        assert project["slug"] == slug
        assert project["id"] == project_id
    atlas_id = manifest["projects"]["e2e-atlas"]

    tasks = {
        key: data_of(client.get(f"{PREFIX}/{atlas_id}/tasks/{task_id}", headers=admin))
        for key, task_id in manifest["tasks"].items()
    }
    assert tasks["todo"]["status"] == "todo"
    assert tasks["in_progress"]["status"] == "in_progress"
    assert tasks["in_review"]["status"] == "in_review"
    assert tasks["accepted"]["status"] == "accepted"
    assert tasks["in_review_submitted_by_manager"]["status"] == "in_review"
    assert (
        tasks["in_review_submitted_by_manager"]["submitted_by_user_id"]
        == manifest["users"]["e2e_manager"]["id"]
    )
    assert tasks["unassigned"]["assignee_user_id"] is None
    assert tasks["uncommitted"]["committed"] is False
    assert tasks["reopened"]["reopen_count"] >= 1
    # Leonardo's requirement: `e2e_member` owns both the `todo` and the `in_progress`
    # task, so the account the E2E run works as has something it may update and submit.
    # `test_the_full_delivery_flow_still_works_on_top_of_the_seed` drives that for real.
    member_user_id = manifest["users"]["e2e_member"]["id"]
    assert tasks["todo"]["assignee_user_id"] == member_user_id
    assert tasks["in_progress"]["assignee_user_id"] == member_user_id

    # Milestones: one closed, one already past due on the run date.
    milestones = {
        row["id"]: row
        for row in data_of(client.get(f"{PREFIX}/{atlas_id}/milestones", headers=admin))["items"]
    }
    assert len(milestones) >= 3
    run_date = date.fromisoformat(manifest["run_date"])
    assert milestones[manifest["milestones"]["closed"]]["status"] == "closed"
    past_due = milestones[manifest["milestones"]["past_due"]]
    assert past_due["status"] == "open"
    assert date.fromisoformat(past_due["due_date"]) < run_date

    # A baseline plus later scope changes, and the reopen recorded as scope history.
    activity = data_of(client.get(f"{PREFIX}/{atlas_id}/activity", headers=admin))
    kinds = {row["kind"] for row in activity["items"]}
    assert {"baseline_set", "task_committed", "task_uncommitted", "reopened"} <= kinds

    # ---- progress: the three `complete` flags ------------------------------ #
    def progress(project_id, actor="e2e_admin"):
        return data_of(client.get(f"{PREFIX}/{project_id}/progress", headers=auth(db, settings, actor)))

    assert progress(manifest["projects"]["e2e-complete"])["complete"] is True

    nearly = progress(manifest["projects"]["e2e-nearly-done"])
    assert (nearly["committed_weight"], nearly["accepted_weight"]) == (1000, 999)
    assert nearly["complete"] is False
    # The whole point of 999/1000: a whole-percent display reads 100% and the flag does not.
    assert round(100 * nearly["ratio"]["numerator"] / nearly["ratio"]["denominator"]) == 100

    empty = progress(manifest["projects"]["e2e-empty"])
    assert (empty["committed_weight"], empty["committed_task_count"]) == (0, 0)
    assert empty["complete"] is False and empty["baseline"] is None

    atlas_progress = progress(atlas_id)
    assert atlas_progress["complete"] is False
    assert atlas_progress["baseline"] is not None
    assert atlas_progress["uncommitted"]["task_count"] >= 1

    assert data_of(client.get(f"{PREFIX}/{manifest['projects']['e2e-archived']}", headers=admin))[
        "status"
    ] == "archived"

    # ---- the Reviews queue ------------------------------------------------- #
    admin_queue = data_of(client.get(REVIEWS, headers=admin))
    assert admin_queue["total"] >= 4
    assert admin_queue["summary"]["project_count"] >= 2
    assert len({row["task"]["submitted_by_user_id"] for row in admin_queue["items"]}) >= 2
    queued_ids = {row["task"]["id"] for row in admin_queue["items"]}
    assert manifest["tasks"]["in_review"] in queued_ids
    assert manifest["tasks"]["in_review_submitted_by_manager"] in queued_ids

    # The composition the queue screen is built against: members submit most of it and
    # **exactly one** row comes from a manager, so the self-accept refusal below is about
    # an unambiguous row rather than one of several.
    # One page holds the whole queue, so counting `items` below counts the whole set.
    assert len(admin_queue["items"]) == admin_queue["total"]
    assert admin_queue["submitters_total"] == 3
    manager_ids = {
        manifest["users"]["e2e_manager"]["id"], manifest["users"]["e2e_manager2"]["id"]
    }
    by_manager = [
        row for row in admin_queue["items"] if row["task"]["submitted_by_user_id"] in manager_ids
    ]
    assert len(by_manager) == 1
    assert by_manager[0]["task"]["id"] == manifest["tasks"]["in_review_submitted_by_manager"]
    assert by_manager[0]["task"]["submitted_by_user_id"] == manifest["users"]["e2e_manager"]["id"]
    assert len(admin_queue["items"]) - len(by_manager) >= 3  # the member majority

    manager_queue = data_of(client.get(REVIEWS, headers=auth(db, settings, "e2e_manager")))
    assert {row["task"]["id"] for row in manager_queue["items"]} == queued_ids
    # The manager's own submission is in their queue and is counted as self-submitted —
    # and it is the only one, matching the single manager submission asserted above.
    assert manager_queue["summary"]["self_submitted_count"] == 1

    # …and the API refuses if they try to accept it, which is the case the screen exists for.
    own = tasks["in_review_submitted_by_manager"]
    data_of(
        client.post(
            f"{PREFIX}/{atlas_id}/tasks/{own['id']}/accept",
            json={},
            headers=auth(db, settings, "e2e_manager", key="self-accept", if_match=own["version"]),
        ),
        409,
        code="SELF_ACCEPTANCE_FORBIDDEN",
    )

    # ---- the outsider sees nothing ----------------------------------------- #
    outsider = auth(db, settings, "e2e_outsider")
    assert data_of(client.get(PREFIX, headers=outsider))["items"] == []
    data_of(client.get(f"{PREFIX}/{atlas_id}", headers=outsider), 404)
    assert data_of(client.get(REVIEWS, headers=outsider))["items"] == []

    # ---- the icon is stored and served ------------------------------------- #
    icon = client.get(f"{PREFIX}/{atlas_id}/icon", headers=admin)
    assert icon.status_code == 200, icon.text
    assert icon.content.startswith(b"\x89PNG\r\n\x1a\n")

    # ---- Home / Team Tonight have rows ------------------------------------- #
    assert db.scalar(select(func.count()).select_from(Person)) == len(manifest["people"])
    assert db.scalar(
        select(func.count()).select_from(AttendanceRecord).where(
            AttendanceRecord.shift_date == run_date
        )
    ) == len(manifest["people"])
    home = data_of(client.get("/api/v1/platform/home", headers=admin))
    assert home is not None


def test_the_full_delivery_flow_still_works_on_top_of_the_seed(seeded):
    """Create → member → task → commit → baseline → work → submit → accept, as an E2E
    run would drive it. Proves the seeded database is a usable *starting point*, not just
    a correct snapshot."""
    manifest, client, db, settings = seeded
    manager_id = manifest["users"]["e2e_manager"]["id"]
    member_id = manifest["users"]["e2e_member"]["id"]

    def admin(**kwargs):
        return auth(db, settings, "e2e_admin", **kwargs)

    # ---- the member works its own seeded task ------------------------------ #
    # `e2e_member` is a viewer whose only authority on E2E Atlas is the `member`
    # membership, so `authorize_task_update` / `authorize_task_submit` reduce to
    # `assignee_user_id == actor.user_id`. The seed therefore has to assign it the
    # `in_progress` task, or this is a 404 and the E2E run has no work to drive.
    atlas_id = manifest["projects"]["e2e-atlas"]
    seeded_id = manifest["tasks"]["in_progress"]
    seeded_task = data_of(
        client.get(f"{PREFIX}/{atlas_id}/tasks/{seeded_id}", headers=auth(db, settings, "e2e_member"))
    )
    assert seeded_task["assignee_user_id"] == member_id
    assert seeded_task["status"] == "in_progress"
    # A member-authority assignee may send `description` and `status` and nothing else.
    seeded_task = data_of(
        client.patch(
            f"{PREFIX}/{atlas_id}/tasks/{seeded_id}",
            json={"description": "E2E member update (synthetic)"},
            headers=auth(
                db, settings, "e2e_member", key="member-update", if_match=seeded_task["version"]
            ),
        )
    )
    assert seeded_task["description"] == "E2E member update (synthetic)"
    seeded_task = data_of(
        client.post(
            f"{PREFIX}/{atlas_id}/tasks/{seeded_id}/submit",
            json={"note": "E2E member submit (synthetic)"},
            headers=auth(
                db, settings, "e2e_member", key="member-submit", if_match=seeded_task["version"]
            ),
        )
    )
    assert seeded_task["status"] == "in_review"
    assert seeded_task["submitted_by_user_id"] == member_id
    # The seeded `todo` task is the member's too, and it is the one it moves first.
    todo_task = data_of(
        client.get(
            f"{PREFIX}/{atlas_id}/tasks/{manifest['tasks']['todo']}",
            headers=auth(db, settings, "e2e_member"),
        )
    )
    assert (todo_task["assignee_user_id"], todo_task["status"]) == (member_id, "todo")
    assert "in_progress" in todo_task["allowed_status_targets"]
    assert set(todo_task["editable_fields"]) == {"description", "status"}  # member authority

    project = data_of(
        client.post(
            PREFIX,
            json={"slug": "e2e-smoke", "name": "E2E Smoke (synthetic)"},
            headers=admin(key="smoke-project"),
        ),
        201,
    )
    pid = project["id"]
    for user_id, kind in ((manager_id, "manager"), (member_id, "member")):
        data_of(
            client.post(
                f"{PREFIX}/{pid}/members",
                json={"user_id": user_id, "kind": kind},
                headers=admin(key=f"smoke-member-{user_id}"),
            ),
            201,
        )

    task = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks",
            json={"title": "E2E smoke task", "weight": 7, "assignee_user_id": member_id},
            headers=admin(key="smoke-task"),
        ),
        201,
    )
    task = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/commit",
            json={},
            headers=admin(key="smoke-commit", if_match=task["version"]),
        )
    )
    version = data_of(client.get(f"{PREFIX}/{pid}", headers=admin()))["version"]
    data_of(
        client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={"reason": "E2E smoke baseline"},
            headers=admin(key="smoke-baseline", if_match=version),
        ),
        201,
    )

    task = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"status": "in_progress"},
            headers=admin(key="smoke-progress", if_match=task["version"]),
        )
    )
    task = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/submit",
            json={"note": "E2E smoke submit"},
            headers=auth(db, settings, "e2e_member", key="smoke-submit", if_match=task["version"]),
        )
    )
    assert task["status"] == "in_review"
    task = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/accept",
            json={"note": "E2E smoke accept"},
            headers=auth(db, settings, "e2e_manager", key="smoke-accept", if_match=task["version"]),
        )
    )
    assert task["status"] == "accepted"
    assert task["accepted_by_user_id"] == manager_id

    progress = data_of(client.get(f"{PREFIX}/{pid}/progress", headers=admin()))
    assert (progress["committed_weight"], progress["accepted_weight"]) == (7, 7)
    assert progress["complete"] is True
