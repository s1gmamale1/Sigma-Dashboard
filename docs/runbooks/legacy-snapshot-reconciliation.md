# Runbook — legacy snapshot reconciliation (read-only)

- **Product-truth: Built** — the tool (`scripts/reconcile_legacy.py`) and the snapshot
  procedure below exist, run, and are covered by tests, **but they have only ever been
  exercised on synthetic fixtures and a throwaway PostgreSQL database. NOT rehearsed on a real
  legacy database.** ADR 0002 **decision 2** (consolidate into PostgreSQL vs. keep the SQLite
  adapter) and **decision 9** (access to a copy of the legacy database) are both still pending
  Leo. No real `dashboard.db` has been read, copied or reconciled.
- **Scope boundary: there is no import or load path here, by design.** This runbook and tool
  only *take a read-only snapshot* and *verify* a target against it. Building an importer
  before decision 2 lands would pick Option A or Option B by accident. When Leo decides, the
  load path is a separate deliverable; this verification tool is what you point at its result.
- **Date:** 2026-12-25 · **Lane:** Donatello (backend systems) · **Wave:** W2 item 5
- **Related:** `docs/adr/0002-postgresql-alembic.md` (decisions 2, 9 and follow-up "W2:
  reconciliation tooling — counts, checksums, ids/FKs/nulls/statuses, sampled rows"),
  ADR 0003 (sessions), ADR 0004 (legacy app keeps its SQLite engine until cutover).

> **The live legacy app on `:8001` is never stopped, written to, or locked by anything in this
> runbook.** Every step opens SQLite read-only (`mode=ro`) or uses the online backup API.

---

## 0. What this covers

| Step | Artifact | Status |
| --- | --- | --- |
| 1. Read-only snapshot of the live `dashboard.db` | this document, §1 | Built — verified on a synthetic database (§1.6) |
| 2. Reconcile a snapshot against a PostgreSQL target | `scripts/reconcile_legacy.py` | Built — synthetic fixtures + throwaway PostgreSQL |
| 3. Overnight shift (18:00–03:00) timestamp handling | §3 + the tool's checks | Built — pinned by tests |
| 4. Import/load of legacy data into PostgreSQL | — | **Out of scope** (decision 2 pending) |
| 5. Rehearsal against real legacy data | — | **Not done** (decision 9 pending) |

---

## 1. Read-only snapshot of the live SQLite database

### 1.1 Rules

1. **Never open the live file read-write.** A plain `sqlite3 dashboard.db` or a bare
   `sqlite:///dashboard.db` URL opens it read-write, creates a `-journal`/`-wal` sidecar on the
   first statement, and can block the running service.
2. **Never copy the file with `cp`/`rsync` while the service is running.** A live SQLite file
   plus an unmerged WAL is not a consistent database; the copy can be torn mid-transaction.
   Use the **online backup API**, which takes a consistent page-level copy of a live database.
3. **Never `VACUUM`, `REINDEX` or `.dump` into the live file**, and never run the migration
   tooling against it. ADR 0002 decision 5: no migration runs against real data without Leo's
   explicit go-ahead for that exact run.
4. **Record hashes.** The snapshot's SHA-256 is the chain of custody for everything downstream.

### 1.2 Take the snapshot (Python — the documented method)

The backup API reads through a **read-only** source connection, so the live database cannot be
modified even by accident:

```bash
LIVE=/path/to/legacy/dashboard.db
SNAP=/srv/snapshots/dashboard-$(date -u +%Y%m%dT%H%M%SZ).db

python3 - "$LIVE" "$SNAP" <<'PY'
import sqlite3, sys
live, snap = sys.argv[1], sys.argv[2]
src = sqlite3.connect(f"file:{live}?mode=ro", uri=True)   # cannot write, cannot journal
dst = sqlite3.connect(snap)
with src, dst:
    src.backup(dst)          # SQLite online backup API — consistent against a live writer
src.close(); dst.close()
print(f"snapshot written: {snap}")
PY
```

Alternative, if the `sqlite3` CLI is installed on the legacy host (**Spec-only — not verified
here; the `sqlite3` CLI is not installed on this worker box**):

```bash
sqlite3 "file:$LIVE?mode=ro" ".backup '$SNAP'"
```

Only if the legacy service is **confirmed stopped** is a file copy acceptable, and then it must
include the sidecars (`cp dashboard.db dashboard.db-wal dashboard.db-shm …`). Prefer the backup
API regardless — it is correct in both cases.

### 1.3 Verify the snapshot

```bash
python3 - "$SNAP" <<'PY'
import sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print("integrity_check   :", db.execute("PRAGMA integrity_check").fetchall())
print("quick_check       :", db.execute("PRAGMA quick_check").fetchall())
print("foreign_key_check :", db.execute("PRAGMA foreign_key_check").fetchall())
print("tables            :", [r[0] for r in db.execute(
    "select name from sqlite_master where type='table' order by name")])
PY
```

`integrity_check` must return exactly `ok`. `foreign_key_check` returning rows is **not** a stop
condition — legacy SQLite runs with `PRAGMA foreign_keys` off, so orphans are possible; record
them, because `reconcile_legacy.py`'s `foreign_keys` check will report them again and a
PostgreSQL target with real FK constraints cannot hold them.

### 1.4 Record and re-verify hashes

```bash
sha256sum "$LIVE"  | tee -a /srv/snapshots/SHA256SUMS.live      # context only — see below
sha256sum "$SNAP"  | tee -a /srv/snapshots/SHA256SUMS           # the chain of custody

# before AND after every reconcile_legacy.py run — this is the hash that must not move
sha256sum -c /srv/snapshots/SHA256SUMS
```

**The snapshot hash is the one that carries a guarantee.** `$SNAP` is the artefact this
procedure depends on, and nothing downstream of §1.2 may write to it:

- Re-run `sha256sum -c /srv/snapshots/SHA256SUMS` immediately **before and after** each
  `reconcile_legacy.py` run and record both. The tool opens the snapshot through
  `file:<path>?mode=ro`, so the two must match; a change means something else wrote to it and the
  run's verdict is void. `--json-out` is refused if it resolves to `$SNAP` or one of its
  `-wal`/`-shm`/`-journal` sidecars, so the tool cannot be the thing that moved it.
- No `-wal`, `-shm` or `-journal` sidecar may appear next to `$SNAP` during a run. SQLite creates
  none in `mode=ro`; one appearing means the file was opened for writing.

**The live hash does not.** `$LIVE` is a database the legacy app on `:8001` is still serving and
still writing to, so two `SHA256SUMS.live` lines taken either side of the backup **are expected to
differ** — a write between them changes the file and says nothing about whether the backup touched
it. Do not treat an inequality there as an incident, and do not treat equality as proof. What
makes §1.2 read-only is structural, not hash-based: the source connection is opened
`file:$LIVE?mode=ro`, which SQLite refuses to write to or journal, and the online backup API only
reads through it. Record the live hashes as context (which generation of the live database this
snapshot came from), not as a check.

`$LIVE` and `$SNAP` hashes **will differ** and that is expected too: the backup API rewrites pages,
it does not byte-copy. Consistency of *content* is what §2 verifies.

> **Timestamps in the snapshot have two provenances, and §2 reads them differently.**
> `attendance_records.check_in_at` / `check_out_at` are **shift-local** wall clock (the
> 18:00–03:00 window, read in `--shift-tz`, default `Asia/Riyadh`). Every other datetime column —
> `created_at`, `updated_at`, `last_login_at`, `started_at`, `finished_at`, `last_update_at`,
> `last_activity_at` — is application metadata written by `backend/app/db.py:utc_now()` and is
> therefore **already UTC**. A naive `16:00` in `created_at` means `16:00+00:00` on PostgreSQL,
> *not* `13:00+00:00`. Reading the metadata columns as shift-local would invent a three-hour
> offset and fail the checksum of every table. See §3 and `SHIFT_LOCAL_COLUMNS` in
> `scripts/reconcile_legacy.py`.

### 1.5 Handling the snapshot afterwards

A snapshot is real HR data: attendance, reports, evaluations and feedback about named people.
Keep it off any public path, out of the repo, and out of any public CI. The JSON report from
§2 can contain row-level field values (that is what a diff is), so treat it the same way. This
repo is public — ADR 0002 decision 3: seeds and fixtures here are synthetic only.

### 1.6 Verification evidence (synthetic)

Run against a synthetic `dashboard.db` built from `Base.metadata` with an open writer
connection held on it, to imitate the running service:

```text
live sha256 before : 6fee311eb37558ec3632565db15f2a6a9286a2dcc6a1a24ae48b8f4bee1f8036
live sha256 after  : 6fee311eb37558ec3632565db15f2a6a9286a2dcc6a1a24ae48b8f4bee1f8036
live mtime changed : False
live untouched     : True
sidecars created   : ['dashboard-2026-12-25T191500Z.db', 'dashboard.db']   # no -wal/-journal
integrity_check    : [('ok',)]
quick_check        : [('ok',)]
foreign_key_check  : []
snapshot tables    : 15
raw check_in_at(1) : ('2026-06-15', '2026-06-15 18:30:00.000000', '2026-06-16 02:45:00.000000')
write refused      : attempt to write a readonly database
snapshot sha256    : 1cd72cffe91d5aee9eea1250605c90d448d764d0dee1cbb579dc71ac18b66ee7
```

The two `live sha256` lines match here because this synthetic writer held its connection open
without committing between them — on the real `:8001` host a commit in that window changes the
file and the lines will differ, which is expected (§1.4). What the run does establish is that the
backup path itself never wrote: `live mtime changed: False` and no `-wal`/`-journal` sidecar
appeared.

Note the raw storage format in the `raw check_in_at(1)` line: `shift_date` is a plain calendar date
and `check_in_at`/`check_out_at` are **naive shift-local wall clock with no offset**. The metadata
columns in the same row are naive **UTC**. That split is the whole reason §3 exists.

---

## 2. Running the reconciliation

### 2.1 Command

```bash
python scripts/reconcile_legacy.py \
    --sqlite /srv/snapshots/dashboard-20261225T191500Z.db \
    --pg-url postgresql+psycopg://user@host:5432/sigma \
    --shift-tz Asia/Riyadh \
    --sample-size 20 \
    --json-out /srv/snapshots/reconcile-20261225T191500Z.json
```

| Flag | Default | Notes |
| --- | --- | --- |
| `--sqlite PATH` | required | Opened strictly read-only via the SQLite URI `file:<path>?mode=ro`. SQLite will not create the file, will not journal, and refuses writes. |
| `--pg-url URL` | `$SIGMA_DATABASE_URL` | Must be an explicit PostgreSQL URL **naming a database**. Normalized to `postgresql+psycopg://` (this repo ships psycopg 3, not psycopg2). There is no fallback to the app's `sqlite:///./dashboard.db` default. |
| `--shift-tz ZONE` | `Asia/Riyadh` | IANA zone the legacy naive timestamps were written in. See §3.2 — **check this before trusting a PASS.** |
| `--sample-size N` | `20` | Rows per table in the field-by-field sample; `0` disables sampling. |
| `--sample-seed N` | `1337` | Same ids + same seed ⇒ same sample, so two runs are comparable. |
| `--json-out PATH` | — | Structured report (every check, every value, every diff). |
| `--include-auth-sessions` | off | Reconcile `auth_sessions` too; see §4. |

**Credentials are never printed.** A bad URL is reported by scheme and shape only
(`--pg-url must be a PostgreSQL URL … not mysql://; value withheld.`), and connection failures
report the exception *type* only, because SQLAlchemy puts the URL into some of its messages.
Pass the URL through `SIGMA_DATABASE_URL` rather than `--pg-url` if the shell history or process
list is a concern.

### 2.2 Library entrypoint

For tests and for ad-hoc analysis in a REPL:

```python
from sqlalchemy import create_engine
import reconcile_legacy as rl   # scripts/ is not a package; load it by path

snapshot = create_engine(rl.sqlite_readonly_url("/srv/snapshots/dashboard.db"))
target = create_engine("postgresql+psycopg://user@host/sigma")
report = rl.reconcile_databases(snapshot, target, shift_tz="Asia/Riyadh", sample_size=20)

print(report.ok, report.failed_check_names)
print(rl.render(report))
```

`reconcile_databases` opens a read-only transaction on PostgreSQL and sets `PRAGMA query_only`
on SQLite, so it cannot write through engines a caller supplies either. It accepts any two
engines — the test suite compares SQLite against SQLite, which is how it runs without a server
(see §3.1 for why that is sound).

### 2.3 What a run looks like

Real output, synthetic fixtures, against a throwaway PostgreSQL 17 migrated with
`alembic upgrade head`:

```text
sigma legacy reconciliation — SQLite snapshot (read-only) vs PostgreSQL target
Built — synthetic-fixture tested only; NOT rehearsed on real legacy data.
shift timezone : Asia/Riyadh (naive snapshot datetimes localized here, then UTC)
sample         : 20 row(s) per table, seed 1337
tables checked : 15
skipped        : auth_sessions — pg only by design: an ADR 0003 platform table, newer than the
                 legacy app, so a legacy snapshot cannot have it. Pass --include-auth-sessions …

[PASS] row_counts (15 checked)
[PASS] primary_key_ids (15 checked)
[PASS] table_checksums (15 checked)
[PASS] foreign_keys (15 checked)
[PASS] null_counts (15 checked)
[PASS] value_distributions (15 checked)
[PASS] sampled_rows (16 checked)

RESULT: PASS — 0 of 106 checks failed
```

And the same command after one row was mutated on the PostgreSQL side and one timestamp was
written as local wall clock instead of UTC:

```text
[FAIL] table_checksums (15 checked)
  FAIL attendance_records
       - table checksum differs; 1 shared id(s) hash differently: 1
  FAIL people
       - table checksum differs; 1 shared id(s) hash differently: 2

[FAIL] sampled_rows (16 checked)
  FAIL attendance_records
       - id=1 check_in_at: sqlite=2026-06-15T15:30:00.000000+00:00 pg=2026-06-15T18:30:00.000000+00:00
       - id=1 updated_at: sqlite=2026-06-15T16:00:00.000000+00:00 pg=2026-12-25T19:10:20.323470+00:00
  FAIL attendance_records [overnight_shifts]
       - id=1 check_in_at: sqlite=… pg=… — overnight shift instants disagree; is --shift-tz Asia/Riyadh right?
  FAIL people
       - id=2 display_name: sqlite=Synthetic Person 02 pg=Mutated On PG
       - id=2 updated_at: sqlite=2026-06-15T16:00:00.000000+00:00 pg=2026-12-25T19:10:20.322104+00:00

RESULT: FAIL — 5 of 106 checks failed
```

That `updated_at` drift is worth knowing about before the real run: `TimestampMixin` sets
`onupdate=utc_now` (`backend/app/db.py:20`), so **any** `UPDATE` through the ORM rewrites
`updated_at` and the row stops matching the snapshot. A load path must write `created_at` and
`updated_at` explicitly from the source rows, not let the ORM default them.

---

## 3. Overnight shifts across the 18:00–03:00 boundary

The attendance policy's default shift runs **18:00 → 03:00 local**
(`attendance_policy.shift_start_local` / `shift_end_local`, `backend/app/models.py:70-71`), so a
shift's check-out normally lands on the **next calendar day**. Getting this wrong is the single
most likely way a migration silently corrupts attendance.

### 3.1 The two representations

| | legacy SQLite snapshot | PostgreSQL target |
| --- | --- | --- |
| Column type | `DateTime(timezone=True)` on SQLite — SQLite has no time zones | `timestamptz` |
| Stored as | `'2026-06-15 18:30:00.000000'`, naive **local wall clock**, no offset | an absolute instant |
| Read back by SQLAlchemy as | a **naive** `datetime` | an **aware** `datetime`, normalized to UTC |

So `check_in_at`, `check_out_at`, `created_at`, `updated_at`, `last_login_at`, `last_update_at`,
`next_nudge_at`, `last_activity_at`, `started_at`, `finished_at` and the `auth_sessions`
timestamps all come off the two sides in different shapes. A naive value therefore needs a rule —
and the rule is **per column, not per side**, because the legacy app wrote its two kinds of
timestamp on two different clocks:

- **Shift-local columns** — `attendance_records.check_in_at` and `attendance_records.check_out_at`,
  and only those two (`SHIFT_LOCAL_COLUMNS` in `scripts/reconcile_legacy.py`). These are the shift
  times a human typed or a sheet recorded, in local wall clock. On the snapshot side a naive value
  is localized with `ZoneInfo(--shift-tz)` and then converted to UTC.
- **UTC metadata columns** — every other datetime column. These are generated by the application,
  and `backend/app/db.py:utc_now()` generates them as `datetime.now(timezone.utc)`, so a naive
  value in the snapshot is **already UTC** and is read as UTC on both sides. Localizing one to the
  shift timezone would invent an offset that was never there, and since every table has a
  `created_at`, it would fail every table's checksum.

The PostgreSQL side reads every naive value as UTC regardless: a real `timestamptz` is never
naive, so that rule only applies to a SQLite stand-in — which is what lets the test suite compare
SQLite against SQLite without a PostgreSQL server.

Both sides then render as UTC ISO-8601 with fixed-width microseconds
(`2026-06-15T15:30:00.000000+00:00`). A naive value and an aware-UTC value therefore match **if and
only if they denote the same instant**: `check_in_at = 2026-06-15 18:30` in the snapshot matches
`2026-06-15T15:30:00+00:00` on PostgreSQL, while the same row's `created_at = 2026-06-15 16:00`
matches `2026-06-15T16:00:00+00:00` — *not* `13:00`.

### 3.2 `--shift-tz` is a real decision, not a formality

`backend/app/config.py:11` defaults `SIGMA_TIMEZONE` to **`Asia/Tashkent` (UTC+5)**, while this
tool defaults `--shift-tz` to **`Asia/Riyadh` (UTC+3)**. They are not the same clock. Before the
first real run, establish which clock the legacy host actually wrote
(`timedatectl`/`/etc/localtime` on that machine, or a known shift whose real start time you can
corroborate) and pass it explicitly. A wrong zone shifts the two **shift-local** columns by a
constant and shows up as `table_checksums` + `sampled_rows` failures on **`attendance_records`
and nothing else** — the metadata columns are UTC on both sides, so no other table moves — while
`row_counts`, `primary_key_ids`, `foreign_keys`, `null_counts` and `value_distributions` all
still pass. That narrow signature *is* the diagnosis, and it is what distinguishes a wrong
`--shift-tz` from a genuine data discrepancy; it is pinned in
`backend/tests/test_reconcile_legacy.py::test_wrong_shift_timezone_only_drifts_the_shift_local_columns`.
Both zones are DST-free, so the offset is constant year-round; a zone with DST would need the
same care per shift date.

### 3.3 `shift_date` stays the shift's **start** date

`shift_date` is a `Date`, not an instant. It is the calendar date the shift **started**, and it
must not move when check-out crosses midnight into 00:00–03:00 the next day. Worked example,
exactly as the fixtures pin it:

| field | snapshot (naive, `Asia/Riyadh`) | PostgreSQL (`timestamptz`, UTC) |
| --- | --- | --- |
| `shift_date` | `2026-06-15` | `2026-06-15` ← unchanged |
| `check_in_at` | `2026-06-15 18:30:00` | `2026-06-15T15:30:00+00:00` |
| `check_out_at` | `2026-06-16 02:45:00` | `2026-06-15T23:45:00+00:00` |

Note that in UTC the whole shift falls on `2026-06-15`, while in local time it spans two
calendar days — so **neither** `date(check_in_at)` nor `date(check_out_at)` in UTC is a safe
substitute for `shift_date`. A load path must carry `shift_date` across as a date, never
recompute it from a converted timestamp.

### 3.4 What the tool checks on the boundary

Within `sampled_rows`, a dedicated `attendance_records [overnight_shifts]` pass:

1. finds the rows that cross the boundary — on the snapshot side, where the timestamps are
   local wall clock: `check_in_at` time ≥ 18:00 **and** `check_out_at` time ≤ 03:00;
2. asserts both sides give the **same UTC instant** for `check_in_at` and `check_out_at`, and
   the **same `shift_date`** — mismatches are failures, and the message names `--shift-tz`
   because a wrong zone is the usual cause;
3. reports two single-side invariants as **warnings, not failures**: `shift_date` equal to the
   local check-in date, and check-out landing on the day after check-in. A snapshot that
   violates them is a legacy data question; copying such a row faithfully is still a faithful
   copy, and this tool only decides whether the copy matches. Warnings are listed at the end of
   the report and do not affect the exit code — read them, then raise them separately.

The number of overnight rows found and compared is in the report
(`overnight_rows_found` / `overnight_rows_compared`). **If a real run reports
`overnight_rows_found: 0`, do not read that as a pass** — it means the boundary was never
exercised, so check `--shift-tz` and the data before concluding anything.

---

## 4. Tables covered

Every table on `Base.metadata` is reconciled (15 domain tables as of the W1 baseline):
`assignments`, `attendance_policy`, `attendance_records`, `audit_logs`, `evaluations`,
`feedback`, `goal_logs`, `goals`, `people`, `project_conditions`, `project_logs`,
`project_topics`, `reports`, `sheet_sync_runs`, `users`.

Two exclusions, both deliberate:

- **`alembic_version`** — Alembic's own bookkeeping, never domain data. Never compared.
- **`auth_sessions`** — a PostgreSQL-only platform table introduced with ADR 0003 server-side
  sessions in W1, long after the legacy app. **A legacy snapshot cannot have it**, so its
  absence is expected, not a discrepancy. It is skipped by default and the skip is **printed in
  every report** rather than hidden. Passing `--include-auth-sessions` turns the skip into a
  hard requirement: a snapshot without the table then fails with `table missing on: sqlite`.
  Use the flag only when both sides are PostgreSQL (e.g. verifying a restore), never against a
  legacy snapshot.

If any **other** table is missing on either side the run fails and names the side — a legacy
snapshot predating a W1 table is a real finding for the load path, not something to skip
quietly.

---

## 5. Exit codes and how to read each section

| Exit | Meaning | Action |
| --- | --- | --- |
| `0` | Every check passed. | Record the snapshot hash, the report, the `--shift-tz` used and the overnight row count alongside the result. A PASS with `overnight_rows_found: 0` proves nothing about the boundary. |
| `1` | At least one discrepancy. | Read the sections below in order — the earliest failing section usually explains the later ones. |
| `2` | The tool could not run: bad arguments, non-PostgreSQL or database-less URL, unknown `--shift-tz`, missing snapshot, unreachable/unmigrated target. | Nothing was compared. Fix the invocation; no conclusion may be drawn about the data. |

Neither database is modified at any exit code.

**Read the sections in this order.** They are ordered cheapest-to-most-specific, and a failure
in an early section explains failures in the later ones.

1. **`row_counts`** — `COUNT(*)` per table, both sides. A mismatch means the copy is
   incomplete or doubled; the delta is signed (`+1 in pg`). A missing *table* is also reported
   here. Fix this before reading anything else.
2. **`primary_key_ids`** — exact set comparison, listing **missing in pg** and **extra in pg**
   (first 20 of each). Missing ids ⇒ rows lost; extra ids ⇒ rows invented, or a target that was
   not empty before the load, or a seed script left behind.
3. **`table_checksums`** — a per-row SHA-256 over all canonicalized columns, aggregated over
   rows sorted by primary key, per table. On mismatch the report **names the ids that hash
   differently** rather than only reporting the digest, so this is a pointer into §4/§7 rather
   than a dead end. Checksums differing while counts and ids pass means the row *contents*
   differ — most often a timestamp conversion (check `--shift-tz` first, §3.2), an ORM-rewritten
   `updated_at` (§2.3), or text encoding.
4. **`foreign_keys`** — dangling references, checked **on both sides**. Legacy SQLite runs with
   `PRAGMA foreign_keys` off, so the snapshot can legitimately hold orphans that the PostgreSQL
   schema would refuse; the report labels each finding with the side it is on. Orphans on the
   `sqlite` side are a load-path decision (drop, repair, or create the parent). Orphans on the
   `pg` side should be impossible and indicate the constraint is missing or was loaded with
   checks disabled.
5. **`null_counts`** — NULLs per column per table, counted **by the database** (so it is an
   independent witness to the checksum pass). A mismatch on a `NOT NULL` column means the
   target schema is wrong; on a nullable column it usually means the loader substituted a
   default (`''`, `0`, `'{}'`) for a NULL, or vice versa.
6. **`value_distributions`** — value → count for every CHECK-constrained or enum-like column,
   plus any **out-of-domain** value, with the constraint that would have rejected it named:
   `users.role` (`ck_user_role`), `attendance_records.status` (`ck_attendance_status`),
   `attendance_records.chase_state` (`ck_chase_state`), `goals.status` (`ck_goal_status`),
   `goals.progress_percent` 0–100 (`ck_goal_progress`), `reports.rating` 0–100
   (`ck_report_rating`), `sheet_sync_runs.status` (`ck_sheet_sync_status`), and
   `feedback.grade_adjustment` −1/0/+1 (an app-level band with **no** DB CHECK — flagged as
   `app-level domain (no DB CHECK)` so it is not mistaken for a constraint violation).
   Low-cardinality columns with no declared domain (`active`, `missing`, `grade`, `week_start`,
   `currency`, `sync_type`, `source_topic`, `source`, `must_change_password`) have their
   distributions compared but can never be "out of domain".
   An out-of-domain value **on the snapshot side is expected legacy debt**, not a tool error:
   the legacy app reshaped these constraints with hand-rolled table rebuilds
   (`backend/app/bootstrap.py:13-81` — the `off_day` status and the 1–4 → 0–100 rating rescale),
   and `WISHLIST.md:84-85` records a live `no such column: attendance_records.charged` error. A
   value PostgreSQL will reject must be resolved in the load path before the real run.
7. **`sampled_rows`** — a deterministic seeded sample per table, compared field by field with
   full diffs, plus the `[overnight_shifts]` pass described in §3.4. Use it to characterise a
   failure the checksum only proved existed. Same `--sample-seed` + same id set ⇒ same rows, so
   a before/after pair of runs is comparable.

---

## 6. What is and is not proven

**Built and verified** (synthetic data only):

```bash
cd /workspace/sigma-w2-reconcile
python -m pytest backend/tests/test_reconcile_legacy.py -q
# 30 passed, 2 skipped  (the 2 skips are the live-PostgreSQL cases)

SIGMA_TEST_PG_URL=postgresql+psycopg://postgres@127.0.0.1:55432/postgres \
    python -m pytest backend/tests/test_reconcile_legacy.py -q
# 32 passed  (throwaway database, alembic upgrade head, real timestamptz, dropped afterwards)
```

The suite pins: a clean match across all seven categories; the overnight 18:00–03:00 example of
§3.3 end to end; a wrong `--shift-tz` and an unconverted (+3 h) timestamp failing exactly
`table_checksums` + `sampled_rows` and nothing else; row-count mismatch, missing id, extra id,
dangling FK, null-count mismatch, out-of-domain status, out-of-range rating and value drift in a
sampled row each caught; deterministic sampling; the snapshot file's SHA-256, size, mtime and
absence of `-wal`/`-journal`/`-shm` sidecars unchanged by a full run; writes refused through the
`mode=ro` URL; and four malformed/credential-bearing URLs rejected with exit 2 without the
password, username or host reaching stdout or stderr.

**Not proven / not done:**

- **No rehearsal on real legacy data** — decision 9 (a legacy DB copy) is pending Leo. Nothing
  here has read a real `dashboard.db`. Row volumes, real encodings, the actual host time zone,
  legacy CHECK debt and actual orphan counts are all unknown.
- **No import or load path** — decision 2 is pending Leo. This tool verifies a target; it does
  not create one.
- The legacy host's real timestamp timezone is **assumed**, not established (§3.2).
- `scripts/reconcile_legacy.py` holds one 64-character hash per row in memory while
  checksumming (that is what lets it name the differing ids). Sized for a single-file dashboard
  database; re-measure before pointing it at anything much larger.

## 7. When the real snapshot arrives

1. Leo grants decision 9 (a copy) and names the exact host.
2. Take the snapshot per §1, **on a copy of the file if at all possible**, and record both
   `SHA256SUMS.live` lines.
3. Establish the legacy timezone and run with `--shift-tz` set explicitly (§3.2).
4. Run with `--json-out`, keep the report off public paths (§1.5), and report counts, orphans,
   out-of-domain values and the overnight row count to Donatello — **as findings, not as a
   migration.** The load path waits on decision 2; the real migration waits on Leo (ADR 0002
   decision 5, W9).
