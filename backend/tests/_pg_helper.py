"""Run the suite's database-backed tests against a real PostgreSQL server.

Opt in with ``SIGMA_TEST_PG_URL``; with it unset every fixture built on this
module stays on fast in-memory SQLite, so the default run is unchanged.

    SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
        pytest backend/tests

Three rules shape everything here, the first two from the PR #11 review and the
third from the W2 review:

1. **The supplied URL is a server (maintenance) connection, never the database
   under test.** An earlier iteration of the PostgreSQL fixtures got a virgin
   schema by running ``DROP SCHEMA public CASCADE`` on whatever the env var
   named — one stray variable away from erasing a developer's own database.
   Instead each session CREATEs its own ``sigma_test_<uuid8>`` database, which
   is virgin by construction and disposable by definition, and DROPs only that.
   No schema in the supplied database is ever touched.
2. **No credentials in output.** Our own messages render the URL with the
   password hidden *and the query string reduced to ``host`` plus a ``port``
   that is actually a port number*, and anything raised out of the driver is
   re-raised with **none of its own text quoted** — only its exception class —
   because a fixture error is printed in full by pytest. A URL carries secrets
   in more places than ``userinfo``: ``?password=`` is a documented libpq
   parameter, so no query parameter is rendered unless it is on the whitelist.
   Scrubbing alone was not enough (W2 round 2): ``?port=<password>`` was
   rendered verbatim by ``safe()`` because ``port`` is whitelisted, and
   ``create_engine`` rejected it with the value quoted through ``repr`` — so a
   password containing a newline arrived escaped and outlived the literal
   replace. ``?port=`` is now validated in ``parse_url`` *before* any engine
   exists, every ``create_engine`` call goes through ``engine_for``, and teardown
   is wrapped too.
3. **The connection is proved to be on the throwaway database before anything
   destructive runs.** ``URL.set(database=...)`` rewrites only the path, and
   *keeps the query string* — so a maintenance URL carrying ``?dbname=live``
   yields a "throwaway" URL that psycopg resolves to ``live``, because libpq
   honours the ``dbname`` keyword over the path. ``?service=`` is the same hole
   one indirection further out (a ``pg_service.conf`` section supplies
   host/port/dbname). Both are **refused** while parsing the env var, both are
   stripped when a throwaway URL is built, and every connection that is about
   to be migrated or truncated first asks the server ``SELECT
   current_database()`` and compares it to the **exact** name this module
   minted. Exact, not prefixed: a pre-existing ``sigma_test_unrelated`` on a
   developer's server matches every fixture prefix and is still not ours.

``backend/tests/test_alembic_baseline.py`` deliberately keeps its own, narrower
copy of the create/drop dance: it is the test of the migration machinery, so it
must not call a helper that itself runs ``upgrade head``. It does import the URL
guards below, which only parse and compare strings.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import quote, quote_plus

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Connection, Engine, make_url

# Importing `models` is what registers the tables on Base.metadata — and, since the
# W6 TRUNCATE guards, it is read for the trigger names as well.
from backend.app import models
from backend.app.db import Base

PG_URL_ENV = "SIGMA_TEST_PG_URL"
APP_URL_ENV = "SIGMA_DATABASE_URL"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ALEMBIC_INI = os.path.join(REPO_ROOT, "backend", "alembic.ini")

# This repo ships psycopg 3, not psycopg2, so the bare scheme (what CI services
# and compose snippets hand out) must be steered to the driver that exists.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")

#: Query parameters that override the database named by the URL path. libpq
#: honours the ``dbname`` keyword over the path, and ``service`` names a
#: ``pg_service.conf`` section that can supply host, port *and* dbname. Either
#: one turns ``URL.set(database=throwaway)`` into a no-op and would point
#: ``upgrade head`` / ``TRUNCATE`` at the supplied database instead.
OVERRIDING_QUERY_KEYS = ("dbname", "service")

#: The only query parameters :func:`safe` will render. Everything else is
#: withheld by count: ``?password=`` is the obvious leak, and an unrecognised
#: key may carry anything at all.
RENDERABLE_QUERY_KEYS = ("host", "port")

#: Query parameters whose *value* is a credential, harvested for scrubbing.
SECRET_QUERY_KEYS = ("password", "sslpassword")

#: Database names this module is willing to TRUNCATE or migrate. Every fixture
#: that creates a throwaway database mints its name with one of these prefixes,
#: so the check doubles as "is this a database we created?". A prefix match is
#: necessary and **not** sufficient: the destructive guard also demands the exact
#: name this process minted (see :func:`require_throwaway_database`).
THROWAWAY_PREFIXES = ("sigma_test_", "sigma_alembic_test_", "sigma_reconcile_test_")

#: libpq's own bounds on a TCP port.
MIN_PORT, MAX_PORT = 1, 65535

requires_pg = pytest.mark.skipif(
    not os.environ.get(PG_URL_ENV),
    reason=f"{PG_URL_ENV} is not set; PostgreSQL-only test skipped",
)


class PgFixtureError(RuntimeError):
    """A PostgreSQL fixture refused to run, or could not.

    Every message raised as one of these is written here and is safe to print:
    it quotes database and parameter *names*, never a URL and never a value.
    """


def normalize_url(url: str) -> str:
    """``postgresql://`` / ``postgres://`` → ``postgresql+psycopg://``."""
    __tracebackhide__ = True
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def overriding_query_keys(url: URL) -> list[str]:
    """The database-overriding query parameters present on ``url``, if any."""
    __tracebackhide__ = True
    return sorted({key for key in url.query if key.lower() in OVERRIDING_QUERY_KEYS})


