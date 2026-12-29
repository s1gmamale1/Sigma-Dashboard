# W5 — Delivery UI: backend read models, allowed actions and the icon contract

**Status: §3 through §7 are Built, and §8 is Built except for its typed-path binding. The frontend
lane is folded into `wave5-ui`, so the W5 screens and the approved restyle are Built in `web/`, and
`web/` consumes the generated schema types with them; the path/method-keyed `paths` operation
binding promised in §8.1 is deferred and stays Spec-only, and the signed-in E2E QA gate is still
pending.** This
document was written against `main` `5af8858` (W4, PR #14) as a plan for the Leonardo (backend)
lane of W5; sections 3–7 have since been implemented (§3–§6 on `wave5-leo-reads`, §7 on
`wave5-leo-icons`) and §8 in part with the frontend lane on `wave5-ui`, and the section headings
below say which parts are Built, with the pre-build
state quoted where the agreed contract still has to be readable. Every route, field and source named below was read in
the base tree before being written down; where a field has no existing source it is marked
**requires new schema** and is not claimed as plannable detail.

What is Built, as of this revision:

| Section | State | Note |
|---|---|---|
| §3 Read models for the existing screens | **Built** | All added fields, the `order` parameter, per-task `history`, and the two derived progress fields of §3.3 |
| §4 The Reviews queue | **Built**, gate cleared | The route, its SQL authority predicate, filters, `summary` and `submitters` are Built, and the **`EXPLAIN` plan gate passes on both engines** against a 100,000-task backlog whose `in_review` rows cover all 200 projects, all 50 submitters and all 50 assignees (`backend/tests/test_w5_review_plans.py`), on Donatello's migration `0005` indexes |
| §5 `/platform/home` names | **Built** | `person_display_name` and `person_slug` |
| §6 `allowed_actions`, `allowed_status_targets`, `editable_fields` | **Built** | Including `icon.upload` and `icon.delete` |
| §7 Project icons | **Built** | The three routes, the §3.2 `icon` field, the `IconRejected` → envelope mapping and the `delete_user` guard, on Donatello's `delivery_project_icons`, migration `0004` and `icons.py` |
| §8 `web/` consumes `contracts/` | **Built** (generated schema types), **Spec-only** (typed `paths` binding) | Built: the `@contracts/*` alias in `web/tsconfig.json` and `import type { Schema… } from "@contracts/api"` in `web/src/lib/deliveryApi.ts`, which re-exports those schema types under screen-readable names and layers on `web/src/lib/api.ts`, whose cookie/CSRF transport is unchanged (additively: the response headers are exposed so `ETag` can be read back, and a non-string body keeps its own media type for the icon `PUT`); the W3 surfaces stay on their hand-written parsers per §8.0. Spec-only (deferred): the path/method-keyed `paths` operation binding of §8.1 — `deliveryApi.ts` still calls `call<T>(path: string)` and names the response schema as an explicit generic at each call site, so the route string and method are unchecked and the response type is asserted, not inferred from `keyof paths` (§8.1, §10) |

Labels used throughout: **Built** = exists in the tree. **Spec-only** = planned here.
**Proposed** = planned here *and* needs another lane's agreement before it is contract.

Scope boundary: this file plans the API. Screens are Michelangelo's lane and live in `web/`. Phase 2
was unlocked by Decision 4, Decision 8 and Leo's restyle sign-off, all landed on Dec 28, 2026 (§10),
and the phase 2 screens and the approved Glass Console restyle are now **Built** in `web/`; unbuilt
areas such as Documents stay hidden rather than faked. The signed-in E2E QA gate is still pending.
Storage and image decoding are Donatello's lane.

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
| Project icon | — none | **New routes**, three of them on one path (§7) |

So the Leonardo lane adds exactly **one new route** (§4), one **optional `order` parameter** on the
task list, display-name hydration, and a server-computed `allowed_actions` block (§6). Everything
else is additive fields on Built routes.

Both cross-lane dependencies are now closed: the Reviews queue's indexes landed in Donatello's
migration `0005` and its `EXPLAIN` gate passes (§4), and the icon storage, `icons.py` and migration
`0004` landed, so §7's routes are Built on them rather than proposed against them. Counting §7, the
Leonardo lane adds **four** new routes, three of which share one path.

**Additive-only rule.** No existing field is removed or retyped, so the W4 contract snapshot stays
a superset-compatible change and `contracts/check_drift.sh` records exactly the additions.

### 2.1 Preconditions from phase 1

- Out-of-range path ids must already return the generic 404 rather than 500
  (QA minor against `delivery/concurrency.py:279`). Every read model here takes `{project_id}` and
  `{task_id}`, so this is a precondition, not a follow-up.
- `contracts/typescript/client.ts` must type-check its `path` argument before `web/` adopts it
  (§8); today it takes `path: string`.
- **The repo-link delete route has moved.** Phase 1's fix for "a stale `DELETE /repo-link` deletes a
  replacement reservation" makes the link id explicit in the path:

  ```
  DELETE /api/v1/platform/projects/{project_id}/repo-link/{repo_link_id}
  ```

  The W4 path resolved the link by project alone and every new link started at version 1
  (`delivery/tasks.py:1186,1233`), so a stale `If-Match` matched a replacement. With the id in the
  path, a stale request names the row that is gone and gets the generic 404. This plan uses the new
  path throughout: `GET /{project_id}` already returns `repo_link.id` (`RepoLinkOut`,
  `delivery/schemas.py:119-125`), so no extra read is needed to build it, and the `delete`
  capability in §6.1 is published on the repo-link object rather than on the project.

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
  duplicate or drop a row **on an unchanged dataset**. Offset pagination guarantees nothing across a
  concurrent insert, delete or sort-key change — a row can still shift between pages, and nothing in
  this plan claims otherwise. A stronger guarantee would need keyset pagination, which is not in W5
  scope; the §9 test is scoped to a frozen fixture accordingly. Where the plan changes an ordering it says so and names the index.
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
- **Always-present fields are required in the contract (Built).** Every field below is built on
  *every* code path of its read, so none of them carries a pydantic default: a default generates as
  `field?: T` in `contracts/typescript/api.d.ts`, which asks `web/` to narrow a value that is never
  absent and makes a server that stopped sending it a silent `undefined` rather than a compile
  error. A field that can legitimately be empty publishes `[]`, and one that can legitimately have
  no value publishes `null` — "required" is about the key, not the value. Request bodies keep their
  defaults (an omitted field is a real state there) and so does the envelope's `meta`.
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

**The collection's own capability is a typed `data` field, not `meta`.** `ProjectList` gains
`allowed_actions: PortfolioActions` beside its existing `items` and `total`, carrying the one
collection-level key `project.create` (§6.1) — a model with that one **required** property, not a
`dict[str, ActionState]`, for the reason §6.1 gives: a string-keyed dict types the values and
leaves arbitrary keys valid, so a renamed key would not be a compile error. It does **not** go in `meta`: `Envelope.meta` is an
unrestricted `dict[str, Any]` (`backend/app/schemas.py:35`) that generates as
`[key: string]: unknown` (`contracts/typescript/api.d.ts:1882`), so a capability placed there would
get none of §8's field-level typing or drift protection — and §1's envelope rule already says `meta`
carries nothing a screen may treat as business state. Putting it in the typed response model is what
makes a removed or renamed key a compile error in `web/`.

`allowed_actions` is **required** on `ProjectList`, not optional, so every `list_projects` return
path must build it — **explicitly including the empty-list early return** for a caller whose visible
set is empty (`delivery/routes.py:158-159`). That path is the one a Project Manager with no project
assignments takes, and it is exactly the caller who most needs to be told they may create one: an
absent or empty map there would hide the "New project" control from the only person who can use it.
`project.create` depends on the caller's account tier alone, so it is computable without touching
the (empty) page.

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

plus the manager/creator name lookup (one query, §3.0), on top of the **existing** `visible_project_ids`
call the Built route already makes for a non-admin (`delivery/routes.py:156`) — which this plan does
not remove. So the portfolio is a page query, a count, that visibility query, four batched queries
and a name lookup, versus 301+ for the naive shape.

**The budget is stated as an invariant, not as an absolute number:** the instrumentation counts
*every* SQL statement the request issues — including the auth dependency's reads,
`visible_project_ids` and per-route authority loads — and asserts that the count is **identical at
page size 1 and page size 100**. An absolute figure would be a brittle restatement of the current
implementation; equality across page sizes is the property that actually matters, and it fails the
moment anything becomes per-item. The caller-membership batch is inside that count, not an untracked
extra.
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
| `icon` | §7, **Built**. `null` when the project has no icon, otherwise the §7.3 metadata object plus `allowed_actions` carrying `icon.delete`. Metadata columns only — `delivery_project_icons.data` is never selected for this read. (Before §7 landed the field was absent entirely, because a present-but-null field tells the UI an icon feature exists; now that the routes are Built, `null` is the honest answer.) |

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

**Two further additive fields, both derived from the same single scan (Built).** The scan gains
one column, `accepted_at`, and issues **no extra query**:

- `by_status: [{status, task_count, weight, committed_weight}]` — one entry per
  `DELIVERY_TASK_STATUSES` value (`models.py:23`), **in that order, always all four**. A status
  with no tasks reports zeros rather than being omitted, so a screen never has to decide what an
  absent status means. `weight` is every task at that status; `committed_weight` is only the
  committed slice, which is the part that moves the ratio's denominator.
- `accepted_trend: [{week_start, accepted_weight}]` — the weekly **cumulative** committed weight
  of tasks *currently* accepted, bucketed by `accepted_at` into ISO weeks (Monday, UTC). The
  window is at most the last **12** weeks ending with the current week, and never starts earlier
  than the week of `delivery_projects.created_at`. Work accepted before the first published week
  is still counted in every point, so **the last point equals `ratio.numerator`** by
  construction.

  **A reopen removes that task from the whole series**, not just from the week it was reopened
  in: `reopen` sets `accepted_at = NULL` (`delivery/tasks.py` reopen's `versioned_update`), so the
  task has no bucket at all and every cumulative point drops by its weight. The series answers
  "what is accepted now, and when was it accepted" — never "what was accepted as of that week".
  Stated here because it is the one way the series can move backwards, and a screen plotting it
  has to know that.

Query cost is unchanged: the single `SELECT committed, status, milestone_id, weight, accepted_at`
scan plus the two baseline lookups, plus one batched name lookup for at most two user ids.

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

**Built**, `EXPLAIN` plan gate included. Placed at the platform root rather than under
`/projects` because it is not a project-scoped resource; it lives in
`backend/app/platform/delivery/reviews.py` with the same `/api/v1/platform` prefix, tags and error
responses.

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
  `submitted_by_user_id`, `limit`, `offset`. Every id filter is bounded to the 32-bit id range
  (`MIN_PLATFORM_ID`/`MAX_PLATFORM_ID`, `platform/ids.py`), the same range a path id is bounded to:
  outside it is a 422, because no row can carry that id. An **unknown or unauthorized** id inside
  the range yields an **empty list** — never a 404, and never a different shape — so the filter
  discloses nothing about who exists or who submitted what.
- **Ordering**: `submitted_at ASC, id ASC` — oldest waiting first, total-ordered.

  **This ordering has no index behind it today, and the backlog is not bounded.** The existing
  `ix_delivery_tasks_project_status` (`models.py:495`) is `(project_id, status)`: it can find one
  project's `in_review` rows, but it cannot produce a *global* `submitted_at` order, so the planner
  would collect every matching row and sort. "A task leaves `in_review` on accept or reopen" does
  **not** bound that set — nothing stops a backlog of unreviewed work from growing without limit,
  and pagination caps the rows *returned*, never the rows examined to order and count them. The
  earlier claim that this set is "small by construction" was wrong and is withdrawn.

  **Built by Donatello (schema lane), migration `0005`:** two partial indexes supporting the
  queue's access paths —

  ```sql
  CREATE INDEX ix_delivery_tasks_review_queue
      ON delivery_tasks (submitted_at, id)
      WHERE status = 'in_review';
  CREATE INDEX ix_delivery_tasks_review_queue_submitter
      ON delivery_tasks (submitted_by_user_id, submitted_at, id)
      WHERE status = 'in_review';
  ```

  Partial indexes exist on PostgreSQL and on SQLite (3.8+), so one definition covers both engines,
  and the predicate matches the queue's only `WHERE` on status. The second serves the
  `submitted_by_user_id` filter, which Donatello measured at a 6x-9x improvement on four of the
  route's eight statements. The per-project variant this plan also floated,
  `(project_id, submitted_at, id) WHERE status = 'in_review'`, was **measured and rejected**: the
  project filter is already served by the existing `ix_delivery_tasks_project_status`, and the
  candidate made the unfiltered admin call slower on PostgreSQL and misfired on SQLite.

- **`status` is compared against the SQL literal `'in_review'`, not a bind parameter (Built).**
  The partial index above can only be matched when the planner can *see* the constant: under a
  **generic** prepared plan a bound `$1` is opaque, so PostgreSQL cannot prove a row satisfies the
  index predicate `WHERE status = 'in_review'` and falls back to a full scan plus a sort — which is
  exactly the plan the index exists to remove. The queue therefore inlines the value with
  `literal_column("'in_review'")` (`delivery/reviews.py`), a module constant with no user input
  anywhere near it, so there is no injection surface. The page query and the count query share one
  `_queue_conditions` builder so neither can drift, and
  `test_the_queue_compares_status_against_a_sql_literal` compiles both statements and asserts the
  literal appears in the SQL and in no bind parameter. Without this, Donatello's index would be
  built and never used.
- **Cost is validated, not asserted (Built).** Fixed query *counts* say nothing about how much
  each query reads, so this route's definition of done is an **`EXPLAIN` (PostgreSQL) /
  `EXPLAIN QUERY PLAN` (SQLite) gate on both engines** —
  `backend/tests/test_w5_review_plans.py`. It bulk-seeds 100,000 tasks, ~10 % `in_review`, over 200
  projects, runs `ANALYZE`, calls the **real route** as an `admin` and as a `manager`, records the
  statements it actually emits with their parameters through a `before_cursor_execute` listener,
  and `EXPLAIN`s those exact strings. No planner option is disabled: the assertion is that the
  planner *chooses* the index when it is free not to. The criteria:

  | statement | index | sort |
  |---|---|---|
  | admin page | `ix_delivery_tasks_review_queue`, matched by **exact name** | must **not** sort the matching set |
  | admin count, manager count | `ix_delivery_tasks_review_queue`, `ix_delivery_tasks_review_queue_submitter` **or** `ix_delivery_tasks_project_status` | unconstrained |
  | manager page | `ix_delivery_tasks_review_queue` **or** `ix_delivery_tasks_project_status` | unconstrained |

  **Why the two counts admit the submitter index.** Both review-queue indexes are **partial on the
  identical `WHERE status = 'in_review'` predicate**, so scanning either in full yields exactly the
  same slice of rows: for a count with no submitter filter the planner is choosing between two
  routes to one set, and on PG17 it takes the submitter index (62 index buffers against 70) once
  the submitters are spread across all 50 users, which the r2 fixture fix made them. That is a
  different path to the same work, not a regression, so the criterion names it rather than failing
  on it. `ix_delivery_tasks_project_status` is **not** a partial index — it is an ordinary
  `(project_id, status)` index over every task — which is why it serves the per-project shapes a
  manager's queue decomposes into, and why the counts may land on it too.

  No plan may full-scan `delivery_tasks` (`Seq Scan on delivery_tasks`, or a bare
  `SCAN delivery_tasks`). The exact-name rule is not pedantry:
  `ix_delivery_tasks_review_queue_submitter` **starts with** the queue index's whole name, and when
  the queue index is dropped the planner really does fall back to it and sort — on both engines — so
  a substring check would pass on the broken plan; that is also why the submitter index is admitted
  for the counts but refused on the admin page. The manager page is deliberately not held to the
  no-sort rule: a manager's rows are spread across their memberships and gathering them before
  ordering is a legitimate plan. **Every criterion is evaluated before the gate fails**, and the
  failures are reported together with all four plans — r2's assertion chain stopped at the admin
  count and hid an identical manager-count failure. Captured plans for both engines are in the
  receipts.
- **Response `data`**: `{items, total}` where each item is

| Field | Source |
|---|---|
| `task` | the §3.5 task shape, including `assignee`, `submitted_by`, `milestone` |
| `project: {id, slug, name}` | `delivery_projects` via the join |
| `waiting_since` | `delivery_tasks.submitted_at` (same column, named for the screen; no new source) |
| `allowed_actions` | §6 — `task.accept` is `{authorized: true, eligible: false, reason: "SELF_ACCEPTANCE_FORBIDDEN"}` when `submitted_by_user_id == actor.id` |

- **Self-submitted work stays visible** with `task.accept.eligible: false` and a reason, rather than
  being filtered out. The actor submitted it, so they demonstrably can see it; hiding it would be
  theatre, and the screen needs to explain *why* — the same reasoning the matrix uses for returning
  409 `SELF_ACCEPTANCE_FORBIDDEN` instead of 404 (`docs/authz-matrix.md:72-74`).
- **`data.summary` — aggregates over the same filtered, authorized set as `total` (Built).**
  Independent of `limit` and `offset`, so paging never changes a number on the screen, and
  computed as **SQL aggregates**: nothing loads the set into Python. One request-time `now` is
  used for every derived age, so the median, the oldest row and all four buckets agree with each
  other instead of drifting across statements.

  | Field | Source |
  |---|---|
  | `total_weight` | `sum(delivery_tasks.weight)` |
  | `project_count` | `count(distinct project_id)` |
  | `self_submitted_count` | `count` where `submitted_by_user_id = :actor` |
  | `reopened_count` | `count` where `reopen_count > 0` |
  | `median_wait_seconds` | `null` when the set is empty; otherwise the median of `now - submitted_at`, and with an even count the **mean of the two middle values, rounded down** |
  | `oldest_submitted_at` | `min(submitted_at)`, or `null` |
  | `age_buckets` | `[{key, min_seconds, max_seconds, count}]` for `under_1d`, `1d_to_3d`, `3d_to_7d`, `over_7d` — lower bound **inclusive**, upper bound **exclusive**, and the last `max_seconds` is `null` |

  The counts, sums and buckets are **one** statement (`CASE WHEN` sums, because SQLite has no
  `FILTER`). The median is the one thing SQL cannot express portably — PostgreSQL has
  `percentile_cont`, SQLite has nothing — so it is read as `LIMIT 1 OFFSET (n-1)/2` for an odd
  count and `LIMIT 2` from the same offset for an even one: that window is exactly the one or two
  middle values, so the whole median costs **two rows**, not `n`.

  One cross-engine trap this pays for: `utc_now()` is timezone-aware but SQLite's `DateTime` keeps
  no offset, so an aware bind would both break the median's arithmetic and compare as a different
  string in the bucket predicates. `request_now` returns the value in the representation the
  **engine stores**, which is what makes a bucket mean the same thing on both.

- **`data.submitters` — who has work waiting (Built).** The distinct submitters in the authorized
  set under the `project_id` and `assignee_user_id` filters but **ignoring
  `submitted_by_user_id`**, each `{user_id, username, display_name, count}`, ordered by `count`
  descending then `user_id`, capped at **50**, with `submitters_total` carrying the uncapped
  distinct count. Ignoring its own filter is the point: a picker built from a list already narrowed
  by its own value could only ever offer the value that is already chosen. The cap exists because
  an unbounded submitter list would be a second unbounded page; `submitters_total` is what makes a
  capped list visibly capped. Two statements, both independent of `limit` and `offset`.

  **Neither `summary` nor `submitters` may ever count a row the caller could not see as an item.**
  They run through the same `queue_scope` builder as the page and the count, so there is one
  authority predicate and not four — and `test_the_summary_and_submitters_exclude_unreviewable_projects`
  asserts a manager's aggregates cover only their own projects while the admin's cover both.

- **Codes**: 200, 401, 404 (denied area), 422 (bad query, including an id outside the 32-bit
  range). No new error code.
- **N+1**: one page query (with the project join, which also yields the caller's membership `kind`
  so no separate authority query is needed), one count, one batched `users` lookup, one batched
  `delivery_milestones` lookup, plus the summary's aggregate and bounded median and the two
  submitter statements. **A fixed number of queries, independent of page size** — necessary, and
  per the plan check above not sufficient. The assertion is the *equality* at page size 1 and 100,
  not an absolute figure.

## 5. `/platform/home` — names for the items that send only ids

`GET /api/v1/platform/home` (`read_routes.py:81-108`, Built) returns `needs_attention` items as
`{type, attendance_id, person_id, shift_date, chase_state}`. QA recorded the consequence: Home shows
`Person #3` and a raw record id.

**Change (Built, additive):** each `attendance_followup` item also carries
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

### 6.1 The capability table — one authoritative map

Every entry is one `ActionState` — `{authorized, eligible, reason}`.

**`allowed_actions` is a model with one explicit required property per key, not
`dict[str, ActionState]` (r5 minor 2, Built).** A string-keyed dict types the *values* but leaves
arbitrary keys valid, so removing or renaming `project.create` would **not** be a compile error in
`web/` — the promise this section used to make was overstated. Each object therefore gets its own
model (`PortfolioActions`, `ProjectActions`, `MilestoneActions`, `MemberActions`, `TaskActions`,
`RepoLinkActions`) whose every key is a **required** field with `additionalProperties: false`, so a
dropped or renamed key fails the generated types rather than silently becoming `undefined` at
runtime. **The dotted names stay the wire format**: each field carries its dotted alias and FastAPI
serializes by alias, so the JSON is byte-identical to the examples below.
`test_the_snapshot_publishes_capabilities_as_required_properties` asserts the snapshot's
`properties` *and* `required` sets equal the table's, per object.

The three fields of each entry:

- `authorized` — may this actor perform this action on this object: role, area, project authority,
  assignment. Never depends on the object's status.
- `eligible` — would it succeed against this object's **current state**.
- `reason` — when `eligible` is `false`, the exact stable `error.code` the write would return.

Each key is one of two kinds, and the kind is fixed per key, not per request:

- **full** — `authorized` and `eligible` are both booleans, because the outcome is decidable from
  facts the read already batches (§6.3).
- **authorization-only** — `authorized` is a boolean and **`eligible` is always `null`**, because
  the outcome depends on the *request body* a read does not have. `null` means "not decidable at
  read time"; the write's own error is the answer, and the UI must not pretend otherwise.

**Every key listed below is always present on its object**, for every caller, whatever their
authority. An authorization-only key is *not* an absent key: it tells a screen whether to render the
control, and says nothing about whether the submission will be accepted. Absence means only one
thing — the key is not in this table.

| Object carrying it | Key | Kind | `eligible` is decided by |
|---|---|---|---|
| **Portfolio** — typed `data.allowed_actions` on `ProjectList` (§3.1), never `meta` | `project.create` | authorization-only | slug collision is in the body |
| **Project** | `project.update` | authorization-only | `INVALID_TRANSITION` depends on the requested `status` |
| | `member.add` | authorization-only | eligibility depends on the requested `user_id` and `kind` |
| | `milestone.create` | authorization-only | title collision is in the body |
| | `task.create` | authorization-only | weight, milestone and assignee are in the body |
| | `scope.baseline_set` | authorization-only | `BASELINE_UNCHANGED` compares the committed task-id set against the latest baseline's `task_ids_json` (`delivery/tasks.py:1065-1072`) — a per-project aggregate plus a JSON parse, not batchable across a page |
| | `repo_link.create` | authorization-only | the provider repo id is in the body |
| | `icon.upload` | authorization-only | the image bytes are the body. **Built** with §7 |
| **Milestone** | `milestone.update` | authorization-only | title collision is in the body |
| | `milestone.delete` | **full** | `MILESTONE_NOT_EMPTY` — total task count per milestone (§6.3) |
| **Member** | `member.update` | authorization-only | eligibility depends on the requested `kind` |
| | `member.delete` | **full** | `LAST_MANAGER` and `MEMBER_HAS_TASKS` (§6.3) |
| **Task** | `task.update` | authorization-only | which edit, and to what value, is in the body — see `allowed_status_targets` and `editable_fields` below |
| | `task.submit` | **full** | status and assignment, both columns on the row |
| | `task.accept` | **full** | status, and `submitted_by_user_id == actor` |
| | `task.reopen` | **full** | status |
| | `task.commit` | **full** | `committed` |
| | `task.uncommit` | **full** | `committed` and status |
| **Repo link** | `repo_link.delete` | **full** | existence — the row is loaded by the detail read. Targets `DELETE /projects/{project_id}/repo-link/{repo_link_id}` (§2.1) |
| **Icon** (§7) | `icon.delete` | **full** | existence — whether the project has an icon row. **Built** with §7: the Icon object appears on the project header read only when there is a row, so an authorized caller is always eligible, exactly as for `repo_link.delete` |

Nothing else is published. `project.delete` is absent because there is no such route.

**Two sibling fields carry what `task.update` cannot.** A field set cannot predict a transition:
with a task at `todo`, `{status: "todo"}` is refused `INVALID_TRANSITION` and
`{status: "in_progress"}` succeeds, and both have the identical field set (`_PATCH_EDGES`,
`delivery/tasks.py:83`). So the two things a board actually needs are published as **values, not
verdicts**, beside `allowed_actions` on every task.

**One real task, fully worked.** Everything below is derived from the §6.1 table and the handler
rules — not an illustration:

> **The task:** `status = "in_progress"`, `committed = true`, no submitter yet.
> **The caller:** a Project Manager assigned to this project (`manager` authority).

```jsonc
"allowed_actions": {
  "task.update":   {"authorized": true, "eligible": null,  "reason": null},
  "task.submit":   {"authorized": true, "eligible": true,  "reason": null},
  "task.accept":   {"authorized": true, "eligible": false, "reason": "TASK_NOT_IN_REVIEW"},
  "task.reopen":   {"authorized": true, "eligible": false, "reason": "INVALID_TRANSITION"},
  "task.commit":   {"authorized": true, "eligible": false, "reason": "SCOPE_UNCHANGED"},
  "task.uncommit": {"authorized": true, "eligible": true,  "reason": null}
},
"allowed_status_targets": ["todo"],
"editable_fields": ["title", "milestone_id", "assignee_user_id", "description", "status"]
```

Each value and where it comes from:

| Field | Value | Derivation |
|---|---|---|
| `task.update` | `eligible: null` | authorization-only in §6.1 |
| `task.submit` | `eligible: true` | only an `in_progress` task may be submitted (`delivery/tasks.py:703-709`); it is |
| `task.accept` | `TASK_NOT_IN_REVIEW` | accept requires `in_review` (`delivery/tasks.py:797`). Not `SELF_ACCEPTANCE_FORBIDDEN` — there is no submitter yet |
| `task.reopen` | `INVALID_TRANSITION` | only a submitted or accepted task may be reopened (`delivery/tasks.py:873-879`) |
| `task.commit` | `SCOPE_UNCHANGED` | already `committed` (`delivery/tasks.py:962`) |
| `task.uncommit` | `eligible: true` | committed and not `accepted`, so `CANNOT_UNCOMMIT_ACCEPTED` does not apply (`delivery/tasks.py:941`) |
| `allowed_status_targets` | `["todo"]` | `_PATCH_EDGES` is `{(todo→in_progress), (in_progress→todo)}` (`delivery/tasks.py:83`); from `in_progress` the only edge is `todo` |
| `editable_fields` | no `weight` | the task is `committed`, so `weight` would return `409 WEIGHT_IMMUTABLE` (`delivery/tasks.py:570-577`) |
| `editable_fields` | keeps `status` | `allowed_status_targets` is non-empty, so a status edit can succeed |

The two rules behind those last two rows:

- `allowed_status_targets` — the statuses this actor may move this task to **from its current
  status**, by filtering `_PATCH_EDGES` on the live status and the actor's authority. It is `[]` for
  an `in_review` or `accepted` task: neither has an outgoing `PATCH` edge, and those transitions
  belong to submit/accept/reopen, which record who did it.
- `editable_fields` — the fields this actor may edit on **this** task now. Authority sets the
  baseline list (`{title, weight, milestone_id, assignee_user_id, description, status}` for manager
  authority, `{description, status}` for an assignee), and the live state then removes two:
  - **`weight` is omitted once the task is `committed`** — a committed task refuses even a valid
    weight with `409 WEIGHT_IMMUTABLE` (`delivery/tasks.py:570-577`).
  - **`status` is omitted whenever `allowed_status_targets` is empty** — with no reachable target,
    every permitted value returns `409 INVALID_TRANSITION` (`delivery/tasks.py:584-591`), so keeping
    it would offer an edit that cannot succeed. So an `in_review` or `accepted` task shows
    `allowed_status_targets: []` and an `editable_fields` list with no `status`.

  Both facts are columns on the row, so neither costs a query.

Both lists are `[]` for an actor with no authority to patch at all.

`reason` only ever appears on an object the caller can already read, which is the same condition
under which the matrix permits a non-404 refusal (`docs/authz-matrix.md:74-76`).

**An unauthorized action never carries a reason.** `authorized: false` always comes with
`reason: null`, even when a specific code exists (`FIELD_NOT_PERMITTED` is reported by the write,
not pre-announced by the read), because "you are not a manager here" and "this is not actionable"
must not be distinguishable beyond what `my_authority` already says.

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

So W5 extracts **two families** into a new `backend/app/platform/delivery/authority.py` (Built),
and the separation is structural, not a convention:

1. **`authorize_*(actor, authority, facts) -> bool`** — pure authorization. Role, area, project
   authority, task assignment, the manager-only field set. **No status, no version, ever.**
2. **`eligible_*(facts) -> str | None`** — state eligibility, returning the exact stable
   `error.code` the write would answer with. Status transitions, self-acceptance, last manager,
   non-empty milestone, already-committed scope.

**The read models are the only callers of either family.** An earlier draft of this section said
family 1 was what "the Built route authorizers are rewritten to call" and that family 2 is "called
by the handler"; that is **not** what was built, and the claim is withdrawn. The W4 write path keeps
its guards exactly where W4 put them — `authorize_task_patch` / `authorize_task_submit` /
`project_authority_only` for authorization, and the state guards **inside the conditional `UPDATE`
predicates**, which is what makes them race-proof and is not a property a pure Python function can
have. Rewriting them to call these predicates would have traded that for tidiness.

So `authority.py` is a **mirror of the write's rules for display**, not a shared implementation of
them, and the two are held together by the **identity tests** rather than by sharing code: §6.4.3
drives the real write at every status and asserts the published `reason` equals the write's actual
`error.code`, and §6.4.7–8 do the same for the two value lists. Those tests are therefore
load-bearing, not decorative — they are the only thing that can catch a drift. The round-2 review
found exactly such a drift (`task.accept` reported `TASK_NOT_IN_REVIEW` where the write answers
`SELF_ACCEPTANCE_FORBIDDEN`), which is the evidence that this arrangement needs its precedence
cases enumerated rather than assumed; §6.4.9 now does that.

Replay keeps calling **only** the W4 authorization callback, which is what preserves W4's replay
semantics unchanged, and §6.4.4 asserts no `eligible_*` is reached on any replay path. The existing
handler ordering is unchanged: version first (412), then eligibility (409).

That makes §6.4.3's identity test
load-bearing rather than decorative: it is the only thing holding the two in step, and it asserts
the published verdict against the write's real outcome at every status rather than against a
restatement of the predicate. The replay path reaches no `eligible_*` at all, which §6.4.4 asserts
by spying on every `eligible_*` in the module and requiring zero calls during a replay.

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

### 6.3 The facts each capability needs, and the query that loads them

A read model must not fetch facts per object — that is the §3.1 N+1 in a different costume. Every
**full** key of §6.1 names its facts and the **one batched query** that supplies them below. An
authorization-only key needs no state facts at all — that is what makes it authorization-only — so
only the full keys appear here.

| Capability | Facts it needs | Batched query that loads them |
|---|---|---|
| `task.submit`, `task.accept`, `task.reopen`, `task.commit`, `task.uncommit`; `allowed_status_targets`; `editable_fields` | `status`, `committed`, `assignee_user_id`, `submitted_by_user_id` | **None.** All four are columns on the task row the page already fetched. `is_submitter` is `submitted_by_user_id == actor.user_id`. |
| project authority (every capability) | the caller's membership `kind` on each project in the page | the §3.1 page-scoped membership batch, query 1 — never a per-item `project_authority` call |
| `member.delete` → `LAST_MANAGER` | `manager_count` per project | `SELECT project_id, count(*) FROM delivery_project_members WHERE project_id IN (...) AND kind = 'manager' GROUP BY 1` |
| `member.delete` → `MEMBER_HAS_TASKS` | assigned-task count per member | `SELECT assignee_user_id, count(*) FROM delivery_tasks WHERE project_id = :p AND assignee_user_id IN (:page_member_user_ids) GROUP BY 1`, served by `ix_delivery_tasks_assignee_status` (`models.py:493`). One query for the whole members list; the write re-counts the same thing under the lock (`delivery/routes.py:566-571`). |
| `milestone.delete` → `MILESTONE_NOT_EMPTY` | **total** task count per milestone | the §3.4 grouped rollup, with a plain `count(*)` column added beside its committed-only counts — emptiness is about *all* tasks, not committed ones |
| `repo_link.delete`, `icon.delete` | existence of the row | already loaded by the detail read |

**`manager_count` uses W4's predicate exactly — manager *rows*, no account-role join.**
`count_project_managers` counts every `kind='manager'` row and deliberately does not join `users`
(`delivery/concurrency.py:934-947`), so a `viewer` holding a stale manager-kind row still counts
toward "a project must keep at least one manager". An earlier draft of this plan proposed adding
`AND users.role IN ('admin','manager')` to that count: with one manager account and one viewer
holding a manager row, W4 counts 2 and that draft counted 1, so the read would have promised a
removal the write refuses — or, worse, the shared-predicate refactor would have silently loosened
the write. **The count is preserved byte-for-byte as W4 has it, and this plan proposes no change to
it.** (Note the asymmetry is real and intended: *authority* re-reads the live `users.role`, the
*last-manager floor* counts rows. §6.4 adds a test asserting the read's count equals
`count_project_managers` for a fixture containing exactly that stale-row case.)

Total added cost for `allowed_actions`: **one grouped query on the members list, one added column on
a rollup the Milestones tab already runs, and nothing at all on task lists or the portfolio.**

### 6.4 How it stays honest

1. **The key set equals the §6.1 table, exactly.** For each object — portfolio, project, milestone,
   member, task, repo link, icon — a test asserts `set(allowed_actions.keys())` equals that object's
   row set in §6.1: no key missing, **and no key present that the table does not list**. Driven for
   every role and authority, so the key set is proven independent of the caller — a screen can rely
   on reading `allowed_actions["task.accept"].authorized` without an existence check. **Including
   the empty portfolio:** a `manager` with no project memberships calls `GET /projects`, gets
   `{"items": [], "total": 0}`, and the test asserts `data.allowed_actions` is present on that
   early-return path with `project.create` = `{authorized: true, eligible: null, reason: null}` —
   and that it is in `data`, with `meta` carrying no capability key at all. A `viewer` on the same
   empty list gets `project.create.authorized: false`.
2. **Authorization-only keys are present with `eligible: null`.** For every key the table marks
   authorization-only, a test asserts the entry exists, `eligible is None` and `reason is None`,
   under every authority — including authorities that would succeed. This is the test that stops
   "unknown eligibility" from degrading into "absent capability".
3. **Full keys match the write outcome.** For every cell of the authorization matrix, a test asserts
   `allowed_actions[key].authorized` is `true` **iff** driving the corresponding write gets past
   authorization (2xx, or a 409/422 that is *not* an authorization refusal), and for **full** keys
   that `eligible: false` with a non-null `reason` predicts that write's exact `error.code` while
   `eligible: true` reaches a 2xx. The matrix is already parametrized and already the source of
   record (`backend/tests/test_w4_authz_matrix.py`, mirrored into `docs/authz-matrix.md`), so this
   is a second assertion over an existing table rather than a new table.
4. **A replay-purity test.** A test asserts that the replay path reaches **no** `eligible_*`
   predicate — by spying on the module and asserting zero calls during a replayed submit, accept,
   reopen and delete — and that the existing `test_w4_review2_fixes.py` replay regressions still
   pass unchanged. This is the guard that stops a later refactor from quietly folding state back
   into authorization.
5. **An ordering test.** For each `If-Match` route, a request that is both stale **and** ineligible
   returns **412**, not 409 — the W4 ordering, re-asserted after the refactor.
6. **`manager_count` equals `count_project_managers`.** A fixture with one manager account plus a
   `viewer` holding a stale `kind='manager'` row asserts the read's batched count and
   `count_project_managers` return the same number (2), and that `member.delete` reports
   `eligible: true` there — the read must not be stricter than the write.
7. **`allowed_status_targets` is exactly the accepted set — for an actor authorized to patch at
   all.** For each (authority, current status) pair, every status in the list is accepted by
   `PATCH`, and every status outside it is refused `409 INVALID_TRANSITION`. An `in_review` and an
   `accepted` task both assert `[]`.

   **The non-assignee member is a different case and is asserted separately (r5 minor 1).** A
   project member who is not the task's assignee gets `allowed_status_targets: []` and
   `editable_fields: []`, and a **valid** `status` or `title` `PATCH` is the generic **404**,
   decided by `authorize_task_patch` (`delivery/tasks.py:137`) *before* any field-set or transition
   check. So the 422/409 expectations in rows 7 and 8 are scoped to **authorized editors**: for an
   unauthorized one there is no field refusal to expect, because the object refuses to admit it
   exists. The same holds for `submit`.
8. **`editable_fields` is exactly the accepted set, and a field outside it expects the handler's
   *actual* refusal — again, for an authorized editor only.** For each authority that may patch,
   patching any single field in the list succeeds. For a field outside it, the expected code follows
   the handler's own order
   (`authorize_task_patch` → description → manager-only fields → status, `delivery/tasks.py:121-151,
   565-591`):

   | Field patched | Expected refusal | Why that code and not another |
   |---|---|---|
   | `status`, when omitted because `allowed_status_targets` is `[]` | **409 `INVALID_TRANSITION`** | `status` is not a manager-only field, so authorization passes; the edge check at `delivery/tasks.py:584-591` is what refuses |
   | `weight`, when omitted because the task is `committed` (manager authority) | **409 `WEIGHT_IMMUTABLE`** | the committed check at `delivery/tasks.py:570-577` runs *before* the status check, and authorization already passed for a manager |
   | any other omitted field (`title`, `weight`, `milestone_id`, `assignee_user_id` for an assignee) | **422 `FIELD_NOT_PERMITTED`** | `authorize_task_patch` refuses on the manager-only field set *before* the handler body runs (`delivery/tasks.py:138-151`) |
   | **any** field, for a member who is **not** the assignee | **404 `HTTP_ERROR`** | non-assignment is checked first and is an existence-style refusal, so no field or transition code is ever reached |

   The committed and uncommitted halves are both asserted: a manager reading a `committed` task gets
   a list **without** `weight` and patching `weight` returns `409 WEIGHT_IMMUTABLE`; after an
   uncommit, `weight` is back in the list and the same patch succeeds. Likewise an `in_review` task
   gets a list without `status` and patching `status` returns `409 INVALID_TRANSITION`; after a
   reopen to `in_progress`, `status` is back and the patch to `todo` succeeds.
9. **Every multi-refusal capability has a precedence test.** A `full` capability whose write can
   answer more than one code must publish the code the write actually picks *when two of them apply
   at once* — and only the write's own ordering decides which. Exactly two capabilities are in that
   position:

   | Capability | Overlapping refusals | The state where both apply | Published code |
   |---|---|---|---|
   | `task.accept` | `SELF_ACCEPTANCE_FORBIDDEN`, `TASK_NOT_IN_REVIEW` | the original submitter reads a task **another reviewer already accepted** — `accept` does not clear `submitted_by_user_id` | `SELF_ACCEPTANCE_FORBIDDEN`: the handler classifies self-submission first, and unconditionally |
   | `member.delete` | `LAST_MANAGER`, `MEMBER_HAS_TASKS` | a project's **sole manager** who also holds assigned tasks | `LAST_MANAGER`: the handler checks the manager floor first |

   `task.uncommit` looks like a third and is not: `CANNOT_UNCOMMIT_ACCEPTED` needs `committed =
   true` and `SCOPE_UNCHANGED` needs `committed = false`, so they are mutually exclusive. The case
   that *looks* like an overlap — an accepted but **uncommitted** task — falls through to
   `SCOPE_UNCHANGED` in the handler, and has its own test. Every other full capability has a single
   refusal. A meta-test reads the refusal codes out of each `eligible_*`'s source and fails if a
   predicate grows a second code without an overlap test being added, so this table cannot silently
   go stale.
10. The Reviews-queue SQL predicate (§4) is the one place an authorization rule *must* exist twice,
   because a cross-project filter cannot be a Python function. It gets a dedicated test: for a
   fixture matrix of roles × membership kinds × projects, the set of project ids the SQL returns
   must equal the set for which `project_authority` resolves to `admin` or `manager`.

`allowed_actions` is advisory in exactly one direction: it may never be the only check. Every write
re-authorizes under its own locks regardless of what any read said — a read is a snapshot, and both
authority and state can change between the two.

**Write responses keep the plain W4 shapes.** `POST`/`PATCH`/`DELETE` still return `ProjectOut`,
`MemberOut`, `MilestoneOut`, `TaskOut` and `RepoLinkOut` with **no** capability map, no hydrated
reference and no rollup — deliberately, for two reasons. A write's body is the stored idempotency
receipt, so it has to be built before the commit and must stay byte-identical on replay; and
`run_write` hands back a pre-built `JSONResponse` that FastAPI never re-validates, so a capability
computed there would be a second, unvalidated code path for the same contract. **So a client that
needs the capability map after a write refetches the read** — which it should anyway, since the
write it just made may have changed other people's capabilities too (accepting a task changes
`task.reopen` on it; removing a member changes `member.delete` on the rest). The extended shapes are
all subclasses of the W4 models (`ProjectSummary`, `MilestoneListItem`, `MemberListItem`,
`TaskRefs`, `RepoLinkDetail`), so this asymmetry costs the client a type, not a parser.

## 7. Project icons — **agreed** contract with Donatello, now Built

**Status: Built on both halves.** This section records the contract settled with Donatello's lane
(Donatello's W5 icon contract, as amended by Leonardo's agreement note): Donatello owns the storage
table, the migration and the image pipeline; Leonardo owns the HTTP routes, authorization and the
API contract. The limits, module, function names, formats and error codes below are **Donatello's**,
reproduced here so the API contract is readable in one place — Donatello's file stays the source for
the storage half.

It closes the Nov **Needs correction** item: project icons shipped with a structural gap in
image-upload validation and the re-review was interrupted (`docs/platform/STATUS.md:33` on the Nov
docs branch).

### 7.1 Storage (Donatello) — `delivery_project_icons`, migration `0004`

**`project_id` is the primary key** — it is both PK and FK to `delivery_projects.id` with
`ON DELETE CASCADE`, and there is **no separate `id` column**. One project, one icon, one row,
addressed by the project. Other columns: `content_type` (CHECK `'image/png'` only), `data`
(bytea / BLOB, re-encoded PNG), `sha256`, `width`, `height` (CHECK 1–256), `byte_size` (CHECK > 0),
`version` (≥ 1), `uploaded_by_user_id` (FK `users.id`, **`ON DELETE RESTRICT`**), `created_at`,
`updated_at`.

Because there is no surrogate id, the SQLite id-reuse class of bug cannot arise here at all — the key
is the project id, which is never reused while the project exists. **Replacement safety comes from
the project version instead:** `PUT` and `DELETE` both carry the project `If-Match` and bump that
version (§7.3), so a stale request naming an icon that has since been replaced or deleted is refused
by the version check, not by an id comparison.

**`ON DELETE RESTRICT` on `uploaded_by_user_id` is a Leonardo obligation:** `delete_user`
(`backend/app/routes.py:1168-1194`) hard-deletes accounts and SQLite does not enforce FKs, so
`delete_user` must refuse an account that uploaded an icon, exactly as it already refuses the seven
W4 history references. Without that service-layer check the constraint is PostgreSQL-only.

### 7.2 Pipeline (Donatello) — `backend/app/icons.py`

- `normalize_icon(raw: bytes) -> NormalizedIcon` — returns `(data, content_type, sha256, width,
  height)`; raises `IconRejected(code)`.
- Codes: `ICON_EMPTY`, `ICON_TOO_LARGE`, `ICON_UNSUPPORTED_FORMAT`, `ICON_INVALID_IMAGE`,
  `ICON_DIMENSIONS_EXCEEDED`, `ICON_ANIMATED`.
- Input: **PNG, JPEG, WebP only, detected from the bytes.** No SVG, no GIF, no URLs.
- Limits: **2 MiB input, 4096 px per side, 16 megapixels — checked before a full decode.**
- Output: EXIF-oriented, metadata stripped, **fit within 256 × 256**, re-encoded PNG.
- `store_icon(db, project_id, icon, user_id)`, `load_icon(db, project_id)`,
  `delete_icon(db, project_id)` — all operate in the **caller's** transaction and never commit, the
  same rule `platform/sessions.py` follows, so the route can bundle them into its write.
- Dependency: pinned Pillow in `requirements.txt`.

**No minimum dimension and no square requirement.** Earlier drafts of this plan proposed a 64 px
floor and a square-within-1 % rule; both are dropped. Output is *fit within* 256 × 256, so a
non-square or small source is scaled, not refused — the API does not make a cropping decision.

### 7.3 Routes (Leonardo)

| Method | Path | Who | Headers | Success |
|---|---|---|---|---|
| `PUT` | `/api/v1/platform/projects/{project_id}/icon` | `admin`, project `manager` | `If-Match` (project version) **and** `Idempotency-Key` | 200, `data` = `{icon: {version, width, height, byte_size, content_type, sha256, updated_at}, project}` |
| `DELETE` | `/api/v1/platform/projects/{project_id}/icon` | `admin`, project `manager` | `If-Match` (project version), `Idempotency-Key` **optional** | 200, `{deleted: true}` |
| `GET` | `/api/v1/platform/projects/{project_id}/icon` | authority ≠ `none` | — | 200, `image/png` bytes |

- **Raw image body on `PUT`**, read with a hard byte cap — not `multipart/form-data`. One icon per
  project, so upload and replace are the same idempotent route and no icon id appears in any path.
- **`PUT` and `DELETE` carry the project `If-Match` and bump the project version**, use the delivery
  write lock, `Idempotency-Key` and the audit rules unchanged from W4
  (`docs/plans/w4-delivery-core.md:929-945`).
- **`GET` is authorized on every request** — no signed URL, no token in a query string, no public
  path. Authority `none` → the generic 404, byte-identical to a project that does not exist; a
  project with no icon is the **same generic 404**, so "no icon" and "no access" are one response.
  Serve headers: `Content-Type: image/png`, **`X-Content-Type-Options: nosniff`**,
  `Cache-Control: no-store`, and `ETag` = the project version.
- **No remote URL is ever fetched on a user's behalf** (`docs/platform/ARCHITECTURE.md:27` on the Nov
  docs branch) — there is no URL input on any of these routes, and `icons.py` accepts bytes only.
