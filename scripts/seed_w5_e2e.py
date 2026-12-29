"""Seed one fresh database with the SYNTHETIC fixture the W5 signed-in E2E run needs.

Every row is fake by construction: the accounts are `e2e_*`, the display names say
"E2E", the people are "E2E Person NN" and every title is a placeholder. None of it is,
or is derived from, real attendance, progress or acceptance data.

What it writes
--------------
* Six accounts — `e2e_admin` (admin), `e2e_manager` / `e2e_manager2` (manager),
  `e2e_member` / `e2e_member2` (viewer) and `e2e_outsider` (viewer, a member of no
  project), all active with `must_change_password` false. One bcrypt hash of
  ``SIGMA_E2E_PASSWORD`` is computed once and shared by all six.
* Five delivery projects, driven **through the real platform API in-process** so every
  row, scope event, idempotency receipt and audit entry obeys the app's own rules:
  "E2E Atlas" (three milestones — one closed, one past due — tasks in all four
  statuses, an unassigned task, an uncommitted task, a scope baseline plus later scope
  changes, and a reopened task), "E2E Complete" (progress `complete` true), "E2E
  Nearly Done" (accepted 999 of 1000, so a whole-percent display reads 100% while
  `complete` stays false), "E2E Empty" (no tasks, no baseline) and one archived
  project.
* Four `in_review` tasks across two projects and three submitters. Three are submitted
  by members and **exactly one** by `e2e_manager`, so the no-self-accept case is visible
  in the Reviews queue and unambiguous about which row it is.
* `e2e_member` (a viewer with `member` authority) owns the `todo` and `in_progress`
  Atlas tasks, so the E2E run has work it is actually authorized to update and submit.
* One generated PNG icon on "E2E Atlas", stored through the icon route.
* Four synthetic people with attendance for today and the previous three days. Those rows
  populate `GET /api/v1/platform/home` — `summary.pending_attendance_followups` and the
  `attendance_followup` entries in `needs_attention`, each carrying its `shift_date` — so
  Home is not blank. They do **not** reach Team Tonight: that screen
  (`web/src/components/team/TonightView.tsx`) stays **Mocked** in W5, with no live
  attendance read wired, so it keeps its honest empty state and em-dash figures whatever
  this seed writes.

Usage
-----
::

    SIGMA_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/sigma_e2e \
    SIGMA_E2E_PASSWORD=... \
        python scripts/seed_w5_e2e.py

The target is read from the **process environment only** — unlike `scripts/seed_sample.py`
there is deliberately no `.env` fallback, because a seed for a throwaway E2E database
must never be steered by a file a developer forgot they had, and certainly never by the
app's `sqlite:///./dashboard.db` default. A missing URL is refused *before*
`backend.app` is imported, so a forgotten variable cannot even build an engine.

Two target shapes are accepted and nothing else:

* **PostgreSQL**, naming a database, whose schema is already at the Alembic head
  (checked with `bootstrap.require_alembic_applied`; this script never migrates).
* **File-backed SQLite**, whose schema is created with `Base.metadata.create_all`.
  In-memory SQLite is refused (there would be nothing left to run against), and so is
  any file named `dashboard.db` — that is the app's own default database. The name is
  checked as the URL spells it and as the path the *dialect* opens reads once its
  symlinks are followed (`realpath(abspath(path))`, derived exactly as pysqlite derives
  it), so an `e2e.db` symlink pointing at `dashboard.db` is refused too — including
  through a `..` segment, which `abspath` collapses before any link is read. SQLite URI
  mode (`?uri=true`) is refused
  outright, because it hands the path to SQLite's own grammar and both of those checks
  would then be reading a name that is not the database opened.

No error here ever contains the URL, a database password or the account password: a
connection string carries a credential and this output lands in CI logs. See `_fail`.

One run seeds a fresh database; a second run refuses. The guard is emptiness, not
provenance, and it covers **every** table `backend.app.models` maps — read off
`Base.metadata.sorted_tables` rather than listed by hand, so a model added later is
guarded the day it is declared. Bootstrap-only rows are the single exception, because
`bootstrap.seed_db` is applied here too so the API starts cleanly against the result:
the attendance policy and the seeded LMS topics (`attendance_policy`, `project_topics`)
are allowed outright, and `audit_logs` is allowed exactly the one `actor="system"` /
`action="bootstrap"` row that bootstrap writes — a second row, a different row, or an
`audit_logs` too old to tell them apart counts as occupied. Nothing existing is ever
modified or deleted.

Spec-free of the test suite: `backend/tests` is never imported, so this script cannot
drift into depending on a fixture.
"""

import hashlib
import io
import json
import os
import re
import secrets
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

URL_ENV = "SIGMA_DATABASE_URL"
PASSWORD_ENV = "SIGMA_E2E_PASSWORD"

#: What SQLAlchemy needs, and the spellings that get rewritten to it.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")

#: The app's own default database. Seeding it would stamp synthetic accounts onto a
#: developer's real local deployment. Matched against the path as written, as it is made
#: absolute, and as that absolute path reads with its symlinks followed — which is how
#: the pysqlite dialect derives the file it opens. See `resolve_target`.
_FORBIDDEN_SQLITE_NAMES = ("dashboard.db",)

#: Every secret seen while resolving the run, in both its decoded form and exactly as
#: it was spelled. Used only to scrub it back out of foreign messages.
_SECRETS: set[str] = set()

#: `scheme://user:password@host` — the password as written, before unquoting.
_RAW_PASSWORD_RE = re.compile(r"://[^/@]*?:([^@/]+)@")

#: `?password=…` / `&sslpassword=…` as written. libpq reads these keywords, so a URL
#: can carry a credential with an empty userinfo.
_RAW_QUERY_SECRET_RE = re.compile(r"[?&](?:password|sslpassword)=([^&#]+)", re.IGNORECASE)

_SECRET_QUERY_KEYS = ("password", "sslpassword")

#: Query parameters that override the database named by the URL path: libpq honours
#: `dbname` over the path and `service` reads host, port and dbname out of
#: `pg_service.conf`, so either one would seed a database other than the one checked.
_OVERRIDING_QUERY_KEYS = ("dbname", "service")

#: SQLite query parameters that turn a file URL into an in-memory one.
_SQLITE_MEMORY_HINTS = ("mode",)

