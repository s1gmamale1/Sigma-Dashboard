# W2 — Legacy data: Decision 2 options side by side

- **Status:** Pending **decision 2** (storage: consolidate vs adapter) and **decision 9** (access to a
  legacy DB copy). Neither option starts until Leo picks (`ROADMAP.md:858`, `:865`).
- **Date:** 2026-12-25
- **Product-truth:** **Spec-only.** Nothing in this document is built. No migration, transform,
  adapter or reconciliation script exists yet; no legacy data has been read.
- **Owners:** Leonardo — `/api/v1` contract, envelope compatibility, Viper ingest, writer
  ownership · Donatello — snapshot, transform, Alembic revisions, reconciliation tooling ·
  Raphael — gate (reconciliation verdict, contract corpus, E2E).
- **Decides:** Leo. This document does not pick an option; it makes both buildable on day 1.
- **Authority:** ADR 0002 (PostgreSQL + Alembic, open sub-decision) · ADR 0004 (legacy untouched
  until cutover) · ADR 0003 (sessions, CSRF) · `ROADMAP.md:195-275` (W2 block).

> Citations to `docs/platform/ARCHITECTURE.md` are **second-hand**: that file is not present in this
> repo. It is quoted here only as ADR 0002 and ADR 0004 quote it (`docs/adr/0002-postgresql-alembic.md:20-25`,
> `:57-60`). Treat its line references as unverified in this worktree.

---

## 1. What "legacy attendance & team data" actually is

Everything below is read from the current repo. No field or table is invented; if it is not in this
list, it does not exist today.

The Alembic baseline (`backend/migrations/versions/0001_baseline.py`, revision `0001_baseline`,
`down_revision = None`) declares exactly the 16 tables `backend/app/models.py` declares, in FK
dependency order:

| Table | Model | Notes that matter to the transform |
|---|---|---|
| `people` | `Person` (`models.py:53-63`) | `slug` unique+indexed; `sort_order`; `active`. The roster identity key. |
| `project_topics` | `ProjectTopic` (`models.py:161-166`) | PK is the **string** `topic_id`, not an int. |
| `users` | `User` (`models.py:16-31`) | Login accounts, `ck_user_role` over `USER_ROLES`. **Distinct from `people`** — a `Person` never logs in (`models.py:17-18`). |
| `auth_sessions` | `AuthSession` (`models.py:34-50`) | **New in W1 (ADR 0003), not legacy data.** Nothing to migrate; hashes only. |
| `attendance_policy` | `AttendancePolicy` (`models.py:66-76`) | `shift_start_local` / `shift_end_local` are `String(5)`, defaults `"18:00"` / `"03:00"`; `grace_minutes` 15; `week_start` `"monday"`; `charge_amount_uzs`; `currency` `"UZS"`. |
| `audit_logs` | `AuditLog` (`models.py:230-238`) | `detail_json` is `Text`, default `"{}"`. |
| `sheet_sync_runs` | `SheetSyncRun` (`models.py:218-227`) | `ck_sheet_sync_status` over `SYNC_STATUSES` = `("success","failed")`. Model default `sync_type="attendance"`, but the importer writes `"attendance_import"` (`attendance_sheet.py:259-260`) — the transform must not assume one value. |
| `attendance_records` | `AttendanceRecord` (`models.py:79-97`) | `uq_attendance_person_shift (person_id, shift_date)`, `ck_attendance_status`, `ck_chase_state`. `check_in_at`/`check_out_at` are `DateTime(timezone=True)`, nullable. |
| `reports` | `Report` (`models.py:100-116`) | `uq_report_person_date`, `ck_report_rating` = `rating is null or (rating >= 0 and rating <= 100)`. |
| `assignments` | `Assignment` (`models.py:119-127`) | `source_topic` is a plain `String(80)`, **not** an FK to `project_topics`. |
| `evaluations` | `Evaluation` (`models.py:189-203`) | `uq_eval_person_period (person_id, period_start, period_end)`; `what`/`how`/`why` default `""`. |
| `feedback` | `Feedback` (`models.py:206-215`) | `grade_adjustment` is a −1/0/+1 band (`models.py:214-215`). |
| `goals` | `Goal` (`models.py:130-148`) | `ck_goal_status`, `ck_goal_progress` 0–100; `topic_id` FKs `project_topics.topic_id`. |
| `goal_logs` | `GoalLog` (`models.py:151-158`) | `cascade="all, delete-orphan"` from `Goal`. |
| `project_conditions` | `ProjectCondition` (`models.py:169-178`) | `topic_id` carries an **unnamed** UNIQUE (PostgreSQL names it `project_conditions_topic_id_key`); `open_items_json` is `Text` — legacy rows store `["str", ...]` and are coerced on read (`models.py:176-178`). |
| `project_logs` | `ProjectLog` (`models.py:181-186`) | `topic_id` FKs `project_topics.topic_id`. |

