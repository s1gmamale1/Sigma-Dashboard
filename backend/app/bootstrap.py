from pathlib import Path

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .auth import hash_password
from .config import Settings, get_settings
from .db import (
    SQLITE_NOT_AUTOINCREMENT,
    SQLITE_NOT_UPGRADED,
    Base,
    engine,
    missing_audit_delivery_columns,
    sqlite_tables_missing_autoincrement,
    utc_now,
)
from .models import AttendancePolicy, AuditLog, ProjectTopic, User

SEEDED_TOPICS = ("3", "5639", "9", "5631", "3569")


def migrate_off_day(target: Engine) -> None:
    """SQLite can't ALTER a CHECK constraint. If attendance_records predates the
    off_day status, rebuild it once (rename → drop named indexes → recreate from
    metadata → copy rows → drop old). Idempotent: no-ops when the DDL already
    mentions off_day or the table doesn't exist yet.

    Legacy SQLite-only: it reads ``sqlite_master``, which does not exist on
    PostgreSQL. The PostgreSQL schema is owned by Alembic (the baseline already
    ships the off_day CHECK), so on any other dialect this is a no-op rather
    than a crash at startup."""
    if target.dialect.name != "sqlite":
        return
    with target.connect() as conn:
        ddl = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name='attendance_records'")
        ).scalar()
    if not ddl or "off_day" in ddl:
        return
    with target.begin() as conn:
        conn.execute(text("ALTER TABLE attendance_records RENAME TO attendance_records_old"))
        named_indexes = conn.execute(
            text(
                "SELECT name FROM sqlite_master WHERE type='index'"
                " AND tbl_name='attendance_records_old' AND sql IS NOT NULL"
            )
        ).all()
        for (index_name,) in named_indexes:
            conn.execute(text(f'DROP INDEX "{index_name}"'))
    Base.metadata.tables["attendance_records"].create(target)
    with target.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO attendance_records (id, person_id, shift_date, check_in_at,"
                " check_out_at, status, minutes_late, chase_state, notes, created_at, updated_at)"
                " SELECT id, person_id, shift_date, check_in_at, check_out_at, status,"
                " minutes_late, chase_state, notes, created_at, updated_at"
                " FROM attendance_records_old"
            )
        )
        conn.execute(text("DROP TABLE attendance_records_old"))


def migrate_report_rating(target: Engine) -> None:
    """The daily-report score moved from the 1–4 band int to a 0–100 percent
    (Abdul, 2026-06-12). Rebuild reports once if its CHECK still caps at 4,
    scaling legacy band ints ×25 (4→100, 3→75, 2→50, 1→25) so every historical
    row lands in the same leaderboard band under the new thresholds. Idempotent.

    Legacy SQLite-only, for the same reason as ``migrate_off_day``: it inspects
    ``sqlite_master``. On PostgreSQL the 0–100 CHECK comes from the Alembic
    baseline, so this returns immediately."""
    if target.dialect.name != "sqlite":
        return
    with target.connect() as conn:
        ddl = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name='reports'")
        ).scalar()
    if not ddl or "rating <= 4" not in ddl:
        return
    with target.begin() as conn:
        conn.execute(text("ALTER TABLE reports RENAME TO reports_old"))
        named_indexes = conn.execute(
            text(
                "SELECT name FROM sqlite_master WHERE type='index'"
                " AND tbl_name='reports_old' AND sql IS NOT NULL"
            )
        ).all()
        for (index_name,) in named_indexes:
            conn.execute(text(f'DROP INDEX "{index_name}"'))
    Base.metadata.tables["reports"].create(target)
    with target.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO reports (id, person_id, report_date, summary, extras, rating,"
                " missing, source_topic, created_at, updated_at)"
                " SELECT id, person_id, report_date, summary, extras,"
                " CASE WHEN rating IS NULL THEN NULL ELSE rating * 25 END,"
                " missing, source_topic, created_at, updated_at"
                " FROM reports_old"
            )
        )
        conn.execute(text("DROP TABLE reports_old"))