#: The query parameter that hands `url.database` to `sqlite3.connect(..., uri=True)`
#: verbatim, so SQLite — not this script — decides what it names. See `resolve_target`.
_SQLITE_URI_KEY = "uri"


def _secret_forms(secret: str) -> set[str]:
    """Every spelling of ``secret`` a foreign message could print.

    A literal ``str.replace`` is not enough: SQLAlchemy renders a rejected query value
    through ``repr``, so a secret containing a newline arrives as the two characters
    ``\\n`` and survives a literal replace. ``repr(secret)[1:-1]`` is exactly that
    escaped spelling; the percent-encoded forms cover a message that echoed the raw URL
    text instead of the decoded value.
    """
    forms = {secret, repr(secret)[1:-1], quote(secret, safe=""), quote_plus(secret)}
    return {form for form in forms if form}


def _remember_secret(value: str | None) -> None:
    """Harvest every credential ``value`` carries, parsable or not.

    The URL itself is deliberately *not* remembered — only the credentials inside it.
    Registering the whole connection string as a secret would make `_scrub` replace its
    host and database name too, and a URL that echoed verbatim is already covered by the
    raw password forms below.
    """
    if not value:
        return
    for secret in _RAW_PASSWORD_RE.findall(value):
        _SECRETS.add(secret)
    for secret in _RAW_QUERY_SECRET_RE.findall(value):
        _SECRETS.add(secret)
    try:
        from sqlalchemy.engine import make_url

        parsed = make_url(value)
    except Exception:  # noqa: BLE001 — unparsable; the regexes above are all we get
        return
    values: list[Any] = [parsed.password]
    for key, query_value in parsed.query.items():
        if key.lower() in _SECRET_QUERY_KEYS:
            values.extend(query_value if isinstance(query_value, tuple) else [query_value])
    for item in values:
        if item:
            _SECRETS.add(str(item))


def _scrub(message: str) -> str:
    forms = {form for secret in _SECRETS for form in _secret_forms(secret)}
    # Longest first: a short secret that is a substring of a longer one must not chop
    # the longer one into unrecognisable pieces.
    for form in sorted(forms, key=len, reverse=True):
        message = message.replace(form, "***")
    return message


def _fail(message: str) -> None:
    """Clear error, nonzero exit, no fallback.

    Every message goes out through here and every message is scrubbed of the secrets
    seen while resolving the run — in the literal, escaped and percent-encoded
    spellings. ``from None`` keeps the original exception off the chain, so a leaky
    ``__context__`` cannot be printed either.

    Scrubbing is defence in depth, not the primary defence: the boundaries known to hold
    a connection string report only the exception's class name and quote none of the
    driver's own text.
    """
    print(f"seed_w5_e2e: {_scrub(message)}", file=sys.stderr)
    raise SystemExit(2) from None


#: Appended wherever a driver's own message is dropped on the floor.
_WITHHELD_HINT = (
    " The driver's own message is withheld in full because it can embed the connection"
    " string — SQLAlchemy quotes a rejected query parameter through repr(), so a"
    " password spelled in ?port= would arrive escaped and outlive any redaction. Check"
    " the URL's driver, host, port and query parameters by hand."
)