def require_no_database_override(url: URL) -> URL:
    """Refuse a URL whose query string can redirect the connection.

    This is the isolation bypass the W2 review found: the fixtures below treat
    the supplied URL as a *server* connection and CREATE/DROP their own database
    on it, which is only safe while the database a connection lands on is the one
    the URL path names.
    """
    __tracebackhide__ = True
    offending = overriding_query_keys(url)
    if offending:
        raise PgFixtureError(
            f"{PG_URL_ENV} carries the query parameter(s)"
            f" {', '.join(offending)}, which override the database named by the"
            " URL itself (libpq honours ?dbname= over the URL path, and"
            " ?service= reads host, port and dbname out of pg_service.conf)."
            " These fixtures CREATE, migrate, TRUNCATE and DROP a throwaway"
            " database, so a URL that can silently resolve somewhere else is"
            " refused. Name the maintenance database in the URL path instead."
            " The value is withheld: it may contain a password."
        )
    return url


def _is_port(value: object) -> bool:
    """True when ``value`` spells a TCP port libpq would accept."""
    __tracebackhide__ = True
    text_value = str(value)
    return text_value.isdigit() and MIN_PORT <= int(text_value) <= MAX_PORT


def query_port_values(url: URL) -> tuple[str, ...]:
    """Every case-insensitive ``?port=`` value as written, as a tuple."""
    __tracebackhide__ = True
    out: list[str] = []
    for k, raw in url.query.items():
        if k.lower() != "port":
            continue
        vals = raw if isinstance(raw, tuple) else (raw,)
        out.extend(str(v) for v in vals)
    return tuple(out)


def require_valid_query_port(url: URL) -> URL:
    """Refuse a URL whose ``?port=`` is not a port number.

    This is the W2 round-2 leak, and it is a leak rather than a typo because of
    *when* it fails: ``?port=<canary>&password=<canary>`` passes every check in
    this module, and dies later inside ``create_engine`` with an ``ArgumentError``
    that quotes the offending value through ``repr`` — so a password spelled in
    ``?port=`` reaches pytest's output in an escaped spelling no literal scrub
    can catch. Validating the value *before* an engine is ever constructed
    deletes that message instead of trying to clean it.
    """
    __tracebackhide__ = True
    values = query_port_values(url)
    if values and not all(_is_port(value) for value in values):
        raise PgFixtureError(
            f"{PG_URL_ENV} carries a ?port= that is not a port number (expected an"
            f" integer {MIN_PORT}–{MAX_PORT}). The value is withheld: a"
            " non-integer ?port= is how a credential ends up quoted inside a"
            " driver error, which is the leak this check exists to prevent."
        )
    return url