Status vocabularies live in one place and the CHECK constraints interpolate them, so a transform that
widens a vocabulary must land as a migration, not a data edit: `ATTENDANCE_STATUSES`, `CHASE_STATES`,
`GOAL_STATUSES`, `SYNC_STATUSES`, `USER_ROLES` (`models.py:9-13`).

**Not yet in the baseline** (verified: no `create_table` for either): the `people ↔ users` linking
table that W2 owes (`ROADMAP.md:215`), and the DB-backed job table from ADR 0002 decision 4. Both are
new Alembic revisions under either option.

Timestamp posture as of W1: `TimestampMixin.created_at/updated_at` are `DateTime(timezone=True)`
(`backend/app/db.py:19-20`), made aware in W1 on Leo's call, so the PostgreSQL baseline ships with no
naive timestamp columns (`0001_baseline.py:18-22`). `utc_now()` returns aware UTC (`db.py:14-15`).

---

## 2. Side-by-side comparison

**Option A (Recommended)** — move legacy attendance & team data into PostgreSQL 17.
**Option B** — keep legacy attendance in SQLite behind a read/write adapter.

| Dimension | Option A — consolidate into PostgreSQL 17 | Option B — SQLite behind a read/write adapter |
|---|---|---|
| **Storage & schema** | One database. All 16 tables live in the Alembic tree; `0001_baseline` already describes them, so attendance/team tables need **no new DDL** — only data. Alembic is the single schema-change mechanism (ADR 0002 decision 2) and `create_all` is retired for the new stack. Constraint classes SQLite forced into table rebuilds (`bootstrap.py:13-52`, `:55-94`) become ordinary `ALTER`. | Two databases, two schema stories. The platform domain + `auth_sessions` stay on PostgreSQL/Alembic; `attendance_records`, `attendance_policy`, `people`, `reports`, `sheet_sync_runs` (and whatever else the boundary keeps) stay on SQLite with **no migration tooling** — the same gap WISHLIST raises at high/P1 (`WISHLIST.md:84-85`). The duplicate table definitions in `0001_baseline` must be either dropped from the PostgreSQL side or deliberately left unused, and that choice becomes a standing source of drift. |
| **Writer ownership (the 5 legacy writers, ADR 0004:20-30)** | All five land on one database, so the import-lock collision is fixed by the storage: (1) the in-process sheet importer loop (`main.py:36-57`), (2) the dual-auth on-demand import `POST /attendance/import-sheet` (`routes.py:895-906`, `auth.require_edit_or_viper:200` — ADR 0004's `auth.py:135-158` is stale after the W1 allowlist), (3) the `/viper/*` upserts (`routes.py:743-817` + `:503`, `:549`), (4) `POST /google-sheet/import` (`routes.py:869-880`), (5) `PATCH /attendance/{record_id}/chase-state` (`routes.py:383-402`) all become **constraint-aware upserts** on `uq_attendance_person_shift` instead of relying on a process-local `threading.Lock` (`attendance_sheet.py:227-234`) that writer (4) bypasses entirely (`WISHLIST.md:134-141`). | The collision class survives. A process-local lock cannot serialize writers in two processes, so the adapter must become the single writer for all five paths and serialize them itself — i.e. the lock moves into the adapter and every write path must be routed through it, including (4), which today reaches `upsert_attendance` via `google_sheets._import_attendance_rows:299-323` without the lock. SQLite's single-writer/`database is locked` behaviour becomes a contended production surface rather than a quirk. |
| **Viper ingest path** | Unchanged contract, new store. Six `/api/v1/viper/*` endpoints (`attendance`, `report`, `goal`, `project-condition`, `evaluation`, `feedback` — `routes.py:743`, `:763`, `:782`, `:802`, `:503`, `:549`) plus dual-auth `POST /api/v1/attendance/import-sheet` keep the `{data, meta, error}` envelope (`main.py:116-123`) byte-for-byte. Idempotency keys are unchanged: `(person, shift_date)` and `(person, report_date)` enforced by `uq_attendance_person_shift` / `uq_report_person_date`. The select-then-insert in `upsert_attendance` (`services.py:120-128`) can become a real `ON CONFLICT … DO UPDATE`. | Same endpoints, same envelope — but each write crosses the adapter boundary. `upsert_attendance` must run on the SQLite session while a Viper call that also touches platform rows (e.g. a future `people ↔ users` link) spans two sessions with **no cross-database transaction**, so partial-write recovery becomes application logic. `X-Viper-Token` allowlisting is unchanged (ADR 0003 decisions 8–9); the adapter adds its own authenticated hop, per the Nov plan's "authenticated compatibility adapter". |
| **Overnight shift / timezone (18:00→03:00)** | Transform once, with the rule written down and tested. The facts: the policy stores wall-clock **strings** `"18:00"`/`"03:00"` (`models.py:70-71`), the performance math hard-codes `time(18,0)`/`time(3,0)` and derives `_SHIFT_CROSSES_MIDNIGHT` from them (`services.py:435-439`), `shift_start_datetime` localizes to `ZoneInfo(settings.timezone)` = `Asia/Tashkent` (`services.py:82-85`, `config.py:11`), the HR-sheet importer builds aware datetimes and adds a day when `check_out < check_in` (`attendance_sheet.py:193-196`), and the performance path strips tzinfo via `_naive()` to keep wall-clock arithmetic safe against either shape (`services.py:442-444`, `:527-546`). On PostgreSQL every column is `timestamptz`, so everything *stored* is normalized to a single instant — but **`timestamptz` does not reject a naive value**: PostgreSQL accepts timezone-less input and resolves it against the connection's `TimeZone` session setting (`SHOW TimeZone`), then stores the result silently. The column type is not the enforcement point, so **explicit application-level validation/localization is still required** — reject naive input at the boundary, or localize it to `Asia/Tashkent` deliberately — and must be tested, since a different session `TimeZone` would otherwise shift every naive row by hours with no error at all. With that validation written once at the import boundary, the known crash (naive sheet cell → `calculate_attendance_status` subtracting an aware start, `google_sheets.py:274-281` → `services.py:107`, 500 on `POST /google-sheet/import`, `WISHLIST.md:199-207`) becomes a **transform test case with one correct answer**: localize to `Asia/Tashkent`, keep the row's explicit `shift_date`, and advance only an overnight check-out into the next calendar day (§3 step 5). | The same transform work still has to happen — it just happens **twice**, at every adapter read and write, forever. SQLite keeps returning naive datetimes (`platform/sessions.py:35-36` documents exactly this for the session table), so the adapter owns localization on the way out and de-localization on the way in, and `_naive()`-style defensive stripping stays load-bearing in the new stack. Shift-day attribution for overnight rows is enforced by adapter code on every read and write rather than once by a tested transform at a single boundary, so a bug there is a silent data error. |
| **Reconciliation & rollback** | Reconciliation is a one-time, repeatable event with a definition of done: counts, checksums, ids/FKs/nulls/status vocabularies and sampled rows per table (`ROADMAP.md:235-238`, `:270-273`), rehearsed on a copy and repeated from a fresh snapshot. Rollback is "legacy is unmodified and was never written to" (ADR 0004 decisions 1, 3) until the W9 switch — note that *serving* on :8001 is a further condition, not a given: the legacy Mac host is offline, so legacy is an executable fallback only once hosting is restored (**open decision 1**, ADR 0004:49-55, `:100-103`). After the switch the runbook states the disposition of post-switch writes (ADR 0004 decision 5). One backup/restore story, one restore drill. | Nothing to reconcile at the start — that is the real benefit. The cost is that reconciliation never ends: two stores with no shared transaction must be checked continuously, and "legacy history provably untouched" (ADR 0002:57-60) is only true while the adapter is read-only. **Note the tension:** ADR 0004 decision 3 says nothing in the new stack writes to the legacy database at any point before cutover, so the **write half of a read/write adapter cannot be exercised against the live legacy DB before the cutover window**. Under Option B the adapter runs read-only until cutover and its write path is proven only against copies — which makes the first real write the cutover itself unless Leo explicitly rules otherwise. |
| **Operational complexity** | One engine to host, back up and restore-drill — but PostgreSQL is **new** operational surface, and hosting + budget are **open decision 1** with the legacy Mac offline (ADR 0002 consequences, ADR 0004:117-119). `backend/app/db.py:23-26` already branches `check_same_thread` on a SQLite URL, so both URLs stay valid side by side; the legacy process keeps its SQLite path until cutover either way (ADR 0004 decision 1). | Two engines, two credential sets, two backup/restore procedures, and a second session factory: `db.py:23-26` builds exactly one engine from one URL at import time, so the adapter needs its own engine/sessionmaker and an explicit rule that no SQLAlchemy session ever spans both. Hosting (decision 1) is still required for PostgreSQL, so Option B does not avoid that cost — it adds SQLite operations on top. |
| **Cutover impact** | W2 is a **migration wave** (ADR 0002:66-67). The migration is rehearsed in W2 on a copy and measured in W9; the real run stops for Leo (ADR 0002 decision 5, ADR 0004 decision 6). At the switch the quiesce order covers all five writers, then exactly one writer remains (ADR 0004 decision 4). Cutover is one coordinated event, already the plan of record. | W2 is an **adapter-boundary wave** (ADR 0002:66-67). Cutover is smaller — no attendance data moves — but it is not eliminated: writer ownership still transfers to the new process, and the adapter becomes the permanent single writer. The migration is deferred, not avoided; whenever consolidation is wanted later it costs the same transform plus the adapter's removal, against a larger dataset. |

### Where the two options genuinely differ, in one line each

- **A buys** one transaction boundary, one migration tool, one backup story, ordinary cross-domain
  joins for the person profile (attendance + reports + goals + assignments), and a storage-level fix
  for the `uq_attendance_person_shift` collision.
- **B buys** a smaller blast radius in W2 and a legacy history that is provably untouched — at the
  price of two of everything, no cross-database transaction, and every cross-domain read becoming
  application-level joining.
- **Both pay** for: the timezone/overnight transform, the Viper contract corpus as the merge gate,
  hosting decision 1, and a legacy DB copy (decision 9).

ADR 0002's recommendation stands and is repeated here unchanged: **Option A** — the rebuild already
rewrites the attendance read path and the importer, so the adapter's main benefit (not touching that
code) is largely spent, and Option B leaves the known import-lock collision in place
(`docs/adr/0002-postgresql-alembic.md:62-64`).