def _normalize(url: str) -> str:
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def resolve_target() -> tuple[str, str]:
    """Return ``(normalized_url, backend)`` for an explicit, allowed target.

    Runs before `backend.app` is imported on purpose: that import calls `create_engine`
    at module scope from `Settings`, which reads `.env`, so a forgotten variable has to
    be refused here or not at all. Only the parsed *driver name* is ever echoed.
    """
    from sqlalchemy.engine import make_url

    # Process environment only — no dotenv fallback. See the module docstring.
    url = os.environ.get(URL_ENV)
    _remember_secret(url)
    if not url or not url.strip():
        _fail(
            f"{URL_ENV} is not set in the environment. Point it at an explicit"
            " PostgreSQL URL (postgresql://… at the Alembic head) or a file-backed"
            " SQLite URL (sqlite:///path/to/e2e.db); there is no .env fallback and the"
            " app's sqlite:///./dashboard.db default is never seeded."
        )

    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 — ArgumentError embeds the string it failed on
        _fail(
            f"{URL_ENV} is not a parsable database URL. Its value is withheld from this"
            " message because it may contain a password; the expected forms are"
            " postgresql+psycopg://user:password@host:port/dbname and"
            " sqlite:////absolute/path/to/e2e.db."
        )

    backend = parsed.get_backend_name()
    if backend in ("postgres", "postgresql"):
        if not (parsed.database or "").strip():
            _fail(
                f"{URL_ENV} names no database. A {parsed.drivername}:// URL with no"
                " /dbname connects to the server's default database, which is not"
                " something a seed script may pick by accident — name the database"
                " explicitly."
            )
        overriding = sorted({k for k in parsed.query if k.lower() in _OVERRIDING_QUERY_KEYS})
        if overriding:
            _fail(
                f"{URL_ENV} carries the query parameter(s) {', '.join(overriding)},"
                " which override the database named by the URL itself (libpq honours"
                " ?dbname= over the URL path, and ?service= reads host, port and dbname"
                " out of pg_service.conf). The database checked above would then not be"
                " the database seeded — name the target in the URL path instead."
            )
        return _normalize(url), "postgresql"

    if backend == "sqlite":
        database = (parsed.database or "").strip()
        # URI mode first, because it invalidates every check below it. With `?uri=true`
        # the pysqlite dialect passes `url.database` to `sqlite3.connect(..., uri=True)`
        # *verbatim* — no `os.path.abspath`, no `:memory:` substitution — so SQLite reads
        # its own URI grammar out of the string and the literal pathname this script can
        # see stops describing the target. Two probes make that concrete:
        # `sqlite:///file::memory:?uri=true` is genuinely in-memory while its pathname is
        # `file::memory:`, and `sqlite:///file:dashboard.db?uri=true` opens the app's own
        # `dashboard.db` while its pathname is `file:dashboard.db`. Re-deriving the
        # effective filename would mean reimplementing that grammar (and its `mode=`,
        # `cache=` and `vfs=` parameters) well enough to be a safety boundary, so the
        # whole mode is refused instead: a plain path is all an E2E seed ever needs. The
        # key's presence is what refuses, not its value — the truthiness is SQLAlchemy's
        # `asbool`, and a spelling this script read as false could still enable it there.
        if any(key.lower() == _SQLITE_URI_KEY for key in parsed.query):
            _fail(
                f"{URL_ENV} asks for SQLite URI mode (?{_SQLITE_URI_KEY}=), which is"
                " refused: in that mode SQLite interprets the path itself, so this"
                " script's in-memory and dashboard.db refusals would be checking a"
                " pathname that is not the database opened. Pass a plain file path"
                " instead (sqlite:///./e2e.db)."
            )
        if not database or database == ":memory:":
            _fail(
                f"{URL_ENV} is an in-memory SQLite URL. An E2E seed has to outlive the"
                " process that writes it, and an in-memory database is discarded the"
                " moment this script exits — name a file (sqlite:///./e2e.db)."
            )
        memory_query = sorted(
            key
            for key, value in parsed.query.items()
            if key.lower() in _SQLITE_MEMORY_HINTS
            and "memory" in " ".join(value if isinstance(value, tuple) else [value]).lower()
        )
        if memory_query:
            _fail(
                f"{URL_ENV} asks for an in-memory SQLite database through"
                f" ?{'/'.join(memory_query)}=memory. The seeded data has to outlive this"
                " process — name a file instead."
            )
        # Three spellings of the name, because the path this script reads and the file
        # pysqlite ends up opening are only the same thing when no symlink is involved:
        # `e2e.db -> dashboard.db` passes a check on `Path(database).name` and opens the
        # app's own database anyway. The checked path is therefore derived exactly the
        # way the dialect derives the one it opens — `os.path.abspath(database)`, which
        # is purely lexical and so collapses `..` *before* any link is followed, and only
        # then the kernel's own symlink resolution over that result.
        #
        # Deriving it as `Path(database).resolve(strict=False)` instead was a bypass,
        # because `resolve` follows links and `..` segments together: given a symlinked
        # directory `link -> real/sub` alongside `e2e.db -> dashboard.db`, the path
        # `link/../e2e.db` *resolves* to `real/e2e.db`, where no such link exists, so the
        # guard passed — while pysqlite opened the `e2e.db` beside the link and wrote to
        # `dashboard.db`. `realpath` reads a *dangling* link too — the case that would
        # otherwise create `dashboard.db` on the spot — and a relative path is made
        # absolute against the working directory, which is where `abspath` starts as well.
        try:
            absolute = os.path.abspath(database)
            effective = os.path.realpath(absolute)
        except (OSError, ValueError):
            # Defence in depth: a symlink loop is not an error here — CPython's
            # non-strict `realpath` returns the unresolved path and pysqlite is then the
            # one that fails to open it — but a path can still be unresolvable
            # (ENAMETOOLONG, a vanished working directory, or an embedded NUL, which
            # comes back as `ValueError` out of `lstat`). The path is never echoed — a
            # SQLite URL is still a URL and may carry a query.
            _fail(
                f"{URL_ENV} names a SQLite path that cannot be resolved on this"
                " filesystem, so the dashboard.db refusal below could not be checked"
                " against the file that would actually be opened. Its value is withheld"
                " from this message; point it at a plain file (sqlite:///./e2e.db)."
            )
        forbidden = sorted(
            {
                name
                for name in (Path(database).name, Path(absolute).name, Path(effective).name)
                if name in _FORBIDDEN_SQLITE_NAMES
            }
        )
        if forbidden:
            _fail(
                f"{URL_ENV} points at a SQLite file named {', '.join(forbidden)} — as"
                " written, as it is made absolute, or as that absolute path reads once"
                " its symlinks are followed — which is the app's own default database."
                " Seeding it would stamp synthetic E2E accounts and projects onto a real"
                " local deployment — name a separate file (sqlite:///./e2e.db)."
            )
        # Hand the engine the very path the guard checked, instead of letting pysqlite
        # re-derive it from the working directory a second time, so the guard and every
        # later connection (the freshness check included) are talking about one file.
        # Only when the pinned URL survives a round trip, though: `render_as_string`
        # writes the database into the URL unquoted, so an absolute path containing `?`
        # or `#` would parse back out truncated. Keeping the original URL is safe in that
        # case — pysqlite's own `abspath` lands on the guarded path anyway.
        if absolute != database:
            pinned = parsed.set(database=absolute).render_as_string(hide_password=False)
            if make_url(pinned).database == absolute:
                return pinned, "sqlite"
        return url, "sqlite"

    _fail(
        f"{URL_ENV} must be a PostgreSQL URL (postgresql://, postgresql+psycopg:// or"
        f" postgres://) or a file-backed SQLite URL, not {parsed.drivername}://."
    )
    raise AssertionError("unreachable")  # pragma: no cover - _fail always exits


def resolve_password() -> str:
    """The account password for every seeded user, from the environment only.

    Validated against the app's own password rules before anything is written: at least
    6 characters (`ChangePasswordRequest.new_password`) and at most 72 UTF-8 bytes
    (bcrypt's hard limit, enforced by `auth.hash_password`). None of the three refusals
    echoes the value, and an accepted password is then remembered as a secret so it is
    scrubbed out of every message this script can emit.
    """
    password = os.environ.get(PASSWORD_ENV)
    if not password:
        _fail(
            f"{PASSWORD_ENV} is not set in the environment. The seeded accounts need a"
            " password you already know; this script never invents, prints or stores"
            " one in plaintext."
        )
    assert password is not None
    if len(password) < 6:
        _fail(
            f"{PASSWORD_ENV} is shorter than the app's own 6-character minimum, so the"
            " seeded accounts could not change their password afterwards. Its value is"
            " not echoed."
        )
    if len(password.encode("utf-8")) > 72:
        _fail(
            f"{PASSWORD_ENV} is longer than bcrypt's 72-byte limit, which"
            " auth.hash_password refuses. Its value is not echoed."
        )
    _SECRETS.add(password)
    return password


# --------------------------------------------------------------------------- #
# The synthetic dataset, declared once.
# --------------------------------------------------------------------------- #

LABEL = "synthetic E2E fixture"

