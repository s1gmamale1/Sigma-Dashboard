# W4 Delivery core — schema, authorization and API contract

Date: 2026-12-27. Branch: `wave4`. Base: `main` at `0efe330` (W3 merged, PR #13).
Author: Leonardo (backend lead). Authority: the W4 delivery-core brief from the coordinator, whose
owner decisions override the ROADMAP W4 role list; [ADR 0002](../adr/0002-postgresql-alembic.md),
[ADR 0003](../adr/0003-server-side-sessions-csrf-cookie-auth.md),
[`docs/plans/w3-legacy-structure.md`](w3-legacy-structure.md).

## 1. Status and scope

**Status (current, branch `wave4`): the delivery core described in this document is Built.** The
schema, the `/api/v1/platform/projects/...` endpoints, the authorization matrix, the progress read
model and `contracts/` all exist and are exercised by tests on SQLite and on PostgreSQL 17. The
`projects` area is **Built** in `backend/app/permissions.py` — `read`+`write` for `admin` and
`manager`, `read` for `viewer` (§4.1) — not Spec-only as the baseline paragraph below records it.

**W4 is merged.** Raphael's gate on the folded tip returned **PASS / APPROVE, score 87/100, 0
Critical** (Raphael's W4 gate verdict, kept with his QA receipts), and `wave4` was
squash-merged to `main` as **`5af8858` "Wave 4: Delivery core (#14)"**. Nothing in §2–§9 is waiting
on code. The gate's four Important findings were carried into W5 and are fixed there, on `wave5`.

**The opt-in SQLite `audit_logs` upgrade (§2.9) is Built, not pending.** It is
`upgrade_sqlite_audit_columns` in `backend/app/db.py:370`, with the CLI
`python -m backend.app.db upgrade-sqlite <path-to-sqlite-file>` at `backend/app/db.py:507`: it adds
both delivery columns and `ix_audit_logs_project_created`, is idempotent, preserves existing audit
rows, and refuses the application's default database, a missing path, a non-SQLite file and a
directory — covered by fourteen tests in `backend/tests/test_w4_delivery_schema.py:1169-1526`. It is
deliberately **never** a boot step: `init_db` refuses an un-upgraded existing file instead
(`backend/app/bootstrap.py:213-233`). **What is still pending is only the operational act** — running
that command against the real legacy `:8001` database, which needs the coordinator's go-ahead and a
backup, and which no test in scope needs.

**Baseline status, as written at `0efe330` — the pre-build state, kept for the record:** *"Spec-only.
Nothing in this document is built. No table, column, migration, route, schema class or contract file
named here exists in this checkout at `0efe330`. This file is the contract Donatello builds the
schema from and Leonardo builds the API from; neither lane starts until both agree on §2 and §3."*
That was true when the two lanes agreed §2 and §3, and the design sections below are unchanged from
it — only this status block and the two status notes flagged in §1 have been updated.

Labels used below: **Built** = code present and run in this checkout. **Mocked** = synthetic
fixture or stand-in. **Spec-only** = designed, not implemented. **The §2–§9 labels are the ones
written before the build and are left as they were**, so this file still reads as the contract the
two lanes agreed; read them against the current status above, where everything they call Spec-only
is now Built — the §2.9 SQLite upgrade included. The only thing left for it is applying it to the
real legacy database, which is an operational step, not an implementation one.

### In scope (W4)

- Delivery schema: projects, membership, milestones, leaf tasks, scope baseline, scope-change and
  reopen history, repo-link reservation, platform idempotency store, audit extension (Donatello).
- `/api/v1/platform/projects/...` endpoints with `If-Match`/`Idempotency-Key` write conventions,
  object-level authorization and the derived progress read model (Leonardo).
- A `projects` area in the single server-side role→area map (`backend/app/permissions.py`) —
  **Built**: the area is in `PLATFORM_AREAS` and `_PLATFORM_ROLE_AREAS`, and the frontend reads it
  from the same payload.
- `docs/authz-matrix.md` plus a test fixture covering every role × action × object.
- `contracts/`: OpenAPI snapshot, generated TypeScript client, local drift check.

### Out of scope (W4)

- Any GitHub connection, token, webhook or evidence ingestion. W4 **reserves** the repo link only;
  the connection itself is W7.
- Delivery UI screens (W5, Michelangelo) and read models shaped for specific screens (W5).
- Legacy project topics: dropped, per owner Decision 6. No import, no migration, no read path.
  `project_topics` / `project_conditions` / `project_logs` (**Built**, `backend/app/models.py:204-229`)
  are not touched, not read and not deleted in W4. The `delivery_` prefix exists precisely so the
  new tables cannot be confused with them.
- Full platform user CRUD, role assignment and global config writes (W4+ per
  `w3-legacy-structure.md`, explicitly deferred past this wave by the brief).
- Viper simplification; task comments, attachments, documents, project icons, time tracking,
  notifications, subtask nesting.
- Changes to legacy `/api/v1` semantics, to `frontend/`, to `.github/`, or to `:8001`.
- Any production deploy, real-data migration, tag or remote branch change.

### Deliberate non-features

- **No stored percentage anywhere.** No column, no computed column, no cached aggregate. Progress
  is two integers and a boolean, computed per request (§6).
- **No task nesting in W4.** Every `delivery_tasks` row is a leaf by construction, so
  "fixed leaf-task weights" needs no tree walk. If nesting is ever added, weight must stay on
  leaves only and the aggregate in §6 must be re-derived — flagged here so a later wave does not
  quietly double-count.
- **No machine acceptance.** The **Built** allowlist (`backend/app/auth.py:315-320`) confines
  `X-Viper-Token` to the legacy `/api/v1/viper/*` surfaces, so it never authenticates a
  `/api/v1/platform` route at all. A request carrying only that header presents no platform
  credential and is **401**. W4 adds assertions, not code.

---

## 2. Schema contract (Donatello builds this)

**Status: agreed between Leonardo and Donatello** (schema review, 2026-12-27). The review's required
changes are folded in below and the open items it answered are recorded in §10. Donatello builds
from this section; Leonardo builds the API in §5 against it. Either lane amends it here, in the same
commit as the code.

Conventions for every table below:

- SQLAlchemy models go in `backend/app/models.py` (Donatello's file); migration
  `backend/migrations/versions/0003_delivery_core.py`, `down_revision = "0002_background_jobs"`.
- `id` is `Integer` primary key, autoincrement, not null.
- `created_at` / `updated_at` are `DateTime(timezone=True)`, not null, from the **Built**
  `TimestampMixin` in `backend/app/db.py:26-28`. Immutable (append-only) tables carry `created_at`
  only and inherit from `Base`, like the **Built** `AuditLog` (`backend/app/models.py:273-288`).
- **`version`**: `Integer`, not null, `default=1`, `server_default="1"`, `CHECK version >= 1`, on
  every *mutable* row. Immutable rows have no `version`: `delivery_scope_baselines`,
  `delivery_scope_events`, `platform_idempotency_keys`, `audit_logs`.
- People are the existing **Built** `users` table (`backend/app/models.py:59-74`). No new person
  table; `Person` (never logs in) stays out of delivery entirely.
- **Defaults: every non-timestamp default is declared twice — a Python `default=` *and* a matching
  `server_default=`** — identically in the model and in the migration, because the repo's parity
  test compares server defaults. **Timestamps are the single exception: Python-only**, matching
  `TimestampMixin`, which supplies `default=utc_now` / `onupdate=utc_now` and no server default
  (`backend/app/db.py:26-28`). So `version` is `default=1, server_default="1"`; `write_seq` is
  `default=0, server_default="0"`; `committed` is `default=False, server_default=false()`;
  `reopen_count` is `default=0, server_default="0"`; every `''` text default and every status
  default carries its literal server default too.
- **Every CHECK constraint is named, and both new `audit_logs` FKs are named.** Unnamed CHECKs
  cannot be dropped on downgrade and the repo has a test that asserts no CHECK is unnamed
  (`backend/tests/test_pg_check_constraints.py`). This includes the ones the first draft left
  implicit: `ck_delivery_project_write_seq`, `ck_delivery_baseline_sequence`,
  `ck_delivery_baseline_committed_weight`, `ck_delivery_baseline_task_count`,
  `ck_delivery_scope_event_committed_weight_after`, `ck_delivery_repo_link_provider`,
  `ck_delivery_repo_link_version`, `ck_platform_idempotency_response_status`, and the FKs
  `fk_audit_logs_actor_user_id` / `fk_audit_logs_project_id`. **Donatello records the exact final
  names in this section in his migration commit**, so the schema tests assert names that exist.
- Status/kind/provider vocabularies are module-level tuples beside the **Built** `USER_ROLES`
  pattern (`backend/app/models.py:9-13`). **The existing `f"... in {TUPLE}"` rendering is not safe
  for a single-element tuple**: `('github',)` interpolates a trailing comma and produces invalid
  SQL. Single-value vocabularies — today only `provider` — render as an explicit `IN ('github')`
  (or an SQLAlchemy `in_()` expression); multi-value tuples keep the existing pattern.

### 2.0 Two facts about this codebase that shape every FK decision below

**(a) Users are hard-deleted.** `DELETE /api/v1/users/{user_id}` (**Built**,
`backend/app/routes.py:1200-1242`) permanently removes the row. It refuses self-deletion and the
last active admin, but every other account can genuinely disappear. Delivery cannot assume
"accounts are only ever deactivated".

**(b) SQLite does not enforce foreign keys here.** The existing code already knows it: `delete_user`
deletes `auth_sessions` rows by hand with the comment that SQLite does not enforce the FK and "a
reused user id would otherwise let an old cookie resolve to a new account"
(`backend/app/routes.py:1333`). Delivery inherits exactly that hazard.

Consequences, decided:

- **Historical person references keep `ON DELETE RESTRICT`**: `delivery_projects.created_by_user_id`,
  `delivery_tasks.assignee_user_id` / `submitted_by_user_id` / `accepted_by_user_id`,
  `delivery_repo_links.reserved_by_user_id`, `delivery_scope_baselines.created_by_user_id`,
  `delivery_scope_events.actor_user_id`. Who accepted what must not be erasable or silently
  re-pointed. On PG17 this blocks the delete; on SQLite it does nothing, which is why the next
  point exists.
- **`delete_user` gains an application-level check that runs on both engines.** Before deleting, it
  queries whether the user is referenced by any delivery history column above. If so it refuses with
  **409** `USER_HAS_DELIVERY_HISTORY` and says to disable the account instead (`PATCH active=false`).
  The check lives in code, not in the FK, because SQLite would not raise at all and PG17 would raise
  an `IntegrityError` that surfaces as a 500 rather than a usable error.
- **The check must be inside the serialized transaction, not before it.** The existing
  `with_for_update` is a no-op on SQLite and the handler's first *write* only happens at the end, so
  a naive implementation reads "no delivery history", a concurrent delivery transaction commits one,
  and the delete then proceeds on a stale answer. So `delete_user` acquires in the shared order of
  §3.0.1: **take the SQLite write lock first** (the no-op write, before any history query), **lock
  the `users` row**, **then lock every project where the user holds a membership, in ascending
  `id`**, and only then re-check history and perform the cleanup.
- **Membership cleanup can orphan a project, so it carries the `LAST_MANAGER` guard too.** A user
  with no delivery *history* can still be a project's sole remaining manager; deleting them would
  silently strip the project of management through the cleanup path, bypassing the guard that
  `DELETE /members/{id}` enforces. `delete_user` therefore refuses with **409** `LAST_MANAGER` if
  removing any of the user's memberships would leave that project without a manager.
- **If a membership appears on a project that was not locked** — created between enumerating the
  memberships and taking the locks — the transaction **rolls back and retries** (§3.6). Locking a
  set enumerated before the locks were held is only safe if a changed set is detected, so the
  post-lock re-enumeration is compared against the locked set and a mismatch is a retry, not a
  warning.
- **Otherwise `delete_user` cleans up explicitly, in the same transaction**: it deletes that user's
  `delivery_project_members` rows and `platform_idempotency_keys` rows, and nulls the `SET NULL`
  references (`delivery_project_members.added_by_user_id`, `audit_logs.actor_user_id`). A reused
  SQLite id then inherits no membership, no replayable idempotency key and no attributed audit row
  — the same reasoning, and the same shape, as the existing `auth_sessions` delete.
- **This is the one change W4 makes to legacy `delete_user`**, and it is a listed-style fix in the
  same spirit as the other carry-forwards: the endpoint's success contract and response shape are
  unchanged, with one new refusal path added. Called out here so it is not mistaken for unplanned
  legacy drift.
- **Every FK invariant is also enforced in the service layer, on both engines.** Since SQLite
  ignores `ForeignKeyConstraint`, the constraints below are documentation plus a PG17 backstop —
  they are not the guard. The **service layer is the primary guard** and the only one that behaves
  identically on both engines. See §3.5.

### 2.1 `delivery_projects` → `DeliveryProject`

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `slug` | String(80) | no | — | UNIQUE, indexed. Stable URL key. |
| `name` | String(180) | no | — | |
| `description` | Text | no | `''` | |
| `status` | String(24) | no | `'active'` | `CHECK status in ('active','archived')` |
| `created_by_user_id` | Integer | no | — | FK `users.id` **ON DELETE RESTRICT** |
| `archived_at` | DateTime(tz) | yes | NULL | |
| `version` | Integer | no | `1` | `CHECK version >= 1`. Client-visible; carried in `ETag`/`If-Match`. |
| `write_seq` | Integer | no | `0` | `CHECK write_seq >= 0`. **Internal project write lock** (§3.0). Never serialized in any response, never accepted in any request, never in OpenAPI. Separate from `version` on purpose: it is bumped by *every* write anywhere in the project, so exposing it would make every client's `If-Match` stale constantly. |
| `created_at`, `updated_at` | DateTime(tz) | no | `utc_now` | TimestampMixin |

- UNIQUE: `uq_delivery_project_slug` (`slug`).
- CHECK: `ck_delivery_project_status`, `ck_delivery_project_version`,
  `ck_delivery_project_archived_at`: `(status = 'archived') = (archived_at IS NOT NULL)`, written
  portably as `(status <> 'archived' AND archived_at IS NULL) OR (status = 'archived' AND archived_at IS NOT NULL)`.
- Index: `ix_delivery_projects_status` (`status`).

### 2.2 `delivery_project_members` → `DeliveryProjectMember`

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `project_id` | Integer | no | — | FK `delivery_projects.id` **ON DELETE CASCADE**, indexed |
| `user_id` | Integer | no | — | FK `users.id` **ON DELETE CASCADE**, indexed (PG17 only; `delete_user` deletes these rows explicitly, §2.0) |
| `kind` | String(16) | no | `'member'` | `CHECK kind in ('manager','member')` |
| `added_by_user_id` | Integer | yes | NULL | FK `users.id` **ON DELETE SET NULL** |
| `version` | Integer | no | `1` | `CHECK version >= 1` |
| `created_at`, `updated_at` | DateTime(tz) | no | `utc_now` | |

- UNIQUE: `uq_delivery_member_project_user` (`project_id`, `user_id`) — one membership row per
  person per project. Changing manager↔member is a `PATCH` on the row, never a second row.
- UNIQUE index `uq_delivery_member_project_user` is also what makes "add member" idempotent at the
  DB level, independent of the idempotency store.
- Index: `ix_delivery_members_user_project` (`user_id`, `project_id`) — drives "projects I can see".
- Membership is an **assignment, not an account role** (brief). It never changes `users.role`.

**"Only admin/manager accounts may hold manager" — how this is enforced.** The constraint spans
two tables, so no `CHECK` can express it. Enforcement is layered:

1. **Authorization never trusts the row alone.** `project_authority()` (§4) resolves manager
   authority as `membership.kind == 'manager' AND users.role IN ('admin','manager')`, evaluated
   per request against the live `users` row. A `viewer` holding a stale `kind='manager'` row has
   **member** authority and nothing more. This makes the invariant a data-hygiene issue, not a
   security hole, which is the point.
2. **Write-time check.** `POST`/`PATCH` on members rejects `kind='manager'` for a target whose
   `users.role` is `viewer` with **422** `MEMBER_ROLE_NOT_ELIGIBLE`.
3. **Assertion, not hope.** The authz fixture asserts case 1 directly (demote an account to
   `viewer`, leave the row, prove manager actions now 404/409).

A composite-FK backstop was considered and rejected (§10 decision 2): it would not be enforced on
SQLite anyway, and authorization already ignores the stale row.

### 2.3 `delivery_milestones` → `DeliveryMilestone`

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `project_id` | Integer | no | — | FK `delivery_projects.id` **ON DELETE CASCADE** |
| `title` | String(180) | no | — | |
| `description` | Text | no | `''` | |
| `due_date` | Date | yes | NULL | |
| `sort_order` | Integer | no | `0` | |
| `status` | String(24) | no | `'open'` | `CHECK status in ('open','closed')` |
| `version` | Integer | no | `1` | `CHECK version >= 1` |
| `created_at`, `updated_at` | DateTime(tz) | no | `utc_now` | |

- UNIQUE: `uq_delivery_milestone_project_title` (`project_id`, `title`).
- UNIQUE: `uq_delivery_milestone_id_project` (`id`, `project_id`) — exists **only** so
  `delivery_tasks` can carry a composite FK (§2.4). SQLite requires this index for the child FK to
  resolve; PG17 requires it too.
- CHECK: `ck_delivery_milestone_status`, `ck_delivery_milestone_version`.
- Index: `ix_delivery_milestones_project_order` (`project_id`, `sort_order`, `id`).

### 2.4 `delivery_tasks` → `DeliveryTask`

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `project_id` | Integer | no | — | FK `delivery_projects.id` **ON DELETE CASCADE** |
| `milestone_id` | Integer | yes | NULL | composite FK, see below |
| `title` | String(240) | no | — | |
| `description` | Text | no | `''` | |
| `weight` | Integer | no | `1` | `CHECK weight > 0 AND weight <= 1000`. Fixed once committed (§5). |
| `committed` | Boolean | no | `false` | In the committed scope baseline iff true |
| `assignee_user_id` | Integer | yes | NULL | FK `users.id` **ON DELETE RESTRICT** |
| `status` | String(24) | no | `'todo'` | `CHECK status in ('todo','in_progress','in_review','accepted')` |
| `submitted_by_user_id` | Integer | yes | NULL | FK `users.id` **ON DELETE RESTRICT** |
| `submitted_at` | DateTime(tz) | yes | NULL | |
| `accepted_by_user_id` | Integer | yes | NULL | FK `users.id` **ON DELETE RESTRICT** |
| `accepted_at` | DateTime(tz) | yes | NULL | |
| `reopen_count` | Integer | no | `0` | `CHECK reopen_count >= 0`. Denormalized counter; the history of record is `delivery_scope_events`. |
| `version` | Integer | no | `1` | `CHECK version >= 1` |
| `created_at`, `updated_at` | DateTime(tz) | no | `utc_now` | |

**Composite FK for milestone containment.** `ForeignKeyConstraint(["milestone_id", "project_id"],
["delivery_milestones.id", "delivery_milestones.project_id"], ondelete="RESTRICT",
name="fk_delivery_task_milestone")`. On PG17 this makes "a task's milestone belongs to the task's
project" a database invariant and makes a non-empty milestone undeletable. **On SQLite it enforces
nothing** (§2.0b), so the service layer checks containment and emptiness itself on both engines
(§3.5) and the API returns **409** `MILESTONE_NOT_EMPTY` / **404** on a foreign `milestone_id` from
that check, never from a driver error. Deleting the project cascades on PG17 and is done explicitly
in code on SQLite.

CHECK constraints (all written without `IS DISTINCT FROM`, which SQLite lacks):

| Name | Expression | Why |
|---|---|---|
| `ck_delivery_task_status` | `status in ('todo','in_progress','in_review','accepted')` | lifecycle vocabulary |
| `ck_delivery_task_weight` | `weight > 0 and weight <= 1000` | fixed positive integer weight, with an upper bound so no plausible number of tasks can overflow an aggregate. The API rejects anything outside the range with **422** `WEIGHT_INVALID` before the DB sees it; the CHECK is the backstop. |
| `ck_delivery_task_version` | `version >= 1` | |
| `ck_delivery_task_reopen_count` | `reopen_count >= 0` | |
| `ck_delivery_task_submitted_fields` | `status not in ('in_review','accepted') or (submitted_by_user_id is not null and submitted_at is not null)` | a reviewable task always names its submitter |
| `ck_delivery_task_accepted_fields` | `(status <> 'accepted' and accepted_by_user_id is null and accepted_at is null) or (status = 'accepted' and accepted_by_user_id is not null and accepted_at is not null)` | acceptance fields exist iff accepted; reopen clears them |
| `ck_delivery_task_no_self_accept` | `accepted_by_user_id is null or submitted_by_user_id is null or accepted_by_user_id <> submitted_by_user_id` | **DB backstop** for "the submitter cannot accept", so no code path can ever persist a self-accepted row |

Indexes:

- `ix_delivery_tasks_project_committed_status` (`project_id`, `committed`, `status`) — serves the
  whole progress aggregate in §6 from one index.
- `ix_delivery_tasks_project_milestone` (`project_id`, `milestone_id`).
- `ix_delivery_tasks_assignee_status` (`assignee_user_id`, `status`) — "my work" and the
  object-level assignment check.
- `ix_delivery_tasks_project_status` (`project_id`, `status`) — the review queue.

**Status lifecycle.** `todo → in_progress → in_review → accepted`, plus `in_review → in_progress`
and `accepted → in_progress` (reopen). Also `in_progress → todo` (manager unassigns/parks). No
other edge exists; anything else is **409** `INVALID_TRANSITION`. `accepted` is not terminal —
reopen is the only way out of it, and it is recorded.

### 2.5 `delivery_scope_baselines` → `DeliveryScopeBaseline` (append-only)

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `project_id` | Integer | no | — | FK `delivery_projects.id` **ON DELETE CASCADE** |
| `sequence` | Integer | no | — | 1 = original baseline; `CHECK sequence >= 1` |
| `committed_weight` | **BigInteger** | no | — | `CHECK committed_weight >= 0` (`ck_delivery_baseline_committed_weight`). BigInteger because it is a *stored aggregate*: individually valid `Integer` task weights can sum past `Integer` range, and the sum is what gets persisted. |
| `committed_task_count` | Integer | no | — | `CHECK committed_task_count >= 0` |
| `task_ids_json` | Text | no | `'[]'` | JSON array of committed task ids at snapshot time |
| `reason` | Text | no | `''` | |
| `created_by_user_id` | Integer | no | — | FK `users.id` **ON DELETE RESTRICT** |
| `created_at` | DateTime(tz) | no | `utc_now` | no `updated_at`, no `version` — rows never change |

- UNIQUE: `uq_delivery_baseline_project_sequence` (`project_id`, `sequence`) — this is also the
  concurrency guard on re-baselining: two concurrent baseline writes collide here, not in a lock.
- Index: `ix_delivery_baselines_project_sequence` (`project_id`, `sequence`).

The **current** baseline is `MAX(sequence)` for the project. Nothing is ever rewritten, so "what
did we originally commit to" survives every re-baseline.

### 2.6 `delivery_scope_events` → `DeliveryScopeEvent` (append-only)

Scope-change **and** reopen history in one table: both answer "why does the denominator or the
numerator differ from the baseline", and splitting them would make §6's activity read two queries.

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `project_id` | Integer | no | — | FK `delivery_projects.id` **ON DELETE CASCADE**, indexed |
| `task_id` | Integer | yes | NULL | FK `delivery_tasks.id` **ON DELETE SET NULL** — history outlives a deleted uncommitted task |
| `task_title` | String(240) | yes | NULL | snapshot, so a SET NULL row is still readable |
| `kind` | String(32) | no | — | see vocabulary below |
| `actor_user_id` | Integer | no | — | FK `users.id` **ON DELETE RESTRICT** |
| `from_weight` | Integer | yes | NULL | |
| `to_weight` | Integer | yes | NULL | |
| `from_status` | String(24) | yes | NULL | |
| `to_status` | String(24) | yes | NULL | |
| `committed_weight_after` | **BigInteger** | no | — | `CHECK committed_weight_after >= 0` (`ck_delivery_scope_event_committed_weight_after`); running denominator so history reads without replay. BigInteger for the same reason as the baseline aggregate. |
| `reason` | Text | no | `''` | required non-empty by the API for `reopened` and `task_uncommitted` |
| `created_at` | DateTime(tz) | no | `utc_now` | no `version` |

- `CHECK ck_delivery_scope_event_kind`: `kind in ('baseline_set','task_committed','task_uncommitted','weight_changed','task_removed','reopened')`.
- Index: `ix_delivery_scope_events_project_created` (`project_id`, `created_at`, `id`) — the
  activity feed and the §6 counters.
- Index: `ix_delivery_scope_events_task` (`task_id`).

Every row is written in the **same transaction** as the effect it describes. A scope event without
its effect, or an effect without its event, is a bug the tests assert against.

### 2.7 `delivery_repo_links` → `DeliveryRepoLink`

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `project_id` | Integer | no | — | FK `delivery_projects.id` **ON DELETE CASCADE**, **UNIQUE** |
| `provider` | String(32) | no | — | `CHECK provider in ('github')` |
| `provider_repo_id` | String(64) | no | — | the provider's **immutable** id, stored as text (GitHub node ids are strings, not ints) |
| `provider_repo_name` | String(200) | yes | NULL | display only, may go stale, **never** a key |
| `reserved_by_user_id` | Integer | no | — | FK `users.id` **ON DELETE RESTRICT** |
| `version` | Integer | no | `1` | `CHECK version >= 1` |
| `created_at`, `updated_at` | DateTime(tz) | no | `utc_now` | |

- UNIQUE: `uq_delivery_repo_link_project` (`project_id`) — **one repo link per project**.
- UNIQUE: `uq_delivery_repo_link_provider_repo` (`provider`, `provider_repo_id`) — **one project
  per repo**, globally. Together these are the reservation: the pair of unique constraints *is*
  the guarantee, with no application-side "check then insert" race.
- CHECK `ck_delivery_repo_link_id_nonblank`: `length(trim(provider_repo_id)) > 0`.
- `provider_repo_id` and `provider` are immutable: no endpoint patches them. Re-pointing a project
  is `DELETE` then `POST`, which leaves an audit trail of both.

### 2.8 `platform_idempotency_keys` → `IdempotencyRecord` (append-only)

Named `platform_` rather than `delivery_` because every `/api/v1/platform` write uses it, not just
delivery (ADR 0003 decision 12). It cannot clash with any legacy table (§10 decision 1).

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `id` | Integer | no | — | PK |
| `user_id` | Integer | no | — | FK `users.id` **ON DELETE CASCADE** (PG17 only; `delete_user` deletes these rows explicitly, §2.0, so a reused SQLite id cannot replay a stranger's key) |
| `key` | String(200) | no | — | client-supplied `Idempotency-Key` |
| `method` | String(8) | no | — | `POST`/`DELETE`/`PATCH` |
| `route` | String(200) | no | — | matched **route template**, e.g. `/api/v1/platform/projects/{project_id}/tasks` |
| `request_hash` | String(64) | no | — | SHA-256 hex over canonicalized `(method, route template, path params, sorted JSON body)` |
| `response_status` | Integer | no | — | `CHECK response_status between 100 and 599` |
| `response_body_json` | Text | no | — | the exact `{data, meta, error}` body that was returned |
| `created_at` | DateTime(tz) | no | `utc_now` | no `updated_at`, no `version` |

- UNIQUE: `uq_platform_idempotency_user_key` (`user_id`, `key`) — exactly as specified. Keys are
  scoped per account, so one user's key choice can never collide with or replay another's.
- CHECK `ck_platform_idempotency_key_nonblank`: `length(trim(key)) > 0`.
- CHECK `ck_platform_idempotency_response_status`: `response_status between 100 and 599`.
- Index: `ix_platform_idempotency_created_at` (`created_at`) — for a later reaper job. W4 does not
  reap; retention is deferred (§10 decision 4).

### 2.9 Audit extension (existing table, not a new one)

The **Built** `audit_logs` table (`backend/app/models.py:273-288`: `actor` String(80), `action`
String(120), `resource` String(120), `detail_json` Text, `created_at`) is extended, not replaced —
the brief and ROADMAP both say extend. The **Built** writer `_audit()`
(`backend/app/routes.py:992-1001`) keeps working unchanged.

**Exactly two nullable columns are added, plus one index:**

| Column | Type | Null | Default | Notes |
|---|---|---|---|---|
| `actor_user_id` | Integer | **yes** | NULL | FK `fk_audit_logs_actor_user_id` → `users.id` **ON DELETE SET NULL**. Numeric actor for joins; `actor` keeps carrying the username string exactly as today. |
| `project_id` | Integer | **yes** | NULL | FK `fk_audit_logs_project_id` → `delivery_projects.id` **ON DELETE SET NULL**. Lets "every audit event for this project" be an indexed query. |

- Index: `ix_audit_logs_project_created` (`project_id`, `created_at`, `id`).
- Both are nullable with no server default, so no existing row is invalidated.

**How each engine actually gets these columns — corrected from the first draft.** Alembic in this
repo runs **only on PostgreSQL**: `env.py` refuses any non-PostgreSQL URL outright with "This schema
is PostgreSQL-only; refusing to migrate it" (`backend/migrations/env.py:244-249`). So:

- **PG17:** ordinary `op.add_column` with the named `SET NULL` FKs plus the index, in
  `0003_delivery_core`. Upgrade creates `delivery_projects` **before** the `project_id` FK; downgrade
  drops the index, both named FKs and both columns **before** dropping the delivery tables, and
  children before parents. Original audit rows and their original columns survive both directions.
  Alembic's `render_as_batch=True` (`backend/migrations/env.py:315`) guides *generated* migrations
  and does not wrap handwritten operations, so the ordering above is written out explicitly.
- **SQLite:** the schema comes from `Base.metadata.create_all()` at startup, not from Alembic
  (`backend/app/bootstrap.py:213-224`). A fresh SQLite file therefore gets all eight delivery tables
  and both audit columns automatically. **An existing SQLite file does not** — `create_all` never
  adds a column to a table that already exists, which is exactly why the two legacy rebuilds
  (`migrate_off_day`, `migrate_report_rating`) sit beside it.

**Jorvis's ruling, built:** an existing SQLite file is **never** upgraded automatically on boot. The
two halves are:

- **An explicit opt-in command**, `python -m backend.app.db upgrade-sqlite <path>`
  (`upgrade_sqlite_audit_columns` in `backend/app/db.py`) — the only thing that writes the change. It
  has to be typed, at a file the operator names, and it **refuses the app's default `dashboard.db`,
  however it is spelled**, along with a path that is not an existing regular file and a file that is
  not a SQLite database by its own header. All three refusals land before any connection is opened,
  so a refused run never creates or clobbers a file. It adds both nullable columns (with their named
  `SET NULL` FKs as column-level `REFERENCES`, the only form `ALTER TABLE ADD COLUMN` accepts, so
  existing rows are preserved and the table is never rebuilt) plus the index, inside one
  `BEGIN IMMEDIATE` transaction, and is idempotent.
- **A boot check that refuses to start**, in `init_db()` (`backend/app/bootstrap.py`): on SQLite it
  tests `audit_logs` for the two columns *before* the two legacy rebuilds and before `create_all`, so
  a refused boot has **written nothing at all**, and raises with the message naming the command
  above. A fresh or in-memory database has no `audit_logs` table yet and starts normally —
  `create_all` builds it complete.

No production SQLite file is in W4 scope either way, and `:8001` stays untouched regardless.

**Nothing else is added.** The remaining needs fit existing fields:

- `resource` carries `"delivery_task:42"`, `"delivery_project:7"`, `"delivery_repo_link:3"` —
  within String(120).
- `action` carries `"delivery.task.accepted"`, `"delivery.task.reopened"`,
  `"delivery.scope.committed"`, `"delivery.scope.uncommitted"`, `"delivery.scope.weight_changed"`,
  `"delivery.scope.baseline_set"`, `"delivery.member.added"`, `"delivery.repo_link.created"` —
  within String(120).
- `detail_json` carries the before/after payload: `from_status`, `to_status`, `from_weight`,
  `to_weight`, `version_before`, `version_after`, `submitted_by_user_id`, `reason`.

Required audits — the brief calls for auditing every acceptance and every scope change: acceptance, reopen,
commit, uncommit, weight change, baseline set, membership change and repo-link create/delete —
each written in the **same transaction** as its effect. A test asserts the transaction boundary by
forcing a post-effect failure and proving neither the effect nor the audit row survives.

### 2.10 Final constraint names (as built, per §10 item 7)

Every name §2.1–§2.9 gives is kept verbatim. These are the twelve §2 left implicit, as `0003` and
`models.py` actually name them. The table part follows the **singular** form each table's named
siblings already use, so a table's constraints read as one family.

| Name | Table | Expression / target |
|---|---|---|
| `ck_delivery_project_write_seq` | `delivery_projects` | `write_seq >= 0` |
| `ck_delivery_member_kind` | `delivery_project_members` | `kind in ('manager', 'member')` |
| `ck_delivery_member_version` | `delivery_project_members` | `version >= 1` |
| `ck_delivery_baseline_sequence` | `delivery_scope_baselines` | `sequence >= 1` |
| `ck_delivery_baseline_committed_weight` | `delivery_scope_baselines` | `committed_weight >= 0` |
| `ck_delivery_baseline_task_count` | `delivery_scope_baselines` | `committed_task_count >= 0` |
| `ck_delivery_scope_event_committed_weight_after` | `delivery_scope_events` | `committed_weight_after >= 0` |
| `ck_delivery_repo_link_provider` | `delivery_repo_links` | `provider in ('github')` |
| `ck_delivery_repo_link_version` | `delivery_repo_links` | `version >= 1` |
| `ck_platform_idempotency_response_status` | `platform_idempotency_keys` | `response_status between 100 and 599` |
| `fk_audit_logs_actor_user_id` | `audit_logs` | `actor_user_id` → `users.id`, `ON DELETE SET NULL` |
| `fk_audit_logs_project_id` | `audit_logs` | `project_id` → `delivery_projects.id`, `ON DELETE SET NULL` |

Apart from `fk_delivery_task_milestone` — named above in §2.4 because the composite constraint is
declared explicitly — every other foreign key in the eight new tables keeps the server's generated
name: they are only ever dropped by `DROP TABLE`, so the downgrade never has to name them. No index or UNIQUE constraint was
added beyond the names §2 already gives — each bare "indexed" note there is served by the leading
column(s) of a named constraint or index.

---

## 3. Concurrency (must hold on PG17 **and** SQLite)

No `SELECT ... FOR UPDATE` anywhere in the delivery write paths. SQLite does not have it, and both
engines are required. Three primitives only: the **project write lock** (§3.0), **conditional
UPDATE on `version`**, and **unique constraints**.

### 3.0 The project write lock — serialize writes per project

Row-level `version` checks protect a single row. They do **not** protect project-wide invariants,
and several of ours are project-wide: `LAST_MANAGER` (demote/remove races another demote),
`MEMBER_HAS_TASKS` (remove races a concurrent assignment to that member),
`MILESTONE_NOT_EMPTY` (delete races a concurrent task create into it), and both
`delivery_scope_events.committed_weight_after` and the baseline snapshot, which read an aggregate
over sibling rows. Under PG17 READ COMMITTED every one of these is a read-then-write race: two
transactions each see a valid precondition and both commit.

**Rule: every delivery write inside a project takes the project write lock first.**

```sql
UPDATE delivery_projects
   SET write_seq = write_seq + 1
 WHERE id = :project_id;
```

- 0 rows → the project does not exist (or was deleted mid-flight) → **404** generic.
- This is an unconditional write to the project row, so on PG17 a second transaction's identical
  statement **blocks** on that row until the first commits, then proceeds and sees its effects. On
  SQLite the write transaction is serialized engine-wide, which is strictly stronger. One statement,
  same guarantee, no engine branch — and no `FOR UPDATE`.
- `write_seq` is internal (§2.1): not in any response, not accepted in any request, not in OpenAPI.
  It is a lock, not a concurrency token. The client-facing optimistic token stays `version`.
- **The lock update must preserve `updated_at`**: write it as
  `SET write_seq = write_seq + 1, updated_at = updated_at`. `TimestampMixin.updated_at` carries
  `onupdate=utc_now` (`backend/app/db.py:28`), so without the explicit self-assignment every
  lock acquisition would bump a client-visible timestamp without changing `version` — a project
  that looks edited because somebody renamed a task in it.

### 3.0.1 One shared lock order

Mixed lock order between two code paths is how deadlocks happen on PG17. The existing code already
cares about this — `delete_user` takes the `users` row before touching `auth_sessions` specifically
to mirror `change_password` (`backend/app/routes.py:1172-1178`). W4 makes that discipline explicit
and global. **Every write path in the application, delivery and legacy alike, acquires in this
order and never the reverse:**

1. **`users` rows, in ascending `id`.**
2. **`delivery_projects` rows, in ascending `id`.**
3. **Child delivery rows** (members, milestones, tasks, repo links, scope rows).
4. **`auth_sessions` rows.**

Consequences, spelled out:

- **Every delivery write locks the actor's `users` row — and any referenced user's row — before the
  project lock.** "Referenced" means the assignee, the member being added/changed/removed, or any
  other user id in the request body. Several users means ascending `id`, always.
- **On PG17 the `users` lock is `FOR SHARE`**, not `FOR UPDATE` and not `FOR KEY SHARE`: delivery
  needs the account to keep existing *with its current `role` and `active` flag* for the duration,
  not exclusive ownership of it. `FOR SHARE` blocks a concurrent role change, an `active` flip and a
  delete, while still letting two concurrent delivery writes by the same actor proceed — which `FOR
  UPDATE` would needlessly serialize. `FOR KEY SHARE` was the first draft and is the wrong mode
  here: it only blocks changes to *key* columns, so a concurrent role change would slip straight
  past it. The implementation bug was separate and worth stating precisely: the code called
  `with_for_update(key_share=True)` **without `read=True`**, and in SQLAlchemy those two flags are
  independent — `key_share` alone selects the *exclusive* `FOR NO KEY UPDATE`, `read=True` alone
  gives `FOR SHARE`, and both together give `FOR KEY SHARE`. So the statement that actually reached
  PG17 was `FOR NO KEY UPDATE`, which serialized same-actor writes across projects.
  The lock is therefore `with_for_update(read=True)`, with `ORDER BY id` inside the locking SELECT
  so the server really takes the rows in the stated order.
- **`delete_user` is the one path that takes `FOR UPDATE`** on the `users` rows (ascending `id` when
  the acting admin's own row is locked too): unlike a delivery write it takes exclusive ownership of
  the row it is about to remove, and the repo's existing lock-order test asserts that exact clause.
- **On SQLite there are no row locks**, so position 1 is instead satisfied by making **the first
  statement of the transaction a no-op write**, which acquires the engine-wide write lock up front
  rather than at first flush. That no-op write preserves `updated_at` by self-assignment, exactly as
  the `write_seq` update does.
- **Reads take no locks at all.**

### 3.0.2 Ordering and re-evaluation within a request

1. **Idempotency replay lookup happens before any lock** (cheap early exit for the common retry)
   **and again after the locks are held** (the first lookup may have missed a duplicate still in
   flight). See §3.2.
2. **Take the `users` locks, then the project lock**, per §3.0.1.
3. **Refresh every ORM object loaded before the lock.** The session is configured
   `expire_on_commit=False` (`backend/app/db.py:34`), so a repeated `SELECT` returns the *cached*
   instance and a pre-lock read can silently survive into the post-lock decision. After acquiring
   the locks, `session.expire_all()` (or `populate_existing=True` on each re-read) — **including the
   actor's own `User` object**, whose `role` and `active` the authorization decision depends on.
   This is the difference between re-reading and actually re-reading.
4. **Re-evaluate authorization.** Membership, role and `active` may all have changed between the
   request's first authority resolution and acquiring the locks; the decision that counts is the one
   made while holding them, against refreshed objects.
5. **Re-evaluate every invariant** — manager counts, task counts per member and per milestone,
   committed aggregates. A precondition read before the lock is worthless.
6. **Then** issue the row-level conditional `UPDATE ... WHERE version = ?` on the child row.

### 3.0.3 The one exemption: project creation

`POST /api/v1/platform/projects` has no pre-existing project row to lock, and must not invent one.
It locks the actor's `users` row, then relies on `uq_delivery_project_slug` and
`uq_platform_idempotency_user_key` for its serialization. Its inserts — the project, the creator's
`kind='manager'` membership, the audit row — and its **idempotency receipt all stay in one
transaction**, so the receipt still cannot exist without the project or the project without the
receipt.

### 3.1 Conditional version update

```sql
UPDATE delivery_tasks
   SET status = :new_status,
       version = version + 1,
       updated_at = :now
       -- plus whatever else this command sets
 WHERE id = :task_id
   AND version = :expected_version;
```

- Issued via Core `update()` with `synchronize_session=False`; the ORM object is expired and
  re-read afterwards so the response carries the committed row.
- **0 rows affected is never silently ignored.** The handler re-reads the row by id *in the same
  transaction* and classifies:
  - row absent → **404** generic (it was deleted, or never visible to this actor);
  - row present, `version <> expected` → **412** `VERSION_CONFLICT`, with
    `error.details.current_version`;
  - row present, version matches but a guard predicate failed → the specific **409** for that
    guard (§3.3).
- `version` starts at 1 and only ever increments by 1 per committed write. A client's `If-Match`
  is the integer it last read; the response `ETag` is the new one.

This is engine-neutral: on PG17 the `WHERE version = ?` loses the race under READ COMMITTED and
reports 0 rows; on SQLite the writer serializes and the later transaction sees the bumped version
and reports 0 rows. Same observable outcome, no engine branch in the code.

### 3.2 Idempotency insert guarded by the unique constraint

One request, one transaction:

1. Resolve the actor and authorization.
2. `SELECT` `platform_idempotency_keys` by (`user_id`, `key`) — **before** the project lock.
   - Found, `request_hash` matches → **replay**: return the stored `response_status` and
     `response_body_json` verbatim, plus `Idempotency-Replayed: true`. No effect, no new audit row,
     no lock taken.
   - Found, `request_hash` differs → **409** `IDEMPOTENCY_KEY_REUSED`.
3. Not found → take the project write lock (§3.0), then **repeat the lookup**. A duplicate that was
   mid-flight during step 2 has committed by the time the lock is released to us, so this second
   lookup is what actually makes concurrent duplicates replay rather than double-apply.
4. Still not found → re-evaluate authorization and invariants, perform the effect, build the
   response body, `INSERT` the idempotency row carrying that exact body, **then one `COMMIT`**. The
   effect and its receipt are atomic: there is no window where the row exists without the effect or
   the effect without the row.
5. `IntegrityError` on that insert (concurrent duplicate) → `ROLLBACK`, re-`SELECT` by
   (`user_id`, `key`):
   - found and hash matches → replay the winner's stored response (this is the **"concurrent
     duplicate resolves to replay"** path);
   - found and hash differs → **409** `IDEMPOTENCY_KEY_REUSED`;
   - absent (the winner rolled back) → retry the whole handler **once**; if it collides again and
     still finds nothing, **409** `IDEMPOTENCY_IN_PROGRESS`.

**Any rollback re-checks the key, not just an idempotency collision.** A concurrent duplicate create
often trips a *different* unique constraint first — `uq_delivery_project_slug` (`SLUG_TAKEN`) or
`uq_delivery_member_project_user` (`ALREADY_MEMBER`) — and a duplicate update can lose the
`version` race and look like a **412**. In all of those cases the handler **rolls back, re-reads
(`user_id`, `key`), and replays the stored response if it is now present**, returning the original
201/200 rather than a spurious 409 or 412. A retry of a request that already succeeded must never
surface as a conflict just because the conflict surfaced on a different constraint. Only when no
idempotency row exists does the underlying `SLUG_TAKEN` / `ALREADY_MEMBER` / `VERSION_CONFLICT`
reach the client.

**`Idempotency-Key` is optional on updates and honoured identically**, with one ordering rule: the
key is checked **before** `If-Match` staleness. A client that retries a `PATCH` whose first attempt
succeeded is holding the pre-write version, so its `If-Match` is legitimately stale; replaying the
stored response is correct and returning 412 is not. Precedence on an update is therefore:
replay (if the key matches) → 409 (if the key is reused with a different body) → 428 (no `If-Match`)
→ 412 (stale).

On PG17 the loser's `INSERT` blocks on the unique index until the winner commits, then raises. On
SQLite the loser's write transaction fails outright. Both land in step 4. `ON CONFLICT` is
deliberately not used: it would need per-engine SQL and would hide whether a row was written.

**A replay is a response, so it is authorized like one.** Before *any* stored receipt is returned —
the early lookup, the post-lock lookup and the rollback re-check alike — the actor's current
authorization for that route and object is re-resolved from live rows: the account still exists and
is active, its live `role` still satisfies the route's area requirement, and its object authority on
this project still satisfies the route's. A demoted manager retrying yesterday's create would
otherwise get its `201` back, receipt and all. What a replay deliberately does **not** re-run is
version and state preconditions: those belong to the effect, and a replay has no effect.

**The fingerprint preserves which fields were sent.** A `PATCH` model fills every unsent field with
`None`, so hashing the whole model makes `{"description": "x"}` and
`{"description": "x", "assignee_user_id": null}` identical — and the second request would replay the
first instead of being refused as a changed body. Canonicalization uses `exclude_unset=True`, which
keeps "omitted" and "explicitly null" distinct.

Because the stored body must be the final body, handlers build the response dict *before* commit.
`get_db` must therefore hand the handler a session it does not auto-commit mid-request — asserted
by a test that a mid-handler exception leaves zero delivery rows, zero audit rows and zero
idempotency rows.

### 3.3 Acceptance is one conditional update that also checks the submitter

Acceptance is not "read, check, write". The self-acceptance refusal lives **inside** the UPDATE
predicate, so no interleaving can produce a self-accepted row:

```sql
UPDATE delivery_tasks
   SET status = 'accepted',
       accepted_by_user_id = :actor_id,
       accepted_at = :now,
       version = version + 1,
       updated_at = :now
 WHERE id = :task_id
   AND project_id = :project_id
   AND version = :expected_version
   AND status = 'in_review'
   AND submitted_by_user_id IS NOT NULL
   AND submitted_by_user_id <> :actor_id;
```

0 rows → re-read and classify, in this order:

| Observed state | Response |
|---|---|
| row absent | **404** generic |
| `version <> expected` | **412** `VERSION_CONFLICT` |
| `submitted_by_user_id = actor_id` | **409** `SELF_ACCEPTANCE_FORBIDDEN` |
| `status <> 'in_review'` | **409** `TASK_NOT_IN_REVIEW` |

`ck_delivery_task_no_self_accept` (§2.4) is the second line of defence: even a future code path
that forgot the predicate cannot commit a self-accepted row — it gets an `IntegrityError`, which
the handler maps to **409** `SELF_ACCEPTANCE_FORBIDDEN` rather than a 500.

### 3.4 Other guards expressed as predicates, not reads

- **Submit**: `AND status = 'in_progress' AND version = :expected`, setting
  `submitted_by_user_id = :actor_id`, `submitted_at = :now`, `status = 'in_review'`. Submission is
  allowed from `in_progress` **only**, matching the lifecycle in §2.4 — there is no `todo → in_review`
  edge. Submitting a `todo` task is **409** `INVALID_TRANSITION`; the assignee moves it to
  `in_progress` first.
- **Reopen**: `AND status in ('in_review','accepted') AND version = :expected`, setting
  `status = 'in_progress'`, `accepted_by_user_id = NULL`, `accepted_at = NULL`,
  `submitted_by_user_id = NULL`, `submitted_at = NULL`, `reopen_count = reopen_count + 1`.
  Clearing `submitted_by_user_id` is intentional: after a reopen the *next* submitter is recorded,
  so the previous submitter is no longer barred from accepting someone else's resubmission.
- **Weight change**: `AND committed = false AND version = :expected`. A committed task's weight is
  fixed; attempting it on a committed task is **409** `WEIGHT_IMMUTABLE` (weights are "fixed" per
  the brief, and the denominator must not move without a scope event).
- **Commit / uncommit**: `AND committed = :expected_before AND version = :expected`; a no-op
  repeat is **409** `SCOPE_UNCHANGED` rather than a silent success, so scope history stays honest.
- **Baseline set**: no row to version-check; `uq_delivery_baseline_project_sequence` is the guard,
  and the project's own `version` is bumped by the same conditional update so `If-Match` applies.

### 3.5 Service-layer enforcement of every FK and containment invariant

Because SQLite does not enforce foreign keys (§2.0b), **the service layer is the primary guard on
both engines** and the declared constraints are a PG17 backstop. Each check below runs *after* the
project write lock (§3.0), so it cannot be invalidated by a concurrent writer, and each maps to a
specific response rather than to a driver error:

| Invariant | Check | Failure |
|---|---|---|
| Milestone belongs to this project | `SELECT 1 FROM delivery_milestones WHERE id = ? AND project_id = ?` | **404** generic (a foreign milestone id must not confirm that it exists) |
| Milestone is empty before delete | `SELECT COUNT(*) FROM delivery_tasks WHERE milestone_id = ?` | **409** `MILESTONE_NOT_EMPTY` |
| Task belongs to this project | `WHERE id = ? AND project_id = ?` on every task route, including the conditional UPDATE predicates | **404** generic |
| Referenced `user_id` exists and is active | `SELECT ... FROM users WHERE id = ? AND active` | **404** generic |
| Assignee is a member of this project | `SELECT 1 FROM delivery_project_members WHERE project_id = ? AND user_id = ?` | **409** `ASSIGNEE_NOT_MEMBER` |
| Member being removed holds no tasks | `SELECT COUNT(*) FROM delivery_tasks WHERE project_id = ? AND assignee_user_id = ?` | **409** `MEMBER_HAS_TASKS` |
| Project retains at least one manager | `SELECT COUNT(*) ... WHERE project_id = ? AND kind = 'manager'` | **409** `LAST_MANAGER` |
| Repo link is free | the two unique constraints in §2.7 **plus** a pre-check | **409** `REPO_ALREADY_LINKED` / `PROJECT_ALREADY_LINKED` |

An `IntegrityError` from any declared constraint is therefore a **bug**, not a flow: it means a
service-layer check is missing. Handlers map it to the matching 409 rather than a 500 so it fails
safely, and the PG17 test suite asserts that the service check fires *first* — a test that only
proves PG17 rejects the row proves nothing about SQLite.

### 3.6 Lock contention is not a conflict — bounded whole-transaction retry

The failure modes in §3.1–§3.3 are *logical* conflicts, reported as 409/412. Lock contention is a
different thing entirely and must not be reported as either: nothing is wrong with the request.

- **SQLite** raises `OperationalError` — `database is locked` / `database is busy` (`SQLITE_BUSY`)
  — when it cannot get the write lock, and can also invalidate a transaction's read snapshot, which
  surfaces as the same error class rather than as an `IntegrityError`.
- **PG17** raises deadlock (`40P01`) and serialization failures (`40001`).

**Rule: all of these roll back and retry the whole transaction, up to 3 attempts total.** A retry is
a fresh transaction from the top, not a resumed one — which means re-running, in order:
the idempotency lookup, the lock acquisition, the ORM refresh, **authorization**, and every
invariant check. Reusing any value read in the failed attempt defeats the point of retrying.

When the attempts run out, the response is **503 `WRITE_CONFLICT_RETRY`** with **`Retry-After: 1`**.
503 rather than 409 because the request is valid and retrying it is expected to succeed; the header
tells a client exactly that. (This is the second reason the generic `HTTPException` handler must stop
dropping `exc.headers`, §5.4.)

Retry is confined to the write transaction. It never replays a side effect: the idempotency lookup
at the top of each attempt means a retry that races a duplicate still resolves to one effect.

---

## 4. Authorization

### 4.1 The single role→area map

`backend/app/permissions.py` (**Built**) gains `"projects"` in `PLATFORM_AREAS` and in
`_PLATFORM_ROLE_AREAS`. No second map, no per-route role lists:

| Role (`users.role`) | Product tier | `projects` area |
|---|---|---|
| `admin` | Global Admin | `read`, `write` |
| `manager` | Project Manager | `read`, `write` |
| `viewer` | User | `read` only |
| unknown | denied | none |

`areas_for_role()` picks the new area up automatically, so login/session payloads and
Michelangelo's nav gate on the same data (`backend/app/platform/routes.py:45-53`, **Built**). Every
delivery route depends on `require_area("projects")` or `require_area("projects", write=True)`,
which already raises generic **404** on a denied area (`backend/app/permissions.py:83-93`, **Built**).

**The one deliberate asymmetry, spelled out:** a `viewer` has no `write` on `projects`, yet must be
able to update and submit tasks assigned to them. Those two routes therefore gate on
`require_area("projects")` (**read**) and then authorize at the object level by assignment. Every
other write route gates on `write`. A `viewer` hitting any other write route gets the area's
generic **404**, not a 403, because that path discloses nothing.

### 4.2 Object-level authority

```
project_authority(user, project) -> "admin" | "manager" | "member" | "none"
```

- `user.role == "admin"` → `"admin"` on **every** project (Global Admin sees and manages all).
- membership row exists with `kind == "manager"` **and** `user.role in ("admin","manager")` →
  `"manager"`.
- any membership row exists → `"member"`. **This includes a `manager` account holding
  `kind='member'`**: the account role grants area access, the membership row grants project
  authority, and a manager added as an ordinary member has exactly member authority on that project
  — no scope, milestone, membership or acceptance powers. Project authority comes from the
  assignment, never from the account tier.
- otherwise → `"none"` → **404** generic on every project-scoped route, read or write. A Project
  Manager who is not assigned to a project cannot tell it exists.

Resolved once per request from the live `users` row plus one membership lookup; never cached
across requests, so a demotion takes effect on the next call, exactly as role changes already do
(`backend/app/auth.py:179-184`, **Built**).

### 4.3 Role × action × object matrix

Columns are object-relative. "PM (assigned)" = `manager` authority on *this* project;
"PM (as member)" = a `manager` account holding `kind='member'` on it; "PM (other)" = a `manager`
account with no membership on it; "User (assignee)" = `viewer` with a membership and the task
assigned to them; "User (member)" = `viewer` with a membership, task not theirs. `404` = generic
not-found. This table is mirrored verbatim by `docs/authz-matrix.md` and asserted pair-by-pair by
the fixture in §9.

| Action | Global Admin | PM (assigned) | PM (as member) | PM (other) | User (assignee) | User (member) | User (non-member) |
|---|---|---|---|---|---|---|---|
| `project.create` | allow | allow (becomes its manager) | allow | allow | **404** (no area write) | **404** | **404** |
| `project.list` | all projects | own + memberships | memberships | own + memberships | memberships | memberships | empty list |
| `project.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `project.update` / `archive` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `member.add` / `update` / `remove` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `milestone.create` / `update` / `delete` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `task.create` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `task.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `task.update` — manager-only fields (title, weight, milestone, assignee) | allow | allow | **422** if assigned, **404** if not | **404** | **422** | **404** | **404** |
| `task.update` — assignee-limited fields (`description`, `status: todo↔in_progress`) | allow | allow | **allow** if assigned, **404** if not | **404** | **allow** | **404** | **404** |
| `task.submit` | allow | allow | **allow** if assigned, **404** if not | **404** | **allow** | **404** | **404** |
| `task.accept` | allow if `submitted_by <> actor`, else **409** | allow if `submitted_by <> actor`, else **409** | **404** | **404** | **404** | **404** | **404** |
| `task.reopen` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `scope.commit` / `uncommit` / `weight_change` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `scope.baseline_set` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `repo_link.create` / `delete` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `progress.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `activity.read` | allow | allow | allow | **404** | allow | allow | **404** |
| **any route presenting only `X-Viper-Token`** | **401** | **401** | **401** | **401** | **401** | **401** | **401** |

**`PATCH task` gates on `projects` *read*, then decides scope by object authority.** It is one
route, not two. With `admin`/`manager` authority the full field set is writable. With **member**
authority — whatever the account role — the writable set is `description` and
`status ∈ {todo, in_progress}`, and only on a task assigned to that actor:

- member authority, assigned, limited fields → **200**;
- member authority, assigned, any manager-only field present in the body → **422**
  `FIELD_NOT_PERMITTED`, naming the offending fields. Never silently dropped;
- member authority, **not** assigned → **404** generic. Non-assignment is an existence-style
  refusal, so it discloses nothing about the task's state.

Assignee-limited updates therefore apply to **any member-authority actor assigned to the task**, not
only to `viewer` accounts.

Rules that the table encodes and that the fixture asserts separately:

1. **Acceptance is human and never self.** No service or machine caller can accept: the allowlist
   (`backend/app/auth.py:315-320`, **Built**) means `X-Viper-Token` does not authenticate a platform
   route at all, so a request presenting only that header is **401** — it never reaches
   authorization. Acceptance needs a *different* Project Manager of that project or a *different*
   Global Admin.
2. **Self-acceptance is 409, not 404.** The actor submitted the task, so they demonstrably can see
   it; hiding it would be theatre and would break the UI's ability to say *why*. Stable code:
   `SELF_ACCEPTANCE_FORBIDDEN`.
3. **Two refusals deliberately diverge from the generic 404**, and only these two: this one, and
   **422 `FIELD_NOT_PERMITTED`** on an assignee's over-reaching `PATCH`. Both fire only on an object
   the actor can already read, so neither discloses existence. Every refusal concerning an object
   the actor cannot see is the generic 404.
4. **A member-authority actor cannot change scope.** The limit is by *field*, not only by object:
   `weight`, `committed`, `milestone_id`, `assignee_user_id` and `title` are manager-only.
5. **An assignee can submit but cannot accept**, even their own work, even as the project's only
   member. There is no role, and no combination of membership and account tier, under which submit
   and accept are the same person.
6. **Membership and account role are independent in both directions.** A `viewer` with
   `kind='manager'` has `member` authority (§2.2); a `manager` with `kind='member'` also has
   `member` authority. Both are asserted directly.
7. **Authentication alone grants nothing** (ADR 0003 decision 14). Being signed in with a valid
   session on a project you are not a member of is indistinguishable from the project not existing.

---

## 5. Endpoints

All under `/api/v1/platform/projects`. Envelope is exactly `{data, meta, error}`
(`backend/app/schemas.py:79-89`, **Built**); `error` is `{code, message, details}`. Auth is the
cookie session (`X-CSRF-Token` required on unsafe methods) or the legacy bearer, per
`get_current_user` (**Built**). Pydantic request models subclass the **Built** `StrictModel`
(`extra="forbid"`), so an unknown field is **422**, never ignored.

### 5.1 Header contract

| Header | Direction | Rule |
|---|---|---|
| `If-Match: "<version>"` | request | **Required on every write to an existing row.** Missing → **428** `IF_MATCH_REQUIRED`. Malformed or `*` → **400** `IF_MATCH_INVALID` (an exact version is required; "any existing version" is not a thing we accept). Stale → **412** `VERSION_CONFLICT` with `details.current_version`. |
| `ETag: "<version>"` | response | On every single-object read and every successful write. Always the quoted integer `version`. |
| `Idempotency-Key` | request | **Required on every create.** Missing or blank → **400** `IDEMPOTENCY_KEY_REQUIRED`. Same key + different body → **409** `IDEMPOTENCY_KEY_REUSED`. Max 200 chars → **400** if longer. |
| `Idempotency-Replayed: true` | response | Present only on a replayed create. |
| `Retry-After: 1` | response | Present only on the **503** `WRITE_CONFLICT_RETRY` that follows exhausted lock-contention retries (§3.6). |
| `Cache-Control: no-store` + `Pragma: no-cache` | response | On **every** `/api/v1/platform` response, reads included (W3 carry-forward). **Shipped:** the middleware at `backend/app/main.py:218-248` covers the whole `/api/v1/platform` namespace, successes and errors alike. (As planned it covered only the auth prefix; W4 widened it, and this row described the pre-build state until this correction.) |
| `X-Viper-Token` | request | Never authenticates a platform route — the allowlist confines it to `/api/v1/viper/*`. A request presenting only this header carries no platform credential and is **401**. |

Creates carry `Idempotency-Key` and **no** `If-Match` (there is no prior version). Updates carry
`If-Match` and may *optionally* carry `Idempotency-Key`; when both are present the key is resolved
**first** and a successful replay wins over a stale `If-Match` (§3.2), because a retry of a request
that already succeeded is necessarily holding the pre-write version. The one create that carries
both is `scope/baseline`, because it also bumps the project row.

### 5.2 Reads

| Method | Path | Who | Response `data` | Codes |
|---|---|---|---|---|
| GET | `/` | `projects:read` | `{items: [ProjectSummary], total}`; admin sees all, others see memberships. Query: `status`, `limit` (1–100, default 50), `offset` | 200, 401, 404 |
| GET | `/{project_id}` | authority ≠ none | `Project` + `my_authority`, `repo_link`, `counts {milestones, tasks, committed_tasks, members}` | 200, 401, 404 |
| GET | `/{project_id}/members` | authority ≠ none | `{items: [{id, user_id, username, display_name, account_role, kind, version, created_at}], total}` | 200, 401, 404 |
| GET | `/{project_id}/milestones` | authority ≠ none | `{items: [Milestone], total}` | 200, 401, 404 |
| GET | `/{project_id}/tasks` | authority ≠ none | `{items: [Task], total}`. Query: `milestone_id`, `status`, `assignee_user_id`, `committed`, `limit`, `offset` | 200, 401, 404, 422 |
| GET | `/{project_id}/tasks/{task_id}` | authority ≠ none | `Task` (+ `ETag`) | 200, 401, 404 |
| GET | `/{project_id}/progress` | authority ≠ none | the §6 payload | 200, 401, 404 |
| GET | `/{project_id}/activity` | authority ≠ none | `{items: [ScopeEvent], total}`, newest first. Query: `kind`, `limit`, `offset` | 200, 401, 404, 422 |

### 5.3 Writes

`Idem` = `Idempotency-Key` required. `IM` = `If-Match` required (target row in parentheses).

| Method | Path | Who | Headers | Request body | Success | Business conflicts |
|---|---|---|---|---|---|---|
| POST | `/` | admin, manager | Idem | `{slug, name, description?}` | **201**, `data` = `Project`, creator gets a `kind='manager'` membership in the same transaction | 409 `SLUG_TAKEN` |
| PATCH | `/{project_id}` | admin, PM | IM (project) | subset of `{name, description, status}` | 200, `Project` | 409 `INVALID_TRANSITION` |
| POST | `/{project_id}/members` | admin, PM | Idem | `{user_id, kind}` | **201**, `Member` | 409 `ALREADY_MEMBER`; 422 `MEMBER_ROLE_NOT_ELIGIBLE`; 404 if `user_id` unknown or inactive |
| PATCH | `/{project_id}/members/{member_id}` | admin, PM | IM (member) | `{kind}` | 200, `Member` | 422 `MEMBER_ROLE_NOT_ELIGIBLE`; 409 `LAST_MANAGER` (cannot demote the only manager) |
| DELETE | `/{project_id}/members/{member_id}` | admin, PM | IM (member) | — | 200, `{deleted: true}` | 409 `LAST_MANAGER`; 409 `MEMBER_HAS_TASKS` (reassign first; FK is RESTRICT) |
| POST | `/{project_id}/milestones` | admin, PM | Idem | `{title, description?, due_date?, sort_order?}` | **201**, `Milestone` | 409 `MILESTONE_TITLE_TAKEN` |
| PATCH | `/{project_id}/milestones/{id}` | admin, PM | IM (milestone) | subset of `{title, description, due_date, sort_order, status}` | 200, `Milestone` | 409 `MILESTONE_TITLE_TAKEN` |
| DELETE | `/{project_id}/milestones/{id}` | admin, PM | IM (milestone) | — | 200, `{deleted: true}` | 409 `MILESTONE_NOT_EMPTY` |
| POST | `/{project_id}/tasks` | admin, PM | Idem | `{title, description?, weight, milestone_id?, assignee_user_id?}` | **201**, `Task` (`committed=false`, `status='todo'`) | 422 `WEIGHT_INVALID` (≤ 0); 404 on a foreign `milestone_id`; 409 `ASSIGNEE_NOT_MEMBER` |
| PATCH | `/{project_id}/tasks/{task_id}` | gates on `projects` **read**; field set decided by object authority — manager/admin full, member authority limited to `{description, status∈{todo,in_progress}}` on a task assigned to them (§4.3) | IM (task) | subset of `{title, description, weight, milestone_id, assignee_user_id, status}` | 200, `Task` | 409 `WEIGHT_IMMUTABLE`; 409 `INVALID_TRANSITION`; 409 `ASSIGNEE_NOT_MEMBER`; 422 `FIELD_NOT_PERMITTED`; 404 if member authority and not the assignee |
| POST | `/{project_id}/tasks/{task_id}/submit` | admin, PM, or any member-authority assignee | IM (task) | `{note?}` | 200, `Task` (`in_review`, `submitted_by` = actor) | 409 `INVALID_TRANSITION` (only `in_progress` may be submitted) |
| POST | `/{project_id}/tasks/{task_id}/accept` | admin, PM, **not** the submitter | IM (task) | `{note?}` | 200, `Task` (`accepted`) | **409 `SELF_ACCEPTANCE_FORBIDDEN`**; 409 `TASK_NOT_IN_REVIEW` |
| POST | `/{project_id}/tasks/{task_id}/reopen` | admin, PM | IM (task) | `{reason}` (non-empty) | 200, `Task` (`in_progress`, `reopen_count+1`) | 409 `INVALID_TRANSITION`; 422 on blank `reason` |
| POST | `/{project_id}/tasks/{task_id}/commit` | admin, PM | IM (task) | `{reason?}` | 200, `Task` (`committed=true`) | 409 `SCOPE_UNCHANGED` |
| POST | `/{project_id}/tasks/{task_id}/uncommit` | admin, PM | IM (task) | `{reason}` (non-empty) | 200, `Task` (`committed=false`) | 409 `SCOPE_UNCHANGED`; 409 `CANNOT_UNCOMMIT_ACCEPTED` |
| POST | `/{project_id}/scope/baseline` | admin, PM | Idem **and** IM (project) | `{reason?}` | **201**, `{baseline, project}` | 409 `BASELINE_UNCHANGED` (committed set identical to the current baseline) |
| POST | `/{project_id}/repo-link` | admin, PM | Idem | `{provider, provider_repo_id, provider_repo_name?}` | **201**, `RepoLink` | 409 `PROJECT_ALREADY_LINKED`; 409 `REPO_ALREADY_LINKED` |
| DELETE | `/{project_id}/repo-link` | admin, PM | IM (repo link) | — | 200, `{deleted: true}` | — |

### 5.4 Status codes, uniformly

| Code | When |
|---|---|
| 200 | successful read, update or delete |
| 201 | successful create (including a replayed create, with `Idempotency-Replayed: true`) |
| 400 | `IDEMPOTENCY_KEY_REQUIRED`, `IF_MATCH_INVALID` — malformed protocol, not malformed data |
| 401 | no/invalid session or bearer; any `X-Viper-Token` |
| 403 | CSRF missing or invalid; `PASSWORD_CHANGE_REQUIRED` (§8) |
| 404 | denied area, authority `none`, or genuinely missing — one indistinguishable response |
| 409 | business conflict on an object the actor **can** see (codes above) |
| 412 | `VERSION_CONFLICT` — `If-Match` present but stale |
| 422 | request-body validation (`VALIDATION_ERROR` via the **Built** handler at `backend/app/main.py:171-175`, which already strips the echoed input) |
| 428 | `IF_MATCH_REQUIRED` |
| 429 | rate limit (existing limiter) |
| 503 | `WRITE_CONFLICT_RETRY` — lock contention survived 3 attempts (§3.6); carries `Retry-After: 1` |

#### How the stable codes actually reach the client

At the time this plan was written, the `HTTPException` handler did two things that made it
unusable for delivery errors: it hard-coded `code="HTTP_ERROR"` for *every* `HTTPException`, **and**
it built a fresh `JSONResponse` that dropped `exc.headers` entirely. Raising
`HTTPException(409, detail="SELF_ACCEPTANCE_FORBIDDEN")` would therefore emit
`code: "HTTP_ERROR"` with the real code buried in `message`, and the `X-Sigma-Auth-State` header
(§8.1) would vanish.

**Shipped:** the second half is fixed — the handler at `backend/app/main.py:164-169` now passes
`exc.headers` through, which is what lets the temp-password gate carry
`X-Sigma-Auth-State` (§8.1). The first half is unchanged **on purpose**: `code="HTTP_ERROR"` for
every `HTTPException` is exactly right for 401/403/404, where the code must disclose nothing, which
is why coded refusals still need their own exception class. So:

- **Delivery errors raise a dedicated exception class**, `DeliveryError(status_code, code, message,
  details)`, with its own handler registered in `backend/app/main.py`. The handler emits
  `error.code` = the stable code and `error.details` = the structured payload
  (`current_version`, the offending field names, and so on) through the same `error_response()`
  helper. Delivery code never raises a bare `HTTPException` for a coded error.
- **The generic `HTTPException` handler is fixed to preserve `exc.headers`** — a one-line change
  passing them to `JSONResponse(headers=...)`. Without it, no `HTTPException` anywhere in the app
  can carry a header, which is exactly what the temp-password gate needs (§8.1). This is a
  behaviour addition, not a contract change: existing responses carry no headers today, so nothing
  observable changes for legacy callers.
- `error.code` values are a frozen `Literal` union in `backend/app/schemas.py`, exported through
  OpenAPI, so the client can branch on them without string-matching messages.
- **401/403/404 keep the generic `HTTP_ERROR` code**, deliberately, so an unauthorized response
  reveals nothing through its code either. Only codes on objects the actor can already read are
  specific.

---

## 6. Progress read model

`GET /api/v1/platform/projects/{project_id}/progress`. Derived at read time from one aggregate
query over `ix_delivery_tasks_project_committed_status` plus two counter queries over
`delivery_scope_events`. Nothing is stored, nothing is cached, nothing is settable.

```json
{
  "project_id": 7,
  "committed_weight": 34,
  "accepted_weight": 21,
  "committed_task_count": 12,
  "accepted_task_count": 7,
  "ratio": { "numerator": 21, "denominator": 34 },
  "complete": false,
  "baseline": {
    "sequence": 2,
    "committed_weight": 30,
    "committed_task_count": 10,
    "created_at": "2026-12-22T09:00:00Z"
  },
  "original_baseline": {
    "sequence": 1,
    "committed_weight": 24,
    "committed_task_count": 8,
    "created_at": "2026-12-20T09:00:00Z"
  },
  "scope_delta": { "weight": 4, "task_count": 2 },
  "scope_changes": {
    "total": 3,
    "committed_weight_added": 6,
    "committed_weight_removed": 2,
    "weight_changed_count": 0,
    "last_at": "2026-12-26T14:11:00Z"
  },
  "reopens": {
    "total": 2,
    "tasks": [{ "task_id": 11, "count": 2, "last_at": "2026-12-26T14:11:00Z" }]
  },
  "uncommitted": { "task_count": 5, "weight": 9 },
  "milestones": [
    { "milestone_id": 3, "committed_weight": 12, "accepted_weight": 12,
      "committed_task_count": 4, "accepted_task_count": 4, "complete": true }
  ]
}
```

Definitions, exactly:

- `committed_weight` = `SUM(weight) WHERE project_id = ? AND committed = true` (0 if none).
- `accepted_weight` = `SUM(weight) WHERE project_id = ? AND committed = true AND status = 'accepted'`.
- `committed_task_count` / `accepted_task_count` = the matching `COUNT(*)`.
- `ratio` is **two integers**, never a float, never a percentage. The client formats it. There is
  no `percent` field in the payload and no percentage column in the schema.
- `baseline` is the **current** baseline: the row with `MAX(sequence)`. `null` before any baseline
  is set.
- `original_baseline` is the row with `sequence = 1` — the commitment the project was *originally*
  held to. Reported alongside the current one so re-baselining cannot quietly become the new
  "original": a project that has re-baselined three times still shows what it first signed up for.
  Equal to `baseline` when nothing has been re-baselined; `null` before any baseline is set.
- `scope_delta.weight` = `committed_weight - baseline.committed_weight` (signed, against the
  **current** baseline; `null` with no baseline).
- **`scope_changes` counters are since the current baseline**, i.e. `delivery_scope_events` with
  `created_at >= baseline.created_at`. Re-baselining resets them, which is the point: they answer
  "how far has scope moved since we last agreed it", not "ever". The full history remains readable
  in `GET /{project_id}/activity`, which is never truncated by a baseline.
- `uncommitted` exists so uncommitted work is **visible without being counted**. It never enters
  `ratio` or `complete`.

Invariants, each one a test:

1. `complete == (committed_task_count > 0 AND accepted_task_count == committed_task_count AND accepted_weight == committed_weight)`.
2. **Empty scope is not complete.** `committed_task_count == 0` → `ratio = {0, 0}`,
   `complete = false`. Zero committed units is not "everything accepted"; it is "nothing committed".
   A `0/0` denominator is reported as-is and never divided.
3. **Never complete while any committed unit is unaccepted**, whatever its weight. One committed
   `todo` task of weight 1 among 999 accepted weight keeps `complete = false`.
4. Uncommitted tasks, accepted or not, never move `ratio` or `complete`.
5. Accepting a task raises `accepted_weight` by exactly that task's `weight`; reopening it lowers it
   by exactly the same amount and `complete` returns to `false`.
6. Committing a task raises only the denominator; the numerator cannot exceed the denominator at
   any point (asserted across a randomized command sequence).
7. The same `complete` rule applies per milestone, with the same empty-scope exclusion.

---

## 7. `contracts/`

New top-level directory, Leonardo's lane per the brief. `.github/` is **not** touched, so the
drift check is a local gate script, run by the author and by Raphael, not a CI workflow.

| Path | Content |
|---|---|
| `contracts/openapi.json` | Snapshot of `create_app().openapi()`, written with sorted keys and 2-space indent so diffs are reviewable. |
| `contracts/typescript/api.d.ts` | Generated from the snapshot by `openapi-typescript`. Types only — no runtime code. |
| `contracts/typescript/client.ts` | Thin generated fetch wrapper: envelope unwrapping, `ETag`→`If-Match` threading, `Idempotency-Key` generation, typed `error.code`. |
| `contracts/generate.sh` | Regenerates both artifacts in place. |
| `contracts/check_drift.sh` | Regenerates into a temp dir, `diff`s against the checked-in snapshot, prints the diff and exits **1** on any difference. Lives in `contracts/` rather than `scripts/` to stay inside the lane boundary. |
| `contracts/README.md` | States that `contracts/` is the contract of record and that the hand-written `web/src/lib/types.ts` is no longer it. |

The legacy repo already shows the cost of skipping this: a hand-written `types.ts` beside a dead
generated `frontend/src/lib/openapi.d.ts` (`WISHLIST.md:95-96`). W4 fixes the direction of
generation for the platform namespace; `web/` adoption is Michelangelo's, in W5.

---

## 8. Carry-forwards for Leonardo

Assigned to the Leonardo lane for this wave, each landing inside Leonardo-owned files:

1. **Goal-slug insert race 500s** — concurrent `upsert_goal` on a new slug collides on the unique
   index `ix_goals_slug` (`backend/migrations/versions/0001_baseline.py:289`) and surfaces as a 500.
   Fix: catch `IntegrityError`, re-`SELECT` by slug, continue on the winner's row. Same shape as
   §3.2.
2. **SQLite password-reset and GoalLog races** — the W3 fixes used `FOR UPDATE`, which SQLite does
   not honour. Re-express both with the conditional-update / unique-constraint primitives from §3
   so the guarantee is engine-independent. Keep `populate_existing=True` on the password-change row
   read: a plain `with_for_update()` can still be served a stale `password_hash` from the identity
   map when auth has already loaded that `User` in the same session.
3. **`Cache-Control: no-store` on platform reads** — widen the **Built** middleware at
   `backend/app/main.py:218-248` from the auth prefix to all of `/api/v1/platform` (§5.1).
4. **"Today" in the configured business timezone** — `backend/app/platform/read_routes.py:51,98`
   (**Built**) uses `utc_now().date()`; replace with the configured business timezone so a late-shift
   team's "today" matches the shift calendar. Legacy `/api/v1` date semantics unchanged.
5. **GoalLog dedupe only against the latest log for that goal** — the W3 implementation compares
   against *all* history (`docs/plans/w3-legacy-structure.md:69`); narrow it to the most recent log.
6. **Redact raw exception text in `/sheets/sync/attendance`** without changing its response
   contract — same status code, same envelope shape, the message replaced by a **fixed controlled
   string**. No correlation id, no request id, no identifier of any kind in the response: adding one
   would be a contract change, and the detail belongs in the server log, not on the wire.
7. **Confirm the temp-password flow contract with Michelangelo** — agreed, recorded below.

### 8.1 Agreed temp-password contract (binding)

Agreed between Leonardo (backend) and Michelangelo (frontend); recorded here as the contract both
lanes build against in this wave.

`POST /api/v1/platform/auth/change-password`

- **Request:** `{current_password, new_password}`.
- **`new_password`:** minimum **6 characters**, maximum **72 UTF-8 bytes** (bcrypt's hard limit,
  already enforced by `MAX_BCRYPT_PASSWORD_BYTES` at `backend/app/auth.py:38,139-144`, **Built**).
  Measured in bytes, not characters, so a multi-byte password cannot sneak past.
- **Auth:** session cookie **+ `X-CSRF-Token`**. Not a bearer-only endpoint.
- **Reachable while a change is pending** — it depends on `get_current_user`, which deliberately
  does not apply the temp-password gate (`backend/app/auth.py:179-184`, **Built**), not on
  `require_view`.
- **Exempt from `If-Match`**: it is an auth endpoint, not a versioned resource.
- **Success:** 200, `data` = `{"password_changed": true}`. Nothing else — no token, no user object.
- **Side effects, in one transaction:** set the new hash, clear `must_change_password`, **revoke
  every session for that user** (`revoked_at`, never delete, per the W2 convention) and clear both
  cookies on the response. The user signs in again.
- **Errors:** **400** on a wrong `current_password`; **422** on an invalid `new_password` (too
  short, too long, missing, wrong type).
- **The `PASSWORD_CHANGE_REQUIRED` 403 also carries `X-Sigma-Auth-State: password-change-required`.**
  The existing detail marker (`backend/app/auth.py:40-46,262-268`, **Built**) stays for
  compatibility; the header is what Michelangelo's screen keys on, since it survives the generic
  error envelope. Emitted on every 403 raised by `_gate_password`, and on no other response. This is
  the concrete reason the generic `HTTPException` handler must stop dropping `exc.headers` (§5.4) —
  today the header would never reach the browser.

---

## 9. Test plan and lane split

### 9.1 Lane split

| Owner | Files | Must agree on |
|---|---|---|
| **Donatello** | `backend/app/models.py`, `backend/migrations/versions/0003_delivery_core.py`, `backend/app/db.py`, `backend/app/bootstrap.py`, `scripts/reconcile_legacy.py`, his tests | §2 verbatim: table names, class names, column types, nullability, defaults, FK on-delete, UNIQUE, CHECK, index names |
| **Leonardo** | `backend/app/platform/delivery/**`, `permissions.py`, `main.py`, `schemas.py`, `routes.py`, `auth.py`, `contracts/**`, `docs/authz-matrix.md`, `docs/API.md`, his tests | §3–§8 |
| **Michelangelo** | `web/**`, `design/mockups/**` | §4.1 (`projects` area arrives in `areas_for_role`), §8.1 (temp-password contract) |
| **Raphael** | QA on the folded `wave4` tip | everything, on PG17 **and** SQLite |

**§2 is agreed between Leonardo and Donatello** (schema review, 2026-12-27), so the delivery build is
unblocked. Either lane amends §2 here, in the same commit as the code. The §8 carry-forwards never
depended on the schema and may proceed independently — they touch existing tables and existing
routes only. No approval is outstanding: the `bootstrap.py` call site in §2.9 is settled and built as
an opt-in command plus a refuse-to-start boot check.

### 9.2 Tests

**Donatello** — `backend/tests/test_w4_delivery_schema.py`. **Migration up/down is a PostgreSQL-only
test**, because Alembic is PostgreSQL-only here (`backend/migrations/env.py:244-249`); the SQLite
schema is tested through `create_all`, which is how SQLite actually gets it
(`backend/app/bootstrap.py:213-224`). Concretely:

- **PG17 (disposable cluster, per ADR 0002 decision 3):** `alembic upgrade head` then `downgrade`
  back to `0002_background_jobs`, with an **existing `audit_logs` row present before the upgrade**
  and asserted intact — original columns and values — after both directions. Asserts the named FKs,
  the index, and the drop ordering (audit index and FKs before the delivery tables; children before
  parents).
- **SQLite:** `create_all` on a fresh file produces all eight tables and both audit columns; every
  CHECK and UNIQUE is exercised there too, since those *are* enforced on SQLite even with FKs off.
- **Both engines:** every CHECK rejects its violation server-side — weight 0, weight −1,
  **weight 1001**, bad status, bad kind, bad provider, negative `write_seq`, negative aggregate,
  out-of-range `response_status`, accepted-without-`accepted_by`, `in_review`-without-`submitted_by`,
  self-accept; every UNIQUE rejects its duplicate. The named-CHECK coverage cases in
  `backend/tests/test_pg_check_constraints.py` are extended for every new name, including the
  multi-column acceptance checks — that test asserts coverage equality, so it fails if a name is
  missed.
- **PG17 only:** the composite milestone FK rejects a cross-project `milestone_id`, and
  `ON DELETE CASCADE` / `RESTRICT` behave as specified. The SQLite equivalents are service-layer
  tests (`test_w4_service_layer_fk.py`), not schema tests, because SQLite enforces none of it.
- **The existing-SQLite-file upgrade path (§2.9):** the opt-in `upgrade-sqlite` command gains both
  columns and the index on an existing `audit_logs` table with its rows preserved, is idempotent, and
  refuses the default database, a missing path and a non-SQLite file without writing anything; and
  `init_db()` refuses to start on a stale file, before the rebuilds and `create_all`, while a fresh
  file still starts. The repo's SQLite-refusal test for Alembic stays as it is — the command is a
  separate entry point and does not go through Alembic.

Use the **Built** `requires_pg` gate (`backend/tests/_pg_helper.py`): a silent SQLite fallback shows
up as skips, so a PG run must skip 0.

**Leonardo** —

- `test_w4_authz_matrix.py`: the §4.3 table as a parametrized fixture, one assertion per
  role × action × object cell, mirroring `docs/authz-matrix.md`. Includes: PM-not-assigned → 404 on
  every route; viewer-assignee can `PATCH description`/`submit` but gets 422 `FIELD_NOT_PERMITTED`
  on `weight`/`committed`; `viewer` with a stale `kind='manager'` row has member authority only;
  every delivery route refuses `X-Viper-Token` with 401.
- `test_w4_acceptance.py`: self-acceptance → **409 `SELF_ACCEPTANCE_FORBIDDEN`** for admin and for
  PM; a different PM accepts; a different admin accepts; after a reopen the original submitter may
  accept the *new* submitter's resubmission; the DB CHECK fires when the predicate is bypassed.
- `test_w4_concurrency.py`: stale `If-Match` → 412; missing → 428; malformed/`*` → 400; two
  concurrent accepts → exactly one 200 and one 412/409, one `accepted_at`, one audit row; two
  concurrent creates with one `Idempotency-Key` → one effect, one 201 and one replayed 201; same
  key + different body → 409; a duplicate create that trips `SLUG_TAKEN` / `ALREADY_MEMBER`, and a
  duplicate update that loses the `version` race, both **replay** instead of returning 409/412; an
  optional key on a `PATCH` beats a stale `If-Match`; a mid-handler failure leaves zero delivery,
  audit and idempotency rows. **Run on both engines**, via the same `requires_pg` split.
- `test_w4_project_lock.py`: the project-wide invariants that only the §3.0 lock protects —
  concurrent demote/remove of the last two managers leaves exactly one manager; a member removal
  racing an assignment to that member cannot both commit; a milestone delete racing a task create
  into it cannot both commit; concurrent commits produce strictly increasing
  `committed_weight_after` with no duplicate value; two concurrent baselines produce one row and
  one `BASELINE_UNCHANGED`/409. Asserts `write_seq` never appears in any response body or in
  `contracts/openapi.json`.
- `test_w4_service_layer_fk.py`: every §3.5 check fires **on SQLite**, where no FK is enforced —
  cross-project `milestone_id` → 404, non-empty milestone delete → 409, unknown/inactive
  `user_id` → 404, non-member assignee → 409. Each asserted without relying on an `IntegrityError`.
- `test_w4_delete_user.py`: `DELETE /api/v1/users/{id}` refuses with 409
  `USER_HAS_DELIVERY_HISTORY` for **every** historical reference — the account submitted, accepted,
  is assigned, created a project, reserved a repo link, appears as a scope-event actor, **or created
  a scope baseline**. The baseline creator is a required case, not an afterthought: it is the
  reference most easily forgotten. Separately, deleting a history-free account that is a project's
  sole manager refuses with 409 `LAST_MANAGER`. Otherwise the delete succeeds and leaves no
  `delivery_project_members` row, no `platform_idempotency_keys` row, and nulled `SET NULL`
  references; on SQLite a subsequently reused id inherits nothing. Plus three race tests, each
  asserting the delete and the delivery write cannot both commit: **deletion vs task assignment**,
  **deletion vs membership creation** (including a membership on a project that was not in the
  locked set, which must retry), and **deletion vs history creation** (a submit/accept committing
  while the history check is in flight). Existing `delete_user` tests keep passing unchanged.
- `test_w4_retry.py`: §3.6's contract — induced SQLite `database is locked` and PG17
  deadlock/serialization failures retry the whole transaction, re-running authorization and the
  invariant checks each attempt (asserted by flipping authority between attempts and proving the
  later decision wins); exhausted retries return **503 `WRITE_CONFLICT_RETRY`** with
  `Retry-After: 1`; a retry never produces two effects. Also asserts the lock update leaves
  `delivery_projects.updated_at` unchanged, and that project creation takes no project lock while
  still committing its inserts and idempotency receipt atomically.
- `test_w4_progress.py`: all seven §6 invariants, plus a randomized command sequence asserting
  numerator ≤ denominator and `complete` ⇒ every committed unit accepted, at every step.
- `test_w4_repo_link.py`: one repo to one project; second project reserving the same
  `provider_repo_id` → 409; second link on one project → 409; delete then re-reserve works and both
  events are audited; renaming the repo does not affect the key.
- `test_w4_audit.py`: every acceptance, reopen, scope change, membership change and repo-link
  write produces exactly one audit row with the right `action`, `resource`, `project_id`,
  `actor_user_id` and before/after detail — and none when the effect fails.
- `test_w4_contracts.py`: `contracts/check_drift.sh` exits 0 on a clean tree; mutating a response
  model makes it exit 1.
- Carry-forward tests, one per §8 item, including a concurrent new-slug `upsert_goal` that must not
  500 and the `X-Sigma-Auth-State` header on the gate 403.

**Raphael** — the full gate on the folded tip: authz matrix, progress invariants, concurrent writes
on PG17 and SQLite, migration up/down, contracts drift, and Michelangelo's fixes against a live
backend with screenshots. Two standing notes for the gate: the frontend contrast run is driven by
`--mock-api` fixtures and is never backend evidence, and the repo's gitleaks run reports known
`generic-api-key` false positives on synthetic test fixtures.

---

## 10. Decisions

Items 1–6 were decided by Leonardo before the schema review; items 7–10 are Donatello's answers from
it. All are recorded so the reasoning survives, not to be re-litigated. The schema contract in §2 is
agreed; nothing in it is open.

### Decided

1. **Idempotency table name: `platform_idempotency_keys`.** Not `delivery_`, because every
   `/api/v1/platform` write uses it (ADR 0003 decision 12), not just delivery. It cannot clash with
   any legacy table.
2. **Manager eligibility: no DB constraint.** Enforced in authorization (live `users.role` checked
   per request alongside the membership row) plus a write-time **422** `MEMBER_ROLE_NOT_ELIGIBLE`.
   The DB alternative — a `member_account_role` column with a composite FK to a new
   `UNIQUE (id, role)` on the legacy `users` table plus `ON UPDATE CASCADE` — is rejected: it means
   touching `users` for hygiene rather than safety, and it would not enforce anything on SQLite
   anyway (§2.0b). A stale row already grants nothing (§4.2).
3. **`users` on-delete policy: decided in §2.0** — `RESTRICT` on the historical person references,
   with `delete_user` refusing 409 `USER_HAS_DELIVERY_HISTORY` and otherwise cleaning up membership
   and idempotency rows explicitly in the same transaction.
4. **Idempotency retention: deferred.** No reaper in W4; `ix_platform_idempotency_created_at`
   exists for one. Growth is bounded in practice by the write volume of an internal app, and a
   retention job is cheap to add later as a `background_jobs` job type. Flagged, not forgotten.
5. **`response_body_json` stays `Text`.** Unbounded on both engines, and a replayed create's
   envelope is small — the largest is a project or task object, not a list.
6. **Migration shape: one migration, `0003_delivery_core`**, covering all eight tables plus the two
   `audit_logs` columns. A split would allow a partial upgrade that leaves delivery writes unable to
   audit, which is worse than a larger single revision.

### Answered by Donatello's schema review

7. **Index and constraint names — now a build obligation, not a question.** Every index and
   constraint in §2 is named, including the ones the first draft left implicit (listed in the §2
   conventions). Unnamed CHECKs cannot be dropped on downgrade and the repo asserts that none are
   unnamed. **Donatello records the exact final names in §2 in his migration commit**; if `0003`
   deviates from a single name, this file is edited in the same commit, otherwise the schema tests
   assert names that do not exist.
8. **Alembic batch mode for the `audit_logs` columns: moot — Alembic never runs on SQLite here.**
   `env.py` refuses any non-PostgreSQL URL outright (`backend/migrations/env.py:244-249`), so the
   migration is ordinary `ALTER` on PG17 and SQLite gets its schema from `create_all` instead
   (§2.9). The draft's "pure `ADD COLUMN` on PG17 and on SQLite" claim was wrong on the SQLite half
   and is corrected. The real SQLite gap is an **existing** file, whose `audit_logs` table
   `create_all` will never alter: that needs an explicit upgrade, which Donatello owns in
   `backend/app/db.py`. Jorvis ruled on the `bootstrap.py` call site and it is built (§2.9): the
   upgrade is the opt-in `python -m backend.app.db upgrade-sqlite <path>` command, which refuses the
   default database, and `init_db()` refuses to start on a stale SQLite `audit_logs` without writing
   anything. Note that `render_as_batch=True` (`backend/migrations/env.py:315`) guides
   *generated* migrations only — it does not wrap handwritten operations and does not bypass the
   URL refusal.
9. **PG fixtures need no hand-maintained list — confirmed.** The disposable database is migrated to
   head by the test fixture and `truncate_all` builds one
   `TRUNCATE ... RESTART IDENTITY CASCADE` from `Base.metadata.tables`
   (`backend/tests/_pg_helper.py`), so the eight new tables are discovered automatically once the
   models land; `CASCADE` makes the new FK graph's ordering irrelevant and `alembic_version` stays
   excluded. SQLite fixtures likewise build current metadata automatically — which is precisely why
   they do not test upgrades.
10. **`PG_ONLY_TABLES` is not in the test helpers — it is in the reconciliation script.** It lives
    at `scripts/reconcile_legacy.py:303` (today `("auth_sessions", "background_jobs")`), where it
    means "absent from the **legacy snapshot**", not "unsupported by SQLite". **Donatello adds all
    eight delivery tables to that existing script list** — no new backend list. Excluding the tables
    is necessary but not sufficient: reconciliation selects every current model column and follows
    every model FK, so an old snapshot's `audit_logs` lacks both new columns and has no
    `delivery_projects` to point at. **The legacy `audit_logs` comparison therefore keeps running
    against its original columns only**, via an explicit legacy-column projection, with the new
    target-only references handled separately. The 15 reconciled legacy tables stay at 15.

### Still open

- **Nothing in the schema contract.** §2 is agreed between Leonardo and Donatello.
- **Nothing outside the schema either.** The one approval that was open — wiring the
  existing-SQLite-file audit-column upgrade into `init_db()` in `backend/app/bootstrap.py` — is
  ruled and built (§2.9): an explicit opt-in `python -m backend.app.db upgrade-sqlite <path>` that
  refuses the default database, and a boot check that refuses to start on a stale SQLite
  `audit_logs` without writing anything. No production SQLite file is in W4 scope either way, and
  `:8001` stays untouched.