- A keyless `DELETE` retry carrying the original `If-Match` is **412**: the first delete bumped the
  project version, and that guard is what stops the retry deleting a *replacement* icon. A client
  that wants the retry to return 200 sends an `Idempotency-Key` and gets the stored receipt replayed
  under the unchanged W4 rule (`backend/tests/test_w4_review2_fixes.py:358`).

### 7.4 `PUT` request order — receipt before version, cap before decode

Both orderings matter and they are not the same ordering:

1. **Authenticate** — session cookie or bearer. No credential → 401. An anonymous caller's body is
   never read.
2. **CSRF** — `X-CSRF-Token` on this unsafe method → 403 on missing or invalid.
3. **Authorize** — area gate `require_area("projects", write=True)`, then object authority must be
   `admin` or `manager` → generic 404 otherwise.
4. **Read the body, bounded in bytes and in time** — consume the raw body in chunks with a running
   byte count and **abort at the first chunk that would exceed 2 MiB** → 413 `ICON_TOO_LARGE`. A
   `Content-Length` over the cap is refused immediately, but its absence or dishonesty changes
   nothing: the running count is the enforcement. The *whole* read is additionally bounded by
   **`ICON_READ_DEADLINE_SECONDS` = 15 s** → 408 `ICON_UPLOAD_TIMEOUT`, and nothing is stored. A
   byte cap alone does not bound the window: a client dripping one byte at a time never trips it and
   never stalls, which is what let the uploader choose how long step 5 was deferred. A per-chunk
   timeout would not bound it either — the client simply sends a byte more often — so the deadline
   is over the total elapsed read. **No database transaction is held open across it:** step 3 ends
   its own transaction before the first chunk is pulled, so a slow upload pins no PostgreSQL
   snapshot and no SQLite read lock.