#: (username, role, display_name). Display names say E2E out loud: these accounts must
#: never be mistaken for real ones in a screenshot.
ACCOUNTS: tuple[tuple[str, str, str], ...] = (
    ("e2e_admin", "admin", "E2E Admin (synthetic)"),
    ("e2e_manager", "manager", "E2E Manager One (synthetic)"),
    ("e2e_manager2", "manager", "E2E Manager Two (synthetic)"),
    ("e2e_member", "viewer", "E2E Member One (synthetic)"),
    ("e2e_member2", "viewer", "E2E Member Two (synthetic)"),
    ("e2e_outsider", "viewer", "E2E Outsider (no projects, synthetic)"),
)

#: (slug, display_name, sort_order) for the Home / Team Tonight rows.
PEOPLE: tuple[tuple[str, str, int], ...] = (
    ("e2e-person-01", "E2E Person 01 (synthetic)", 10),
    ("e2e-person-02", "E2E Person 02 (synthetic)", 20),
    ("e2e-person-03", "E2E Person 03 (synthetic)", 30),
    ("e2e-person-04", "E2E Person 04 (synthetic)", 40),
)

#: (status, minutes_late, chase_state) per person, newest day first. Chosen to cover
#: each rendering path in the attendance views, not to describe anyone.
ATTENDANCE_PATTERN: dict[str, tuple[tuple[str, int, str], ...]] = {
    "e2e-person-01": (("on_time", 0, "none"), ("on_time", 0, "none"), ("late", 6, "none"), ("on_time", 0, "none")),
    "e2e-person-02": (("late_15", 21, "chased"), ("on_time", 0, "none"), ("off_day", 0, "none"), ("on_time", 0, "none")),
    "e2e-person-03": (("no_show", 0, "needs_chase"), ("absent", 0, "resolved"), ("on_time", 0, "none"), ("late", 3, "none")),
    "e2e-person-04": (("on_time", 0, "none"), ("late", 4, "none"), ("on_time", 0, "none"), ("off_day", 0, "none")),
}

#: Statuses that mean the person never checked in, so there is no instant to record.
_NO_CHECK_IN = ("no_show", "absent", "off_day")

PREFIX = "/api/v1/platform/projects"


def _png_icon() -> bytes:
    """A small, obviously-generated PNG. Built here rather than committed as a binary so
    the fixture has no opaque blob in version control."""
    from PIL import Image

    image = Image.new("RGB", (48, 48))
    for x in range(48):
        for y in range(48):
            image.putpixel((x, y), ((x * 5) % 256, (y * 5) % 256, 120))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# Emptiness guard.
# --------------------------------------------------------------------------- #


class SeedRefusal(RuntimeError):
    """The target is not a fresh database. Raised before the first write."""


#: The tables `bootstrap.seed_db` fills on purpose, and that therefore never make a
#: database "not fresh": the attendance policy row and the seeded LMS topics. A database
#: the API has merely *started* against holds these, and this script applies the same
#: bootstrap itself, so refusing over them would make such a database unseedable.
#: `audit_logs` is bootstrap's third table and is deliberately **not** listed here — it is
#: guarded, with only bootstrap's own single row allowed. See `_audit_logs_occupied`.
_PURE_BOOTSTRAP_TABLES = frozenset({"attendance_policy", "project_topics"})

#: The table whose one bootstrap row is tolerated.
_AUDIT_TABLE = "audit_logs"

#: That row, column for column, exactly as `bootstrap.seed_db` writes it. Anything else
#: in `audit_logs` is a real deployment's history, which is precisely what this guard
#: exists to protect.
_BOOTSTRAP_AUDIT_ROW: dict[str, str] = {
    "actor": "system",
    "action": "bootstrap",
    "resource": "database",
    "detail_json": '{"seeded": true}',
}


def _guarded_tables() -> tuple[Any, ...]:
    """Every table whose emptiness makes the target "a fresh database".

    Read off the mapped metadata rather than listed by hand: a hand-written list silently
    stops covering the schema the moment a model is added, which is how `assignments`,
    `audit_logs`, `background_jobs`, `reports` and nine others went unguarded. Importing
    `backend.app.models` is what registers them on `Base.metadata` — `backend.app.db`
    alone yields an empty `sorted_tables` — so the import is for its side effect as much
    as for the symbol.

    Imported lazily and returned from one place because two callers need it at different
    times: `_prepare_schema` checks the tables a SQLite file *already* has before it
    creates the missing ones, and `seed` re-checks all of them once the schema is whole.
    """
    import backend.app.models  # noqa: F401 — registers every model on Base.metadata
    from backend.app.db import Base

    return tuple(
        table
        for table in Base.metadata.sorted_tables
        if table.name not in _PURE_BOOTSTRAP_TABLES
    )


def _audit_logs_occupied(db, table) -> bool:
    """Whether `audit_logs` holds anything beyond bootstrap's own single row.

    One row is allowed and only one: the `actor="system"` / `action="bootstrap"` entry
    `bootstrap.seed_db` writes. More than one row, a single row that is not that one, or
    an `audit_logs` whose schema is too old to carry the columns that tell them apart
    while still holding a row — all occupied. The last case matters because this check
    also runs against a partial-schema SQLite file, where `audit_logs` may predate the
    columns compared here; a row that cannot be identified as bootstrap's is not treated
    as bootstrap's.

    `SELECT count(*)` names no column, so it answers even on that older schema.
    """
    from sqlalchemy import func, inspect, literal, select

    rows = db.scalar(select(func.count()).select_from(table))
    if not rows:
        return False
    if rows > 1:
        return True
    present = {column["name"] for column in inspect(db.get_bind()).get_columns(table.name)}
    if not set(_BOOTSTRAP_AUDIT_ROW) <= present:
        return True
    statement = select(literal(1)).select_from(table).limit(1)
    for column, value in _BOOTSTRAP_AUDIT_ROW.items():
        statement = statement.where(table.c[column] == value)
    return db.execute(statement).first() is None


def _occupancy(db, tables) -> list[str]:
    """Which of the guarded tables already hold a row, by table name only.

    Names, never values: the rows may belong to a real deployment and this message goes
    to stderr and into CI logs.
    """
    from sqlalchemy import literal, select

    occupied = []
    for table in tables:
        if table.name == _AUDIT_TABLE:
            if _audit_logs_occupied(db, table):
                occupied.append(table.name)
            continue
        # `SELECT 1 FROM <table> LIMIT 1` — no column is named at all. Selecting the whole
        # table would break on a pre-upgrade file that is missing a column the models now
        # declare, turning "is this database occupied?" into a driver error; and no single
        # named column exists across every mapped table anyway (`delivery_project_icons`
        # is keyed by `project_id`, `project_topics` by `topic_id`).
        statement = select(literal(1)).select_from(table).limit(1)
        if db.execute(statement).first() is not None:
            occupied.append(table.name)
    return occupied


