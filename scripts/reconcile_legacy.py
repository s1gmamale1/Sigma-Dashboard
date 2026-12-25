#!/usr/bin/env python3
"""Read-only reconciliation of a legacy SQLite snapshot against a PostgreSQL target.

**Product-truth: Built — exercised on synthetic fixtures only. NOT rehearsed on a
real legacy database.** ADR 0002 decision 2 (consolidate vs. adapter) and decision 9
(access to a legacy DB copy) are both still pending Leo, so nothing here has ever
seen real attendance data. See `docs/runbooks/legacy-snapshot-reconciliation.md`.

This tool **only reads**. It builds no schema, imports nothing, writes nothing to
either database, and deliberately contains no load path — building one before
decision 2 lands would pick the answer by accident.

    python scripts/reconcile_legacy.py \
        --sqlite /srv/snapshots/dashboard-2026-12-25.db \
        --pg-url postgresql+psycopg://user@host:5432/sigma \
        --shift-tz Asia/Riyadh --sample-size 20 --json-out reconcile.json

Seven check categories, per domain table in ``Base.metadata``:

  1. ``row_counts``          — ``COUNT(*)`` on each side.
  2. ``primary_key_ids``     — exact set comparison (missing in PG / extra in PG).
  3. ``table_checksums``     — canonicalized per-row SHA-256, aggregated over
                               rows sorted by primary key; on mismatch the first
                               differing primary keys are listed.
  4. ``foreign_keys``        — dangling FK references, checked on *both* sides.
  5. ``null_counts``         — NULLs per column per table, both sides.
  6. ``value_distributions`` — value → count for every CHECK-constrained or
                               enum-like column, plus out-of-domain values.
  7. ``sampled_rows``        — a deterministic seeded sample compared field by
                               field, plus a dedicated overnight-shift pass that
                               pins the 18:00–03:00 boundary.

Timestamp comparison is the whole point of the shift timezone. Legacy SQLite has
no time zones: SQLAlchemy reads its ``DateTime(timezone=True)`` columns back as
**naive** datetimes holding local wall-clock time. PostgreSQL ``timestamptz``
reads back **aware** and normalized to UTC. So each side declares how to read a
naive value:

  * SQLite side  → naive means "local wall clock in ``--shift-tz``" (default
    ``Asia/Riyadh``); it is localized, then converted to UTC.
  * PostgreSQL side → naive means UTC. A real ``timestamptz`` is never naive, so
    this only matters when a SQLite fixture stands in for PostgreSQL in tests —
    which is exactly how the test suite runs without a server.

Both sides then canonicalize to UTC ISO-8601, so a naive-local value and an
aware-UTC value match **if and only if they denote the same instant**. A shift
with ``check_in_at = 2026-06-15 18:30`` and ``check_out_at = 2026-06-16 02:45``
in the snapshot matches ``2026-06-15T15:30:00+00:00`` /
``2026-06-15T23:45:00+00:00`` in PostgreSQL, while ``shift_date`` stays
``2026-06-15`` on both sides even though check-out crossed midnight.

Exit codes: ``0`` every check passed · ``1`` at least one discrepancy ·
``2`` the tool could not run (bad arguments, unusable URL, unopenable snapshot,
unreachable database). Credentials are never printed: URL problems are reported
by scheme and shape, never by echoing the URL.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ENV_VAR = "SIGMA_DATABASE_URL"

# What SQLAlchemy needs, and the spellings that get rewritten to it.
_PG_DRIVER = "postgresql+psycopg://"
_PG_ALIASES = ("postgresql://", "postgres://")  # plain + Heroku-style alias


def _scheme(url: str) -> str:
    return url.split("://", 1)[0].lower()


def _is_postgres(url: str) -> bool:
    scheme = _scheme(url)
    return scheme in ("postgres", "postgresql") or scheme.startswith("postgresql+")


def _normalize_pg_url(url: str) -> str:
    for prefix in _PG_ALIASES:
        if url.startswith(prefix):
            return _PG_DRIVER + url[len(prefix) :]
    return url


def _presanitize_env() -> None:
    """Steer a bare ``postgresql://`` in the environment to psycopg 3 *before* the
    app is imported.

    ``backend.app.db`` calls ``create_engine`` at import time from ``Settings``,
    and this repo pins psycopg 3, not psycopg2 — so importing the models with a
    bare ``postgresql://`` in ``SIGMA_DATABASE_URL`` (what CI service blocks and
    compose files hand out) raises ``ModuleNotFoundError: psycopg2`` during the
    import, before anything in ``main()`` could fix it up. Mirrors
    ``backend/migrations/env.py`` and ``scripts/seed_sample.py``.

    No connection is opened by this, and the URL is never printed. A bare
    ``postgresql://`` written into a local ``.env`` is normalized the same way,
    because ``Settings`` would read it during that same import.
    """
    url = os.environ.get(ENV_VAR)
    if url is None:
        try:  # python-dotenv is a hard dependency of pydantic-settings
            from dotenv import dotenv_values

            # cwd-relative on purpose: exactly the file `Settings` resolves.
            url = dotenv_values(".env").get(ENV_VAR)
        except Exception:  # pragma: no cover - dotenv absent or unreadable
            url = None
        if url is None:
            return
    if _is_postgres(url) and not url.startswith(_PG_DRIVER):
        os.environ[ENV_VAR] = _normalize_pg_url(url)


_presanitize_env()

# Imported after _presanitize_env() on purpose — see its docstring.
from sqlalchemy import Boolean, and_, create_engine, func, inspect, or_, select  # noqa: E402
from sqlalchemy.engine import Connection, Engine, make_url  # noqa: E402
from sqlalchemy.schema import Table  # noqa: E402

from backend.app.db import Base  # noqa: E402
from backend.app import models  # noqa: E402,F401  (importing it registers the tables)

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

#: The legacy app writes naive local timestamps; this is the clock they were
#: written on. NOTE: `backend/app/config.py` defaults `SIGMA_TIMEZONE` to
#: `Asia/Tashkent` (UTC+5), which is *not* this default (UTC+3) — if the legacy
#: host ran on the configured app timezone, pass `--shift-tz Asia/Tashkent`.
#: Getting this wrong is a whole-table checksum failure, not a silent one.
DEFAULT_SHIFT_TZ = "Asia/Riyadh"
DEFAULT_SAMPLE_SIZE = 20
DEFAULT_SAMPLE_SEED = 1337

#: Alembic bookkeeping, never a domain table (and not in `Base.metadata` anyway).
ALWAYS_EXCLUDED = ("alembic_version",)

#: Tables the new platform owns that legacy SQLite cannot have. `auth_sessions`
#: arrived with ADR 0003 server-side sessions in W1, long after the legacy app —
#: so its absence from a snapshot is expected, not a discrepancy. Skipped unless
#: `--include-auth-sessions` is passed; when included it is reconciled like any
#: other table, which means a snapshot without it fails loudly and on purpose.
PG_ONLY_TABLES = ("auth_sessions",)

#: Shift boundary from `attendance_policy` defaults (`models.py:70-71`):
#: 18:00 local start, 03:00 local end the next calendar day.
SHIFT_START_LOCAL = time(18, 0)
SHIFT_END_LOCAL = time(3, 0)

NULL_TOKEN = "\x00NULL"
_FIELD_SEP = "\x1f"
_MAX_LISTED = 20  # cap on ids/values echoed per finding

CHECK_NAMES = (
    "row_counts",
    "primary_key_ids",
    "table_checksums",
    "foreign_keys",
    "null_counts",
    "value_distributions",
    "sampled_rows",
)


@dataclass(frozen=True)
class Domain:
    """A declared value domain for a column.

    ``constraint`` names the DB-level CHECK that enforces it, or is ``None`` for
    an app-level convention (``feedback.grade_adjustment``'s -1/0/+1 band has no
    CHECK — see `models.py:214-215`). Both are reported, with the distinction
    kept visible so an operator knows whether a stray value was a constraint
    violation or just unexpected.
    """

    kind: str  # "enum" | "range"
    values: tuple[Any, ...] | None = None
    low: int | None = None
    high: int | None = None
    constraint: str | None = None

    def violates(self, value: Any) -> bool:
        if value is None:
            return False  # nullability is the null_counts check's job
        if self.kind == "enum":
            return value not in (self.values or ())
        return not (self.low <= value <= self.high)  # type: ignore[operator]

    def describe(self) -> str:
        if self.kind == "enum":
            return "one of " + ", ".join(repr(v) for v in (self.values or ()))
        return f"{self.low}–{self.high}"


#: CHECK-constrained and enum-like columns, read straight off `models.py`.
DOMAINS: dict[tuple[str, str], Domain] = {
    ("users", "role"): Domain("enum", models.USER_ROLES, constraint="ck_user_role"),
    ("attendance_records", "status"): Domain(
        "enum", models.ATTENDANCE_STATUSES, constraint="ck_attendance_status"
    ),
    ("attendance_records", "chase_state"): Domain(
        "enum", models.CHASE_STATES, constraint="ck_chase_state"
    ),
    ("goals", "status"): Domain("enum", models.GOAL_STATUSES, constraint="ck_goal_status"),
    ("goals", "progress_percent"): Domain("range", low=0, high=100, constraint="ck_goal_progress"),
    ("reports", "rating"): Domain("range", low=0, high=100, constraint="ck_report_rating"),
    ("sheet_sync_runs", "status"): Domain(
        "enum", models.SYNC_STATUSES, constraint="ck_sheet_sync_status"
    ),
    ("feedback", "grade_adjustment"): Domain("enum", (-1, 0, 1), constraint=None),
}

#: Low-cardinality columns with no declared domain. Their distributions are
#: compared between the two sides, but no value is ever "out of domain".
DISTRIBUTION_ONLY: tuple[tuple[str, str], ...] = (
    ("users", "active"),
    ("users", "must_change_password"),
    ("people", "active"),
    ("assignments", "active"),
    ("assignments", "source_topic"),
    ("project_topics", "active"),
    ("reports", "missing"),
    ("reports", "source_topic"),
    ("evaluations", "grade"),
    ("feedback", "source"),
    ("attendance_policy", "week_start"),
    ("attendance_policy", "currency"),
    ("sheet_sync_runs", "sync_type"),
)


# --------------------------------------------------------------------------- #
# Report model
# --------------------------------------------------------------------------- #


@dataclass
class CheckResult:
    """One check against one table. ``errors`` are cross-database discrepancies
    and fail the run; ``warnings`` are single-side observations (a legacy
    invariant that does not hold) and do not, because a faithful copy of odd data
    is still a faithful copy."""

    check: str
    table: str
    ok: bool
    info: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scope: str = ""

    @property
    def subject(self) -> str:
        return f"{self.table} [{self.scope}]" if self.scope else self.table

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "table": self.table,
            "scope": self.scope,
            "ok": self.ok,
            "info": self.info,
            "errors": self.errors,
            "warnings": self.warnings,
        }


@dataclass
class ReconcileReport:
    shift_tz: str
    sample_size: int
    sample_seed: int
    tables: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def failed(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.ok]

    @property
    def failed_check_names(self) -> set[str]:
        return {c.check for c in self.failed}

    def errors(self) -> list[str]:
        return [f"{c.check}/{c.subject}: {msg}" for c in self.failed for msg in c.errors]

    def warnings(self) -> list[str]:
        return [f"{c.check}/{c.subject}: {msg}" for c in self.checks for msg in c.warnings]

    def to_dict(self) -> dict[str, Any]:
        return {
            "product_truth": (
                "Built — tested on synthetic data only; NOT rehearsed on real legacy data"
            ),
            "ok": self.ok,
            "shift_tz": self.shift_tz,
            "sample_size": self.sample_size,
            "sample_seed": self.sample_seed,
            "tables": self.tables,
            "skipped_tables": self.skipped,
            "totals": {
                "checks": len(self.checks),
                "failed": len(self.failed),
                "warnings": sum(len(c.warnings) for c in self.checks),
            },
            "checks": [c.to_dict() for c in self.checks],
        }


# --------------------------------------------------------------------------- #
# Canonicalization
# --------------------------------------------------------------------------- #


def canonical(value: Any, naive_tz: tzinfo) -> str:
    """Render one column value as a side-independent string.

    The only interesting case is ``datetime``: a naive value is read as wall
    clock in ``naive_tz`` and an aware one is taken as-is, and both end up as UTC
    ISO-8601 with fixed-width microseconds. Booleans are normalized because
    SQLite stores 0/1 where PostgreSQL stores true/false.
    """
    if value is None:
        return NULL_TOKEN
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        aware = value.replace(tzinfo=naive_tz) if value.tzinfo is None else value
        utc = aware.astimezone(timezone.utc)
        return utc.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, Decimal)):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    return str(value)


def display(canon: str, limit: int = 120) -> str:
    """Human-readable form of a canonical value, for diff output."""
    if canon == NULL_TOKEN:
        return "NULL"
    return canon if len(canon) <= limit else canon[: limit - 1] + "…"


def _row_hash(row: Sequence[Any], naive_tz: tzinfo) -> str:
    joined = _FIELD_SEP.join(canonical(v, naive_tz) for v in row)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Sides and connections
# --------------------------------------------------------------------------- #


@dataclass
class Side:
    """One end of the comparison: a live connection plus how to read a naive
    datetime off it."""

    label: str
    conn: Connection
    naive_tz: tzinfo

    @property
    def dialect(self) -> str:
        return self.conn.dialect.name


@contextmanager
def readonly_connection(engine: Engine) -> Iterator[Connection]:
    """Open a connection that cannot write, and leave no transaction behind.

    PostgreSQL gets a read-only transaction; SQLite gets ``PRAGMA query_only``
    on top of whatever the URL already guarantees (the CLI opens snapshots with
    ``mode=ro``, which makes writes impossible at the file level). The pragma is
    reset on the way out because connections go back to a pool that a caller —
    a test fixture building the next scenario, say — will reuse for writes.
    """
    conn = engine.connect()
    dialect = conn.dialect.name
    try:
        if dialect == "postgresql":
            conn.execution_options(postgresql_readonly=True)
        elif dialect == "sqlite":
            conn.exec_driver_sql("PRAGMA query_only = 1")
        yield conn
    finally:
        if dialect == "sqlite":
            try:
                conn.exec_driver_sql("PRAGMA query_only = 0")
            except Exception:  # pragma: no cover - read-only file, nothing to undo
                pass
        conn.rollback()  # never commit, not even an empty read transaction
        conn.close()


def sqlite_readonly_url(path: str | os.PathLike[str]) -> str:
    """SQLAlchemy URL that opens ``path`` strictly read-only.

    ``mode=ro`` means SQLite will not create the file, will not create a journal
    or WAL sidecar, and fails any write attempt — which is what keeps the live
    ``:8001`` database safe even if someone points this at it by mistake.
    """
    return "sqlite+pysqlite:///file:" + quote(str(path)) + "?mode=ro&uri=true"


# --------------------------------------------------------------------------- #
# Table/column helpers
# --------------------------------------------------------------------------- #


def domain_tables() -> list[Table]:
    """Every domain table on ``Base.metadata``, alphabetically for a stable report.

    ``PG_ONLY_TABLES`` are included here and skipped (visibly, with a reason) by
    the run itself, so an operator reading the report always sees what was left
    out rather than having to know.
    """
    return [t for name, t in sorted(Base.metadata.tables.items()) if name not in ALWAYS_EXCLUDED]


def _pk_columns(table: Table) -> list[Any]:
    cols = list(table.primary_key.columns)
    if not cols:  # pragma: no cover - every model table has a PK
        raise ValueError(f"{table.name} has no primary key; cannot reconcile row identity")
    return cols


def _pk_positions(columns: Sequence[Any], pk_cols: Sequence[Any]) -> list[int]:
    """Positions of the PK columns in a row tuple, matched by name: ``==`` on a
    Column builds SQL instead of comparing, so ``list.index`` is not safe here."""
    names = [c.name for c in columns]
    return [names.index(c.name) for c in pk_cols]


def _pk_in_clause(table: Table, raw_pks: Iterable[tuple[Any, ...]]) -> Any:
    """``WHERE pk IN (...)`` that also works for a composite primary key."""
    pk_cols = _pk_columns(table)
    raw = list(raw_pks)
    if not raw:  # pragma: no cover - callers skip the query when there is nothing to fetch
        raise ValueError("no primary keys given")
    if len(pk_cols) == 1:
        return pk_cols[0].in_([values[0] for values in raw])
    return or_(*[and_(*[c == v for c, v in zip(pk_cols, values)]) for values in raw])


def _distribution_columns(table: Table) -> list[Any]:
    names = [col for (t, col) in DOMAINS if t == table.name]
    names += [col for (t, col) in DISTRIBUTION_ONLY if t == table.name]
    return [table.c[name] for name in names if name in table.c]


def _pick_sample(keys: Sequence[str], size: int, seed: int, salt: str) -> list[str]:
    """Deterministic sample: same ids + same seed → same selection, every run."""
    ordered = sorted(keys)
    if size <= 0 or len(ordered) <= size:
        return ordered
    rng = random.Random(f"{seed}:{salt}")
    return sorted(rng.sample(ordered, size))


# --------------------------------------------------------------------------- #
# The seven checks
# --------------------------------------------------------------------------- #


def _check_row_counts(table: Table, left: Side, right: Side) -> CheckResult:
    counts = {
        side.label: side.conn.execute(select(func.count()).select_from(table)).scalar_one()
        for side in (left, right)
    }
    ok = counts[left.label] == counts[right.label]
    errors = []
    if not ok:
        delta = counts[right.label] - counts[left.label]
        errors.append(
            f"row count differs: {left.label}={counts[left.label]}"
            f" {right.label}={counts[right.label]} ({delta:+d} in {right.label})"
        )
    return CheckResult("row_counts", table.name, ok, info=counts, errors=errors)


def _row_index(table: Table, side: Side) -> tuple[dict[str, tuple[Any, ...]], dict[str, str]]:
    """Read every row once: canonical PK → raw PK, and canonical PK → row hash.

    One 64-char hash per row is held in memory. The legacy database is a
    single-file SQLite dashboard, not a warehouse, so this is deliberate: it buys
    a checksum that can name *which* rows differ instead of only that they do.
    """
    pk_cols = _pk_columns(table)
    columns = list(table.columns)
    pk_positions = _pk_positions(columns, pk_cols)
    raw: dict[str, tuple[Any, ...]] = {}
    hashes: dict[str, str] = {}
    result = side.conn.execute(select(*columns).order_by(*pk_cols))
    for row in result:
        values = tuple(row)
        pk_raw = tuple(values[i] for i in pk_positions)
        key = _FIELD_SEP.join(canonical(v, side.naive_tz) for v in pk_raw)
        raw[key] = pk_raw
        hashes[key] = _row_hash(values, side.naive_tz)
    return raw, hashes


def _check_primary_keys(
    table: Table, left_keys: Iterable[str], right_keys: Iterable[str]
) -> CheckResult:
    left_set, right_set = set(left_keys), set(right_keys)
    missing = sorted(left_set - right_set)
    extra = sorted(right_set - left_set)
    errors = []
    if missing:
        errors.append(
            f"{len(missing)} id(s) present in the snapshot but missing in pg: "
            + ", ".join(display(k) for k in missing[:_MAX_LISTED])
            + (" …" if len(missing) > _MAX_LISTED else "")
        )
    if extra:
        errors.append(
            f"{len(extra)} id(s) present in pg but not in the snapshot: "
            + ", ".join(display(k) for k in extra[:_MAX_LISTED])
            + (" …" if len(extra) > _MAX_LISTED else "")
        )
    return CheckResult(
        "primary_key_ids",
        table.name,
        not errors,
        info={
            "sqlite_ids": len(left_set),
            "pg_ids": len(right_set),
            "missing_in_pg": missing[:_MAX_LISTED],
            "extra_in_pg": extra[:_MAX_LISTED],
        },
        errors=errors,
    )


def _check_checksum(
    table: Table, left_hashes: dict[str, str], right_hashes: dict[str, str]
) -> CheckResult:
    def aggregate(hashes: dict[str, str]) -> str:
        digest = hashlib.sha256()
        for key in sorted(hashes):
            digest.update(hashes[key].encode("ascii"))
            digest.update(b"\n")
        return digest.hexdigest()

    left_sum, right_sum = aggregate(left_hashes), aggregate(right_hashes)
    errors = []
    differing: list[str] = []
    if left_sum != right_sum:
        shared = sorted(set(left_hashes) & set(right_hashes))
        differing = [k for k in shared if left_hashes[k] != right_hashes[k]]
        detail = (
            f"{len(differing)} shared id(s) hash differently: "
            + ", ".join(display(k) for k in differing[:_MAX_LISTED])
            + (" …" if len(differing) > _MAX_LISTED else "")
            if differing
            else "the row sets themselves differ (see primary_key_ids)"
        )
        errors.append(f"table checksum differs; {detail}")
    return CheckResult(
        "table_checksums",
        table.name,
        not errors,
        info={
            "sqlite": left_sum,
            "pg": right_sum,
            "differing_ids": differing[:_MAX_LISTED],
        },
        errors=errors,
    )


def _check_foreign_keys(table: Table, left: Side, right: Side) -> CheckResult:
    """Dangling references, on both sides.

    Legacy SQLite runs with ``PRAGMA foreign_keys`` off by default, so it can and
    does hold orphans the PostgreSQL schema would refuse — finding them here,
    read-only, is cheaper than finding them mid-migration.
    """
    errors: list[str] = []
    info: dict[str, Any] = {}
    for constraint in sorted(table.foreign_key_constraints, key=lambda c: str(c.column_keys)):
        child_cols = [table.c[name] for name in constraint.column_keys]
        parent_cols = [element.column for element in constraint.elements]
        parent = parent_cols[0].table
        alias = parent.alias("_fk_parent")
        join_cond = and_(*[c == alias.c[p.name] for c, p in zip(child_cols, parent_cols)])
        pk_cols = _pk_columns(table)
        stmt = (
            select(*pk_cols, *child_cols)
            .select_from(table.outerjoin(alias, join_cond))
            .where(and_(*[c.is_not(None) for c in child_cols]))
            .where(alias.c[parent_cols[0].name].is_(None))
            .order_by(*pk_cols)
            .limit(_MAX_LISTED + 1)
        )
        label = f"{'+'.join(constraint.column_keys)} -> {parent.name}"
        for side in (left, right):
            rows = side.conn.execute(stmt).all()
            info[f"{side.label}:{label}"] = len(rows)
            if rows:
                shown = [
                    f"id={display(canonical(r[0], side.naive_tz))}"
                    f" {constraint.column_keys[0]}={display(canonical(r[len(pk_cols)], side.naive_tz))}"
                    for r in rows[:_MAX_LISTED]
                ]
                errors.append(
                    f"{side.label}: {len(rows)}{'+' if len(rows) > _MAX_LISTED else ''} dangling"
                    f" {label} reference(s): " + ", ".join(shown)
                )
    return CheckResult("foreign_keys", table.name, not errors, info=info, errors=errors)


def _check_null_counts(table: Table, left: Side, right: Side) -> CheckResult:
    """NULLs per column, counted by the database rather than by this process, so
    it is an independent witness to the checksum pass."""
    columns = list(table.columns)
    stmt = select(func.count(), *[func.count(col) for col in columns])

    per_side: dict[str, dict[str, int]] = {}
    for side in (left, right):
        row = side.conn.execute(stmt).one()
        total = row[0]
        per_side[side.label] = {
            col.name: total - row[i + 1] for i, col in enumerate(columns)
        }

    errors = []
    for col in columns:
        a, b = per_side[left.label][col.name], per_side[right.label][col.name]
        if a != b:
            errors.append(
                f"{col.name}: NULL count differs ({left.label}={a} {right.label}={b})"
            )
    return CheckResult("null_counts", table.name, not errors, info=per_side, errors=errors)


def _check_distributions(table: Table, left: Side, right: Side) -> CheckResult:
    errors: list[str] = []
    info: dict[str, Any] = {}
    for col in _distribution_columns(table):
        domain = DOMAINS.get((table.name, col.name))
        per_side: dict[str, dict[str, int]] = {}
        for side in (left, right):
            rows = side.conn.execute(
                select(col, func.count()).group_by(col).order_by(col)
            ).all()
            dist: dict[str, int] = {}
            for value, count in rows:
                # SQLite hands booleans back as 0/1 even through a Boolean
                # column when the value was written as an int; normalize first.
                if isinstance(col.type, Boolean) and value is not None:
                    value = bool(value)
                dist[display(canonical(value, side.naive_tz))] = count
                if domain is not None and domain.violates(value):
                    constraint = (
                        f"CHECK {domain.constraint}"
                        if domain.constraint
                        else "app-level domain (no DB CHECK)"
                    )
                    errors.append(
                        f"{col.name}: {side.label} holds {count} row(s) with out-of-domain"
                        f" value {display(canonical(value, side.naive_tz))}"
                        f" — expected {domain.describe()} [{constraint}]"
                    )
            per_side[side.label] = dist
        info[col.name] = per_side
        left_dist, right_dist = per_side[left.label], per_side[right.label]
        if left_dist != right_dist:
            diffs = [
                f"{value}: {left.label}={left_dist.get(value, 0)}"
                f" {right.label}={right_dist.get(value, 0)}"
                for value in sorted(set(left_dist) | set(right_dist))
                if left_dist.get(value, 0) != right_dist.get(value, 0)
            ]
            errors.append(f"{col.name}: distribution differs — " + "; ".join(diffs))
    return CheckResult("value_distributions", table.name, not errors, info=info, errors=errors)


def _fetch_rows(
    table: Table, side: Side, raw_pks: Sequence[tuple[Any, ...]]
) -> dict[str, dict[str, str]]:
    """Canonical field values for the named rows, keyed by canonical PK."""
    if not raw_pks:
        return {}
    columns = list(table.columns)
    pk_cols = _pk_columns(table)
    pk_positions = _pk_positions(columns, pk_cols)
    stmt = select(*columns).where(_pk_in_clause(table, raw_pks)).order_by(*pk_cols)
    out: dict[str, dict[str, str]] = {}
    for row in side.conn.execute(stmt):
        values = tuple(row)
        key = _FIELD_SEP.join(canonical(values[i], side.naive_tz) for i in pk_positions)
        out[key] = {
            col.name: canonical(values[i], side.naive_tz) for i, col in enumerate(columns)
        }
    return out


def _diff_rows(
    left_rows: dict[str, dict[str, str]],
    right_rows: dict[str, dict[str, str]],
    left_label: str,
    right_label: str,
) -> list[str]:
    errors: list[str] = []
    for key in sorted(set(left_rows) | set(right_rows)):
        a, b = left_rows.get(key), right_rows.get(key)
        if a is None or b is None:
            missing_from = right_label if b is None else left_label
            errors.append(f"id={display(key)}: sampled row absent from {missing_from}")
            continue
        for column in sorted(set(a) | set(b)):
            if a.get(column, NULL_TOKEN) != b.get(column, NULL_TOKEN):
                errors.append(
                    f"id={display(key)} {column}: {left_label}={display(a.get(column, NULL_TOKEN))}"
                    f" {right_label}={display(b.get(column, NULL_TOKEN))}"
                )
    return errors


def _check_sampled_rows(
    table: Table,
    left: Side,
    right: Side,
    left_raw: dict[str, tuple[Any, ...]],
    right_raw: dict[str, tuple[Any, ...]],
    sample_size: int,
    sample_seed: int,
) -> CheckResult:
    shared = sorted(set(left_raw) & set(right_raw))
    keys = _pick_sample(shared, sample_size, sample_seed, table.name)
    left_rows = _fetch_rows(table, left, [left_raw[k] for k in keys])
    right_rows = _fetch_rows(table, right, [right_raw[k] for k in keys])
    errors = _diff_rows(left_rows, right_rows, left.label, right.label)
    return CheckResult(
        "sampled_rows",
        table.name,
        not errors,
        info={"sampled": len(keys), "available": len(shared), "ids": [display(k) for k in keys]},
        errors=errors,
    )


def _check_overnight_shifts(
    table: Table,
    left: Side,
    right: Side,
    left_raw: dict[str, tuple[Any, ...]],
    right_raw: dict[str, tuple[Any, ...]],
    sample_size: int,
    sample_seed: int,
) -> CheckResult:
    """The 18:00–03:00 boundary, verified on the rows that actually cross it.

    Overnight rows are identified on the snapshot side, where the timestamps are
    naive local wall clock: check-in at or after 18:00 local, check-out at or
    before 03:00 local on the following calendar day. For each one this asserts
    that both sides denote the same UTC instants and carry the same
    ``shift_date``.

    Two single-side invariants are reported as **warnings**, not failures:
    ``shift_date`` equal to the local check-in date, and check-out landing on the
    next calendar day. A snapshot that violates them is a legacy data question;
    copying it faithfully is still a correct copy, and this tool only decides
    whether the copy matches.
    """
    pk_cols = _pk_columns(table)
    check_in, check_out, shift_date = (
        table.c["check_in_at"],
        table.c["check_out_at"],
        table.c["shift_date"],
    )
    stmt = (
        select(*pk_cols, shift_date, check_in, check_out)
        .where(check_in.is_not(None), check_out.is_not(None))
        .order_by(*pk_cols)
    )

    candidates: list[tuple[str, date, datetime, datetime]] = []
    for row in left.conn.execute(stmt):
        pk_raw = tuple(row[: len(pk_cols)])
        key = _FIELD_SEP.join(canonical(v, left.naive_tz) for v in pk_raw)
        row_date, raw_in, raw_out = row[len(pk_cols)], row[len(pk_cols) + 1], row[len(pk_cols) + 2]
        local_in = raw_in.astimezone(left.naive_tz) if raw_in.tzinfo else raw_in
        local_out = raw_out.astimezone(left.naive_tz) if raw_out.tzinfo else raw_out
        if local_in.time() >= SHIFT_START_LOCAL and local_out.time() <= SHIFT_END_LOCAL:
            candidates.append((key, row_date, local_in, local_out))

    by_key = {key: (d, i, o) for key, d, i, o in candidates}
    keys = _pick_sample(sorted(by_key), sample_size, sample_seed, f"{table.name}:overnight")

    errors: list[str] = []
    warnings: list[str] = []
    missing = [k for k in keys if k not in right_raw]
    for key in missing:
        errors.append(f"id={display(key)}: overnight shift row missing from {right.label}")

    present = [k for k in keys if k in right_raw]
    left_rows = _fetch_rows(table, left, [left_raw[k] for k in present])
    right_rows = _fetch_rows(table, right, [right_raw[k] for k in present])
    for key in present:
        a, b = left_rows[key], right_rows[key]
        for column in ("check_in_at", "check_out_at", "shift_date"):
            if a[column] != b[column]:
                errors.append(
                    f"id={display(key)} {column}: {left.label}={display(a[column])}"
                    f" {right.label}={display(b[column])}"
                    + (
                        f" — overnight shift instants disagree; is --shift-tz"
                        f" {left.naive_tz} right?"
                        if column != "shift_date"
                        else " — shift_date must stay the shift's start date"
                    )
                )
        row_date, local_in, local_out = by_key[key]
        if row_date != local_in.date():
            warnings.append(
                f"id={display(key)}: shift_date {row_date} is not the local check-in date"
                f" {local_in.date()} (both sides agree; legacy data question)"
            )
        if local_out.date() != local_in.date() + timedelta(days=1):
            warnings.append(
                f"id={display(key)}: check-out {local_out.date()} is not the day after"
                f" check-in {local_in.date()}"
            )
    return CheckResult(
        "sampled_rows",
        table.name,
        not errors,
        info={
            "overnight_rows_found": len(candidates),
            "overnight_rows_compared": len(present),
            "shift_window_local": f"{SHIFT_START_LOCAL:%H:%M}-{SHIFT_END_LOCAL:%H:%M}",
            "ids": [display(k) for k in keys],
        },
        errors=errors,
        warnings=warnings,
        scope="overnight_shifts",
    )


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def reconcile_databases(
    sqlite_engine: Engine,
    pg_engine: Engine,
    *,
    shift_tz: str = DEFAULT_SHIFT_TZ,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    sample_seed: int = DEFAULT_SAMPLE_SEED,
    include_auth_sessions: bool = False,
) -> ReconcileReport:
    """Compare two databases and return the report. Neither is modified.

    ``sqlite_engine`` is the side whose naive datetimes mean local wall clock in
    ``shift_tz``; ``pg_engine`` is the side whose naive datetimes mean UTC. A
    real PostgreSQL ``timestamptz`` always reads back aware, so the second rule
    only ever applies to a SQLite stand-in — which is how the test suite compares
    SQLite against SQLite without a PostgreSQL server.
    """
    tz = ZoneInfo(shift_tz)  # raises for an unknown zone; the CLI maps that to exit 2
    report = ReconcileReport(shift_tz=shift_tz, sample_size=sample_size, sample_seed=sample_seed)

    with readonly_connection(sqlite_engine) as left_conn, readonly_connection(
        pg_engine
    ) as right_conn:
        left = Side("sqlite", left_conn, tz)
        right = Side("pg", right_conn, timezone.utc)
        left_present = set(inspect(left_conn).get_table_names())
        right_present = set(inspect(right_conn).get_table_names())

        for table in domain_tables():
            if table.name in PG_ONLY_TABLES and not include_auth_sessions:
                report.skipped[table.name] = (
                    "pg only by design: an ADR 0003 platform table, newer than the legacy"
                    " app, so a legacy snapshot cannot have it. Pass"
                    " --include-auth-sessions to demand it on both sides."
                )
                continue
            absent = [
                side.label
                for side, present in ((left, left_present), (right, right_present))
                if table.name not in present
            ]
            if absent:
                report.skipped[table.name] = f"table missing on: {', '.join(absent)}"
                report.checks.append(
                    CheckResult(
                        "row_counts",
                        table.name,
                        False,
                        errors=[f"table is missing on: {', '.join(absent)}"],
                    )
                )
                continue

            report.tables.append(table.name)
            try:
                report.checks.append(_check_row_counts(table, left, right))
                left_raw, left_hashes = _row_index(table, left)
                right_raw, right_hashes = _row_index(table, right)
                report.checks.append(_check_primary_keys(table, left_hashes, right_hashes))
                report.checks.append(_check_checksum(table, left_hashes, right_hashes))
                report.checks.append(_check_foreign_keys(table, left, right))
                report.checks.append(_check_null_counts(table, left, right))
                report.checks.append(_check_distributions(table, left, right))
                report.checks.append(
                    _check_sampled_rows(
                        table, left, right, left_raw, right_raw, sample_size, sample_seed
                    )
                )
                if table.name == "attendance_records":
                    report.checks.append(
                        _check_overnight_shifts(
                            table, left, right, left_raw, right_raw, sample_size, sample_seed
                        )
                    )
            except Exception as exc:  # noqa: BLE001 - one bad table must not hide the rest
                report.checks.append(
                    CheckResult(
                        "row_counts",
                        table.name,
                        False,
                        errors=[f"check aborted: {type(exc).__name__}: {exc}"],
                    )
                )
    return report


def render(report: ReconcileReport) -> str:
    lines = [
        "sigma legacy reconciliation — SQLite snapshot (read-only) vs PostgreSQL target",
        "Built — synthetic-fixture tested only; NOT rehearsed on real legacy data.",
        f"shift timezone : {report.shift_tz} (naive snapshot datetimes localized here, then UTC)",
        f"sample         : {report.sample_size} row(s) per table, seed {report.sample_seed}",
        f"tables checked : {len(report.tables)}",
    ]
    for name, reason in sorted(report.skipped.items()):
        lines.append(f"skipped        : {name} — {reason}")
    for name in CHECK_NAMES:
        results = [c for c in report.checks if c.check == name]
        if not results:
            continue
        failed = [c for c in results if not c.ok]
        lines.append("")
        lines.append(f"[{'FAIL' if failed else 'PASS'}] {name} ({len(results)} checked)")
        for check in results:
            if check.ok:
                continue
            lines.append(f"  FAIL {check.subject}")
            for message in check.errors:
                lines.append(f"       - {message}")
    warnings = report.warnings()
    if warnings:
        lines.append("")
        lines.append(f"warnings ({len(warnings)}) — single-side observations, not discrepancies:")
        lines.extend(f"  ! {w}" for w in warnings)
    lines.append("")
    lines.append(
        f"RESULT: {'PASS' if report.ok else 'FAIL'} — "
        f"{len(report.failed)} of {len(report.checks)} checks failed"
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


class CliError(Exception):
    """A message that is safe to print: it never carries a URL."""


def _fail(message: str) -> None:
    raise CliError(message)


def resolve_pg_url(raw: str | None) -> str:
    """Validate and normalize the PostgreSQL target.

    Nothing derived from the URL is ever echoed: a bad URL is described by its
    scheme and shape only, because the value may carry a password. ``make_url``
    puts the whole URL in its own exception message, so that message is swallowed
    deliberately.
    """
    url = raw or os.environ.get(ENV_VAR)
    if not url:
        _fail(
            f"no PostgreSQL target: pass --pg-url or set {ENV_VAR}. There is no default"
            " and the app's sqlite fallback is never reconciled against."
        )
    assert url is not None
    if "://" not in url:
        _fail("--pg-url is not a database URL (no scheme); value withheld.")
    if not _is_postgres(url):
        _fail(
            f"--pg-url must be a PostgreSQL URL (postgresql://, postgresql+psycopg:// or"
            f" postgres://), not {_scheme(url)}://; value withheld."
        )
    normalized = _normalize_pg_url(url)
    try:
        parsed = make_url(normalized)
    except Exception:  # noqa: BLE001 - the exception text contains the URL
        _fail("--pg-url could not be parsed as a database URL; value withheld.")
    if not parsed.database:  # type: ignore[possibly-undefined]
        _fail("--pg-url names no database (expected postgresql://host/<dbname>); value withheld.")
    return normalized


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reconcile_legacy.py",
        description=(
            "Read-only reconciliation of a legacy SQLite snapshot against a PostgreSQL"
            " target. Reads only: it never writes to, imports into or migrates either"
            " database."
        ),
    )
    parser.add_argument("--sqlite", required=True, help="path to the SQLite snapshot (opened mode=ro)")
    parser.add_argument("--pg-url", default=None, help=f"PostgreSQL URL; defaults to ${ENV_VAR}")
    parser.add_argument("--shift-tz", default=DEFAULT_SHIFT_TZ, help=f"default {DEFAULT_SHIFT_TZ}")
    parser.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE_SIZE)
    parser.add_argument("--sample-seed", type=int, default=DEFAULT_SAMPLE_SEED)
    parser.add_argument("--json-out", default=None, help="write the structured report here")
    parser.add_argument(
        "--include-auth-sessions",
        action="store_true",
        help="reconcile auth_sessions too (skipped by default: PG-only platform table)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    sqlite_engine: Engine | None = None
    pg_engine: Engine | None = None
    try:
        snapshot = Path(args.sqlite)
        if not snapshot.is_file():
            _fail(f"--sqlite snapshot not found: {snapshot}")
        pg_url = resolve_pg_url(args.pg_url)
        try:
            ZoneInfo(args.shift_tz)
        except Exception:  # noqa: BLE001
            _fail(f"--shift-tz is not a known IANA time zone: {args.shift_tz!r}")
        if args.sample_size < 0:
            _fail("--sample-size must be >= 0")

        sqlite_engine = create_engine(sqlite_readonly_url(snapshot))
        pg_engine = create_engine(pg_url)
        try:
            report = reconcile_databases(
                sqlite_engine,
                pg_engine,
                shift_tz=args.shift_tz,
                sample_size=args.sample_size,
                sample_seed=args.sample_seed,
                include_auth_sessions=args.include_auth_sessions,
            )
        except Exception as exc:  # noqa: BLE001
            # Connection and snapshot failures land here. SQLAlchemy puts the URL
            # in some of these messages, so only the exception *type* is shown.
            _fail(
                f"could not reconcile: {type(exc).__name__} while connecting or reading."
                " Check that the snapshot is a readable SQLite file and the PostgreSQL"
                " target is reachable and migrated. Details withheld (may contain a URL)."
            )
    except CliError as exc:
        print(f"reconcile_legacy: {exc}", file=sys.stderr)
        return 2
    finally:
        if sqlite_engine is not None:
            sqlite_engine.dispose()
        if pg_engine is not None:
            pg_engine.dispose()

    print(render(report))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
        print(f"\nJSON report written to {args.json_out}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