5. **Fingerprint and authorized replay** — the `Idempotency-Key` fingerprint over
   `(method, route template, path params, SHA-256 of the body bytes)`, then the W4 replay gate:
   re-authorize, and if a receipt exists, **return it**.
6. **Only now check `If-Match`** against the live project version → 428 / 400 / 412.
7. **Normalize and store** — hand the bounded bytes to `normalize_icon`, then `store_icon` inside
   the route's transaction.

**Why the replay gate precedes the version check, and why that is not a loosening.** A successful
`PUT` bumps the project version, so an identical retry necessarily holds a stale `If-Match`;
checking the version first would answer **412** to a request that already succeeded and the client
could never recover its response. W4 settled this precedence explicitly — a receipt is resolved
before any version check, and a successful replay wins over a stale `If-Match`
(`docs/plans/w4-delivery-core.md:672`, `delivery/concurrency.py:715-735`) — and that is exactly why
the replay gate re-authorizes but never re-checks a version or a state precondition. The body still
has to be read before step 5 because **the body is the fingerprint**: this route has no JSON to
hash. The cap in step 4 is what makes that safe, and steps 1–3 are what stop an unauthenticated or
unauthorized caller from ever reaching it.

So: **authorization before any byte is read; the cap before any decode; the receipt before the
version.**