def require_empty(db, tables) -> None:
    """Refuse — without writing anything — unless the database is fresh.

    "Fresh" is emptiness of every table `backend.app.models` maps, not of a hand-picked
    subset: the users, people, attendance records and delivery rows this script writes,
    the idempotency receipts and auth sessions the write path leaves behind, and equally
    the tables it never touches — `assignments`, `background_jobs`, `evaluations`,
    `feedback`, `goals`, `goal_logs`, `project_conditions`, `project_logs`, `reports`,
    `sheet_sync_runs` — because a row in any of them means the target is somebody's
    database rather than a throwaway. The only tolerated rows are bootstrap's own: the
    attendance policy and LMS topics (`_PURE_BOOTSTRAP_TABLES`, excluded by
    `_guarded_tables`) and the single `audit_logs` entry checked by
    `_audit_logs_occupied`.

    Emptiness rather than provenance is the right guard here precisely because this
    script's rows are not deterministic — ids, timestamps and idempotency receipts all
    move — so "these are the rows I wrote" is not a claim it could ever prove. A second
    run therefore refuses instead of reconciling, and nothing existing is touched.
    """
    occupied = _occupancy(db, tables)
    if occupied:
        raise SeedRefusal(
            f"refusing to seed: the database already holds rows in {', '.join(occupied)}."
            f" This script seeds one fresh database with a {LABEL} and never modifies or"
            " deletes existing data, so a second run on the same database is a refusal,"
            " not an update. Nothing was written. Point it at an empty database (only"
            " the bootstrap attendance policy, LMS topics and audit row may be present)."
        )


# --------------------------------------------------------------------------- #
# The in-process API driver.
# --------------------------------------------------------------------------- #


class Api:
    """Thin driver over the real FastAPI app, bearer-authenticated.

    Bearer tokens, not the cookie login, on purpose: `/platform/auth/login` issues a
    server-side `auth_sessions` row, and the seeded database must contain no sessions at
    all. A JWT is stateless, so this leaves nothing behind.
    """

    def __init__(self, client, settings, hashes: dict[str, str], roles: dict[str, str]):
        self.client = client
        self.settings = settings
        self.hashes = hashes
        self.roles = roles
        self._key = 0

    def headers(self, actor: str, *, key: str | None = None, if_match: int | None = None) -> dict:
        from backend.app.auth import create_access_token

        token, _ = create_access_token(
            self.settings, actor, self.roles[actor], password_hash=self.hashes[actor]
        )
        sent = {"Authorization": f"Bearer {token}"}
        if key is not None:
            sent["Idempotency-Key"] = key
        if if_match is not None:
            sent["If-Match"] = f'"{if_match}"'
        return sent

    def next_key(self, label: str) -> str:
        self._key += 1
        return f"e2e-{label}-{self._key}"

    def data(self, response, expected: int):
        if response.status_code != expected:
            # The app's own error text is synthetic-data-only and carries no credential,
            # but it is scrubbed anyway on the way out through `_fail`.
            raise SeedRefusal(
                f"the platform API refused a seed write: {response.request.method}"
                f" {response.request.url.path} returned {response.status_code}, expected"
                f" {expected} — {response.text[:400]}"
            )
        return response.json()["data"]

    def get(self, path: str, actor: str = "e2e_admin", expected: int = 200):
        return self.data(self.client.get(path, headers=self.headers(actor)), expected)

    def post(self, path, body=None, *, actor="e2e_admin", expected=201, if_match=None, label="post"):
        return self.data(
            self.client.post(
                path,
                json={} if body is None else body,
                headers=self.headers(actor, key=self.next_key(label), if_match=if_match),
            ),
            expected,
        )

    def patch(self, path, body, *, actor="e2e_admin", expected=200, if_match=None, label="patch"):
        return self.data(
            self.client.patch(
                path,
                json=body,
                headers=self.headers(actor, key=self.next_key(label), if_match=if_match),
            ),
            expected,
        )

    # -- delivery conveniences ------------------------------------------------

    def project(self, slug: str, name: str, *, description: str = "") -> dict:
        return self.post(
            PREFIX,
            {"slug": slug, "name": name, "description": description or f"{LABEL} — {name}."},
            label=f"project-{slug}",
        )

    def project_version(self, project_id: int) -> int:
        return self.get(f"{PREFIX}/{project_id}")["version"]

    def member(self, project_id: int, user_id: int, kind: str) -> dict:
        return self.post(
            f"{PREFIX}/{project_id}/members",
            {"user_id": user_id, "kind": kind},
            label=f"member-{project_id}-{user_id}",
        )

    def milestone(self, project_id: int, title: str, *, due_date=None, sort_order=0) -> dict:
        body: dict[str, Any] = {"title": title, "sort_order": sort_order}
        if due_date is not None:
            body["due_date"] = due_date.isoformat()
        return self.post(f"{PREFIX}/{project_id}/milestones", body, label="milestone")

    def task(self, project_id: int, title: str, weight: int, **extra) -> dict:
        body: dict[str, Any] = {"title": title, "weight": weight, **extra}
        return self.post(f"{PREFIX}/{project_id}/tasks", body, label="task")

    def task_patch(self, project_id: int, task: dict, body: dict, *, actor="e2e_admin") -> dict:
        return self.patch(
            f"{PREFIX}/{project_id}/tasks/{task['id']}",
            body,
            actor=actor,
            if_match=task["version"],
            label="task-patch",
        )

    def task_action(self, project_id: int, task: dict, action: str, *, actor="e2e_admin", body=None) -> dict:
        return self.post(
            f"{PREFIX}/{project_id}/tasks/{task['id']}/{action}",
            body,
            actor=actor,
            expected=200,
            if_match=task["version"],
            label=f"task-{action}",
        )

    def commit(self, project_id: int, task: dict) -> dict:
        return self.task_action(project_id, task, "commit", body={"reason": f"{LABEL} commit"})

    def to_in_review(self, project_id: int, task: dict, *, submitter: str) -> dict:
        moved = self.task_patch(project_id, task, {"status": "in_progress"})
        return self.task_action(project_id, moved, "submit", actor=submitter, body={"note": LABEL})

    def accept(self, project_id: int, task: dict, *, acceptor: str) -> dict:
        return self.task_action(project_id, task, "accept", actor=acceptor, body={"note": LABEL})

    def progress(self, project_id: int, actor: str = "e2e_admin") -> dict:
        return self.get(f"{PREFIX}/{project_id}/progress", actor)