def validate_admin_url(url: URL) -> URL:
    """Scheme, database name and query string of the maintenance URL.

    A SQLite URL or a PostgreSQL URL with no database both used to be accepted
    here; the first cannot CREATE DATABASE at all, and the second connects to
    the server's default database (usually the role's own name), which is
    exactly the database these fixtures promise never to touch.
    """
    __tracebackhide__ = True
    # get_backend_name() drops the driver: postgresql+psycopg -> postgresql.
    if url.get_backend_name() not in ("postgres", "postgresql"):
        raise PgFixtureError(
            f"{PG_URL_ENV} must be a PostgreSQL URL (postgresql://,"
            f" postgresql+psycopg:// or postgres://), not {url.drivername}://."
            " These fixtures CREATE and DROP a throwaway database on the server"
            " it names, which no other backend can do. Value withheld."
        )
    if not (url.database or "").strip():
        raise PgFixtureError(
            f"{PG_URL_ENV} names no database. A {url.drivername}:// URL with no"
            " /dbname connects to the server's default database, which is the one"
            " database these fixtures must never land on — name the maintenance"
            " database explicitly (…@host:5432/postgres, or"
            " …@/postgres?host=/tmp over a unix socket). Value withheld."
        )
    return require_valid_query_port(require_no_database_override(url))


def parse_url(raw: str) -> URL:
    """``make_url`` + :func:`validate_admin_url`, with nothing echoed on failure.

    ``ArgumentError`` embeds the string it failed on, on some SQLAlchemy
    versions, so a malformed URL carrying a password would print the password.
    Nothing from the original exception is re-raised or chained.
    """
    __tracebackhide__ = True
    try:
        parsed = make_url(normalize_url(raw))
    except Exception:  # noqa: BLE001 — see docstring
        raise PgFixtureError(
            f"{PG_URL_ENV} is not a parsable database URL. Its value is withheld"
            " from this message because it may contain a password; the expected"
            " form is postgresql+psycopg://user:password@host:port/dbname."
        ) from None
    return validate_admin_url(parsed)


def pg_url_from_env() -> URL | None:
    """The configured maintenance URL, normalized and validated — or None when
    PostgreSQL is off."""
    __tracebackhide__ = True
    raw = os.environ.get(PG_URL_ENV)
    return parse_url(raw) if raw else None


def throwaway_target(admin_url: URL, db_name: str) -> URL:
    """The URL of the throwaway database ``db_name`` on ``admin_url``'s server.

    ``URL.set(database=...)`` alone is not enough: it rewrites the path and keeps
    the query string, so a ``?dbname=`` left on the maintenance URL would win at
    connect time. :func:`parse_url` already refuses such a URL; stripping the
    keys here as well means a target built from a hand-made URL (a test, a
    future caller) cannot carry the bypass back in.
    """
    __tracebackhide__ = True
    query = {k: v for k, v in admin_url.query.items() if k.lower() not in OVERRIDING_QUERY_KEYS}
    return URL.create(
        drivername=admin_url.drivername,
        username=admin_url.username,
        password=admin_url.password,
        host=admin_url.host,
        port=admin_url.port,
        database=db_name,
        query=query,
    )


def safe(url: URL) -> str:
    """Render a URL for human eyes: password hidden, query string whitelisted.

    Only ``host`` and a *valid* ``port`` survive — they are what makes a
    unix-socket URL readable and neither can be a credential. Anything else is
    reported as a count, because ``?password=`` is a real libpq parameter and an
    unknown key could be anything.

    ``port`` being on the whitelist was itself the leak: ``?port=<password>``
    rendered the credential verbatim out of a function whose entire job is to be
    safe to print. A ``?port=`` that is not an integer in
    ``MIN_PORT``–``MAX_PORT`` is not a port, so it is withheld like any other
    unrecognised value, and the authority port is checked the same way in case a
    hand-made ``URL.create`` put something else there.
    """
    __tracebackhide__ = True
    kept = {
        k: v
        for k, v in url.query.items()
        if k.lower() in RENDERABLE_QUERY_KEYS
        and (
            k.lower() != "port"
            or all(_is_port(p) for p in (v if isinstance(v, tuple) else (v,)))
        )
    }
    withheld = len(url.query) - len(kept)
    rendered = URL.create(
        drivername=url.drivername,
        username=url.username,
        password=url.password,
        host=url.host,
        port=url.port if url.port is not None and _is_port(url.port) else None,
        database=url.database,
        query=kept,
    ).render_as_string(hide_password=True)
    if withheld:
        rendered += f" [+{withheld} query parameter(s) withheld]"
    return rendered