---

## 3. Day-1 checklist — Option A

Preconditions: Leo picks **A** (decision 2) **and** supplies a legacy DB copy (decision 9). Until
both land, every step below is synthetic-only (§5). Steps are ordered; items marked **(parallel)**
need no predecessor.

**Donatello — data & migration**

1. **Snapshot procedure, read-only** (ADR 0004 follow-up, W2). Document and script the copy: open the
   legacy SQLite file read-only (`file:…?mode=ro` / `immutable=1`), copy it, checksum the copy, and
   record the checksum in the rehearsal report. Operate only on the copy from here on. Never a write
   handle, never `init_db()` against it — `bootstrap.migrate_off_day` / `migrate_report_rating`
   mutate SQLite tables in place (`bootstrap.py:31-52`, `:72-94`) and are dialect-guarded no-ops only
   on non-SQLite engines (`bootstrap.py:23-24`, `:64-65`).
2. **Inventory the copy against the baseline.** Diff the snapshot's `sqlite_master` DDL against
   `0001_baseline` table by table: missing tables, extra columns, CHECK text, index names. Expect
   drift — the hand-rolled rebuilds reshaped the live schema. Record it; do not fix it in place.
3. **(parallel) Land the drift as migrations.** Any real divergence becomes a new Alembic revision on
   top of `0001_baseline` (ADR 0002 decision 2). Confirm the known live defect
   `no such column: attendance_records.charged` (`WISHLIST.md:84-85`) is explained by the diff, and
   record which side is authoritative.