# --------------------------------------------------------------------------- #
# The delivery fixture, built through the API.
# --------------------------------------------------------------------------- #


def build_delivery(api: Api, user_ids: dict[str, int], today: date) -> dict[str, Any]:
    """Create every project, milestone and task, and return the manifest fragments."""
    manifest: dict[str, Any] = {"projects": {}, "tasks": {}}

    # ---- E2E Atlas: the main project -------------------------------------- #
    atlas = api.project("e2e-atlas", "E2E Atlas")
    atlas_id = atlas["id"]
    for username, kind in (
        ("e2e_manager", "manager"),
        ("e2e_manager2", "manager"),
        ("e2e_member", "member"),
        ("e2e_member2", "member"),
    ):
        api.member(atlas_id, user_ids[username], kind)

    # Three milestones: one closed, one already past due relative to the run date, and
    # one still ahead, so every milestone badge has a row to render.
    done = api.milestone(atlas_id, "E2E Milestone 1 — Foundations", due_date=today - timedelta(days=40), sort_order=10)
    overdue = api.milestone(atlas_id, "E2E Milestone 2 — Beta (past due)", due_date=today - timedelta(days=7), sort_order=20)
    ahead = api.milestone(atlas_id, "E2E Milestone 3 — GA", due_date=today + timedelta(days=30), sort_order=30)

    member_id, member2_id, manager_id = (
        user_ids["e2e_member"], user_ids["e2e_member2"], user_ids["e2e_manager"],
    )
    # `todo` and `in_progress` both belong to `e2e_member` — a viewer with `member`
    # authority — because that is the account the E2E run drives work with: with
    # `authority = member`, `authorize_task_update` and `authorize_task_submit` both fall
    # back to `assignee_user_id == actor.user_id`, so a task assigned to anyone else
    # answers 404 and the member has nothing to update or submit.
    todo = api.task(atlas_id, "E2E task — wire up the settings page", 3, assignee_user_id=member_id, milestone_id=overdue["id"])
    doing = api.task(atlas_id, "E2E task — draft the migration", 5, assignee_user_id=member_id, milestone_id=overdue["id"])
    reviewing = api.task(atlas_id, "E2E task — review the queue layout", 2, assignee_user_id=member_id, milestone_id=overdue["id"])
    mgr_review = api.task(atlas_id, "E2E task — manager-submitted sample", 2, assignee_user_id=manager_id, milestone_id=ahead["id"])
    accepted = api.task(atlas_id, "E2E task — ship the home cards", 4, assignee_user_id=member_id, milestone_id=done["id"])
    reopened = api.task(atlas_id, "E2E task — fix the late badge", 2, assignee_user_id=member2_id, milestone_id=done["id"])
    dropped = api.task(atlas_id, "E2E task — dropped from scope", 3, assignee_user_id=member_id, milestone_id=ahead["id"])

    baselined = [todo, doing, reviewing, mgr_review, accepted, reopened, dropped]
    committed = {task["id"]: api.commit(atlas_id, task) for task in baselined}

    # The baseline snapshots exactly those seven. Everything after it is a scope change.
    api.post(
        f"{PREFIX}/{atlas_id}/scope/baseline",
        {"reason": f"{LABEL} baseline"},
        if_match=api.project_version(atlas_id),
        label="baseline",
    )

    # Scope changes after the baseline: one task committed into scope, one taken out.
    unassigned = api.task(atlas_id, "E2E task — triage the inbox (unassigned)", 1, milestone_id=ahead["id"])
    api.commit(atlas_id, unassigned)
    uncommitted = api.task(atlas_id, "E2E task — explore offline mode (uncommitted)", 2, assignee_user_id=member2_id)
    api.task_action(
        atlas_id, committed[dropped["id"]], "uncommit", body={"reason": f"{LABEL} descoped"},
    )

    # Statuses: todo stays put; the rest are driven through the real transitions.
    doing = api.task_patch(atlas_id, committed[doing["id"]], {"status": "in_progress"})
    reviewing = api.to_in_review(atlas_id, committed[reviewing["id"]], submitter="e2e_member")
    # Submitted by a manager, and left waiting: the Reviews queue must show a row its
    # own submitter may not accept.
    mgr_review = api.to_in_review(atlas_id, committed[mgr_review["id"]], submitter="e2e_manager")
    accepted = api.accept(
        atlas_id, api.to_in_review(atlas_id, committed[accepted["id"]], submitter="e2e_member"), acceptor="e2e_manager",
    )
    reopened = api.accept(
        atlas_id, api.to_in_review(atlas_id, committed[reopened["id"]], submitter="e2e_member2"), acceptor="e2e_manager",
    )
    reopened = api.task_action(
        atlas_id, reopened, "reopen", actor="e2e_manager", body={"reason": f"{LABEL} reopen"},
    )
    # Closed last, so the milestone's own tasks reached their final statuses first.
    api.patch(
        f"{PREFIX}/{atlas_id}/milestones/{done['id']}",
        {"status": "closed"},
        if_match=done["version"],
        label="milestone-close",
    )

    manifest["projects"]["e2e-atlas"] = atlas_id
    manifest["tasks"] = {
        "todo": committed[todo["id"]]["id"],
        "in_progress": doing["id"],
        "in_review": reviewing["id"],
        "in_review_submitted_by_manager": mgr_review["id"],
        "accepted": accepted["id"],
        "reopened": reopened["id"],
        "unassigned": unassigned["id"],
        "uncommitted": uncommitted["id"],
    }
    manifest["milestones"] = {
        "closed": done["id"], "past_due": overdue["id"], "upcoming": ahead["id"],
    }

    # ---- E2E Complete: every committed task accepted ----------------------- #
    complete = api.project("e2e-complete", "E2E Complete")
    api.member(complete["id"], user_ids["e2e_manager"], "manager")
    api.member(complete["id"], member_id, "member")
    for title, weight in (("E2E task — done A", 5), ("E2E task — done B", 3)):
        task = api.commit(complete["id"], api.task(complete["id"], title, weight, assignee_user_id=member_id))
        api.accept(
            complete["id"], api.to_in_review(complete["id"], task, submitter="e2e_member"), acceptor="e2e_manager",
        )
    manifest["projects"]["e2e-complete"] = complete["id"]

    # ---- E2E Nearly Done: 999/1000 accepted ------------------------------- #
    # A whole-percent display rounds 999/1000 to 100% while `complete` stays false,
    # which is the exact pair the UI has to render differently.
    nearly = api.project("e2e-nearly-done", "E2E Nearly Done")
    nearly_id = nearly["id"]
    api.member(nearly_id, user_ids["e2e_manager"], "manager")
    api.member(nearly_id, member_id, "member")
    # `e2e_member2` is a member here only so it can submit one of the waiting reviews
    # below; a viewer with no membership would be answered 404 by the project itself.
    api.member(nearly_id, member2_id, "member")
    bulk = api.commit(nearly_id, api.task(nearly_id, "E2E task — the 999 of it", 999, assignee_user_id=member_id))
    api.accept(
        nearly_id, api.to_in_review(nearly_id, bulk, submitter="e2e_member"), acceptor="e2e_manager",
    )
    api.commit(nearly_id, api.task(nearly_id, "E2E task — the last unit", 1, assignee_user_id=member_id))
    # Two more waiting reviews, uncommitted so the 999/1000 arithmetic is untouched.
    # Both are submitted by members: the Reviews queue has to show a member majority, and
    # **exactly one** manager submission in total — Atlas's `mgr_review` is that one, so a
    # second manager submission here would make the no-self-accept case ambiguous.
    api.to_in_review(
        nearly_id, api.task(nearly_id, "E2E task — awaiting review A", 2, assignee_user_id=member_id),
        submitter="e2e_member",
    )
    api.to_in_review(
        nearly_id, api.task(nearly_id, "E2E task — awaiting review B", 2, assignee_user_id=member2_id),
        submitter="e2e_member2",
    )
    manifest["projects"]["e2e-nearly-done"] = nearly_id

    # ---- E2E Empty: active, no tasks, no baseline ------------------------- #
    empty = api.project("e2e-empty", "E2E Empty")
    api.member(empty["id"], user_ids["e2e_manager"], "manager")
    manifest["projects"]["e2e-empty"] = empty["id"]

    # ---- One archived project --------------------------------------------- #
    archived = api.project("e2e-archived", "E2E Archived")
    api.member(archived["id"], user_ids["e2e_manager2"], "manager")
    api.patch(
        f"{PREFIX}/{archived['id']}",
        {"status": "archived"},
        if_match=api.project_version(archived["id"]),
        label="archive",
    )
    manifest["projects"]["e2e-archived"] = archived["id"]

    # ---- The project icon, stored through the icon route ------------------- #
    icon = _png_icon()
    response = api.client.put(
        f"{PREFIX}/{atlas_id}/icon",
        content=icon,
        headers={
            **api.headers("e2e_admin", key=api.next_key("icon"), if_match=api.project_version(atlas_id)),
            "Content-Type": "image/png",
        },
    )
    body = api.data(response, 200)
    manifest["icon"] = {
        "project_id": atlas_id,
        "sha256": body["icon"]["sha256"],
        "byte_size": body["icon"]["byte_size"],
        "source_sha256": hashlib.sha256(icon).hexdigest(),
    }
    return manifest