def _secrets(url: URL) -> set[str]:
    """Every credential ``url`` carries, in every spelling a message may print.

    Decoded (what psycopg reports), percent-encoded (what an echoed raw URL
    carries) and ``repr``-escaped (what SQLAlchemy prints when it quotes a
    rejected query parameter — a newline in the value becomes the two characters
    ``\\n``, which is what defeated the literal scrub in W2 round 2).
    """
    __tracebackhide__ = True
    values: set[str] = set()
    candidates = [url.password]
    for key, value in url.query.items():
        if key.lower() in SECRET_QUERY_KEYS:
            candidates.extend(value if isinstance(value, tuple) else [value])
    for candidate in candidates:
        if not candidate:
            continue
        text_value = str(candidate)
        values.update(
            {
                text_value,
                repr(text_value)[1:-1],
                quote(text_value, safe=""),
                quote_plus(text_value),
            }
        )
    return {value for value in values if value}


def _scrub(message: str, url: URL) -> str:
    """Remove `url`'s credentials from a message, in every spelling.

    Defence in depth only. :func:`_reraise` no longer quotes foreign text at all,
    because scrubbing somebody else's string is a denylist and a denylist loses
    to whatever escaping that side invents.
    """
    __tracebackhide__ = True
    for form in sorted(_secrets(url), key=len, reverse=True):
        message = message.replace(form, "***")
    return message


def _reraise(what: str, exc: Exception, url: URL) -> None:
    """Re-raise `exc` as a fixture error that quotes none of its text.

    Only the exception's class name survives — SQLAlchemy and psycopg derive that
    from the code, never from the URL — alongside :func:`safe`'s sanitized
    rendering of the URL. The driver's own message is dropped: ``create_engine``
    quotes a rejected ``?port=`` through ``repr``, so a credential spelled there
    reached pytest in an escaped form that no literal replace could catch.

    ``from None``, not ``from exc``: chaining would print the original,
    unwithheld message right underneath this one.
    """
    __tracebackhide__ = True
    raise PgFixtureError(
        _scrub(
            f"{what} ({safe(url)}): {type(exc).__name__}. The driver's own message"
            " is withheld in full: it can embed the connection string, and"
            " SQLAlchemy renders a rejected query parameter through repr(), so a"
            " credential spelled there survives a literal scrub in escaped form.",
            url,
        )
    ) from None


def assert_connected_database(conn: Connection, expected: str) -> None:
    """Ask the server which database this connection actually landed on.

    The authority on that is the server, not the URL: libpq resolves
    ``?dbname=``, ``?service=``, ``PGDATABASE`` and the path, and only it knows
    the answer. Called before every migration and every TRUNCATE. Database names
    are not credentials, so both sides of the comparison can be printed.
    """
    __tracebackhide__ = True
    actual = conn.execute(text("SELECT current_database()")).scalar_one()
    if actual != expected:
        raise PgFixtureError(
            f"connection landed on database {actual!r}, not the throwaway"
            f" database {expected!r} this fixture created. Refusing to migrate or"
            " truncate it. A query parameter (?dbname= / ?service=), PGDATABASE,"
            " or a pg_service.conf entry can redirect a connection away from the"
            " database its URL names."
        )


def require_throwaway_database(conn: Connection, expected_db_name: str) -> str:
    """Refuse to run a destructive statement outside *this run's* database.

    The last line of defence, independent of every URL check above: whatever the
    URL said, the database the server reports must be the exact name this process
    minted. A prefix match is not enough and used to be all that was asked —
    ``sigma_test_unrelated_existing`` sitting on a developer's own server starts
    with a minted prefix and is not a database these fixtures created, so a
    connection redirected onto it would have been TRUNCATEd. Both are checked:
    the prefix says "this looks like a fixture database", the exact name says
    "and it is *ours*".
    """
    __tracebackhide__ = True
    actual = str(conn.execute(text("SELECT current_database()")).scalar_one())
    if not actual.startswith(THROWAWAY_PREFIXES):
        raise PgFixtureError(
            f"refusing to TRUNCATE database {actual!r}: it is not a throwaway"
            f" database created by these fixtures (expected a name starting with"
            f" one of {', '.join(THROWAWAY_PREFIXES)})."
        )
    if actual != expected_db_name:
        raise PgFixtureError(
            f"refusing to TRUNCATE database {actual!r}: this fixture minted"
            f" {expected_db_name!r}, and that exact database is the only one it"
            " may touch. The name matches a throwaway prefix, which is why a"
            " prefix check alone is not the guard — a pre-existing database"
            " someone else named that way is still not ours."
        )
    return actual