4. **Scaffold `backend/migrations/legacy_import/`** (proposed path, `ROADMAP.md:206`) as three
   separable stages — `snapshot.py`, `transform.py`, `load.py` — so a failed load re-runs without a
   re-fetch and the transform is unit-testable with no database.
5. **Write the transform rules down before any code**, one test per rule:
   - **Naive → aware:** every naive `check_in_at` / `check_out_at` is localized to
     `settings.timezone` (`Asia/Tashkent`, `config.py:11`). Aware values pass through unchanged.
     Ambiguous/nonexistent local times (DST) must have a stated policy even though Tashkent has no
     DST today — state it, do not leave it implicit.
   - **Shift-local vs UTC metadata (Decision 2):** the overnight **18:00–03:00 local**
     attendance values follow the localization and shift-day rules here; do not apply that
     timezone to metadata. Naive `created_at` / `updated_at` values written under the
     `utc_now()` convention represent **UTC** and must be marked UTC, not reinterpreted as
     Tashkent time (`backend/app/db.py:14-20`). Preserve aware instants. Verify each source
     column's convention before transforming it; unknown provenance stops the load rather
     than guessing. Test local attendance rollover and UTC metadata separately under either
     Decision 2 option.
   - **Shift-day attribution:** the row's `shift_date` is authoritative and is **never recomputed
     from the clock**. Both wall-clock times are combined with that explicit `shift_date`
     (`attendance_sheet.py:193-194`), and then **only the check-out** is advanced by one calendar
     day, and only when it would otherwise fall before the check-in
     (`attendance_sheet.py:195-196`) — so an overnight pair reads `shift_date 18:00 →
     shift_date + 1 ≈ 03:00`, and the check-in is never moved at all. An **early arrival is not
     reattributed to the preceding day**: 17:55 against an 18:00 start stays on its own `shift_date`,
     scores `minutes_late = 0` / `on_time` because the lateness math clamps at zero
     (`services.py:107-109`), and keeps its true negative offset only in the performance averages
     (`services.py:527-546`). Carry every row over with its stored `shift_date` unchanged.
   - **Shift-day reconciliation exceptions** (a separate rule — these are *not* fixed by
     reattributing the day): rows whose `shift_date` is missing or unparseable; rows with a check-out
     but no check-in, where the `check_out < check_in → +1 day` rule has nothing to compare against;
     check-outs whose wall-clock sits in the daytime gap between the shift end and the next shift
     start (`"03:00"`–`"18:00"`, `models.py:70-71`), where advancing a day would land a full day out;
     and two rows that would collide on `uq_attendance_person_shift` after the transform. Each of
     these **stops the load** and is reported (§5 gate 2) — never merged, defaulted or re-dated. The
     thresholds come from `attendance_policy` (`shift_start_local` / `shift_end_local` /
     `grace_minutes`), not from hard-coded times, and overnight rows stay a named sample class in
     `reconcile_legacy.py` (`ROADMAP.md:265`).
   - **Report ratings carry as-is.** `migrate_report_rating` already rescaled 1–4 bands ×25 to 0–100
     (`bootstrap.py:55-94`); re-scaling would corrupt them. Assert every row satisfies
     `ck_report_rating` and reject rather than coerce.
   - **Status vocabularies:** every `status`, `chase_state`, `goal.status`, `sheet_sync_runs.status`
     and `users.role` value must already be in `models.py:9-13`. Out-of-vocabulary values stop the
     load; they are never mapped silently.
   - **`open_items_json`:** legacy `["str", ...]` rows are coerced to `[{"text","done"}]` on read
     (`models.py:176-178`). Decide once whether the transform normalizes them or preserves them, and
     keep the read coercion either way.
   - **Identity:** `people.slug` is the join key. Note that `google_sheets._slug` does not collapse
     consecutive separators (`WISHLIST.md` low item), so existing slugs may contain `---`. Preserve
     them verbatim; do not "fix" slugs during the migration.