# --------------------------------------------------------------------------- #
# People and attendance (plain models — there is no write API for them).
# --------------------------------------------------------------------------- #


def seed_people(db, today: date) -> int:
    """Four synthetic people with attendance for today and the previous three days."""
    from backend.app.models import AttendanceRecord, Person

    people = {}
    for slug, display_name, sort_order in PEOPLE:
        person = Person(slug=slug, display_name=display_name, active=True, sort_order=sort_order)
        db.add(person)
        people[slug] = person
    db.flush()

    written = 0
    for slug, _display_name, _sort_order in PEOPLE:
        for offset, (status, minutes_late, chase_state) in enumerate(ATTENDANCE_PATTERN[slug]):
            shift_date = today - timedelta(days=offset)
            # `check_in_at` is tz-aware on purpose: a naive value would be read back as
            # whatever the server's TimeZone happens to be.
            check_in = (
                None
                if status in _NO_CHECK_IN
                else datetime(
                    shift_date.year, shift_date.month, shift_date.day, 18, 0, tzinfo=timezone.utc
                )
                + timedelta(minutes=minutes_late)
            )
            db.add(
                AttendanceRecord(
                    person_id=people[slug].id,
                    shift_date=shift_date,
                    check_in_at=check_in,
                    check_out_at=None if check_in is None else check_in + timedelta(hours=9),
                    status=status,
                    minutes_late=minutes_late,
                    chase_state=chase_state,
                    notes=f"{LABEL} — not a real shift",
                )
            )
            written += 1
    return written


# --------------------------------------------------------------------------- #
# Orchestration.
# --------------------------------------------------------------------------- #


def _settings():
    """Isolated `Settings` for the in-process app.

    `_env_file=None` so nothing in `.env` can reach it, a random per-run `jwt_secret` so
    a token minted here is worthless afterwards, sheet sync off and HQ credentials
    disabled so no external call is ever attempted. `database_url` stays a harmless
    placeholder: nothing builds an engine from `Settings` at request time (`get_db` is
    overridden), and keeping the real URL out of `Settings` keeps a credential out of
    any `settings` repr a traceback might print.
    """
    from backend.app.config import Settings

    return Settings(
        _env_file=None,
        jwt_secret=secrets.token_urlsafe(32),
        viper_token=secrets.token_urlsafe(16),
        database_url="sqlite://",
        sheet_sync_enabled=False,
        google_credentials_path=None,
        hq_control_creds_path="",
        session_cookie_secure=False,
        frontend_dist_path="/nonexistent-e2e-seed-frontend",
    )