def engine_for(url: URL, what: str, **kwargs: object) -> Engine:
    """``create_engine``, with its own failure withheld.

    ``create_engine`` is itself a credential-bearing boundary: it is where the
    dialect rejects a query parameter, quoting the offending value. Every engine
    these fixtures build goes through here so there is no construction site left
    that can raise an unwithheld ``ArgumentError`` into pytest's output.
    """
    __tracebackhide__ = True
    try:
        return create_engine(url, **kwargs)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 — withhold before it reaches pytest
        _reraise(what, exc, url)
        raise  # unreachable: _reraise always raises


def verify_throwaway(url: URL, db_name: str) -> None:
    """Connect to ``url`` once and prove it is ``db_name``, nothing else."""
    __tracebackhide__ = True
    engine = engine_for(url, f"could not build an engine for the test database {db_name}")
    try:
        with engine.connect() as conn:
            assert_connected_database(conn, db_name)
    except PgFixtureError:
        raise
    except Exception as exc:  # noqa: BLE001 — withhold before it reaches pytest
        _reraise(f"could not connect to the test database {db_name}", exc, url)
    finally:
        engine.dispose()


@contextmanager
def _env_var(name: str, value: str) -> Iterator[None]:
    """Set an environment variable for the duration of the block.

    `monkeypatch` would be the obvious tool, but it is function-scoped and the
    throwaway database is created once per session.
    """
    __tracebackhide__ = True
    missing = object()
    previous: object = os.environ.get(name, missing)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is missing:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous  # type: ignore[arg-type]


@contextmanager
def throwaway_database(prefix: str = "sigma_test_") -> Iterator[URL]:
    """CREATE a uniquely-named database on the configured server, yield its URL,
    DROP it afterwards.

    ``prefix`` picks which of :data:`THROWAWAY_PREFIXES` the minted name carries,
    so a caller that wants its own namespace (``sigma_reconcile_test_``) gets one
    without reimplementing the create/verify/drop dance and losing the URL
    validation, the override stripping and the ``current_database()`` proof along
    with it. A trailing underscore is optional; an unknown prefix is refused,
    because the destructive guards only recognise these three.

    ``WITH (FORCE)`` on the drop terminates any connection a test left behind (a
    pooled engine, or a session aborted by a failing assert) so teardown cannot
    hang and leak the database.
    """
    __tracebackhide__ = True
    normalized_prefix = prefix if prefix.endswith("_") else f"{prefix}_"
    if normalized_prefix not in THROWAWAY_PREFIXES:
        raise PgFixtureError(
            f"throwaway_database() was asked for the prefix {prefix!r}, which is"
            f" not one of {', '.join(THROWAWAY_PREFIXES)}. The destructive guards"
            " only recognise those, so a database minted under any other name"
            " could never be truncated or dropped by this module."
        )
    admin_url = pg_url_from_env()
    assert admin_url is not None, f"{PG_URL_ENV} is not set"
    db_name = f"{normalized_prefix}{uuid.uuid4().hex[:8]}"
    target = throwaway_target(admin_url, db_name)

    # CREATE/DROP DATABASE cannot run inside a transaction block.
    admin_engine = engine_for(
        admin_url,
        "could not build a maintenance engine",
        isolation_level="AUTOCOMMIT",
    )
    try:
        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        except Exception as exc:  # noqa: BLE001 — withhold before it reaches pytest
            _reraise(f"could not create test database {db_name}", exc, admin_url)
        try:
            # Before anything is migrated or truncated: prove the target URL
            # really resolves to the database just created.
            verify_throwaway(target, db_name)
            yield target
        finally:
            # Teardown is a credential-bearing boundary too: a DROP that fails
            # raises out of the driver, and pytest prints teardown errors in
            # full. Withheld like everything else that touches the URL.
            try:
                with admin_engine.connect() as conn:
                    conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
            except Exception as exc:  # noqa: BLE001 — withhold before it reaches pytest
                _reraise(f"could not drop test database {db_name}", exc, admin_url)
    finally:
        admin_engine.dispose()