6. **`scripts/reconcile_legacy.py`** (proposed path, `ROADMAP.md:207`): per table — row counts,
   column checksums, PK/FK integrity, null counts, status-vocabulary histograms, and N sampled rows
   with a stable sampling seed. Overnight-shift rows are a named sample class, asserted per row
   (`ROADMAP.md:265`).
7. **(parallel) Sequence reset — sequence-backed integer PKs only.** Most tables have a SQLAlchemy
   `Integer` primary key, but **not all**: `project_topics.topic_id` is a `String(80)` PK
   (`models.py:164`) with no sequence behind it, and `goals`, `project_conditions` and `project_logs`
   reference it by that string. After a load that preserves ids, advance the PostgreSQL
   identity/serial sequence past `max(id)` for **every sequence-backed integer primary key** — and
   skip the rest, where `pg_get_serial_sequence` returns NULL and a reset is meaningless. Derive the
   list from the metadata (integer PK **and** a sequence) rather than looping over all 16 tables, and
   assert that list in reconciliation, so a later string-keyed table does not silently break the step.
8. **Rehearse twice.** Two runs from two fresh snapshots must produce identical reconciliation output
   (`ROADMAP.md:271-272`). Commit the report with synthetic or redacted numbers only.

**Leonardo — API & contract**

