# ADR 0002 — PostgreSQL + Alembic for platform, sessions and jobs

- **Status:** Proposed — **the legacy-attendance consolidation sub-decision is pending Leo**
- **Date:** 2026-12-25
- **Deciders:** Leo (owner, decides) · Jorvis (coordinator) · Leonardo (backend lane, author) ·
  Donatello (systems lane, schema and migrations) · Raphael (gate)
- **Product-truth:** Spec-only

## Context

The legacy app runs on SQLite with no migration tooling. `init_db()` calls
`Base.metadata.create_all` after two hand-rolled, idempotent SQLite table rebuilds — one to add the
`off_day` status to a CHECK constraint SQLite cannot `ALTER`, one to rescale report ratings from a
1–4 band to 0–100 (`backend/app/bootstrap.py:84-87`, `:13-45`, `:48-81`). The legacy
wishlist records this as high/P1 with a live `no such column: attendance_records.charged` error
already observed, and names Alembic as the fix (`WISHLIST.md:84-85`). The engine is built
from a SQLite-defaulted URL with a SQLite-only `check_same_thread` branch
(`backend/app/db.py:23-26`, `backend/app/config.py:11`).

The Nov 17 2026 platform plan specified **PostgreSQL for the new platform domain** — workspaces,
people, projects, milestones, tasks, scope, acceptance, sessions and background jobs — while
**retaining the existing SQLite attendance/history module** as a single writer behind an
authenticated compatibility adapter, explicitly not ported, with no transaction spanning both
databases (`docs/platform/ARCHITECTURE.md:11-13`). Verification was to run backend tests against a
disposable PostgreSQL (`docs/platform/VERIFICATION.md:7`).

The Dec 25 2026 council split on whether that two-database boundary should survive the rebuild.
Claude recommended consolidating legacy attendance into PostgreSQL; Codex recommended keeping the
SQLite adapter first. That split is unresolved and is Leo's call.

## Decision

1. **PostgreSQL is the database for the platform domain, server-side sessions and the job table.**
   Sessions in particular must be revocable server-side (ADR 0003), which needs a real store.
2. **Alembic is the only schema-change mechanism.** In W1 the baseline migration is authored from the
   current models and proven on synthetic sample data; W1 does not wait on a legacy DB copy.
   Because hand-rolled rebuilds have reshaped the live schema (`backend/app/bootstrap.py:13-81`),
   the baseline is then reconciled against a read-only snapshot of the live database as a separate
   step once the copy arrives (decision 9, W2). Any drift found there lands as a new migration. `create_all` is retired for the new stack.
3. **CI runs `alembic upgrade head` and `downgrade` against a disposable PostgreSQL instance** on
   every PR, alongside a synthetic seed. This repo is public, so seeds are synthetic only.
4. **Jobs live in a DB-backed job table** with leases, retries and de-duplication. No Redis unless a
   measured need appears.
5. **No migration runs against real data without Leo's explicit go-ahead** for that exact run.

### Open sub-decision for Leo (decision 2)

Where legacy attendance and history live:

- **Option A — consolidate into PostgreSQL (recommended; Claude's position).** One database, one
  migration tool, one transaction boundary, one backup and restore story. Cross-domain reads — a
  person profile joining attendance, reports, goals and project assignments — become ordinary
  queries. PostgreSQL also fixes constraint classes SQLite forced into table rebuilds, and removes
  the process-local import lock in favour of constraint-aware upserts, which matters because the
  dashboard-import path currently bypasses that lock and can collide on
  `uq_attendance_person_shift` (`WISHLIST.md:134-141`).
- **Option B — retain SQLite behind an authenticated adapter (the Nov plan; Codex's position).**
  Smaller blast radius, no attendance migration risk, legacy history provably untouched
  (`docs/platform/ARCHITECTURE.md:12-13`). Costs: two databases, two migration stories, no
  cross-database transaction, and every cross-domain read becomes application-level joining.

**Recommendation: Option A.** The rebuild already rewrites the attendance read path and the
importer, so the adapter's main benefit — not touching that code — is largely spent anyway, and
Option B leaves the known import-lock collision in place.

**This ADR does not decide it.** W2 is unplannable in detail until Leo does: Option A makes W2 a
migration wave, Option B makes it an adapter-boundary wave.

## Alternatives considered

- **Stay on SQLite for everything.** Rejected: no server-side session store worth the name, CHECK
  changes require table rebuilds (`backend/app/bootstrap.py:13-45`), and concurrent
  writers already collide today (`WISHLIST.md:134-141`).
- **Keep `create_all` and hand-write rebuild scripts, as legacy does.** Rejected: it is the exact
  defect the legacy wishlist raises at high/P1 (`WISHLIST.md:84-85`).
- **Another migration tool.** Not pursued: Alembic is the SQLAlchemy-native option, already named as
  the fix, and SQLAlchemy 2 stays (ADR 0001).
- **Redis for jobs and sessions.** Rejected as a default: one more runtime component for a
  single-worker workload. A DB-backed job table with leases is sufficient until measured otherwise.
- **Generate the Alembic baseline from models only.** Rejected: it would encode the models' idea of
  the schema, not the live one, and the drift is exactly what the rebuilds introduced.

## Consequences

**Positive**

- Schema changes become reviewable, reversible artifacts instead of boot-time side effects.
- Disposable-PostgreSQL CI catches migration defects before they reach any real data.
- Revocable sessions, idempotency records and optimistic version columns (ADR 0003) all get a store
  that supports them.

**Negative**

- PostgreSQL is new operational surface: it needs hosting, backups and a restore drill. Hosting and
  budget are **open decision 1** and the legacy Mac is offline.
- Reconciling the baseline against a live snapshot requires **access to a legacy DB copy** — **open
  decision 9**. Without it, W2 cannot rehearse, and no amount of synthetic data substitutes.
- Until the consolidation sub-decision lands, W2's deliverables are provisional.
- The legacy process keeps its SQLite engine path until cutover (ADR 0004), so both configurations
  must stay valid simultaneously.

## Follow-ups

- **Leo:** decide option A or B (decision 2), and grant access to a legacy DB copy (decision 9).
- W1 (Donatello): Alembic baseline + `upgrade`/`downgrade` on disposable PostgreSQL in CI; a test
  diffing the models against the baseline. The snapshot diff follows in W2.
- W1 (Donatello): job table with leases, retries and de-duplication.
- W2: reconciliation tooling — counts, checksums, ids/FKs/nulls/statuses, sampled rows — and a
  repeatable rehearsal.
- W9: measured migration rehearsal and restore drill; the real migration stops for Leo.
- Supersede this ADR with a follow-up once the sub-decision is answered. (Amended in W1 while still
  Proposed: the baseline source moved from the snapshot to the models, per Jorvis, Dec 25 2026.)