def migrate_to_head(url: URL) -> None:
    """Build the schema the way production does: ``alembic upgrade head``.

    The URL is handed over through ``SIGMA_DATABASE_URL`` rather than
    ``alembic.ini`` because that is the resolution path the app and CI use, and
    because an ambient value would otherwise redirect the run (env.py treats a
    programmatic URL plus a *different* env var as a configuration conflict).

    The target is re-verified here rather than trusted from the caller: this is
    the function that writes a schema, so it is where "which database is this,
    really?" has to be answered.
    """
    __tracebackhide__ = True
    assert url.database, "migrate_to_head needs a URL that names a database"
    verify_throwaway(url, url.database)
    with _env_var(APP_URL_ENV, url.render_as_string(hide_password=False)):
        try:
            alembic_command.upgrade(Config(ALEMBIC_INI), "head")
        except Exception as exc:  # noqa: BLE001 — withhold before it reaches pytest
            _reraise("alembic upgrade head failed", exc, url)


def make_engine(url: URL) -> Engine:
    __tracebackhide__ = True
    return engine_for(url, "could not build an engine for the test database")


#: The W6 TRUNCATE guards, by table. Named from `models` rather than spelled
#: here so a rename in the revision cannot leave this list quietly stale.
_TRUNCATE_GUARDS: dict[str, str] = {
    table: models.DOCUMENT_TRUNCATE_TRIGGER.format(table=table)
    for table in models.DOCUMENT_TABLES
}


def _truncate_guard_triggers(conn: Connection) -> tuple[tuple[str, str], ...]:
    """``((table, trigger), ...)`` for the W6 TRUNCATE guards present right now.

    The production triggers refuse ``TRUNCATE`` unconditionally, which is the
    point of them and is exactly what :func:`truncate_all` has to do between
    tests. ``ALTER TABLE ... DISABLE TRIGGER`` is transactional, so the two
    statements that bracket the ``TRUNCATE`` leave no window in which the guard
    is off for anyone else, and this is a test fixture besides — nothing in
    ``backend/app`` can reach it.

    "Present right now" rather than "always": a database at a revision before
    ``0007``, or one downgraded past it, has no such trigger and ``ALTER TABLE``
    would be a hard error on a name that does not exist. The dialect is checked
    first because this is the one PostgreSQL-only statement in the function, and
    ``test_db_hardening``'s probe drives :func:`truncate_all` against a SQLite
    engine wearing a PostgreSQL URL.
    """
    if conn.dialect.name != "postgresql":
        return ()
    rows = conn.execute(
        text(
            "SELECT c.relname, t.tgname FROM pg_trigger t"
            " JOIN pg_class c ON c.oid = t.tgrelid"
            " WHERE t.tgname = ANY(:names)"
        ),
        {"names": list(_TRUNCATE_GUARDS.values())},
    ).all()
    return tuple(
        (table, trigger)
        for table, trigger in rows
        if _TRUNCATE_GUARDS.get(table) == trigger
    )


def truncate_all(engine: Engine, expected_db_name: str) -> None:
    """Return the migrated database to its empty state between tests.

    One statement over every model table: ``RESTART IDENTITY`` resets the
    sequences so ids start at 1 for each test (matching the SQLite runs), and
    ``CASCADE`` makes the order of the table list irrelevant. Alembic's own
    ``alembic_version`` is not a model table and is deliberately left alone —
    truncating it would un-migrate the database.

    The server is asked which database it is before the statement runs, and the
    answer has to be ``expected_db_name`` exactly — the name this session minted —
    not merely something that starts with a fixture prefix. A ``TRUNCATE`` that
    landed on a developer's own database would be silent and irreversible.

    The four W6 document tables refuse ``TRUNCATE`` outright
    (``0007_delivery_documents``). That refusal is production's and stays
    unconditional, so this fixture — and only this fixture, inside the same
    transaction the identity check above already guards — switches those four
    triggers off and straight back on again: see :func:`_truncate_guard_triggers`.
    """
    __tracebackhide__ = True
    tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    try:
        with engine.begin() as conn:
            require_throwaway_database(conn, expected_db_name)
            guards = _truncate_guard_triggers(conn)
            for table, trigger in guards:
                conn.execute(text(f'ALTER TABLE "{table}" DISABLE TRIGGER "{trigger}"'))
            conn.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
            for table, trigger in guards:
                conn.execute(text(f'ALTER TABLE "{table}" ENABLE TRIGGER "{trigger}"'))
    except PgFixtureError:
        raise  # Preserve our own database-identity refusal, already safe to print.
    except Exception as exc:  # noqa: BLE001 — driver text can contain credentials
        _reraise("could not truncate the test database", exc, engine.url)