def _require_present_tables_empty(engine) -> None:
    """Run the freshness guard over the guarded tables the database *already* has.

    This is what keeps "Nothing was written" true on SQLite. `create_all` is the first
    thing in this script that touches the database, and it is `CREATE TABLE IF NOT
    EXISTS` for all ~26 tables — so pointed at a populated file with a partial schema it
    would add two dozen tables *before* `require_empty` could speak. Checking the subset
    that exists first costs one `SELECT 1` per present table and moves the refusal back
    in front of the first DDL. The post-`create_all` `require_empty` in `seed` still runs
    and is still the complete check; this one only has to fire before any write.

    Every present guarded table is checked, `audit_logs` included, so a file holding only
    `audit_logs`, `background_jobs` and `reports` is refused with zero tables created.
    """
    from sqlalchemy import inspect
    from sqlalchemy.orm import Session

    present = set(inspect(engine).get_table_names())
    tables = [table for table in _guarded_tables() if table.name in present]
    if not tables:
        return
    with Session(engine) as db:
        require_empty(db, tables)


def _prepare_schema(engine, backend: str) -> None:
    """Make sure the target carries the current schema, or refuse.

    PostgreSQL is Alembic's: `require_alembic_applied` is reused verbatim and this
    script never migrates. SQLite is `create_all`'s, exactly as `bootstrap.init_db`
    builds a fresh file — behind the same two refusals, so an older E2E file that
    `create_all` cannot bring forward is named instead of silently half-upgraded.

    Order matters on the SQLite branch: the freshness guard runs before the schema
    checks, so a populated database is refused as populated whatever state its schema is
    in, and — see `_require_present_tables_empty` — before `create_all` writes anything.
    """
    from backend.app.bootstrap import require_alembic_applied
    from backend.app.db import (
        SQLITE_NOT_AUTOINCREMENT,
        SQLITE_NOT_UPGRADED,
        Base,
        missing_audit_delivery_columns,
        sqlite_tables_missing_autoincrement,
    )

    if backend != "sqlite":
        require_alembic_applied(engine)
        return
    _require_present_tables_empty(engine)
    stale = missing_audit_delivery_columns(engine)
    if stale:
        raise SeedRefusal(SQLITE_NOT_UPGRADED.format(columns=", ".join(stale)))
    reusing = sqlite_tables_missing_autoincrement(engine)
    if reusing:
        raise SeedRefusal(SQLITE_NOT_AUTOINCREMENT.format(tables=", ".join(reusing)))
    Base.metadata.create_all(bind=engine)


def seed(engine, backend: str, password: str, *, today: date | None = None) -> dict[str, Any]:
    """Seed `engine`'s database and return the manifest. Raises `SeedRefusal` instead of
    writing anything when the target is not fresh."""
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from backend.app import ratelimit
    from backend.app.auth import hash_password
    from backend.app.bootstrap import seed_db
    from backend.app.db import get_db
    from backend.app.main import create_app
    from backend.app.config import get_settings
    from backend.app.models import AuthSession, User

    guarded = _guarded_tables()
    run_date = today or date.today()
    settings = _settings()

    with Session(engine) as db:
        # Every check runs before the first write, so a refusal has nothing to roll back.
        require_empty(db, guarded)

        # The app's own bootstrap rows, so the API starts cleanly against the result.
        seed_db(db)

        # One hash for every account: bcrypt at 12 rounds is the slowest thing here, and
        # the password is identical by design.
        password_hash = hash_password(password)
        db.add_all([
            User(
                username=username,
                display_name=display_name,
                role=role,
                password_hash=password_hash,
                active=True,
                must_change_password=False,
            )
            for username, role, display_name in ACCOUNTS
        ])
        attendance_rows = seed_people(db, run_date)
        db.commit()

        user_ids = {user.username: user.id for user in db.scalars(select(User))}
        hashes = {username: password_hash for username, _role, _name in ACCOUNTS}
        roles = {username: role for username, role, _name in ACCOUNTS}

        ratelimit.reset()
        application = create_app()
        application.dependency_overrides[get_db] = lambda: db
        application.dependency_overrides[get_settings] = lambda: settings
        client = TestClient(application)  # No lifespan: never initialize the runtime DB.
        try:
            api = Api(client, settings, hashes, roles)
            manifest = build_delivery(api, user_ids, run_date)
        finally:
            client.close()
            application.dependency_overrides.clear()
        db.commit()

        # Bearer-only by design, so there must be nothing in `auth_sessions`.
        leftover = _occupancy(db, (AuthSession.__table__,))
        if leftover:
            raise SeedRefusal(
                "internal error: the seed left auth sessions behind, which it must not —"
                " every call is bearer-authenticated. Nothing was committed beyond the"
                " seed itself; drop this database and report the bug."
            )

    manifest["label"] = LABEL
    manifest["run_date"] = run_date.isoformat()
    manifest["users"] = {
        username: {"id": user_ids[username], "role": role}
        for username, role, _name in ACCOUNTS
    }
    manifest["people"] = [slug for slug, _name, _order in PEOPLE]
    manifest["attendance_records"] = attendance_rows
    return manifest


def main() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError

    url, backend = resolve_target()
    password = resolve_password()
    # Makes the validated URL outrank `.env` for anything downstream that still reads
    # Settings, and keeps the normalized driver (this repo pins psycopg 3, not psycopg2).
    os.environ[URL_ENV] = url

    try:
        engine = create_engine(url)
    except Exception as exc:  # noqa: BLE001 — can quote the connection string
        _fail(f"could not initialise the database engine: {type(exc).__name__}.{_WITHHELD_HINT}")

    try:
        _prepare_schema(engine, backend)
        manifest = seed(engine, backend, password)
    except SeedRefusal as exc:
        _fail(str(exc))
    except SQLAlchemyError as exc:
        # Driver and SQLAlchemy errors can quote the connection string, and scrubbing one
        # is a denylist that loses to repr-escaping — so none of the driver's text is
        # quoted. `_fail` drops the exception chain too.
        _fail(f"database error: {type(exc).__name__}.{_WITHHELD_HINT}")
    finally:
        engine.dispose()

    # The manifest is the script's only stdout. It is built from ids, slugs and digests
    # by construction — no credential ever reaches it, so it is printed as-is rather
    # than through `_scrub`, which exists for *foreign* strings (driver messages) and
    # would otherwise be free to mangle a legitimate value that happens to collide.
    print(json.dumps(manifest, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