_NOT_MIGRATED = (
    "database schema is not under Alembic control: {reason}. On PostgreSQL the"
    " schema is owned by Alembic, not by the app — run `cd backend && alembic"
    " upgrade head` before starting the API."
)

#: ``backend/alembic.ini``. Anchored to this file, not to the working directory,
#: because the API is started from the repo root, from ``backend/`` and from a
#: container's own WORKDIR alike.
_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def expected_heads() -> set[str] | None:
    """The head revision(s) ``backend/migrations`` declares, or None.

    ``None`` means one specific thing: **the migrations are not shipped**, as in
    a deployment that installs only ``backend/app``. Nothing else. The caller
    then falls back to the weaker "some revision is stamped" check rather than
    refusing to boot over a question it genuinely cannot answer.

    When the migrations *are* shipped and loading them fails — ``alembic`` not
    importable, a script that does not parse, a directory that declares no head
    at all — that is a broken deployment, not an unanswerable question, and it
    raises. Returning ``None`` there was the W2 round-2 finding: it silently
    downgraded this guard to "something is stamped", so a database stamped
    ``not_the_head`` booted clean. A check that disables itself on error is worse
    than no check, because it reads like one that passed.

    Reading the scripts rather than hard-coding a revision is the point: the
    expected value has to move when a migration is added, and nothing but the
    migrations themselves knows what it moved to.
    """
    if not _ALEMBIC_INI.is_file() or not (_ALEMBIC_INI.parent / "migrations").is_dir():
        return None
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        heads = set(ScriptDirectory.from_config(Config(str(_ALEMBIC_INI))).get_heads())
    except Exception as exc:  # noqa: BLE001 - re-raised loudly, never swallowed
        raise RuntimeError(
            "backend/migrations is shipped but its revisions could not be read"
            f" ({type(exc).__name__}), so the head revision this database has to"
            " be stamped at is unknown. Refusing to boot: accepting an unknown"
            " head would silently downgrade the Alembic guard to 'some revision"
            " is stamped', which a half-migrated database passes."
        ) from exc
    if not heads:
        raise RuntimeError(
            "backend/migrations is shipped but declares no head revision."
            " Refusing to boot: there is nothing to compare alembic_version"
            " against, and accepting that would silently downgrade the Alembic"
            " guard to 'some revision is stamped'."
        )
    return heads


def require_alembic_applied(target: Engine) -> None:
    """Refuse to boot against a PostgreSQL database Alembic has not stamped.

    ``create_all`` issues ``CREATE TABLE IF NOT EXISTS``, so booting the API
    against a virgin PostgreSQL database used to *succeed*: the app built the
    schema from the models, Alembic never ran, and ``alembic_version`` stayed
    empty. The schema it produces is shaped like the models — but it is outside
    Alembic's version tracking and migration history entirely, so the next
    ``alembic upgrade head`` starts from the baseline and tries to create tables
    that already exist, and no later migration can ever be applied in order.

    Three things are checked, each one a database state the previous check
    accepts:

    1. ``alembic_version`` exists at all;
    2. it holds at least one revision — a downgraded or half-initialised
       database has the table and no row, which is just as unmigrated;
    3. the revision(s) it holds are the *head* of ``backend/migrations``. A
       stamp of ``not_the_head`` — a database migrated to an older revision, or
       stamped by hand — passes (1) and (2) while the schema is missing
       everything the later migrations add. Skipped only when the migration
       scripts are **not shipped at all**; if they are shipped and unreadable,
       :func:`expected_heads` raises rather than letting this check quietly
       evaporate.
    """
    if not inspect(target).has_table("alembic_version"):
        raise RuntimeError(_NOT_MIGRATED.format(reason="there is no alembic_version table"))
    with target.connect() as conn:
        stamped = {
            row[0]
            for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            if row[0]
        }
    if not stamped:
        raise RuntimeError(_NOT_MIGRATED.format(reason="alembic_version holds no revision"))
    heads = expected_heads()
    if heads and stamped != heads:
        # Revision identifiers are not secrets, and naming both sides is the
        # whole diagnostic value of this message.
        raise RuntimeError(
            _NOT_MIGRATED.format(
                reason=(
                    f"alembic_version is stamped {sorted(stamped)} but the migrations"
                    f" in backend/migrations head at {sorted(heads)}"
                )
            )
        )