#### 7.4.1 The credential is rechecked under the write lock

Steps 1–2 decide *authentication* in a FastAPI dependency, before step 4. On every other delivery
route that is microseconds ahead of the commit; here the **uploader controls the gap**, because the
body is read after authorization. W5 phase-1 QA reproduced the consequence over a real chunked
socket: 60 of 218 bytes sent, an admin `reset-password` on the uploader (new hash,
`must_change_password`, every session revoked), the last chunk sent → **200**, project version
bumped, icon stored, and the same cookie 401-ing on the next request (`VERDICT.draft.md` I-2).

The fix is **not** in the route. `authorize_attempt` is the one function every delivery write and
every replay exit already goes through, and it re-resolved the *account* but never the *credential*.
It now does both, and the credential is a **required** keyword argument — the same hole in
`route_authorize` reopened twice while that argument was optional. `run_write` resolves it from the
request (`auth.request_credential`), which fails closed when the dependency recorded nothing, so no
route can pass the wrong one or omit it.

| Captured at the dependency (`auth.RequestCredential`) | Rechecked from live rows |
|---|---|
| `kind` — `session` or `bearer`, whichever this request actually used | — |
| `user_id` | The row is re-read with `populate_existing=True` |
| `password_hash_digest` — SHA-256 of the account's `password_hash` | Must still match; a self-change and an admin reset both move it |
| `session_token_hash` (cookie only) — the `auth_sessions` key, never the raw cookie | Row must exist, be unrevoked and unexpired |
| `expires_at` (bearer only) — the `exp` claim | Must still be in the future |