9. **Run the W1 Viper contract corpus against PostgreSQL-backed storage, unchanged.** All six
   `/api/v1/viper/*` endpoints plus `POST /api/v1/attendance/import-sheet`, with valid / missing /
   wrong token, envelope keys exactly `{data, meta, error}`, error shape `{code, message, details}`
   with `data: null` (`docs/plans/W1-leonardo.md:15-27`, `main.py:116-123`). This corpus is the merge
   gate for the wave (`ROADMAP.md:264`).
10. **Convert the attendance upsert to a constraint-aware upsert.** Replace the select-then-insert in
    `services.upsert_attendance` (`services.py:120-135`) with `INSERT … ON CONFLICT
    (person_id, shift_date) DO UPDATE`, preserving today's field semantics exactly: `status` and
    `minutes_late` are always derived server-side via `calculate_attendance_status`
    (`services.py:88-112`), and `chase_state` / `notes` are admin-owned and **not** reset by the
    sheet importer (`attendance_sheet.py:218`). Same for `uq_report_person_date` and
    `uq_eval_person_period`.
11. **Retire the process-local import lock behind the upsert.** With the conflict clause in place,
    `_import_lock` (`attendance_sheet.py:227-234`) stops being the correctness mechanism and writer
    (4) `POST /google-sheet/import` can no longer 500 on `IntegrityError`
    (`WISHLIST.md:134-141`). Keep the "never raises" contract of `import_attendance_sheet`
    (`attendance_sheet.py:289-295`) and keep `SheetSyncRun` recording on both paths.
12. **Fix the naive-datetime crash in the new stack, as a contract test.** Localize naive parsed
    datetimes in the ingest path (`google_sheets._parse_datetime:274-281`) so writer (4) stops
    500-ing; the existing strict-xfail
    `backend/tests/test_google_sheets.py::test_import_attendance_naive_checkin_datetime` XPASSes and
    is promoted to a plain test. **This is a new-stack change only** — the legacy app on :8001 is not
    touched (§5).
13. **(parallel) `people ↔ users` linking table contract** (`ROADMAP.md:215`): the column shape, the
    cardinality rule (a `User` may have at most one `Person`; a `Person` may have none), the
    permission consequence, and the response fields that expose it. It is a new Alembic revision —
    not in `0001_baseline`.
14. **(parallel) Legacy-compatibility API layer** under `backend/app/legacy/` (proposed path,
    `ROADMAP.md:211-212`): serve `/api/v1` from the new storage with the envelope and status codes
    unchanged, so Viper and the legacy SPA contract both survive.

**Raphael — gate**

15. Reconciliation verdict (counts, checksums, ids/FKs/nulls/statuses, sampled rows match), contract
    corpus green, repeatability proven, and the per-wave legacy check: unmodified code verified, and
    the unchanged-envelope check against a live :8001 either green or recorded as **blocked on
    hosting** while the legacy host is offline — never as passed (ADR 0004 decision 7, open
    decision 1).

---

## 4. Day-1 checklist — Option B

