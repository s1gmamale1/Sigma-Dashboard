# W5 — Delivery UI: backend read models, allowed actions and the icon contract

**Status: Spec-only.** Nothing in this document is built. It plans the Leonardo (backend) lane of
W5 against `main` `5af8858` (W4, PR #14). Every route, field and source named below was read in
that tree before being written down; where a field has no existing source it is marked
**requires new schema** and is not claimed as plannable detail.

Labels used throughout: **Built** = exists and was read in this tree. **Spec-only** = planned here.
**Proposed** = planned here *and* needs another lane's agreement before it is contract.

Scope boundary: this file plans the API. Screens are Michelangelo's lane and are held for phase 2
(Decision 4, Decision 8, Leo's restyle sign-off). Storage and image decoding are Donatello's lane.

## 1. Invariants this plan does not get to change

1. **Three roles only** — `admin`, `manager`, `viewer` (`backend/app/models.py:13`). Project
   authority (`admin | manager | member | none`) is an *object* relation resolved per request from
   the live `users.role` **and** the membership row
   (`backend/app/platform/delivery/concurrency.py:243-265`, Built). No fourth tier, no new area.
2. **Generic 404** — a denied area, authority `none`, and a genuinely missing row are one
   indistinguishable response: `error.code = "HTTP_ERROR"`, `error.message = "Not found"`
   (`docs/authz-matrix.md:28-31`). Every read model below inherits this, including the new ones.
3. **Envelope is exactly `{data, meta, error}`** (`backend/app/schemas.py`, Built), `error` is
   `{code, message, details}`. Reads put nothing in `meta` that the screens are allowed to treat as
   business state.
4. **Never invent data fields or sources.** Every field in §3–§6 cites the column it comes from. A
   field with no column is either derived in the response from cited columns (and says so) or is
   marked **requires new schema**.
5. **No secrets**, no credential material, no environment in any payload. The read models below
   expose `users.username` and `users.display_name` only, never `password_hash`,
   `must_change_password` or session rows — matching the existing allowlist discipline in
   `backend/app/platform/read_routes.py:53-56`.
6. **`web/`, not `frontend/`.** The legacy tree is not touched by W5.

## 2. What already exists, and what W5 actually adds

W4 shipped 26 delivery routes. The screens in the W5 roadmap block (`ROADMAP.md:456-530`) are
portfolio, project workspace (Overview / Work / Milestones / Documents / Activity), board, task
detail and the Reviews queue. Mapping the screens onto what is Built:

| Screen need | Existing route | Verdict |
|---|---|---|
| Portfolio list | `GET /api/v1/platform/projects` (`delivery/routes.py:142`) | **Reuse**, extend fields (§3.1) |
| Workspace header + Overview | `GET /projects/{id}` (`routes.py:174`) | **Reuse**, extend fields (§3.2) |
| Overview progress panel | `GET /projects/{id}/progress` (`delivery/tasks.py:329`) | **Reuse as-is**, plus two name fields (§3.3) |
| Milestones tab | `GET /projects/{id}/milestones` (`routes.py:217`) | **Reuse**, add per-milestone rollup (§3.4) |
| Board + Work tab | `GET /projects/{id}/tasks` (`delivery/tasks.py:251`) | **Reuse**, extend fields + ordering (§3.5) |
| Task detail | `GET /projects/{id}/tasks/{task_id}` (`delivery/tasks.py:280`) | **Reuse**, extend fields (§3.6) |
| Activity tab | `GET /projects/{id}/activity` (`delivery/tasks.py:296`) | **Reuse**, add actor names (§3.7) |
| Members / people pickers | `GET /projects/{id}/members` (`routes.py:200`) | **Reuse as-is** — already carries `username`, `display_name`, `account_role` (`routes.py:120-131`) |
| **Reviews queue (cross-project)** | — none | **New route** (§4) |
| Home items that send only ids | `GET /platform/home` (`read_routes.py:81`) | **Extend** (§5) |
| Project icon | — none | **Proposed contract only** (§7) |

So the Leonardo lane adds exactly **one new route** (§4), one **optional `order` parameter** on the
task list, display-name hydration, and a server-computed `allowed_actions` block (§6). Everything
else is additive fields on Built routes.

Two of those carry a dependency on another lane, and neither is self-contained in this plan: the
Reviews queue needs an index from Donatello before its cost is acceptable (§4), and the icon routes
need the whole §7 contract agreed.

**Additive-only rule.** No existing field is removed or retyped, so the W4 contract snapshot stays
a superset-compatible change and `contracts/check_drift.sh` records exactly the additions.

### 2.1 Two preconditions from phase 1

- Out-of-range path ids must already return the generic 404 rather than 500
  (QA minor against `delivery/concurrency.py:279`). Every read model here takes `{project_id}` and
  `{task_id}`, so this is a precondition, not a follow-up.
- `contracts/typescript/client.ts` must type-check its `path` argument before `web/` adopts it
  (§8); today it takes `path: string`.

## 3. Read models for the existing screens

### 3.0 Conventions that apply to every read below

- **Authorization**: the area gate `require_area("projects")` (`backend/app/permissions.py`, Built)
  then `require_readable_project` (`concurrency.py:277`), which raises the generic 404 for
  authority `none`. No read route gains a new gate. The one existing asymmetry (task PATCH/submit
  gate on *read*) is a write concern and is untouched.
- **Pagination**: `limit` 1–100 default 50, `offset` ≥ 0 — identical to the Built reads, so the
  client has one pagination shape. `data.total` is the unpaginated count from a `SELECT count(*)`
  over the same `WHERE`, as `list_tasks` already does (`delivery/tasks.py:274`).
- **Ordering**: every list orders on a **total** order ending in `id`, so a page boundary can never
  duplicate or drop a row. Where the plan changes an ordering it says so and names the index.
- **Expansion, not a second shape**: name hydration and `allowed_actions` are *added fields*, not a
  variant payload. There is no `?view=` switch; a screen that does not need a field ignores it.
  Rationale: a second shape per screen is a second contract to keep honest, and the QA gate asserts
  the matrix per route, not per view.
- **N+1 avoidance — the one pattern used everywhere**: fetch the page with one indexed query, then
  hydrate from **at most two batch lookups** keyed on the ids *present in that page*:
  `SELECT id, username, display_name FROM users WHERE id IN (:page_user_ids)` and
  `SELECT id, title FROM delivery_milestones WHERE project_id = :p AND id IN (:page_milestone_ids)`.
  That is a fixed **3 queries per page plus 1 count**, independent of page size, and both lookups
  hit a primary key or `uq_delivery_milestone_id_project` (`models.py:426`). No lazy relationship
  is added to any delivery model: the W4 models deliberately declare none, and adding one would
  make an N+1 reachable from any later serializer.
- **`ETag`** on single-object reads stays the object's `version`, unchanged. The *added* fields
  (names, counts, `allowed_actions`) are **not** part of the concurrency token — they can change
  without the object's version changing, which is correct, because `If-Match` guards the row the
  write targets, not the caller's view of other people's names.

### 3.1 Portfolio — `GET /api/v1/platform/projects`

Route, auth, pagination and the `status` filter are unchanged (`delivery/routes.py:142-172`).
Ordering stays `created_at DESC, id DESC`.

Added to each item (`ProjectSummary` → the existing `ProjectOut` plus):

| Field | Source |
|---|---|
| `managers: [{user_id, username, display_name, member_id, member_version}]` | `delivery_project_members` where `kind='manager'` joined to `users`, filtered to `users.role IN ('admin','manager')` so the list matches what `project_authority` would resolve (`concurrency.py:262`). Existing columns only. |
| `created_by: {user_id, username, display_name}` | `delivery_projects.created_by_user_id` → `users.username`, `users.display_name` |
| `counts: {milestones, tasks, committed_tasks, members}` | the same four `count(*)` queries `read_project` already runs (`routes.py:186-196`) |
| `progress: {ratio: {numerator, denominator}, complete}` | derived exactly as §6 of the W4 plan does — committed/accepted weight sums over `delivery_tasks` |
| `my_authority` | resolved from the page-scoped membership batch below, by the *same* rule as `project_authority` (`concurrency.py:243-265`) |
| `allowed_actions` | §6 |

**N+1 and the aggregate problem.** Per-item counts, progress **and authority** are the real risk
here: 50 projects × 6 aggregates is 300 queries if written naively, and `my_authority` is the
easiest one to miss — `project_authority` runs *one membership query per project* for every
non-admin caller (`concurrency.py:254-261`), so naming it per item would silently add a 51st query
to a 50-project page. The manager-name lookup cannot cover it either: that lookup returns
`kind='manager'` rows, and the caller's own membership on a project is very often `kind='member'`,
which it would never see.

The portfolio therefore computes everything from **four** batched queries over the page's project
ids:

1. **The caller's memberships for this page** —
   `SELECT project_id, kind FROM delivery_project_members WHERE user_id = :actor AND project_id IN (...)`,
   served by `ix_delivery_members_user_project` (`models.py:401`). Skipped entirely when
   `users.role = 'admin'`, since a Global Admin's authority is `admin` on every project without a
   membership row. The resulting `{project_id: kind}` map is the **single** input to both
   `my_authority` and `allowed_actions` for every item on the page (§6.3) — resolved by the same
   `kind='manager' AND users.role IN ('admin','manager')` rule, against the caller's one live
   `users.role` the request already loaded.
2. `SELECT project_id, count(*) FROM delivery_project_members WHERE project_id IN (...) GROUP BY 1`
3. `SELECT project_id, count(*) CASE ... , sum(weight) ... FROM delivery_tasks WHERE project_id IN (...) GROUP BY 1` — one pass yields `tasks`, `committed_tasks`, committed weight and accepted weight. Served by `ix_delivery_tasks_project_committed_status` (`models.py:490`).
4. `SELECT project_id, count(*) FROM delivery_milestones WHERE project_id IN (...) GROUP BY 1`

plus the manager/creator name lookup (one query, §3.0). Total: **1 page + 1 count + 5 = 7 queries
for a non-admin, 6 for an admin, at any page size**, versus 301+ for the naive shape. The
membership batch is a *counted* query in the §9 instrumentation, not an untracked extra.
`CASE WHEN` is used rather than `FILTER` because SQLite has no `FILTER` clause on aggregates in the
versions this app supports.

`complete` is computed with the same guard as `read_progress` (`delivery/tasks.py:355-358`): zero
committed units is **not** complete. Screens key completion on `complete`, never on the ratio
(60000/60001 rounds to 100.00%) — stated here so the field is impossible to misread.

### 3.2 Project workspace header — `GET /api/v1/platform/projects/{project_id}`

Unchanged: auth, `ETag`, `repo_link`, `counts`, `my_authority` (`routes.py:174-198`).

Added:

| Field | Source |
|---|---|
| `created_by: {user_id, username, display_name}` | `created_by_user_id` → `users` |
| `managers: [{user_id, username, display_name, member_id, member_version}]` | as §3.1, plus `delivery_project_members.id` **and** `delivery_project_members.version` (`models.py:417`). Both are required to target the membership row without a second call: `PATCH`/`DELETE` on a member take `If-Match` against the **membership's** version, not the project's (`delivery/routes.py:482-484`), so `member_id` alone would still force a `GET /members` before any change. |
| `allowed_actions` | §6 |
| `icon` | **requires new schema** — §7. Absent until Donatello agrees the storage contract; the field is not shipped as `null` in the meantime, because a present-but-null field tells the UI an icon feature exists. |

The five-item sub-nav (Overview, Work, Milestones, Documents, Activity) needs **no** backend
field: Documents is W6 and is hidden, not faked (`docs/platform/ARCHITECTURE.md:31` on the Nov docs
branch). The UI hides it from its own route table. Adding a `tabs` array here would put product
layout in the API.

### 3.3 Overview progress panel — `GET /{project_id}/progress`

**Unchanged.** The W4 payload already carries everything the screens need: `ratio` as two integers,
`complete`, `baseline`, `original_baseline`, `scope_delta`, `scope_changes`, `reopens`,
`uncommitted`, `milestones[]` (`delivery/schemas.py:428-443`). Progress stays the integer ratio
plus `complete`; nothing is stored and nothing is settable.

Two **additive** fields, both from existing columns:

- `reopens.tasks[].task_title` — from `delivery_scope_events.task_title` (`models.py:596`), the
  snapshot column that exists precisely so a `SET NULL` row stays readable. Without it the reopen
  panel shows bare task ids.
- `baseline.created_by` / `original_baseline.created_by` as `{user_id, username, display_name}`
  from `delivery_scope_baselines.created_by_user_id` (`models.py:559`).

Query cost is unchanged: the single `SELECT committed, status, milestone_id, weight` scan plus the
two baseline lookups, plus one batched name lookup for at most two user ids.

### 3.4 Milestones tab — `GET /{project_id}/milestones`

Route, auth and ordering unchanged (`sort_order, id` — `ix_delivery_milestones_project_order`,
`models.py:429`). This list is **not** paginated today; it stays unpaginated, because a project's
milestone count is bounded by human planning and the index returns it in one scan. If pagination is
ever added it takes the §3.0 shape.

Added per item: `rollup: {committed_weight, accepted_weight, committed_task_count,
accepted_task_count, complete}` — the same numbers `read_progress` already derives per milestone
(`delivery/tasks.py:360-374`), computed here in **one** grouped query over
`ix_delivery_tasks_project_milestone` (`models.py:491`) so the Milestones tab does not have to call
`/progress` and re-match ids client-side. Milestones with no committed task report zeros and
`complete: false`, matching the empty-scope rule.

### 3.5 Board / Work tab — `GET /{project_id}/tasks`

Route, auth and all five filters unchanged (`milestone_id`, `status`, `assignee_user_id`,
`committed`, pagination).

**Ordering change, stated explicitly.** Today the list orders on `id` only
(`delivery/tasks.py:276`). A board wants a stable, meaningful order, so W5 adds an **opt-in**
`order` parameter with exactly three values and keeps `id` as the default so no existing caller
changes behaviour:

| `order` | Sort | Index |
|---|---|---|
| `id` (default) | `id ASC` | PK |
| `board` | `milestone_sort_order ASC NULLS LAST, milestone_id ASC, status, id ASC` | `ix_delivery_tasks_project_milestone` then sort |
| `review_age` | `submitted_at ASC NULLS LAST, id ASC` | `ix_delivery_tasks_project_status` |

Every variant ends in `id`, so paging is total-ordered. `NULLS LAST` is written as an explicit
`CASE WHEN col IS NULL THEN 1 ELSE 0 END` leading key: PostgreSQL and SQLite disagree on default
null ordering, and the board must not depend on the engine.

Added per item, on top of the Built `TaskOut`:

| Field | Source |
|---|---|
| `assignee: {user_id, username, display_name} \| null` | `assignee_user_id` → `users` |
| `submitted_by: {...} \| null` | `submitted_by_user_id` → `users` |
| `accepted_by: {...} \| null` | `accepted_by_user_id` → `users` |
| `milestone: {id, title} \| null` | `milestone_id` → `delivery_milestones.title` |
| `allowed_actions` | §6 |

All four resolve through the §3.0 two-lookup hydration: at most `3 × limit` distinct user ids and
`limit` milestone ids per page, both fetched in one `IN` query each. **4 queries per page, fixed.**

### 3.6 Task detail — `GET /{project_id}/tasks/{task_id}`

Route, auth, generic 404 on a cross-project `task_id` and the `ETag` are unchanged
(`delivery/tasks.py:280-293`). Added: the four hydrated references of §3.5, `allowed_actions`, and

- `history: [ScopeEvent]` — the rows of `delivery_scope_events` with `task_id = :task_id`, newest
  first (`created_at DESC, id DESC`), served by `ix_delivery_scope_events_task` (`models.py:584`),
  capped at the same `limit`/`offset` shape with its own `history_total`. This gives task detail its
  own scope-change and reopen story without re-filtering the project-wide activity feed.

  **What `history` deliberately does not contain: baseline events.** `baseline_set` rows are written
  with `task_id = NULL` (`delivery/tasks.py:1096` via `_scope_event` at `:183`), because a baseline
  is a project-level event — so a `task_id = :task_id` filter excludes every one of them, by
  construction. Task detail therefore gets its baseline context from the **project** reads, not from
  this list: `GET /{project_id}/progress` carries `baseline`, `original_baseline` and `scope_delta`
  (§3.3), and `GET /{project_id}/activity?kind=baseline_set` carries the full baseline history
  (§3.7). The screen shows "committed against baseline #N" from the progress read it already makes
  for the Overview panel. The alternative — widening the filter to
  `task_id = :id OR kind = 'baseline_set'` — is rejected: it pulls unbounded project-wide rows into
  one task's list and cannot use `ix_delivery_scope_events_task`.

  Together, §3.3 and §3.7 are what satisfy the roadmap's "baseline, scope change and reopen history
  rather than a bare percentage" (`ROADMAP.md:495-497`); this per-task list is the task-scoped slice
  of it, not the whole answer.

`reopen_count` stays the denormalized counter it is (`models.py:526`); `history` is the record.

### 3.7 Activity tab — `GET /{project_id}/activity`

Route, auth, `kind` filter, newest-first ordering and pagination unchanged
(`delivery/tasks.py:296-322`). Added per item: `actor: {user_id, username, display_name}` from
`delivery_scope_events.actor_user_id` (`models.py:598`), hydrated by the single batched `users`
lookup. `task_title` is already on the row and already returned.

## 4. The Reviews queue — one new route

This is the only screen with no Built route behind it: it is cross-project by definition, and every
W4 delivery read is scoped under `/projects/{project_id}`.

```
GET /api/v1/platform/reviews
```

**Spec-only.** Placed at the platform root rather than under `/projects` because it is not a
project-scoped resource; it lives in a new `backend/app/platform/delivery/reviews.py` router with
the same `/api/v1/platform` prefix, tags and error responses.

- **Authorization**: `require_area("projects")` (read) and then, per row, *acceptance* authority.
  Only `admin` or `manager` authority on the owning project can accept
  (`docs/authz-matrix.md:52`), so the queue returns **only** tasks in projects where the caller
  resolves to `admin` or `manager` authority. A `viewer`, and a manager with no manager-kind
  membership, get `{"items": [], "total": 0}` — the same "a collection says 'you cannot tell it
  exists' with an empty list" rule the portfolio already follows (`docs/authz-matrix.md:99-102`).
  A queue that listed items the caller cannot act on would be a disclosure channel.
- **Authority is resolved in SQL, not in Python.** `visible_project_ids` (`concurrency.py:267`)
  returns a Python `set` and would become an unbounded `IN` list for an admin-adjacent manager with
  many memberships. The queue instead joins:
  `delivery_tasks JOIN delivery_projects ON ... LEFT JOIN delivery_project_members m ON m.project_id = t.project_id AND m.user_id = :actor`, with
  `WHERE t.status = 'in_review' AND (:actor_role = 'admin' OR (m.kind = 'manager' AND :actor_role IN ('admin','manager')))`.
  The predicate is the exact `project_authority` rule (`concurrency.py:253-265`) expressed as SQL —
  **and that is a duplication, which §6.2 says how to keep honest.**
- **Filters**: `project_id` (optional, narrows to one project; a project the caller lacks manager
  authority on yields an empty list, never a 404 that confirms it exists), `assignee_user_id`,
  `limit`, `offset`.
- **Ordering**: `submitted_at ASC, id ASC` — oldest waiting first, total-ordered.

  **This ordering has no index behind it today, and the backlog is not bounded.** The existing
  `ix_delivery_tasks_project_status` (`models.py:495`) is `(project_id, status)`: it can find one
  project's `in_review` rows, but it cannot produce a *global* `submitted_at` order, so the planner
  would collect every matching row and sort. "A task leaves `in_review` on accept or reopen" does
  **not** bound that set — nothing stops a backlog of unreviewed work from growing without limit,
  and pagination caps the rows *returned*, never the rows examined to order and count them. The
  earlier claim that this set is "small by construction" was wrong and is withdrawn.

  **Proposed to Donatello (schema lane, requires a new Alembic migration):** a partial index
  supporting the queue's exact access path —

  ```sql
  CREATE INDEX ix_delivery_tasks_review_queue
      ON delivery_tasks (submitted_at, id)
      WHERE status = 'in_review';
  ```

  Partial indexes exist on PostgreSQL and on SQLite (3.8+), so one definition covers both engines,
  and the predicate matches the queue's only `WHERE` on status. A per-project variant
  `(project_id, submitted_at, id) WHERE status = 'in_review'` serves the `project_id`-filtered call;
  Donatello decides whether one composite or both is the right trade against write cost, since every
  submit and accept maintains it.

- **Cost is validated, not asserted.** Fixed query *counts* say nothing about how much each query
  reads, so this route's definition of done includes an **`EXPLAIN` (PostgreSQL) / `EXPLAIN QUERY
  PLAN` (SQLite) check against a representative large backlog** — a synthetic fixture on the order
  of 10⁵ tasks with a five-figure `in_review` subset spread over many projects — asserting that the
  page query and the count query both use the proposed index and that neither plan contains a sort
  over the full matching set. The check runs on **both engines** and its output goes in the
  receipts. Without that evidence this route is not cleared, whatever its query count.
- **Response `data`**: `{items, total}` where each item is

| Field | Source |
|---|---|
| `task` | the §3.5 task shape, including `assignee`, `submitted_by`, `milestone` |
| `project: {id, slug, name}` | `delivery_projects` via the join |
| `waiting_since` | `delivery_tasks.submitted_at` (same column, named for the screen; no new source) |
| `allowed_actions` | §6 — `accept` is `{authorized: true, eligible: false, reason: "SELF_ACCEPTANCE_FORBIDDEN"}` when `submitted_by_user_id == actor.id` |

- **Self-submitted work stays visible** with `accept.eligible: false` and a reason, rather than
  being filtered out. The actor submitted it, so they demonstrably can see it; hiding it would be
  theatre, and the screen needs to explain *why* — the same reasoning the matrix uses for returning
  409 `SELF_ACCEPTANCE_FORBIDDEN` instead of 404 (`docs/authz-matrix.md:72-74`).
- **Codes**: 200, 401, 404 (denied area), 422 (bad query). No new error code.
- **N+1**: one page query (with the project join, which also yields the caller's membership `kind`
  so no separate authority query is needed), one count, one batched `users` lookup, one batched
  `delivery_milestones` lookup. **4 queries, fixed** — necessary, and per the plan check above not
  sufficient.

## 5. `/platform/home` — names for the items that send only ids

`GET /api/v1/platform/home` (`read_routes.py:81-108`, Built) returns `needs_attention` items as
`{type, attendance_id, person_id, shift_date, chase_state}`. QA recorded the consequence: Home shows
`Person #3` and a raw record id.

**Change (Spec-only, additive):** each `attendance_followup` item also carries
`person_display_name` from `people.display_name` (`models.py:92`) and `person_slug` from
`people.slug`.

**Why this discloses nothing new.** The gate on `/home` is `require_area("home")`, and in
`_PLATFORM_ROLE_AREAS` (`backend/app/permissions.py`) every role that has `home: read` — `admin`,
`manager`, `viewer` — also has `people: read`. All three can therefore already call
`GET /api/v1/platform/people`, which returns `display_name` and `slug` for every person via
`_PERSON_FIELDS` (`read_routes.py:26`). The added fields are the same two columns from the same
allowlist, so no caller learns anything a second request would not already tell it. Nothing else on
the item is widened: `users_total` keeps its existing `can_access_area(..., "administration")`
null-gate (`read_routes.py:101`), and no user, session or password column is added.

**N+1**: the handler already materializes the whole `followups` list in one query
(`read_routes.py:88-91`); the names come from **one** added
`SELECT id, slug, display_name FROM people WHERE id IN (:ids)` over that list's distinct person
ids. One extra query, not one per row.

Timestamp *formatting* (raw ISO strings in the UI) is Michelangelo's lane: the API keeps emitting
ISO-8601 and does not gain a pre-formatted string, which would bake locale and timezone policy into
the contract.

## 6. `allowed_actions` — authority computed server-side

Goal, from the assignment: the frontend has **no business logic**. A screen must not decide whether
to show an Accept button by reasoning about roles, membership, status and submitter.

### 6.1 Shape

Every object that a screen can act on carries one `allowed_actions` map. Keys are the action names
already used in the authorization matrix (`docs/authz-matrix.md:33-62`). Each value has **two
independent booleans**, because the question "may this actor do this at all" and the question "is
this object in a state where that would succeed" are different questions with different lifetimes
(§6.2):

```jsonc
"allowed_actions": {
  "accept":  {"authorized": true,  "eligible": false, "reason": "SELF_ACCEPTANCE_FORBIDDEN"},
  "submit":  {"authorized": true,  "eligible": false, "reason": "INVALID_TRANSITION"},
  "reopen":  {"authorized": true,  "eligible": true,  "reason": null},
  "update":  {"authorized": false, "eligible": true,  "reason": null}
}
```

- `authorized` — may this actor perform this action on this object, from role, area, project
  authority, assignment and field set. Never depends on the object's status.
- `eligible` — would the action succeed against this object's **current state** (status
  transitions, self-acceptance, last manager, non-empty milestone, already-committed scope).
- A screen renders a control when `authorized` is true, and enables it when `eligible` is also
  true — which is exactly the distinction a disabled-with-explanation button needs, and the reason
  one merged boolean was the wrong shape.

- Per **project**: `update`, `member.add`, `member.update`, `member.remove`, `milestone.create`,
  `task.create`, `scope.baseline_set`, `repo_link.create`, `repo_link.delete`, and (once §7 is
  agreed) `icon.upload` / `icon.delete`.
- Per **task**: `update`, `update_limited` (the assignee's `{description, status∈{todo,in_progress}}`
  field set), `submit`, `accept`, `reopen`, `commit`, `uncommit`.
- Per **member** row: `update`, `remove`. Per **milestone**: `update`, `delete`.

`reason` carries the **stable `error.code` the write would actually return** when `eligible` is
false — `SELF_ACCEPTANCE_FORBIDDEN`, `INVALID_TRANSITION`, `LAST_MANAGER`, `MILESTONE_NOT_EMPTY`,
`SCOPE_UNCHANGED`, `CANNOT_UNCOMMIT_ACCEPTED`, and so on. Two consequences, both deliberate: the UI
renders an explanation without a string table of its own, and `reason` is never a *disclosure* — it
only ever appears on an object the caller can already read, which is the same condition under which
the matrix permits a non-404 refusal (`docs/authz-matrix.md:74-76`).

**An unauthorized action never carries a reason.** `authorized: false` always comes with
`reason: null`, even when a specific code exists (`FIELD_NOT_PERMITTED` is reported by the write, not
pre-announced by the read), because "you are not a manager here" and "this is not actionable" must
not be distinguishable beyond what `my_authority` already says. When `authorized` is false,
`eligible` is still reported honestly from the object's state: it is public information to anyone who
can read the object, and suppressing it would make the two fields interdependent for no gain.

### 6.2 Two predicate families, kept apart — and why that is not optional

The obvious risk is a second implementation of "can this actor accept this task" drifting from the
first. The *less* obvious risk, and the more damaging one, is unifying too much: W4's write path
deliberately separates **authorization** from **state**, and collapsing them would break replay.

`authorize_task_patch` says so in its own docstring — "Authorization only: no version check, no
status check. A replay legitimately holds a stale version, and the state it describes has already
been committed" (`delivery/tasks.py:121-134`) — and `authorize_attempt` repeats it for every route:
it re-checks the account, its live role and its object authority, and "deliberately does **not**
check: version or state preconditions — those belong to the effect, and a replay has no effect"
(`concurrency.py:608-618`). The regression is already in the suite
(`backend/tests/test_w4_review2_fixes.py:222`). If `allowed_actions` reused one merged predicate and
the replay gate called it, then a retried `submit` whose first attempt succeeded would be refused
for `INVALID_TRANSITION` — the task is already `in_review` — and a client that lost a response
could never recover it. The same collapse would break the ordering rule the W4 reviews settled:
a stale `If-Match` must be reported **before** any business-state refusal, so a caller is never told
about state it has already moved past.

So W5 extracts **two families** into a new `backend/app/platform/delivery/authority.py`, and the
separation is structural, not a convention:

1. **`authorize_*(actor, action, facts) -> None | Refusal`** — pure authorization. Role, area,
   project authority, task assignment, the manager-only field set. **No status, no version, ever.**
   This family is what the Built route authorizers (`authorize_task_patch` at `delivery/tasks.py:121`,
   `authorize_task_submit` at `:154`, `project_authority_only` at `concurrency.py:653`, and the
   member/milestone equivalents) are rewritten to call, keeping their current signatures and their
   current call sites — including the required `route_authorize` callback that `authorize_attempt`
   threads into both the locked attempt and the replay gate (`concurrency.py:643-650`). Replay keeps
   calling **only** this family, which is what preserves W4's replay semantics unchanged.
2. **`eligible_*(actor, action, facts) -> None | Refusal`** — state eligibility. Status
   transitions, self-acceptance, last manager, non-empty milestone, already-committed scope. Called
   by the **handler**, inside the locks, *after* `require_current_version` — never by a replay gate
   and never before the version check. The existing handler ordering is unchanged: version first
   (412), then eligibility (409).

Read models call *both* families, independently, and publish the two booleans of §6.1. That is the
only place the two are combined, and it is combined into a response, not into a decision.

**Signature.** Each predicate takes `(actor, action, facts)`:

- `actor` — **identity**, not just a tier: `{user_id, role}`, because self-acceptance, assignment
  and "the submitter cannot accept" are all comparisons against the actor's *id*. The W4 reviews
  already established that a retry loop must revalidate the acting account under the locks, so the
  identity is re-read there, not cached from the dependency.
- `action` — the action name, and for field-scoped actions the **payload field set**
  (`payload.model_fields_set`), which is what `FIELD_NOT_PERMITTED` is decided from.
- `facts` — a **preloaded** bundle of the related rows the rule needs, never a `Session`:
  `{project_authority, task, member, milestone, manager_count, milestone_task_count, is_submitter}`.
  Pure functions cannot query, and that is the point — the caller decides how the facts were
  fetched, so the write path fetches them under its locks and a read model fetches them in a batch.
  `(actor_role, project_authority, row)` alone would have been unable to decide assignment,
  self-acceptance, `LAST_MANAGER` or `MILESTONE_NOT_EMPTY` at all.

### 6.3 Where the facts come from in a read

A read model must not fetch facts per object — that is the §3.1 N+1 in a different costume. Each
read assembles one page-scoped fact set and passes slices of it to the predicates:

- **Project authority** comes from the caller's page-scoped membership batch (§3.1, query 1), never
  from a per-item `project_authority` call.
- **`manager_count`** per project comes from the same grouped membership query, adding a
  `count(*) CASE WHEN kind='manager' AND users.role IN ('admin','manager')` column — so
  `member.remove` / `member.update` can report `LAST_MANAGER` without another query.
- **`milestone_task_count`** per milestone comes from the §3.4 grouped rollup, so `milestone.delete`
  can report `MILESTONE_NOT_EMPTY`.
- **`is_submitter`** is `task.submitted_by_user_id == actor.user_id`, already on the row.

No read gains a query in order to compute `allowed_actions`; every fact it needs is a column on a
row the page already fetched or a column added to a grouped query it already runs.

### 6.4 How it stays honest

1. **Tests assert the identity, not the two implementations.** For every cell of the authorization
   matrix, a test asserts `allowed_actions[action].authorized` is `true` **iff** driving the
   corresponding write gets past authorization (2xx, or a 409/422 that is *not* an authorization
   refusal), and that `eligible: false` with a non-null `reason` predicts that write's exact
   `error.code`. The matrix is already parametrized and already the source of record
   (`backend/tests/test_w4_authz_matrix.py`, mirrored into `docs/authz-matrix.md`), so this is a
   second assertion over an existing table rather than a new table.
2. **A replay-purity test.** A test asserts that the replay path reaches **no** `eligible_*`
   predicate — by spying on the module and asserting zero calls during a replayed submit, accept,
   reopen and delete — and that the existing `test_w4_review2_fixes.py` replay regressions still
   pass unchanged. This is the guard that stops a later refactor from quietly folding state back
   into authorization.
3. **An ordering test.** For each `If-Match` route, a request that is both stale **and** ineligible
   returns **412**, not 409 — the W4 ordering, re-asserted after the refactor.
4. The Reviews-queue SQL predicate (§4) is the one place an authorization rule *must* exist twice,
   because a cross-project filter cannot be a Python function. It gets a dedicated test: for a
   fixture matrix of roles × membership kinds × projects, the set of project ids the SQL returns
   must equal the set for which `project_authority` resolves to `admin` or `manager`.

`allowed_actions` is advisory in exactly one direction: it may never be the only check. Every write
re-authorizes under its own locks regardless of what any read said — a read is a snapshot, and both
authority and state can change between the two.

## 7. Project icons — **proposed** contract for Donatello

**Status: Proposed. Not agreed, not built.** Donatello owns storage, decode, validation and
re-encode; Leonardo owns the routes, authorization, headers, envelope, error codes and audit. This
section is a proposal to that lane and is **not contract until Donatello agrees**. It also
**requires new schema** — no icon column or table exists in `backend/app/models.py` at `5af8858` —
so the schema half is Donatello's to design, with the fields below as the API's requirements rather
than a table definition.

The item exists because the Nov work left project icons **Needs correction**: the image-upload
validation has a structural gap and the re-review was interrupted
(`docs/platform/STATUS.md:33` on the Nov docs branch).

### 7.1 Routes (Leonardo)

| Method | Path | Who | Headers | Success |
|---|---|---|---|---|
| `PUT` | `/api/v1/platform/projects/{project_id}/icon` | `admin`, project `manager` | `If-Match` (project version) **and** `Idempotency-Key` | 200, `data` = `{icon: {version, width, height, byte_size, content_type, updated_at}, project}` |
| `DELETE` | `/api/v1/platform/projects/{project_id}/icon` | `admin`, project `manager` | `If-Match` (project version), `Idempotency-Key` **optional** | 200, `{deleted: true}` |
| `GET` | `/api/v1/platform/projects/{project_id}/icon` | authority ≠ `none` | — | 200, image bytes |

- **One icon per project**, so upload and replace are the *same* idempotent route: `PUT`, not
  `POST`. There is no icon id in any path — the project is the key — which removes a whole class of
  cross-project id confusion.
- `If-Match` carries the **project** version, and a successful upload or delete bumps it. The icon
  is part of the project's presentation; giving it a separate version would mean two concurrency
  tokens for one screen. `If-Match` missing → 428 `IF_MATCH_REQUIRED`; malformed or `*` → 400
  `IF_MATCH_INVALID`; stale → 412 `VERSION_CONFLICT` with `details.current_version` — unchanged
  from the W4 header contract (`docs/plans/w4-delivery-core.md:929-945`).
- `Idempotency-Key` is **required on `PUT`** and **optional on `DELETE`**, exactly as the other W4
  deletes have it. A retried upload of a 2 MiB body over a flaky connection is exactly the case the
  key exists for. For `PUT`, the fingerprint covers `(method, route template, path params, SHA-256
  of the image bytes)` — the bytes, not a parsed body, since this route takes no JSON.

  **A keyless `DELETE` retry carrying the original `If-Match` is a `412`, and that is correct, not a
  gap.** The first delete bumped the project version, so the retried `If-Match` is genuinely stale;
  without a stored receipt there is nothing to replay, and the version guard is what stops the retry
  from deleting a *replacement* icon uploaded in between — the same stale-`If-Match`-deletes-the-
  replacement defect QA found on `DELETE /repo-link` and that W5 is fixing. A client that wants a
  retry to come back **200 `{deleted: true}`** sends an `Idempotency-Key`, and the W4 replay rule
  then applies unchanged: the stored receipt is returned after re-authorization, no version or state
  precondition is re-run, and the replay still succeeds when the icon is already gone
  (`backend/tests/test_w4_review2_fixes.py:358`). Both behaviours are contract and both get a test.
- **`GET` is authorized on every request**, with no signed URL, no token in a query string and no
  public path. Authority `none` → the generic 404, byte-identical to a project that does not exist.
  Response carries `Cache-Control: no-store` like every other `/api/v1/platform` response, plus
  `ETag` = the project version and `Content-Type` = the stored (re-encoded) type. A `<img src>` to
  this path works because the session cookie is sent same-origin; it is never served cross-origin.
- **No remote URL is ever fetched on a user's behalf** — there is no "icon from URL" input, in any
  form, on any of these routes (`docs/platform/ARCHITECTURE.md:27` on the Nov docs branch).
- Upload and delete are **audited** through the Built `audit` helper (`concurrency.py:293`) with the
  project scope, as every other delivery write is.

### 7.2 Request handling order — who holds the body, and when

The earlier draft said Donatello's validator "refuses oversized uploads before a full read" while
also handing it complete raw bytes. Those cannot both be true: by the time a function receives
`bytes`, the buffering already happened. The ownership boundary is therefore drawn at the byte cap,
not inside the decoder.

**Leonardo's route, in this exact order — nothing before it touches the body:**

1. **Authenticate.** The session cookie or bearer, via the Built `get_current_user`. No credential →
   401. A 2 MiB body from an anonymous caller is never read.
2. **CSRF.** `X-CSRF-Token` on this unsafe method, by the Built check → 403 on missing or invalid.
3. **Area gate** `require_area("projects", write=True)`, then **object authorization**:
   `project_authority` must be `admin` or `manager` → generic 404 otherwise.
4. **`If-Match`.** Parsed and checked against the live project version → 428 / 400 / 412. A caller
   holding a stale version does not get to upload 2 MiB first.
5. **Only now read the body**, as a bounded stream: the route consumes the single `multipart/form-data`
   part named `file` in chunks, maintaining a running byte count, and **aborts at the first chunk
   that would exceed 2 MiB** — 413 `ICON_TOO_LARGE`, connection closed, nothing buffered beyond the
   cap. A `Content-Length` above the cap is refused immediately, but its *absence or dishonesty
   changes nothing*, because the running count is what enforces the limit. The whole-request limit
   (one part, no nested multipart, bounded header size) is the route's too.
6. **Hand the bounded bytes to Donatello's validator** — at most 2 MiB, already in memory, with the
   declared part `Content-Type` passed alongside as *untrusted metadata*.

So the ordering guarantee is Leonardo's and the cap is enforced before Donatello's code is reached;
what Donatello receives is by construction small enough to hold.

**Donatello's validator, on those bounded bytes:**

1. **Sniff the format from the magic bytes**, not from the declared type or the filename. Not one of
   the three accepted formats → `ICON_FORMAT_UNSUPPORTED`.
2. **Read the header only** to get dimensions and frame count, and check the min/max/pixel-cap/aspect
   and multi-frame rules **before** a full decode → `ICON_DIMENSIONS_INVALID` / `ICON_ANIMATED`.
   This is the step that stops a decode bomb: a 1 × 500 000 000 image is refused from a header, never
   expanded into memory. A declared type that disagrees with the sniffed one is
   `ICON_DECODE_FAILED` (the polyglot case).
3. **Only then decode in full**, and re-encode to 256 × 256 PNG.

Each of the three steps bounds the next: bytes bound the header read, the header bounds the decode.

### 7.3 Accepted input (proposed limits)

These numbers are the **opening proposal** to Donatello, not an owner decision:

| Limit | Proposed value | Why |
|---|---|---|
| Request `Content-Type` | `multipart/form-data`, one part named `file` | A raw body gives no filename and no clean size framing |
| Accepted formats | `image/png`, `image/jpeg`, `image/webp` | Decided by **sniff + decode**, never by the declared type or the extension |
| Max encoded bytes | 2 MiB, enforced by the route's **streaming byte count** (§7.2 step 5) | A `Content-Length` header is attacker-controlled |
| Min dimensions | 64 × 64 | Below this an icon is unusable at any UI size |
| Max dimensions | 4096 × 4096, **and** a total-pixel cap of 16 Mpx | Dimension caps alone do not stop a 1 × 500 000 000 decode bomb |
| Aspect ratio | Must be square within 1 % | An icon slot is square; cropping is a product decision, not an API one |
| Stored output | Re-encoded to `image/png`, 256 × 256 | One stored form means the serve route has no format negotiation |
| Animation / multi-frame | Rejected | A single frame is all an icon needs, and multi-frame decoding is the larger attack surface |

### 7.4 Error codes (proposed, all new)

All are **422** except where noted, and all fire only on a project the actor can already write, so
none discloses existence:

| Code | When |
|---|---|
| `ICON_FORMAT_UNSUPPORTED` | Sniffed format is not one of the three accepted formats |
| `ICON_DECODE_FAILED` | Bytes are not a decodable image, or are a polyglot whose decode disagrees with its declared type |
| `ICON_TOO_LARGE` | **413**, encoded bytes exceed the 2 MiB cap — raised by the route's streaming count (§7.2 step 5), before the validator is reached. 413 rather than 422 because the refusal is about the request's size, not its content |
| `ICON_DIMENSIONS_INVALID` | Outside the min/max/pixel-cap/aspect rules; `details` names the offending measurement and the limit |
| `ICON_ANIMATED` | Multi-frame input |
| `ICON_NOT_FOUND` | **Not used.** A project with no icon returns the **generic 404** on `GET`, so "no icon" and "no access" are one response |

`details` always names the limit that was breached (`{"limit": "max_pixels", "value": 25000000,
"max": 16777216}`), so the UI can say what to fix without a client-side copy of the rules — and
without the client ever deciding acceptability, which is the gap that caused the original
correction.

### 7.5 The split

| Leonardo (this lane) | Donatello |
|---|---|
| The three routes, their router, OpenAPI entries and the `contracts/` snapshot | Storage: where bytes live, how they are keyed, retention on project delete |
| Authenticate → CSRF → authorize → `If-Match`, **all before the body is read** (§7.2 steps 1–4) | Decode, validate, re-encode — the single server-side function the route calls |
| Reading the body as a bounded stream and enforcing the **2 MiB cap and the whole-request/part limits** (§7.2 step 5), including `413 ICON_TOO_LARGE` | Enforcing **format, dimension, pixel-cap, aspect and frame-count limits on the bounded bytes, header-first, before a full decode** (§7.2) |
| `If-Match` / `Idempotency-Key` / `ETag` / `Retry-After` / `no-store` handling | Malformed, oversized, polyglot, decode-bomb and animated fixtures in the test suite |
| The `error.code` union and `details` payloads | The Alembic migration for the new schema, proven up **and** down on PG17 |
| Audit rows, generic 404, area gate | The actual columns/table satisfying the API's §7.1 response fields |

The seam is one function and one invariant: **the route owns the byte cap, the validator owns
everything the bytes mean.** The route hands over at most 2 MiB plus the untrusted declared type,
and gets back either validated, re-encoded bytes plus `(width, height, byte_size, content_type)` or
a typed refusal. The route never inspects image bytes; the validator never reads a socket and never
raises HTTP.

**Open to Donatello:** whether icon bytes live in PostgreSQL or on a filesystem path changes nothing
above except the serve route's read, which is deliberately the only place that touches storage.

## 8. How `web/` consumes `contracts/`

`contracts/` is already the contract of record (`contracts/README.md`); W5 is where `web/` starts
consuming it.

### 8.0 What the generated types can and cannot cover in W5

**Scope: the delivery responses, and only those.** The delivery routes declare
`response_model=Envelope[ProjectList]`, `Envelope[TaskOut]`, `Envelope[ProgressOut]` and so on
(`delivery/routes.py:142`, `delivery/tasks.py:251`), so their payload schemas are in
`openapi.json` and the generated types describe them field by field. The new and extended reads of
§3–§6 are all in that family, so this wave's adoption is real type safety where the screens actually
live.

**Home, Performance, People and Administration are *not* in that family and are out of scope for
this wave.** Those routes declare a bare `response_model=Envelope` (`read_routes.py:81, 111, 161,
183, 194, 210, 228, 236`), whose `data` is an unconstrained object in the snapshot. Their real
shapes are hand-written parsers in `web/src/lib/w3Api.ts:25-85` (`HomeData`, `AttendanceFollowup`,
`Person`, `PerformanceItem`, `PlatformUser`), which validate at runtime. Narrowing `client.ts`'s
`path` type does nothing for them: a generated `paths` entry would type the *route*, while `data`
stays `unknown`, so the new `person_display_name` field of §5 would be neither typed nor noticed if
it disappeared.

**Decision: those surfaces stay on their hand-written parsers in W5.** Typing them properly means
adding explicit backend response models to `read_routes.py` — pydantic models for the home summary,
the attention items, the person and user allowlists — and that is a contract change to four W3
surfaces with their own tests and their own consumers. **W5 does not add them.** It is a clean,
separable follow-up (a WISHLIST/W6 item), and bundling it with the first delivery screens would put
a W3 contract change and a W5 feature in one review. The §5 Home name fields are therefore covered
by `w3Api.ts`'s parser and its tests, not by a generated type — stated here so nobody later mistakes
"`web/` consumes `contracts/`" for "every platform response is typed".

**Frontend-only state types stay.** Router state, view models, form state and the mock-API fixtures
are not API shapes and are not generated; nothing in this section touches them.

### 8.1 The adoption

1. **Types come from the generated file, by path alias, with no copy step.** `web/tsconfig.json`
   gains `"paths": {"@contracts/*": ["../contracts/typescript/*"]}` and the directory is added to
   `include`. `api.d.ts` is **types only** (`contracts/README.md`), so every import from it is
   `import type` and erases at build time — Vite's bundler never sees a module outside `web/`, and
   no `server.fs.allow` change is needed. A copy step instead would reintroduce exactly the stale
   duplicate the legacy tree demonstrates.
2. **Transport stays `web/src/lib/api.ts`.** That module carries the cookie/CSRF behaviour the
   platform requires — `X-CSRF-Token` from `sigma_csrf` on unsafe methods, the
   `X-Sigma-Auth-State` handling, and the rule that no `Authorization` header ever leaves it
   (`web/src/lib/api.ts:1-28`). `contracts/typescript/client.ts` carries the four platform
   concerns (envelope unwrapping, `ETag`→`If-Match`, `Idempotency-Key`, typed `error.code`).
   W5 **does not** replace one with the other: `api.ts` keeps the transport and gains its generics
   from `paths`, so a call site states a path and a method and gets a typed body and a typed
   response. Rewriting the auth transport in the same wave as the first delivery screens would put
   two risks in one change.
3. **Typed paths are a precondition.** `client.ts` takes `path: string` today, so routes are not
   type-checked (QA minor). Phase 1 narrows it to `keyof paths` with the method constrained per
   path; until that lands, `web/` adopting the types buys names but not safety.
4. **Drift is caught before the UI compiles — for the delivery surfaces.** `contracts/check_drift.sh`
   stays the local gate, and `web/`'s `npm run typecheck` becomes a *second* consumer of it: a
   delivery field that disappears fails the frontend type-check, not a screen at runtime. Per §8.0
   this guarantee covers the modeled delivery responses and **not** Home/People, whose protection
   remains their runtime parsers.
5. **`web/src/lib/types.ts` is narrowed, not deleted, in W5.** It keeps the legacy `/api/v1` shapes,
   the envelope/meta helpers `api.ts` imports, and the frontend-only state types; the **delivery**
   types it would otherwise duplicate come from `@contracts/api` instead. Deleting it outright would
   drag the legacy screens, and the W3 surfaces of §8.0, into this wave.
6. **Regeneration is a reviewed commit, never automatic.** The additive fields in §3–§6 land in one
   `./contracts/generate.sh` run per API change, with the snapshot diff in the same commit as the
   route change, so the review sees the contract move.

## 9. Test plan (Spec-only)

Backend tests for this lane, all on **PG17 and SQLite**:

1. **Field provenance** — for each added field, a test asserting the response value equals the
   named column for a fixture where that column differs from every other candidate. This is what
   makes "never invent a source" checkable rather than a promise.
2. **`allowed_actions` ≡ the write** — the §6.4 identity test over every matrix cell, in both
   halves: `authorized` against the write's authorization outcome, `eligible`/`reason` against the
   write's business outcome.
3. **Replay purity and ordering** — the §6.4 tests: no `eligible_*` predicate is reached on any
   replay path (spy, zero calls, across submit/accept/reopen/delete); the W4 replay regressions in
   `backend/tests/test_w4_review2_fixes.py` still pass unchanged; and a request that is both stale
   and ineligible returns **412**, not 409, on every `If-Match` route.
4. **Reviews queue authority** — the §4 set-equality test, plus: a `viewer` and an unassigned
   manager get an empty list; a `project_id` filter naming a project without manager authority
   returns an empty list and no 404 that confirms existence; self-submitted rows appear with
   `authorized: true, eligible: false, reason: SELF_ACCEPTANCE_FORBIDDEN`.
5. **Reviews queue plan check** — the §4 `EXPLAIN` / `EXPLAIN QUERY PLAN` assertion against a
   representative large backlog on **both** engines: page and count queries use the proposed partial
   index, neither plan sorts the full matching set. Output goes in the receipts. This gate is
   independent of query counts and does not pass without Donatello's index.
6. **Generic 404 preserved** — every new and extended read driven as an outsider, as a non-member
   and with a cross-project child id, asserting 404 / `HTTP_ERROR` / `Not found` with no version in
   the body and no `ETag`, and that no added name field leaks on the refusal path.
7. **Query counts** — each list read asserted to issue a *fixed* number of queries at page size 1
   and page size 100 (an instrumented `before_cursor_execute` counter), with the portfolio asserted
   at **7 for a non-admin and 6 for an admin** so the caller-membership batch of §3.1 is counted and
   a per-item `project_authority` regression fails the test. A failing count is the only reliable
   alarm for a reintroduced N+1.
8. **Pagination totality** — a fixture whose rows tie on every sort key except `id`, paged through
   at size 1, must yield every row exactly once for each `order` value.
9. **`complete` is never a rounding artefact** — the 60000/60001 fixture asserted through the
   portfolio's per-project progress as well as `/progress`.
10. **Member references are actionable** — a `PATCH`/`DELETE` on a membership succeeds using only
    the `member_id` and `member_version` returned by the portfolio and the workspace header, with no
    intervening `GET /members`.
11. **Task history excludes baselines by design** — a fixture with a baseline event asserts the
    per-task `history` omits it and that the same event is present in
    `GET /{project_id}/activity?kind=baseline_set`, so §3.6's split is pinned rather than assumed.
12. **Home names disclose nothing new** — a `viewer` gets the same `person_display_name` from
    `/home` and from `/people`, and no user/session column appears in either.
13. **Contract snapshot** — `contracts/check_drift.sh` clean, and the new route present in the
    snapshot with its codes.

Icon tests (§7) belong to this list only once Donatello agrees the contract. The split follows §7.5:
Leonardo's half is the ordering and the cap — unauthenticated, CSRF-less, unauthorized and
stale-`If-Match` uploads are all refused **without the body being read** (asserted by a request whose
body is larger than the cap: it must still get 401/403/404/412, not 413), an oversized body is
`413 ICON_TOO_LARGE` from the streaming count with no honest `Content-Length`, and the DELETE pair
(keyless retry → 412, keyed retry → replayed 200). Donatello's half is the malformed, oversized,
polyglot, decode-bomb and animated fixtures.

## 10. Open items — not decided here

- **Decision 4 — dense-data extension of the chosen visual direction.** Open
  (`ROADMAP.md:868`). The board and the Reviews queue are where it bites first. This plan does not
  decide it and does not pre-empt it: nothing in §3–§6 assumes a row height, a column count or a
  table-versus-card rendering. The API returns the same fields either way.
- **Decision 8 — mobile scope.** Open (`ROADMAP.md:872`); the standing proposal is Home, Team
  Tonight and Reviews fully mobile with Projects readable. Not decided here. The read models are
  deliberately not split into "mobile" and "desktop" variants, because that split would bake the
  undecided answer into the contract.
- **Leo's restyle sign-off.** Open. W5 screens in `web/` stay held until Jorvis unlocks phase 2;
  this plan covers the API only, which is why it can land first.
- **Icon storage and decode contract** — **proposed** until Donatello agrees (§7), including the
  ownership split at the byte cap (§7.2, §7.5) and the opening limits of §7.3.
- **The Reviews-queue index** (§4) is a **request to Donatello's lane**: a partial index on
  `(submitted_at, id) WHERE status = 'in_review'` plus the migration for it. The route's `EXPLAIN`
  gate does not pass without it, so this is a sequencing dependency, not a nice-to-have.
- **Explicit backend response models for the W3 read surfaces** (Home, Performance, People,
  Administration) — **deliberately deferred out of W5** (§8.0). Until they exist those payloads
  cannot be covered by generated types, whatever `web/` imports.
- Decision 2 (storage consolidation) and Decision 9 (legacy DB copy) remain open and are untouched
  by this wave.