def init_db() -> None:
    if engine.dialect.name == "sqlite":
        # W4 added two columns to `audit_logs`, and `create_all` below cannot
        # add a column to a table that already exists. An existing SQLite file
        # is never upgraded automatically on boot (Jorvis' ruling), so refuse
        # here — before the two rebuilds and before create_all, so a refused
        # boot writes nothing at all — and name the opt-in command instead. A
        # fresh or in-memory database has no `audit_logs` table yet and starts
        # normally: create_all builds it complete.
        stale = missing_audit_delivery_columns(engine)
        if stale:
            raise RuntimeError(SQLITE_NOT_UPGRADED.format(columns=", ".join(stale)))
        # W5, same ruling for the same reason: `create_all` cannot add
        # AUTOINCREMENT to a table that already exists, and a file whose
        # delivery tables reuse deleted ids serves a stale `If-Match` against the
        # replacement row. Refuse here too, before anything is written.
        reusing = sqlite_tables_missing_autoincrement(engine)
        if reusing:
            raise RuntimeError(SQLITE_NOT_AUTOINCREMENT.format(tables=", ".join(reusing)))
        # The legacy :8001 deployment's SQLite file has no migration history —
        # its schema is still owned by create_all plus the two rebuilds above.
        migrate_off_day(engine)
        migrate_report_rating(engine)
        Base.metadata.create_all(bind=engine)
    else:
        # Everything else (i.e. PostgreSQL) is Alembic's. Deliberately *no*
        # create_all: see require_alembic_applied.
        require_alembic_applied(engine)
    with Session(engine) as db:
        seed_db(db)
        seed_users(db, get_settings())
        db.commit()


def seed_users(db: Session, settings: Settings) -> None:
    """Bootstrap the accounts table from the legacy single-admin env config.

    Runs only when the table is empty: the env admin (`SIGMA_ADMIN_USERNAME` +
    `SIGMA_ADMIN_PASSWORD_HASH`/`SIGMA_ADMIN_PASSWORD`) becomes the first `admin`
    user so existing logins keep working. Additional users are created through the
    admin Users UI / `scripts/create_user.py`, never hard-coded here."""
    if db.scalar(select(User.id).limit(1)) is not None:
        return
    password_hash = settings.admin_password_hash or (
        hash_password(settings.admin_password) if settings.admin_password else None
    )
    if password_hash is None:
        # No admin credentials configured — nothing to migrate; the table stays empty.
        return
    db.add(
        User(
            username=settings.admin_username,
            display_name="Administrator",
            password_hash=password_hash,
            role="admin",
            active=True,
            must_change_password=False,
        )
    )


def seed_db(db: Session) -> None:
    if db.scalar(select(AttendancePolicy.id).limit(1)) is None:
        db.add(AttendancePolicy(charge_amount_uzs=0))

    for topic_id in SEEDED_TOPICS:
        if db.get(ProjectTopic, topic_id) is None:
            db.add(ProjectTopic(topic_id=topic_id, title=f"LMS Topic {topic_id}", active=True))

    if db.scalar(select(AuditLog.id).limit(1)) is None:
        db.add(
            AuditLog(
                actor="system",
                action="bootstrap",
                resource="database",
                detail_json='{"seeded": true}',
                created_at=utc_now(),
            )
        )