Nothing in that row is a usable secret: the cookie is kept only as the hash the table already
stores, and the password revision only as a digest used for comparison.

Outcomes match the dependency exactly: a revoked, expired or retired credential is the same **401**
(`Invalid session` / `Invalid token`), and `must_change_password` is the same **403** carrying
`PASSWORD_CHANGE_REQUIRED` and `X-Sigma-Auth-State: password-change-required`. Account existence and
`active` are deliberately *not* decided there — a delivery write answers both with the generic 404
(§4.2) and the recheck must not turn that into a 401.

**Closing the window between the recheck and the commit.** The recheck is a read, and a read is not
a lock. On PostgreSQL an admin reset and a self-change cannot commit inside the transaction anyway —
both take `users` `FOR UPDATE` and position 1 of the lock order already holds that row `FOR SHARE`
(on SQLite the engine write lock does the same) — but **`POST /platform/auth/logout` writes only
`auth_sessions`**, which positions 1–3 do not hold back at all. `lock_credential` closes it with the
module's own primitives (§3): a conditional no-op `UPDATE auth_sessions SET last_used_at =
last_used_at WHERE token_hash = ? AND revoked_at IS NULL`. A logout that already committed leaves
`revoked_at` set, so the update matches 0 rows and the write is refused; one that has not committed
blocks on that row-exclusive lock until this transaction commits, and then applies. Expiry is read
back in Python afterwards, because a clock is not a predicate another writer can lose on — and
because SQLite stores these naive while PostgreSQL stores them aware.

**It is taken last, after the child rows, and that is what keeps it deadlock-free.** The one
application-wide lock order is `users → delivery_projects → child delivery rows → auth_sessions`
(§3.0.1), and `delete_user` really walks it in that order, so taking `auth_sessions` *before* the
children would be the reverse of a live path. Nothing takes `auth_sessions` and then a `users` or
`delivery_projects` row: `logout` writes that one table, and `change_password`, `reset_user_password`
and `delete_user` all reach it after `users`. A bearer credential has no row to lock and needs none,
for the reason above.

### 7.5 Error codes

Donatello's `IconRejected` codes surface as the route's stable `error.code`. All are **422** except
`ICON_TOO_LARGE`, which is **413** — the refusal is about the request's size, not its content — and
`ICON_UPLOAD_TIMEOUT`, which is **408**. All fire only on a project the actor can already write, so
none discloses existence:

| Code | When |
|---|---|
| `ICON_EMPTY` | Zero-length body |
| `ICON_TOO_LARGE` | **413.** Over 2 MiB. Raised by the route's streaming count (§7.4 step 4), before `normalize_icon` is reached |
| `ICON_UNSUPPORTED_FORMAT` | Sniffed bytes are not PNG, JPEG or WebP |
| `ICON_INVALID_IMAGE` | Not a decodable image, or a polyglot whose sniffed format contradicts its content |
| `ICON_DIMENSIONS_EXCEEDED` | Over 4096 px per side or over 16 megapixels, caught before full decode |
| `ICON_ANIMATED` | Multi-frame input |
| `ICON_UPLOAD_TIMEOUT` | **408.** The body did not finish arriving within `ICON_READ_DEADLINE_SECONDS` (§7.4 step 4). Raised by the route, before `normalize_icon`; `details.max_seconds` is the deadline, never how long this client took. Nothing is stored and the project version is unchanged |

`details` names the limit that was breached, so the UI can say what to fix without a client-side copy
of the rules — and without the client ever deciding acceptability, which is the gap that caused the
original correction.

### 7.6 The split, as agreed

| Leonardo | Donatello |
|---|---|
| The three routes, their router, OpenAPI entries and the `contracts/` snapshot | `delivery_project_icons` + migration `0004`, proven up **and** down on PG17 |
| Authenticate → CSRF → authorize **before the body is read**; the 2 MiB streaming cap; `413 ICON_TOO_LARGE` | `backend/app/icons.py`: `normalize_icon`, `store_icon`, `load_icon`, `delete_icon`; pinned Pillow |
| `If-Match` / `Idempotency-Key` / `ETag` / `no-store` / `nosniff`, and the receipt-before-version order | Format, dimension, pixel and frame limits, header-first, before a full decode |
| Surfacing `IconRejected` codes in the envelope; audit rows; generic 404 | Malformed, oversized, polyglot, decode-bomb and animated fixtures |
| `delete_user` refusing accounts referenced by `uploaded_by_user_id` | EXIF orientation, metadata stripping, 256 × 256 re-encode |

The seam is one invariant: **the route owns the byte cap, `icons.py` owns what the bytes mean.**
The route never inspects image bytes; `icons.py` never reads a socket, never commits and never
raises HTTP.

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

**What landed, and what did not.** Items 1, 4, 5 and 6 are **Built**; the typed-path half of items 2
and 3 is **Spec-only (deferred)**.

- **Built — generated schema types, by alias.** `web/tsconfig.json` carries
  `"paths": {"@contracts/*": ["../contracts/typescript/*"]}` and `../contracts/typescript` in
  `include`, and `web/src/lib/deliveryApi.ts` imports the generated payload schemas
  (`import type { SchemaProjectList, SchemaTaskDetail, SchemaActionState, … } from "@contracts/api"`)
  and re-exports them under screen-readable names. The delivery screens therefore compile against the
  contract, and a delivery field that disappears from it is a frontend type error. `api.ts` keeps the
  transport and the W3 surfaces keep their hand-written parsers, exactly as §8.0 and item 2 require.
- **Spec-only — the path/method-keyed `paths` binding.** Phase 1 did narrow
  `contracts/typescript/client.ts` to `keyof paths` with the method constrained per path
  (`ApiRoute`, `ApiJsonRoutesWith`, per-operation request and response inference), but the delivery
  layer does not route through it: `deliveryApi.ts` keeps its own `call<T>(path: string)` over
  `api.ts` and states the response schema as an explicit generic at each call site — for example
  `call<ProjectList>` on an interpolated `/projects` path, `call<TaskOut>` on an interpolated task
  path. So the route string and the method are still unchecked, and the response type is **asserted**
  by the call site rather than **inferred** from the operation — which is weaker than item 2's "a call
  site states a path and a method and gets a typed body and a typed response". Binding `call` to
  `keyof paths`, or moving the delivery layer onto `client.ts`, is deferred past W5 and carried as an
  open item in §10.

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
   *(Half Built: phase 1 did narrow `client.ts`, but the delivery layer in `web/` does not consume
   it — see the Spec-only note above. The adoption in `deliveryApi.ts` is therefore the "names"
   half, not the route-and-method half.)*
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

## 9. Test plan

Backend tests for this lane, all on **PG17 and SQLite**, and all **Built**: rows 1–4 and 6–16 in
`backend/tests/test_w5_read_models.py` and `backend/tests/test_w5_allowed_actions.py`, row 5 in
`backend/tests/test_w5_review_plans.py` (it could not pass before Donatello's migration `0005`),
and the §7 icon rows in `backend/tests/test_w5_icon_routes.py`.

1. **Field provenance** — for each added field, a test asserting the response value equals the
   named column for a fixture where that column differs from every other candidate. This is what
   makes "never invent a source" checkable rather than a promise.
2. **`allowed_actions` ≡ the write** — the §6.4 identity test over every matrix cell, in both
   halves: `authorized` against the write's authorization outcome, and, for every capability where
   `eligible` is non-null, `eligible`/`reason` against the write's business outcome. Including the
   §6.4.9 **precedence** cases: for each capability whose write can answer more than one code, the
   state where two of them apply at once is driven and the published `reason` must equal the code the
   write actually returns there. A capability
   this plan declines to publish (§6.1) is asserted *absent* from the payload, so nobody later adds
   an undecidable one back.
3. **Replay purity and ordering** — the §6.4 tests: no `eligible_*` predicate is reached on any
   replay path (spy on **every** `eligible_*` in the module, zero calls, across submit, accept,
   reopen **and delete** — the delete case matters most, because a replayed `DELETE` must still
   succeed when the object is already gone, and a replay gate that reached
   `eligible_member_delete` would be re-deciding `LAST_MANAGER` against a row that no longer
   exists); the W4 replay regressions in
   `backend/tests/test_w4_review2_fixes.py` still pass unchanged; and a request that is both stale
   and ineligible returns **412**, not 409, on every `If-Match` route.
4. **Reviews queue authority** — the §4 set-equality test, plus: a `viewer` and an unassigned
   manager get an empty list; a `project_id` filter naming a project without manager authority
   returns an empty list and no 404 that confirms existence; self-submitted rows appear with
   `task.accept` = `{authorized: true, eligible: false, reason: "SELF_ACCEPTANCE_FORBIDDEN"}`.
5. **Reviews queue plan check (Built)** — the §4 `EXPLAIN` / `EXPLAIN QUERY PLAN` gate against a
   100,000-task backlog on **both** engines, driving the real route and explaining the statements it
   actually emitted, to §4's criteria: the admin page on `ix_delivery_tasks_review_queue` by exact
   name and with no sort of the matching set; the two counts on either review-queue index (both are
   partial on the same `status = 'in_review'` rows, so both read the same slice) or on
   `ix_delivery_tasks_project_status`; the manager page on the queue index or
   `ix_delivery_tasks_project_status`; no full scan of `delivery_tasks` anywhere. All criteria are
   evaluated and reported together, so one failure cannot mask another.
   The test writes no files — the captured plans go to the receipts from a one-off `-s` run. It is
   independent of query counts and does not pass without Donatello's migration `0005`.
6. **Generic 404 preserved** — every new and extended read driven as an outsider, as a non-member
   and with a cross-project child id, asserting 404 / `HTTP_ERROR` / `Not found` with no version in
   the body and no `ETag`, and that no added name field leaks on the refusal path.
7. **Query counts** — each list read asserted to issue the **same** number of queries at page size 1
   as at page size 100, via an instrumented `before_cursor_execute` counter that counts every
   statement of the request (auth dependency, `visible_project_ids`, authority loads and all). The
   assertion is the *equality*, not an absolute figure, so it survives an unrelated query being added
   and still fails the moment anything goes per-item — which is the regression it exists to catch.
   Driven for admin and non-admin callers separately, since their paths differ.
8. **Pagination totality on a frozen dataset** — a fixture whose rows tie on every sort key except
   `id`, paged through at size 1 **with no concurrent writes**, must yield every row exactly once for
   each `order` value. The test asserts the total ordering; it does not assert anything about pages
   taken across a change, because offset pagination cannot provide that (§3.0).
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
13. **Contract snapshot** — `contracts/check_drift.sh` clean, the new routes present in the
    snapshot with their codes, every capability model published with its keys as **required**
    properties under their dotted names (§6.1), and **every always-present read field required**:
    a field the server builds on every code path carries no pydantic default, so it generates as
    `field: T` rather than `field?: T` and a server that stopped sending it is a compile error.
    Nullable entries stay `T | null` — "required" is about the key, not the value. Asserted per
    model by `test_every_always_present_read_field_is_required_in_the_snapshot`.
14. **The status literal** — the Reviews queue's page and count statements are compiled and
    asserted to contain `'in_review'` as SQL text and in **no** bind parameter (§4). Without it
    Donatello's partial index would be built and never used, and nothing else in the suite would
    notice.
15. **The derived progress fields** (§3.3) — `by_status` carries all four statuses in
    `DELIVERY_TASK_STATUSES` order including zeros; `accepted_trend` ends at `ratio.numerator`,
    publishes Mondays only, spans at most 12 points, and **empties entirely after a reopen**; and
    `/progress` issues the same number of statements for a 10-task project as for an empty one.
16. **The Reviews aggregates** (§4) — `summary` is identical at page size 1 and 100; the median
    averages the two middle values on an even count; `submitters` ignores `submitted_by_user_id`
    while `items` honours it; an unknown submitter id is an empty list and an out-of-range one is a
    422; and neither `summary` nor `submitters` counts a row from a project the caller cannot
    review.

**Icon tests (§7), Leonardo's half** — **Built** in `backend/tests/test_w5_icon_routes.py`, plus the
three `icon.*` rows added to `MATRIX` in `backend/tests/test_w4_authz_matrix.py` and the icon keys
folded into the §6 identity and replay-purity tests:

- **Authorization precedes ingestion.** An unauthenticated, CSRF-less or unauthorized `PUT` whose
  body is *larger than the cap* must still return 401 / 403 / 404 — **not** 413 — proving the body
  was never read. This test covers steps 1–3 only; `If-Match` is deliberately **not** in it, because
  §7.4 checks the version *after* ingestion and replay.
- **The cap.** An oversized body from an authorized caller is `413 ICON_TOO_LARGE` from the
  streaming count, including when `Content-Length` is absent or understates the real size.
- **Receipt before version.** An identical `PUT` retried with the **same `Idempotency-Key` and the
  now-stale original `If-Match`** returns the **stored 200**, not 412 — the regression that this
  ordering exists for. A *different* body under the same key is still `409
  IDEMPOTENCY_KEY_REUSED`. And the stale case proper: a `PUT` with a **fresh `Idempotency-Key`** and
  a stale `If-Match` is **412** — a new key has no receipt to replay, so the version check decides.
  (`Idempotency-Key` stays **required** on `PUT`; omitting it is `400 IDEMPOTENCY_KEY_REQUIRED`
  before any version check, `concurrency.py:181-199`, so a keyless request can never be the stale
  test.)
- **DELETE pair.** Keyless retry → 412; keyed retry → replayed 200, including when the icon is
  already gone.
- **Serve.** `GET` returns `image/png` with `nosniff` and `no-store`; a non-member and a project
  with no icon both get the identical generic 404.
- **`delete_user`** refuses an account referenced by `uploaded_by_user_id`, on both engines.

Donatello's half is the malformed, oversized, polyglot, decode-bomb and animated fixtures against
`normalize_icon`, plus the `0004` up/down proof on PG17.

## 10. Decisions and remaining open items

- **Decision 4 — dense-data extension of the chosen visual direction.** **Decided Dec 28, 2026**
  (the `Open decisions for Leo` table in `ROADMAP.md`): dense data follows the approved W5 mockups —
  glass is for chrome, data sits on solid surfaces, and numbers come with their context (never a bare
  percentage; the fraction, baseline and scope deltas travel with it). Every chart or count must
  trace to a field the API returns. The board and the Reviews queue are where it bites first. Nothing
  in §3–§6 changes: the plan never assumed a row height, a column count or a table-versus-card
  rendering, and the API returns the same fields either way — what the decision adds is that no
  screen may render a mark these payloads do not source.
- **Decision 8 — mobile scope.** **Decided Dec 28, 2026** (the `Open decisions for Leo` table in
  `ROADMAP.md`): Home, Team Tonight and Reviews are fully usable on mobile; Projects is readable and
  read-only on mobile; anything else on mobile is a WISHLIST item. The read models stay unsplit — no
  "mobile" and "desktop" variants — so the same payloads serve both. Mobile read-only Projects is a
  **frontend scope restriction in `web/`**: the API does not distinguish devices, and
  `allowed_actions` (§6) and the write guards behind it keep enforcing the same actor permissions and
  project authority on every device. Product-truth reconciliation for W5: **Team Tonight**
  (`web/src/components/team/TonightView.tsx`) stays **Mocked** — restyled and usable on mobile, but
  with no live attendance API read in W5 — while the synthetic E2E seed's attendance rows
  (`scripts/seed_w5_e2e.py`) feed `GET /api/v1/platform/home`, not that screen.
- **Leo's restyle sign-off.** **Approved Dec 28, 2026**: the liquid-glass redesign with glowing
  bubbles, from the Glass Console design in Tuff Designs. The W5 phase 2 screens and that restyle are
  **Built** in `web/`; this plan still covers the API only, which is why it landed first.
- **Per-project member candidates — Built, phase 2.**
  `GET /api/v1/platform/projects/{project_id}/member-candidates`
  (`backend/app/platform/delivery/routes.py`, `schemas.py`) returns
  `{items: [{user_id, username, display_name, can_manage}], total}` for active accounts that hold no
  membership row on the project, so the "add member" control has a picker. `q` is a case-insensitive
  **literal** substring match on `username` and `display_name`. The route is gated identically to
  `member.add` — area write authority, then `admin`/`manager` object authority — with the generic 404
  for everyone else (`docs/authz-matrix.md`, `backend/tests/test_w5_member_candidates.py`).
- **Synthetic E2E seed — Built, phase 2, Donatello's lane.** `scripts/seed_w5_e2e.py` and
  `backend/tests/test_w5_e2e_seed.py` build deterministic synthetic users, projects and tasks for the
  signed-in E2E verification; every row is fake by construction.
- **Icon contract — closed and Built.** §7 was agreed with Donatello (storage table, `icons.py`,
  limits, codes and the split) and is now implemented on both halves. The two obligations it created
  for this lane are met: `delete_user` refuses accounts referenced by `uploaded_by_user_id` (§7.1,
  `delivery/cleanup.py`) and `PUT` resolves the receipt before the version check (§7.4,
  `delivery/icon_routes.py`).
- **The Reviews-queue index** (§4) was a request to Donatello's lane and is **closed**: migration
  `0005` adds `ix_delivery_tasks_review_queue` and `ix_delivery_tasks_review_queue_submitter`, both
  partial on `status = 'in_review'` (the pre-existing `ix_delivery_tasks_project_status` is not
  partial), and the route's `EXPLAIN` gate passes on both engines against a 100,000-task backlog —
  PG17 answers both counts from the submitter index, which §4's criteria admit because it covers the
  same slice. The per-project candidate was measured and rejected (§4).
- **Explicit backend response models for the W3 read surfaces** (Home, Performance, People,
  Administration) — **deliberately deferred out of W5** (§8.0). Until they exist those payloads
  cannot be covered by generated types, whatever `web/` imports.
- **Path/method-keyed `paths` binding for the delivery client — Spec-only, deferred out of W5**
  (§8.1). `web/src/lib/deliveryApi.ts` adopts the generated *schema* types (Built) but still calls
  `call<T>(path: string)` with an explicit response generic per call site, so route strings and
  methods are not type-checked and the response type is asserted rather than inferred from the
  operation. `contracts/typescript/client.ts` already carries the typed binding (`ApiRoute`,
  `ApiJsonRoutesWith`, per-path method constraints), so the follow-up is to route the delivery layer
  through it, or lift the same generics onto `call`, without disturbing `api.ts`'s cookie/CSRF
  transport. Not attempted in W5: it is a frontend data-layer refactor touching every delivery call
  site, which does not belong in the same change as the first delivery screens.
- Decision 2 (storage consolidation) and Decision 9 (legacy DB copy) remain open and are untouched
  by this wave.