Preconditions: Leo picks **B** (decision 2) **and** supplies a legacy DB copy (decision 9). Steps 1–3
are shared with Option A — the snapshot and the schema diff are needed either way.

**Leonardo — adapter contract (owns the boundary)**

1. **Write the boundary list first, and freeze it.** Name exactly which tables stay in SQLite and
   which live in PostgreSQL. Starting proposal, to be confirmed by Leo: SQLite keeps `people`,
   `attendance_policy`, `attendance_records`, `reports`, `assignments`, `evaluations`, `feedback`,
   `sheet_sync_runs`; PostgreSQL keeps `users`, `auth_sessions` (ADR 0003 needs a real store),
   `audit_logs`, the platform domain, the job table, and the `people ↔ users` link. `goals`,
   `goal_logs`, `project_topics`, `project_conditions`, `project_logs` are the contested middle —
   they FK into `people`/`project_topics`, so splitting them breaks referential integrity at the
   database level and pushes it into adapter code. **Every FK that crosses the line must be listed
   explicitly with the rule that replaces it.**
2. **State the write posture against ADR 0004 decision 3.** Nothing in the new stack writes to the
   legacy database before cutover, so the adapter ships **read-only** and its write half is exercised
   only against copies until the cutover window. Get this confirmed by Leo in writing before any
   write path is built; if Leo wants live writes earlier, that is an amendment to ADR 0004, not an
   implementation detail.
3. **Define the adapter's authenticated surface** (the Nov plan's "authenticated compatibility
   adapter", per `docs/adr/0002-postgresql-alembic.md:57-60`): in-process module boundary or a
   separate authenticated HTTP hop? Decide on day 1 — it changes the deployment, the credential set
   and the failure modes. Recommendation: in-process module with a hard rule that no code outside it
   touches the SQLite session, because a second HTTP hop adds a failure mode with no new guarantee.
4. **Single-writer enforcement, in the adapter.** All five legacy writers (ADR 0004:20-30) must route
   every attendance write through one adapter entry point that holds the serialization lock —
   including writer (4) `POST /google-sheet/import`, which today reaches `upsert_attendance` without
   the lock (`google_sheets.py:299-323`, `WISHLIST.md:134-141`). Add a test that fails if any other
   module imports the SQLite session factory.
5. **Timezone contract at the boundary, both directions.** SQLite returns naive datetimes (the
   pattern is already documented for sessions at `platform/sessions.py:35-36`). Specify: reads
   localize naive `check_in_at`/`check_out_at` to `settings.timezone` before they leave the adapter;
   writes convert aware values back to the stored convention **without changing it**, since the
   legacy process reads the same file until cutover. Pin both directions with the overnight case
   (check-out ~03:00 attributed to the previous `shift_date`) and the known naive-crash case
   (`WISHLIST.md:199-207`) as adapter tests.
6. **Cross-store read contract.** Document every cross-domain read that now needs application-level
   joining (person profile = attendance + reports + goals + assignments), the ordering guarantees it
   does **not** have, and the pagination/consistency rules. Note explicitly that there is no
   transaction spanning the two stores and no read-your-writes guarantee across them.
7. **Run the W1 Viper contract corpus through the adapter, unchanged** — same six `/viper/*`
   endpoints plus `POST /attendance/import-sheet`, same `{data, meta, error}` envelope, same
   idempotency keys `(person, shift_date)` / `(person, report_date)` backed by the SQLite-side unique
   constraints. The corpus is still the merge gate (`ROADMAP.md:264`).

**Donatello — data & operations**

8. **Shared steps 1–3 from Option A**: read-only snapshot procedure with checksum; inventory the copy
   against `0001_baseline`; record the drift (including `attendance_records.charged`,
   `WISHLIST.md:84-85`).
9. **Second engine and session factory.** `backend/app/db.py:23-26` builds one engine from one URL at
   import time; add a separate SQLite engine/sessionmaker owned solely by the adapter, with
   `check_same_thread=False` kept for the SQLite side only and a guard that no `Session` is ever
   given both binds.
10. **Decide the duplicate-definition problem.** `0001_baseline` already creates the attendance/team
    tables on PostgreSQL. Either drop them in a follow-up revision or leave them deliberately unused
    and documented; an undocumented shadow copy is the drift risk that eventually bites.
11. **SQLite durability and concurrency settings** for a store that is now production-critical in the
    new stack: journal mode, busy timeout, and a backup procedure that is safe against a live
    writer — documented, with a restore drill, since there is no Alembic story here.
12. **Reconciliation, continuous rather than one-shot.** Even with no migration, build a checker that
    compares what the adapter reports against what the SQLite file holds — counts, status
    vocabularies, overnight attribution on sampled rows — and run it per wave. "No migration" is not
    "no verification".

**Raphael — gate**

13. Adapter contract tests green (both timezone directions, single-writer enforcement, no
    cross-binding), Viper corpus green through the adapter, the :8001 legacy check (unmodified
    verified; live-host envelope check green or **blocked on hosting** — ADR 0004 decision 7, open
    decision 1), and an explicit verdict that the adapter performed **no writes** to any legacy file.

---

## 5. Hard gates — both options

These are not guidance. Work stops at each of them.

1. **Synthetic-only until decision 9 lands.** No real attendance, report, goal, evaluation or
   feedback row is read, copied, committed or fixtured before Leo grants access to a legacy DB copy
   (`ROADMAP.md:865`). Until then: synthetic fixtures only, and the repo is public, so seeds stay
   synthetic permanently (ADR 0002 decision 3). Committed rehearsal reports carry synthetic or
   redacted numbers only (`ROADMAP.md:270-271`).
2. **Never invent attendance or progress data.** No placeholder check-ins, no backfilled
   `minutes_late`, no interpolated ratings, no guessed `chase_state`, no synthetic row that could be
   mistaken for a real one. Out-of-vocabulary or unparseable rows **stop the load** and are reported;
   they are never mapped, defaulted or dropped silently. Anything stood in for is labelled **Mocked**
   in the report, not left implicit.
3. **The legacy app on :8001 is untouched until cutover.** No code, config, schema or service change
   lands on it through W1–W8 (ADR 0004 decision 1), and the legacy database is **read-only to the
   rebuild** — nothing in the new stack writes to it at any point before cutover (ADR 0004
   decision 3). Rehearsals work from snapshots. Every wave re-verifies that the legacy app is
   unmodified, and that a live :8001 still serves the unchanged `{data, meta, error}` envelope — the
   latter only once the offline legacy host is back (**open decision 1**); until then the wave records
   it as blocked, not passed (ADR 0004 decision 7, `main.py:116-123`).
4. **No migration or write against real data without Leo's explicit go-ahead for that exact run**
   (ADR 0002 decision 5). Rehearsal is not the migration: the real run is W9 and it stops for Leo
   (ADR 0004 decision 6).
5. **No hybrid shell, no dual-write.** The new app is not mounted inside the legacy app and legacy
   pages are not embedded in the new shell (ADR 0004 decision 2); dual-writing to both stores during
   the transition is rejected (ADR 0004, alternatives).
6. **Schema changes only through Alembic** on the new stack (ADR 0002 decision 2). No new
   hand-rolled rebuild scripts in the pattern of `bootstrap.migrate_off_day`; `create_all` is retired
   for the new stack even though the legacy boot path still uses it (`bootstrap.py:97-100`).
7. **The W1 Viper contract corpus is the merge gate.** A changed response shape fails the wave
   regardless of how good the data work is (`ROADMAP.md:264`).

---

## 6. Questions this plan cannot answer

1. **Decision 2** — A or B. Everything in §3 and §4 is blocked on it; the two produce different
   deliverables (ADR 0002:66-67).
2. **Decision 9** — the legacy DB copy. Without it the transform cannot be rehearsed and no amount of
   synthetic data substitutes (ADR 0002 consequences).
3. **Option B only:** does Leo accept that the adapter's write half stays unexercised against the live
   legacy DB until the cutover window (ADR 0004 decision 3), or is ADR 0004 amended?
4. **Option B only:** confirm the boundary table list in §4 step 1, especially the contested
   `goals` / `goal_logs` / `project_*` group whose FKs cross the line.
5. **Decision 1** — hosting and budget. PostgreSQL needs a host under **both** options; the legacy Mac
   is offline (ADR 0004:117-119).
