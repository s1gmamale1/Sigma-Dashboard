# Sigma Dashboard — API Reference

The internal HTTP API behind the Sigma Dashboard: attendance, daily reports & performance,
goals, and project condition for the Viper-tracked team.

- **Base URL:** `http://<host>:8001` (FastAPI serves both the API and the built SPA)
- **Base path:** every endpoint lives under `/api/v1`
- **Interactive docs:** `/docs` (Swagger UI) · `/redoc` (ReDoc) · `/openapi.json` (raw OpenAPI 3.1)

The OpenAPI spec is the source of truth; this file is the quick reference. Regenerate the spec
**and** the frontend's typed copy with `cd frontend && npm run generate:api`
(`frontend/src/lib/openapi.json` + `openapi.d.ts`); running `export_openapi.py` alone refreshes
only the JSON and leaves the typed `.d.ts` stale.

## Response envelope

Every endpoint returns the same envelope:

```jsonc
{
  "data":  <typed payload, or null on error>,
  "meta":  { /* optional context, e.g. week_start/week_end */ },
  "error": null            // or { "code": "...", "message": "...", "details": { } }
}
```

On success `error` is `null`. On failure the HTTP status is non-2xx, `data` is `null`, and
`error` carries a machine-readable `code` + human `message`. Dates are `YYYY-MM-DD` (the shift
day, Asia/Tashkent); datetimes are ISO-8601 with offset.

## Authentication

Two schemes (both visible under **Authorize** in `/docs`):

| Scheme | Header | Used by | How to get it |
|---|---|---|---|
| **AdminBearer** (JWT) | `Authorization: Bearer <token>` | all read/admin endpoints | `POST /api/v1/auth/login`; token expires (default 8h) |
| **ViperToken** (API key) | `X-Viper-Token: <secret>` | the `/viper/*` ingest endpoints | the shared `SIGMA_VIPER_TOKEN` secret (a bearer of the same secret also works) |

```bash
# 1) Log in → grab the token
TOKEN=$(curl -s -X POST http://localhost:8001/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"YOUR_PASSWORD"}' | jq -r .data.access_token)

# 2) Call a read endpoint
curl -s http://localhost:8001/api/v1/dashboard/overview?shift_date=2026-06-03 \
  -H "Authorization: Bearer $TOKEN" | jq .

# 3) Viper writes a record (no login; uses the shared token)
curl -s -X POST http://localhost:8001/api/v1/viper/attendance \
  -H "X-Viper-Token: $SIGMA_VIPER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"person":{"slug":"oliver","display_name":"Oliver"},
       "shift_date":"2026-06-03","check_in_at":"2026-06-03T18:02:00+05:00","status":"late"}' | jq .
```

## Endpoints

### Auth
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/auth/login` | — | Exchange admin username + password for a bearer JWT. |

### Dashboard
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/dashboard/overview?shift_date=` | Admin | Aggregated home view: tonight, weekly lateness, missing reports, at-risk goals, stale topics. |

### Attendance
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/attendance/today?shift_date=` | Admin | Each person's record for the shift day (defaults to today). |
| `GET` | `/attendance/history?from=&to=` | Admin | People × days grid; missing days return a `missing` cell. |
| `GET` | `/attendance/weekly-summary?week_start=` | Admin | Per-person counts of each status (on-time / late / 15+ late / no-show / absent) for the Mon–Sun week. |
| `PATCH` | `/attendance/{record_id}/chase-state` | Admin | Set chase state (`none`/`needs_chase`/`chased`/`resolved`). |
| `POST` | `/attendance/import-sheet` | Admin / Viper | Pull the wide HR `Sigma Attendnace` tab into the dashboard now (same job as the interval auto-sync); also accepts `X-Viper-Token` so the ingest agent can refresh on demand. |

Attendance records and history cells expose both `check_in_at` and `check_out_at` (the
after-midnight ~03:00 checkout, `null` until the next-day sync fills it in), alongside `status`,
`minutes_late`, `chase_state`, and `notes`.

### Reports
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/reports/daily?date=` | Admin | Each person's report for the day (summary, rating 0–100, missing flag, assignments). `meta.latest_report_date` carries the most recent report date ≤ `date` (or `null`) so the UI can fall back when the day is empty. |

### Performance
A strict WHAT (output) / HOW (work pattern) / WHY (verdict) view per person over `[from, to]`.
`GET /performance` joins reports + attendance + the latest in-window feedback and returns a
server-computed **composite grade** (`Under`/`Average`/`Good`/`Over`, plus a 0–100 `composite_score`):

- **Output band (WHAT)** — from `average_rating`: `>=3.5` Over, `>=2.5` Good, `>=1.5` Average, else Under; no rated reports (`average_rating: null`) starts at Under.
- **Attendance penalty (HOW)** — a `no_show` drops 2 bands; `>=2` late arrivals while **not** compensating drop 1.
- **Compensation** — when someone is late but their check-outs run past the **scheduled shift end**, `compensates: true` if average overtime `>=` average lateness (only meaningful when there is lateness to offset), which **cancels** the chronic-late penalty.
- **Feedback override (WHY)** — the latest in-window feedback's `grade_adjustment` (`-1/0/+1`) shifts the final band, clamped to `[Under, Over]`.
- **Completion %** — `report_completion_rate` = non-missing reports / Mon–Sat work-days in the window.
- `avg_check_in`/`avg_check_out` are `"HH:MM"` strings (or `null` when there's no check-in/out data in the window); `avg_hours` is the mean shift length (≈9h for an 18:00 → next-day 03:xx pair), `null` when unknown. Rows are returned best→worst.

Evaluations (Viper's weekly WHAT/HOW/WHY narrative) and feedback notes (Abdul's judgment) have their
own read endpoints. `evaluation.updated_at` and `feedback.created_at` are **naive-UTC** (no `Z`)
on this legacy surface, deliberately unchanged; the `/api/v1/platform` mirror of the same rows
carries an explicit UTC offset.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/performance?from=&to=` | Admin | Enriched per-person rows (WHAT/HOW metrics + composite grade/score, rating trend), best-first. |
| `GET` | `/evaluations?from=&to=` | Admin | Evaluations whose period overlaps the window, newest period first (latest per person is the WHY). |
| `GET` | `/feedback?from=&to=` | Admin | Feedback notes dated within the window, newest first (the per-person timeline under WHY). |

### Goals
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/goals?status=` | Admin | All goals (owner, progress, deadline, latest log); optional `status` filter. |

### Projects
Each project carries a title, a rolling condition summary, a task checklist (`open_items` =
`[{text, done}]`), and an append-only **log timeline**. The Viper agent still writes conditions
via `/viper/project-condition`; admins additionally create/edit/archive/delete from the dashboard.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/project-conditions?include_archived=` | Admin | Each project's condition (summary, last activity, task checklist, recent logs). Active only unless `include_archived=true`. |
| `POST` | `/projects` | Admin | Create a project (`title`, optional `topic_id`/`summary`/`open_items`); `topic_id` is auto-generated when omitted. |
| `PATCH` | `/projects/{topic_id}` | Admin | Patch `title`/`summary`/`open_items`/`active`. `active:false` archives (hides from the board); `active:true` restores. |
| `DELETE` | `/projects/{topic_id}` | Admin | Permanently delete a project, its condition, and its logs (referencing goals are detached). |
| `POST` | `/projects/{topic_id}/logs` | Admin | Append a timestamped log entry and bump `last_activity_at`. |
| `DELETE` | `/projects/{topic_id}/logs/{log_id}` | Admin | Remove a single log entry. |

### Delivery (W4) — `/api/v1/platform/projects`

The W4 delivery API. **Separate from the legacy `/projects` family above**, which tracks
per-topic project *condition*: these are `delivery_*` tables and the `projects` platform area,
and the two never share a row. Full authorization table: `docs/authz-matrix.md`. Generated
types and a typed client: `contracts/`.

Auth is the cookie session (`X-CSRF-Token` on unsafe methods) or the legacy bearer. Every route
gates on the `projects` area — `read`+`write` for `admin` and `manager`, `read` for `viewer` —
and then on **object authority**: `admin` on every project, `manager` on the projects whose
membership row says `kind='manager'`, `member` on any other membership, `none` otherwise.
Authority `none` is the generic **404** on every project-scoped route, read or write: a Project
Manager who is not assigned to a project cannot tell it exists.

#### Headers

| Header | Direction | Rule |
|---|---|---|
| `If-Match: "<version>"` | request | Required on every write to an existing row. Missing → **428** `IF_MATCH_REQUIRED`. `*`, a weak validator (`W/"1"`), a list, a non-integer, or an integer past `2147483647` (the `version` column's range, reported as `error.details.max_version`) → **400** `IF_MATCH_INVALID` — an exact, representable version is required; "any existing version" is not accepted. Stale → **412** `VERSION_CONFLICT` with `error.details.current_version`. |
| `ETag: "<version>"` | response | On every single-object read and every successful write. Always the quoted integer `version`. |
| `Idempotency-Key` | request | Required on every create: missing or blank → **400** `IDEMPOTENCY_KEY_REQUIRED`, longer than 200 characters → **400** `IDEMPOTENCY_KEY_INVALID` (with `error.details.max_length`). Optional on updates. Same key + a different body → **409** `IDEMPOTENCY_KEY_REUSED`. Keys are scoped per account, so one user's key can never replay another's. |
| `Idempotency-Replayed: true` | response | Present only when the server replayed a stored response instead of acting again. The body is byte-for-byte the original. |
| `Retry-After: 1` | response | Only on the **503** `WRITE_CONFLICT_RETRY` that follows exhausted lock-contention retries. |
| `Cache-Control: no-store` + `Pragma: no-cache` | response | On every `/api/v1/platform` response, reads and errors included. |
| Timestamps | response | Every datetime in a `/api/v1/platform` response carries an **explicit UTC offset** (`2026-12-28T09:00:00+00:00`), on SQLite as well as on PostgreSQL. Plain **dates** (`due_date`, `shift_date`, `period_start`) have no time of day and carry no offset, by design. One exception, below: a **replayed idempotency receipt** stored before this rule existed. |
| `X-Viper-Token` | request | Never authenticates a platform route — the allowlist confines it to `/api/v1/viper/*`. A request presenting only this header is **401**. |

`ETag`, `Idempotency-Replayed`, `Retry-After` and `X-Sigma-Auth-State` are listed in
`Access-Control-Expose-Headers`, so browser JS can read them.

**When a create is retried, send the same `Idempotency-Key`.** When an update is retried, send
the key *and* the original `If-Match`: the key is resolved **first**, so a retry of a request
that already succeeded replays its stored 200 rather than failing the now-stale `If-Match`.

**A replayed receipt is byte-identical to the original — including its timestamps.** A stored
`Idempotency-Key` receipt is returned exactly as it was stored, which is the whole point of
`Idempotency-Replayed: true`: a client that retried must be able to treat the replay as the response
it missed. That rule outranks the timestamp guarantee above, so a receipt **written before the UTC
offset rule shipped** replays with its original offset-less timestamps — on SQLite, where that is
what the row rendered as at the time. This affects stored receipts only, never a fresh response, and
it is deliberately **not** rewritten on the way out: normalizing a replay would make it disagree with
the original response the client is reconciling against, and would break the byte-for-byte guarantee
for every client that checksums it. Receipts are short-lived; a client that re-reads the object (as
it should after any write, since a write changes capabilities on other objects too) sees the
normalized form immediately.

**Out-of-range ids.** A `{..._id}` **path** segment past the 32-bit column range is the generic
**404** — it cannot name a row, and a 422 there would confirm the route and the object exist. An
out-of-range **query** filter (`/performance?person_id=`, the task list's `milestone_id` and
`assignee_user_id`, the Reviews queue's `project_id`, `assignee_user_id` and
`submitted_by_user_id`) is **422** `VALIDATION_ERROR` instead: the collection is already readable by
the caller, so nothing is disclosed by saying the filter is malformed, and a silently empty page
would hide the caller's bug. An *in-range* id that matches nothing stays an empty page.

**`offset` is bounded too.** Every paginated platform read takes `limit` (1–100) and `offset`
(0–`2147483647`); an `offset` above that ceiling is **422** `VALIDATION_ERROR`, for the same reason
and with the same shape as an out-of-range query filter. It used to be unbounded, so a value past
64 bits reached the driver and came back as a 500 on PostgreSQL and a different error on SQLite.
Every `offset` parameter in `contracts/openapi.json` carries the bound, and the test that checks it
is derived from that document rather than from a list, so a new paginated read is covered by it.

**Authentication is re-resolved under the write lock, not just at the door.** Every delivery write
re-reads the credential it authenticated with from live rows before it commits, and a stored
idempotency receipt is only ever returned after that same check. So a session revoked by a logout, a
bearer whose `exp` has passed, and a password retired by a self-change or an admin reset are the
ordinary **401** even when they land after the request was already accepted — and an account put
behind the change-password gate mid-request is the ordinary **403** with
`X-Sigma-Auth-State: password-change-required`. Nothing is written in either case. This matters most
on `PUT /{project_id}/icon`, the one route whose body the client can hold open.

#### Reads

| Method | Path | Who | Returns |
|---|---|---|---|
| `GET` | `/` | `projects:read` | `{items, total}`. Admin sees every project; everyone else sees their memberships, and a non-member gets an empty list. Query: `status`, `limit` (1–100, default 50), `offset`. Each item also carries `my_authority`, `counts`, `progress`, `created_by` and `managers` (W5). |
| `GET` | `/{project_id}` | authority ≠ none | The project plus `my_authority`, `repo_link`, `counts {milestones, tasks, committed_tasks, members}` and (W5) `created_by`, `managers`, `icon`. Carries `ETag`. |
| `GET` | `/{project_id}/members` | authority ≠ none | `{items, total}` — each with `user_id`, `username`, `display_name`, `account_role`, `kind`, `version`. |
| `GET` | `/{project_id}/member-candidates` | admin, PM — **not** authority ≠ none | `{items, total}` of accounts `POST /{project_id}/members` would accept. Query: `limit` (1–100, default 50), `offset`, `q`. Each item is exactly `{user_id, username, display_name, can_manage}`. See below (W5). |
| `GET` | `/{project_id}/milestones` | authority ≠ none | `{items, total}`, ordered by `sort_order` then `id`. Unpaginated. Each item also carries `rollup` (W5). |
| `GET` | `/{project_id}/tasks` | authority ≠ none | `{items, total}`. Query: `milestone_id`, `status`, `assignee_user_id`, `committed`, `order`, `limit`, `offset`. Each item also carries `assignee`, `submitted_by`, `accepted_by` and `milestone` (W5). |
| `GET` | `/{project_id}/tasks/{task_id}` | authority ≠ none | One task with the four W5 references, plus `history` and `history_total`. Query: `limit`, `offset` (they page `history`). Carries `ETag`. |
| `GET` | `/{project_id}/progress` | authority ≠ none | The derived progress payload below. |
| `GET` | `/{project_id}/activity` | authority ≠ none | `{items, total}` of scope and reopen events, newest first. Query: `kind`, `limit`, `offset`. Never truncated by a baseline. Each item also carries `actor` (W5). |

#### Member candidates (W5) — `GET /{project_id}/member-candidates`

The picker behind `POST /{project_id}/members`. A Project Manager may add members but may **not**
list accounts (`GET /api/v1/platform/administration/users` is admin-only), so before this read a
manager had nobody to choose from.

It is the one read on this router that is **not** gated on "authority ≠ none". Authorization is
identical to `member.add` — the area's *write* authority, then `admin`/`manager` object authority —
so a manager holding only `kind='member'`, a non-member and an unknown project are the same generic
404. A read that answered where the write refuses would disclose the project *and* a staff list.

- **Candidates** are accounts with `users.active` true and **no** membership row on this project —
  exactly the two things that make `add_member` answer 404 and 409 `ALREADY_MEMBER`. The exclusion
  is by *row*, so a `viewer` holding a stale `kind='manager'` row (which grants no authority) is
  still excluded, because the write would still refuse them.
- **The payload is exactly four fields** — `user_id`, `username`, `display_name`, `can_manage` —
  and nothing else: never `account_role`, `active`, `must_change_password` or anything else on
  `users`. The account tier is a directory fact the platform reserves to `admin`, so a project
  manager gets the one decision derived from it rather than the tier itself.
- **`can_manage`** is the write's own `_eligible_for_manager` predicate: `true` exactly when
  `POST /members` with `kind="manager"` would be accepted rather than refused 422
  `MEMBER_ROLE_NOT_ELIGIBLE`.
- **`q`** (optional, max 160 characters) matches `username` or `display_name` case-insensitively as
  a **literal** substring: `%`, `_` and `\` are ordinary characters, so a `q` of `_` matches only a
  real underscore. A blank or whitespace-only `q` filters nothing. Case folding is Python's
  `str.casefold()` applied to both sides in the route, **not** the database's `lower()`, so the
  answer does not depend on the engine or its locale — `élodie` finds `Élodie Dupont` everywhere.
  (An `ILIKE` filter would not: SQLite's built-in `lower()` is ASCII-only, and PostgreSQL 17 in the
  `C` locale folds nothing above ASCII either.) When `q` is present the route therefore reads the
  eligible candidates — one project's slice of the account directory, in the order below, with only
  the four published columns plus `role` — and both `total` and the page come from the folded
  matches; with no `q` the count and the page stay in SQL. Pinned by
  `test_q_folds_non_ascii_case_on_every_engine` and
  `test_a_non_ascii_q_totals_and_pages_the_matches`, which assert the same result on both engines
  with no dialect branch.
- **Order** is `display_name` then `user_id`; the id tiebreak is what makes paging deterministic on
  both engines when two accounts share a display name.
- **`total`** is the count after `q` and the membership exclusion and **before** the page, so a
  picker can show "5 of 120" without a second call.
- Bounds are 422, not a clamp: `limit` outside 1–100, `offset` outside `0 … 2**31-1`, or a `q`
  longer than 160 characters. The body never echoes the submitted value, and it is the envelope —
  the route declares `ValidationErrorEnvelope` for 422, with the entries under
  `error.details.errors`, rather than FastAPI's default `{"detail": [...]}`, which this app never
  emits.

#### W5 read models — the added fields

Every field below is **additive**: no existing field is removed or retyped, and a screen that
does not need one ignores it. They are **not** part of the concurrency token — `ETag` stays the
object's `version`, because `If-Match` guards the row a write targets, not the caller's view of
other people's names.

| Field | On | Source |
|---|---|---|
| `created_by {user_id, username, display_name}` | project list + detail | `delivery_projects.created_by_user_id` → `users` |
| `managers [{user_id, username, display_name, member_id, member_version}]` | project list + detail | `kind='manager'` rows joined to `users`, filtered to `users.role IN ('admin','manager')` so the list matches what object authority resolves — a `viewer` holding a stale manager-kind row is **not** listed. `member_version` is included because member writes take `If-Match` on the **membership**, so no `GET /members` is needed first. |
| `counts {milestones, tasks, committed_tasks, members}` | project list | the same four counts the detail read returns, batched per page |
| `progress {ratio {numerator, denominator}, complete}` | project list | committed/accepted weight sums over `delivery_tasks`. **Key completion on `complete`, never on the ratio**: 60000/60001 rounds to 100.00 %, and zero committed units is "nothing committed", not "everything accepted". |
| `my_authority` | project list | resolved from one page-scoped membership batch, by the same rule the write path's object authority uses |
| `rollup {committed_weight, accepted_weight, committed_task_count, accepted_task_count, complete}` | milestone list | one grouped query over the committed set — the same numbers `/progress` derives per milestone, so the tab need not call `/progress` and re-match ids. A milestone with no committed task reports zeros and `complete: false`. |
| `assignee`, `submitted_by`, `accepted_by` (`{user_id, username, display_name}` or `null`) | task list + detail + reviews | the matching `*_user_id` column → `users` |
| `milestone {id, title}` or `null` | task list + detail + reviews | `milestone_id` → `delivery_milestones.title` |
| `history [ScopeEvent]`, `history_total` | task detail | `delivery_scope_events` with `task_id = :task_id`, newest first. **Baseline events are excluded by construction** — `baseline_set` rows carry `task_id = NULL` — so baseline context comes from `/{project_id}/progress` and `/{project_id}/activity?kind=baseline_set`. |
| `actor {user_id, username, display_name}` | activity + task `history` | `delivery_scope_events.actor_user_id` → `users` |
| `reopens.tasks[].task_title` | progress | `delivery_scope_events.task_title`, the snapshot column that keeps a `SET NULL` row readable |
| `baseline.created_by`, `original_baseline.created_by` | progress | `delivery_scope_baselines.created_by_user_id` → `users` |
| `by_status: [{status, task_count, weight, committed_weight}]` | progress | one entry per task status, **in schema order, always all four** — a status with no tasks reports zeros. Derived from the same single scan. |
| `icon {version, width, height, byte_size, content_type, sha256, updated_at, allowed_actions}` or `null` | project detail | `delivery_project_icons`, **metadata columns only** — the header read never selects `data`, so loading a workspace never pulls a PNG into memory. `version` is the icon's replacement counter (1 on first upload, +1 per replace), useful as a cache key; it is **not** a concurrency token. The bytes come from `GET /{project_id}/icon`. |
| `accepted_trend: [{week_start, accepted_weight}]` | progress | weekly **cumulative** committed weight of tasks *currently* accepted, bucketed by `accepted_at` into ISO weeks (Monday, UTC). At most the last 12 weeks ending with the current week, never starting before the week of `delivery_projects.created_at`; the last point equals `ratio.numerator`. **A reopen clears `accepted_at`, so that task leaves the whole series** and every point drops by its weight — the series says what is accepted *now* and when it was accepted, never what was accepted as of that week. |

**Capabilities — `allowed_actions`.** Every read model below carries a server-computed capability
map, so a screen never decides whether to show an Accept button by reasoning about roles,
membership, status and submitter. Each entry is `{authorized, eligible, reason}`:

- `authorized` — may this actor perform this action on this object (role, area, project authority,
  assignment). **Never** depends on the object's status.
- `eligible` — would it succeed against this object's **current state**. `null` means "not
  decidable at read time", because the outcome depends on the request body a read does not have;
  the write's own error is the answer.
- `reason` — when `eligible` is `false`, the exact stable `error.code` the write would return.
  **An unauthorized action never carries a reason** (`authorized: false` always comes with
  `reason: null`), so "you are not a manager here" and "this is not actionable" are not
  distinguishable beyond what `my_authority` already says.

Each key is published as an **explicit required property** under its dotted name, not as an open
string-keyed map, so a removed or renamed key is a compile error against `contracts/` rather than an
`undefined` at runtime. Every key listed is **always present**, whatever the caller's authority.

| Object carrying it | Keys | `eligible` |
|---|---|---|
| `data.allowed_actions` on the project **list** | `project.create` | always `null` |
| Project (list item and detail) | `project.update`, `member.add`, `milestone.create`, `task.create`, `scope.baseline_set`, `repo_link.create`, `icon.upload` | always `null` |
| Milestone (list item) | `milestone.update` (`null`), `milestone.delete` | `MILESTONE_NOT_EMPTY` |
| Member (list item) | `member.update` (`null`), `member.delete` | `LAST_MANAGER`, `MEMBER_HAS_TASKS` |
| Task (list item, detail, reviews row) | `task.update` (`null`), `task.submit`, `task.accept`, `task.reopen`, `task.commit`, `task.uncommit` | status, `committed`, and whether the actor is the submitter |
| Repo link (on `repo_link` in the project detail) | `repo_link.delete` | existence |
| Icon (on `icon` in the project detail) | `icon.delete` | existence — the key is published only when the project has an icon, so an authorized caller is always eligible. `icon.upload` sits on the **project** instead, because it must be readable when there is no icon at all. |

`allowed_actions` is **advisory in exactly one direction: it may never be the only check.** Every
write re-authorizes under its own locks regardless of what any read said — a read is a snapshot,
and both authority and state can change between the two.

**Write responses keep the plain W4 shapes.** `POST`, `PATCH` and `DELETE` still return
`ProjectOut`, `MemberOut`, `MilestoneOut`, `TaskOut` and `RepoLinkOut` — **no** `allowed_actions`,
no hydrated references, no rollup. A write's body is the stored idempotency receipt, so it must be
built before the commit and stay byte-identical on replay. **Refetch the read after a write** if you
need the capability map: you should anyway, because the write may have changed capabilities on
*other* objects too (accepting a task changes `task.reopen` on it; removing a member changes
`member.delete` on the rest). The extended read shapes are all supersets of the write shapes, so
this costs a type, not a parser.

**`allowed_status_targets` and `editable_fields`** sit beside `allowed_actions` on every task,
because a field set cannot predict a transition: at `todo`, `{status: "todo"}` is refused
`INVALID_TRANSITION` and `{status: "in_progress"}` succeeds, with the identical field set. So the
*values* are published instead of a verdict.

- `allowed_status_targets` — the statuses this actor may move this task to **from its current
  status**. `[]` for an `in_review` or `accepted` task: neither has an outgoing `PATCH` edge, and
  those transitions belong to submit/accept/reopen, which record who did it.
- `editable_fields` — the fields this actor may edit on **this** task now. Manager authority starts
  from `{title, weight, milestone_id, assignee_user_id, description, status}` and an assignee from
  `{description, status}`; live state then removes `weight` once the task is `committed`
  (**409 `WEIGHT_IMMUTABLE`**) and `status` whenever `allowed_status_targets` is empty
  (**409 `INVALID_TRANSITION`**), because keeping either would offer an edit that always fails.
- Both are `[]` for an actor with no authority to patch at all — including a **project member who
  is not the assignee**, whose `PATCH` is the generic **404**, decided before any field or
  transition check.

Only `users.username` and `users.display_name` ever leave a user row. No `password_hash`, no
`must_change_password`, no session column, and `write_seq` appears nowhere.

Every list resolves its references from batch lookups keyed on the ids in the page, so the number
of statements a read issues is **identical at page size 1 and at page size 100**.

**`order` on the task list** is opt-in with exactly three values; `id` stays the default, so no
existing caller's behaviour changes. Every variant ends in `id`, so a page boundary cannot
duplicate or drop a row *on an unchanged dataset* — offset pagination guarantees nothing across
a concurrent insert, delete or sort-key change.

| `order` | Sort |
|---|---|
| `id` (default) | `id ASC` |
| `board` | milestone `sort_order ASC` (nulls last), `milestone_id ASC`, `status`, `id ASC` |
| `review_age` | `submitted_at ASC` (nulls last), `id ASC` |

Nulls last is written as an explicit leading `CASE` key: PostgreSQL and SQLite disagree on
default null ordering, and the board must not depend on the engine.

#### Writes

`Idem` = `Idempotency-Key` required. `IM` = `If-Match` required, on the row in parentheses.

| Method | Path | Who | Headers | Body | Success | Conflicts |
|---|---|---|---|---|---|---|
| `POST` | `/` | admin, manager | Idem | `{slug, name, description?}` | **201** — the creator also gets a `kind='manager'` membership in the same transaction | 409 `SLUG_TAKEN` |
| `PATCH` | `/{project_id}` | admin, PM | IM (project) | subset of `{name, description, status}` | 200 | — |
| `POST` | `/{project_id}/members` | admin, PM | Idem | `{user_id, kind?}` | **201** | 409 `ALREADY_MEMBER`; 422 `MEMBER_ROLE_NOT_ELIGIBLE`; 404 if the account is unknown or inactive |
| `PATCH` | `/{project_id}/members/{member_id}` | admin, PM | IM (member) | `{kind}` | 200 | 422 `MEMBER_ROLE_NOT_ELIGIBLE`; 409 `LAST_MANAGER` |
| `DELETE` | `/{project_id}/members/{member_id}` | admin, PM | IM (member) | — | 200 `{deleted: true}` | 409 `LAST_MANAGER`; 409 `MEMBER_HAS_TASKS` |
| `POST` | `/{project_id}/milestones` | admin, PM | Idem | `{title, description?, due_date?, sort_order?}` | **201** | 409 `MILESTONE_TITLE_TAKEN` |
| `PATCH` | `/{project_id}/milestones/{id}` | admin, PM | IM (milestone) | subset of `{title, description, due_date, sort_order, status}` | 200 | 409 `MILESTONE_TITLE_TAKEN` |
| `DELETE` | `/{project_id}/milestones/{id}` | admin, PM | IM (milestone) | — | 200 `{deleted: true}` | 409 `MILESTONE_NOT_EMPTY` |
| `POST` | `/{project_id}/tasks` | admin, PM | Idem | `{title, description?, weight, milestone_id?, assignee_user_id?}` | **201** (`status='todo'`, `committed=false`) | 422 `WEIGHT_INVALID`; 404 on a foreign `milestone_id`; 409 `ASSIGNEE_NOT_MEMBER` |
| `PATCH` | `/{project_id}/tasks/{task_id}` | gates on `projects` **read**; field set decided by object authority | IM (task) | subset of `{title, description, weight, milestone_id, assignee_user_id, status}` | 200 | 409 `WEIGHT_IMMUTABLE`; 409 `INVALID_TRANSITION`; 409 `ASSIGNEE_NOT_MEMBER`; 422 `FIELD_NOT_PERMITTED`; 404 with member authority and not the assignee |
| `POST` | `/{project_id}/tasks/{task_id}/submit` | admin, PM, or a member-authority assignee | IM (task) | `{note?}` | 200 (`in_review`) | 409 `INVALID_TRANSITION` — only `in_progress` may be submitted |
| `POST` | `/{project_id}/tasks/{task_id}/accept` | admin, PM, **not** the submitter | IM (task) | `{note?}` | 200 (`accepted`) | **409 `SELF_ACCEPTANCE_FORBIDDEN`**; 409 `TASK_NOT_IN_REVIEW` |
| `POST` | `/{project_id}/tasks/{task_id}/reopen` | admin, PM | IM (task) | `{reason}` | 200 (`in_progress`, `reopen_count+1`) | 409 `INVALID_TRANSITION`; 422 on a blank `reason` |
| `POST` | `/{project_id}/tasks/{task_id}/commit` | admin, PM | IM (task) | `{reason?}` | 200 (`committed=true`) | 409 `SCOPE_UNCHANGED` |
| `POST` | `/{project_id}/tasks/{task_id}/uncommit` | admin, PM | IM (task) | `{reason}` | 200 (`committed=false`) | 409 `SCOPE_UNCHANGED`; 409 `CANNOT_UNCOMMIT_ACCEPTED` |
| `POST` | `/{project_id}/scope/baseline` | admin, PM | Idem **and** IM (project) | `{reason?}` | **201** `{baseline, project}` | 409 `BASELINE_UNCHANGED` |
| `POST` | `/{project_id}/repo-link` | admin, PM | Idem | `{provider, provider_repo_id, provider_repo_name?}` | **201** | 409 `PROJECT_ALREADY_LINKED`; 409 `REPO_ALREADY_LINKED` |
| `DELETE` | `/{project_id}/repo-link/{repo_link_id}` | admin, PM | IM (repo link) | — | 200 `{deleted: true}` | 404 when `repo_link_id` is not this project's current link |
| `PUT` | `/{project_id}/icon` | admin, PM | Idem **and** IM (project) | **raw image bytes** (`image/png`, `image/jpeg`, `image/webp`), max 2 MiB | 200 `{icon, project}` | 408 `ICON_UPLOAD_TIMEOUT`; 413 `ICON_TOO_LARGE`; 422 `ICON_EMPTY`, `ICON_UNSUPPORTED_FORMAT`, `ICON_INVALID_IMAGE`, `ICON_DIMENSIONS_EXCEEDED`, `ICON_ANIMATED` |
| `DELETE` | `/{project_id}/icon` | admin, PM | IM (project); Idem optional | — | 200 `{deleted: true}` | 404 when the project has no icon |
| `GET` | `/{project_id}/icon` | authority ≠ none | — | — | 200 `image/png` bytes | 404 — the same response for no access **and** no icon |

There is **no** task `DELETE`: a task leaves the picture by being uncommitted, which is recorded
as a scope event, not by vanishing.

#### Project icons (W5)

One icon per project, so upload and replace are the same idempotent route and **no icon id
appears in any path**. The body is **raw image bytes** — not `multipart/form-data`, and never a
URL: no remote resource is ever fetched on a user's behalf. PNG, JPEG and WebP are accepted,
detected from the bytes rather than from `Content-Type`; everything is stored re-encoded as a PNG
fitted inside 256 × 256 with all metadata stripped, so `sha256` and `byte_size` describe the
*stored* image, not the upload.

- **Limits:** 2 MiB of input, 4096 px per side, 16 megapixels, single frame, and **15 seconds for
  the whole body to arrive**. The breached limit is named in `error.details` (`max_bytes`,
  `max_side`/`max_pixels`, `max_frames`, `allowed_formats`, `max_seconds`), so a client can say what
  to fix without holding a copy of the rules — and without ever deciding acceptability itself.
- **Request order on `PUT`:** authenticate → CSRF → authorize → **bounded body read** →
  `Idempotency-Key` receipt → `If-Match` → decode and store. Two consequences worth relying on: an
  unauthorized caller's body is never read (an oversized upload from one is 401/403/404, not 413),
  and a retry that carries **the same key and the original, now-stale `If-Match` replays its stored
  200** — a successful `PUT` bumps the project version, so checking the version first would refuse
  a request that already succeeded. A *fresh* key with a stale validator is **412**, as everywhere
  else.
- **The read deadline:** the body has 15 seconds in total to arrive, not 15 seconds per chunk →
  **408** `ICON_UPLOAD_TIMEOUT` with `details.max_seconds`, and nothing is stored. The byte cap
  alone does not bound the request, because a client sending one byte at a time never reaches it.
  Retry the whole upload; the same `Idempotency-Key` is still usable, since a timed-out request
  stored no receipt.
- **The credential is rechecked before the write commits.** Authentication is decided before the
  body is read, and this is the one route where the *client* chooses how long that gap lasts — so
  the session or token the request authenticated with is re-resolved from live rows under the write
  lock, on this and every other delivery write. A session revoked by a logout, a token whose `exp`
  has passed, and a password retired by a self-change or an admin reset are all the ordinary
  **401**; an account put behind the change-password gate mid-request is the ordinary **403** with
  `X-Sigma-Auth-State: password-change-required`. In every case nothing is stored and the project
  version is unchanged — including when the refusal lands on a request that would otherwise have
  **replayed** a stored receipt.
- **`If-Match` and `ETag` are the project's `version`** on all three routes; both writes bump it.
  The icon's own `version` is a replacement counter for cache-busting, never a concurrency token.
- **`DELETE`** takes an optional key: keyless, a retry carrying the original validator is **412**
  (which is what stops it deleting a *replacement* icon); with a key it replays the stored 200, even
  once the icon is gone. A `DELETE` on a project with no icon is the generic **404**, decided after
  the version check, and does not bump the version.
- **`GET` is authorized on every request** — no signed URL, no token in a query string, no public
  path. It serves `Content-Type: image/png` with `X-Content-Type-Options: nosniff`,
  `Cache-Control: no-store` and `ETag`. **No access and no icon are the identical generic 404**, so
  the response discloses neither.

#### Documents (W6) — `/{project_id}/documents`

Immutable revisions, one decision per revision, restore, authorized download and a verifiable
export bundle. Bytes live **in the database**, exactly as project icons do: there is no filesystem
path, no blob store, no `storage_key` and no static mount anywhere in this surface, and no remote
resource is ever fetched on a user's behalf.

| Method + path | Headers | Body / returns |
|---|---|---|
| `GET /{project_id}/documents` | — | `limit`, `offset`, `include_archived` (default false), `order` (`-updated_at` default, `title`, `created_at`) → `{items, total, allowed_actions}` |
| `POST /{project_id}/documents` | `Idempotency-Key` **required**, no `If-Match` | `multipart/form-data` → **201** `{document, revision}`, `ETag: "1"` |
| `GET …/documents/{document_id}` | — | one document, `ETag` = `version` |
| `PUT …/documents/{document_id}/revisions` | `If-Match` + `Idempotency-Key` **required** | multipart minus `title` → **200** `{document, revision}` |
| `GET …/documents/{document_id}/revisions` | — | newest first, paginated; **metadata only**, never content |
| `GET …/revisions/{revision_id}` | — | one revision, `ETag` = the **document's** `version` |
| `GET …/revisions/{revision_id}/content` | — | the stored bytes, always as an attachment |
| `POST …/revisions/{revision_id}/decision` | `If-Match` + `Idempotency-Key` **required**, **cookie session only** | `{"decision": "approved"\|"rejected", "note": "…"}` → **200** `{document, approval}` |
| `POST …/revisions/{revision_id}/restore` | `If-Match` + `Idempotency-Key` **required** | `{"note": "…"}` → **201** `{document, revision}` |
| `POST …/documents/{document_id}/archive` · `/unarchive` | `If-Match` **required**, `Idempotency-Key` optional | → **200** `{document}` |
| `GET …/documents/{document_id}/export` · `GET /{project_id}/documents/export` | — | the ZIP bundle |

- **Authorization.** Listing, reading, downloading and exporting need **any project authority**
  (members and admin); creating, uploading a revision, restoring, archiving, unarchiving, approving
  and rejecting need `can_manage` (`kind='manager'` **and** a live `users.role` of
  `admin`/`manager`) or a Global Admin. A `viewer` holding a stale `kind='manager'` row therefore
  reads and downloads but cannot write, because the live role is re-read every request. Everything
  else is the generic **404** — denied area, authority `none`, a missing row, and a cross-project or
  cross-document id are one indistinguishable response. The full table is in
  [`docs/authz-matrix.md`](authz-matrix.md).
- **Approving and rejecting require a cookie session.** `X-Viper-Token` does not authenticate a
  platform route at all, but a *user bearer JWT* does — so "no Viper token" is not "human session".
  A bearer-authenticated decision is **403 `APPROVAL_REQUIRES_HUMAN_SESSION`**, raised *before any
  object is looked up* and *before the area gate*, so every bearer holder gets the identical
  refusal whatever their role and membership is never disclosed. A replay re-checks it too: a
  cookie-session receipt cannot be replayed by a bearer token.
- **A decision is about a *revision*, never "the document", and is not reversible** — a reversal is
  a new revision. It must target the latest revision (409 `REVISION_NOT_LATEST`), a revision may
  carry only one (409 `REVISION_ALREADY_DECIDED`), and **the uploader may not decide their own
  revision** unless they are a Global Admin (409 `SELF_APPROVAL_FORBIDDEN`). `rejected` requires a
  non-empty `note`. Supersession is derived from `MAX(revision_no)` and never stored, which is what
  keeps revisions, their contents and approvals append-only.
- **Decision and restore body size: a 64 KiB memory guard.** Both bodies are read as they stream,
  and one larger than `65536` bytes — by its declared `Content-Length` or by its running total — is
  refused with the identical **422 `VALIDATION_ERROR`** *before it is parsed*, with
  `Connection: close`. That ceiling is about transport memory only, not about the note: 64 KiB
  clears the worst legal encoding of a maximal body (UTF-32 with every character escaped) with
  headroom, and the `note` rule — ≤ 2000 **bytes** of UTF-8 — is unchanged and still decided on the
  parsed body.
- **Upload shape.** `multipart/form-data` with **exactly one** `file` part (carrying its own
  `Content-Type`), plus `title` (create only, 1–200 characters) and an optional `note` (≤ 2000
  **bytes** of UTF-8). A second `file` part, a repeated text part, an unknown field, a missing
  `file` or a malformed envelope is **422 `MULTIPART_INVALID`** with one `{loc, msg, type}` per
  offending field under `error.details.errors`.
- **Six declared types, four stored ones.** `text/plain` and `text/markdown` are stored **byte for
  byte** as uploaded — no CRLF→LF, no BOM strip, no trailing-newline fix anywhere in the lane, so a
  client that hashes what it sent gets the `sha256` the API publishes. `image/png`, `image/jpeg` and
  `image/webp` are re-encoded through the icon pipeline and all three read back as **`image/png`**
  with metadata gone by construction. `application/pdf` is **validated, not sanitized**: a bounded
  scan refuses active content and refuses anything it cannot see into (422 `DOCUMENT_REJECTED` with
  `details.reason`), and rewrites not one byte — which is why every PDF download also carries
  `Content-Security-Policy: sandbox`.
- **Limits travel with the data.** `meta.limits` on the list and the detail read publishes the
  per-declared-type caps, `request_max_bytes`, `max_revisions_per_document`, `max_title_length` and
  `max_note_bytes`, so a client validates what it is about to send without holding a copy of the
  rules. Writes carry `meta: {}`, because a write body *is* its stored idempotency receipt and
  threading limits through it would freeze a replay's limits at write time.
- **Request order on an upload, and what to rely on.** Authenticate → CSRF → **object authority,
  before a single byte is read** → declared-length gate → streamed parse → fingerprint →
  `Idempotency-Key` receipt → validation **only on a receipt miss** → `If-Match` → store. Three
  consequences: an unauthorized caller's body is never read (an oversized upload from one is
  401/403/404, **never** 413); a retry with **the same key and the original, now-stale `If-Match`
  replays its stored response**, because a successful upload bumps `version` and a version-first
  order would refuse a request that already succeeded; and a replay costs **no second PDF scan and
  no second decode**. A *fresh* key with a stale validator is **412**, as everywhere else. Same key
  with a different `title`, `note`, filename, declared type or bytes is **409
  `IDEMPOTENCY_KEY_REUSED`**.
- **Size refusals: one declared-length gate, then first-observed-wins.** A declared `Content-Length`
  over `21037056` (20 MiB + 64 KiB of multipart framing slack) is **413 `REQUEST_TOO_LARGE`**
  refused *before one body byte is read* — the only check that refuses on a size the server has not
  seen. Once the body is streaming, the first limit the parser actually observes wins, in arrival
  order and not in any fixed code order: the running envelope total, a framing error, the `file`
  part's declared type being outside the six (**415 `DOCUMENT_TYPE_UNSUPPORTED`**, decided at its
  part headers before one byte of its body), the per-type cap at **cap + 1** (**413
  `DOCUMENT_TOO_LARGE`** with `details.max_bytes`), and finally content validation, which cannot
  run until the part is complete. So one chunked body can answer three different codes depending on
  what it declares. **On any refusal the read stops** — there is no drain — and the response carries
  `Connection: close`, so the unread remainder can never be read as the next request on that
  connection. The whole body read has **30 seconds** in total, not per chunk → **408
  `DOCUMENT_UPLOAD_TIMEOUT`** with `details.max_seconds`, and nothing is stored.
- **Download.** Authorized on every request: no signed URL, no token in a query string, no public
  path. `Content-Disposition: attachment` with both halves specified (RFC 6266 plus the RFC 5987
  `filename*`), `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, `ETag` = the
  document's `version`, and `Content-Security-Policy: sandbox` for `application/pdf` only. **Text is
  always served `text/plain`**, never `text/markdown` and never inline — an inline render of stored
  bytes from the app's own origin would be a content channel into the session. The stored filename
  is sanitized at upload (path segment only, controls and Windows-reserved characters removed, NFC,
  ≤ 255 **bytes**, extension set from the **stored** type), so a `.md` upload downloads as
  `text/plain` while keeping its `.md` name.
- **Restore** creates a **new** revision whose type, size, digest, filename and content row are
  copied from the named one, with `restored_from_revision_id` set. No bytes are re-uploaded or
  re-validated, history is untouched, and the restored-from revision keeps its own approval.
  Restoring the latest revision is **409 `REVISION_ALREADY_LATEST`**.
- **Archive is a soft flag.** It hides a document from the default list and refuses every write
  with **409 `DOCUMENT_ARCHIVED`** — *including a repeat `archive`*, so there is exactly one
  archived-document refusal code — **except `unarchive`**, which is explicitly exempt or archiving
  would be irreversible. Reads, downloads and exports still succeed for everyone authorized:
  hiding evidence from the people who may see it is the opposite of custody. `unarchive` on an
  active document is **409 `DOCUMENT_NOT_ARCHIVED`**. **Nothing in W6 deletes** a revision, its
  content or an approval; all three tables are append-only at the database level.
- **Export** answers `application/zip` with `manifest.json`, `SHA256SUMS` and one member per
  revision under `revisions/<document_id>/<revision_no>-<name>`. `SHA256SUMS` lists every member
  **including `manifest.json`**; the manifest's own digest additionally travels in
  **`X-Sigma-Manifest-SHA256`**, because verifying `manifest.json` against a line inside the file it
  would have to trust proves nothing on its own. The manifest carries **user ids only** — no
  usernames, display names or emails. The archive's own filename is assembled from constants and
  ids (`sigma-<project-slug>-documents-<YYYYMMDDTHHMMSSZ>.zip`), never from a title or a stored
  filename. Nothing selected is **409 `EXPORT_EMPTY`**; over 500 documents, 500 revisions or 500 MiB
  is **413 `EXPORT_TOO_LARGE`**, checked by a snapshot preflight **and** again on the assembled
  bundle before any header is sent.
- **Downloads and exports are audited, and the audit row describes a response that was really
  prepared.** The read opens a snapshot transaction, re-resolves authorization from fresh rows,
  assembles the whole body, writes one audit row in its own short transaction, and only then
  streams. If that audit write fails the request answers **503 `WRITE_CONFLICT_RETRY`** with
  `Retry-After: 1` and **sends nothing**. A refused or failed read writes no row at all, so the
  audit table cannot be grown by somebody who cannot read anything.
- **`allowed_actions` is published on the collection, the document and every revision**, with every
  key always present whatever the caller's authority. `authorized` is role/area/project authority
  and never status; `eligible` is the object's current state, `null` when the outcome depends on a
  body a read does not have (`document.create` — the bytes *are* the body); `reason` is the exact
  code the write would answer with, and an `authorized: false` **always** carries `reason: null`.
  `document.upload_revision` is **partly decidable**: the bytes decide a normal upload, but an
  archived document and a document at the 500-revision cap refuse *every* upload whatever the body
  is, so the read publishes those two — `eligible: false` with `DOCUMENT_ARCHIVED` or
  `DOCUMENT_REVISION_LIMIT_REACHED`, in that order, from the same function the write calls — and
  keeps `eligible: null` (never `true`) otherwise.
  `documents.export`/`document.export` are judged by the **same size
  calculation the endpoint's preflight uses** — document count, revision count and stored bytes, with
  the manifest, `SHA256SUMS` and per-member ZIP overhead charged at their per-row ceilings — so an
  `eligible: true` is never followed by a 413 `EXPORT_TOO_LARGE` on an unchanged bundle.
  `revision.approve`/`revision.reject` additionally require a **cookie session**: a bearer caller is
  refused 403 `APPROVAL_REQUIRES_HUMAN_SESSION` before any lookup, so both keys answer
  `authorized: false` for one rather than advertising a write that cannot succeed.
- **Replayed write bodies carry capabilities as of the original write**, because the body *is* the
  stored receipt, built before the commit. `Idempotency-Replayed: true` is the signal to refetch
  when that matters. The replayed body is **semantically identical JSON, never byte-identical** (the
  receipt is serialized with sorted keys), so compare parsed objects.
- **`DELETE /api/v1/users/{user_id}` refuses** an account named by a document, a revision or an
  approval, with the same **409 `USER_HAS_DELIVERY_HISTORY`** every other delivery history column
  already produces.

#### Task lifecycle

`todo → in_progress → in_review → accepted`, plus `in_review → in_progress` and
`accepted → in_progress` (reopen) and `in_progress → todo` (park). No other edge exists; anything
else is **409** `INVALID_TRANSITION`. `accepted` is not terminal — reopen is the only way out of
it, and it is recorded. `PATCH` may drive only `todo ↔ in_progress`; `in_review` and `accepted`
are reachable only through submit/accept/reopen, which record *who* did it.

A reopen clears `submitted_by_user_id`, so the next submitter is the one barred from accepting.
**An omitted PATCH field and an explicit `null` are different requests.** Omitting a field leaves it
alone; sending `null` for a field the schema declares NOT NULL (`name`, `description`, `status`,
`title`, `weight`, `sort_order`) is **422** `VALIDATION_ERROR`. The genuinely nullable fields —
`due_date`, `milestone_id`, `assignee_user_id` — do accept an explicit `null`, because clearing them
is a real edit. The distinction is also part of the `Idempotency-Key` fingerprint, so replaying a key
with an added `"assignee_user_id": null` is **409** `IDEMPOTENCY_KEY_REUSED`, not a replay.

A member-authority assignee may `PATCH` only `description` and `status ∈ {todo, in_progress}`;
sending `title`, `weight`, `milestone_id` or `assignee_user_id` is **422** `FIELD_NOT_PERMITTED`
with the offending field names in `error.details.fields` — never a silent drop.

#### Progress (derived, read-only)

`GET /{project_id}/progress` is computed at read time. Nothing is stored, nothing is cached and
nothing is settable — there is no percentage field anywhere in the schema.

- `ratio` is **two integers** (`{numerator, denominator}` = accepted / committed weight), never a
  float and never a percentage. The client formats it.
- `complete` is `committed_task_count > 0 AND accepted_task_count == committed_task_count AND
  accepted_weight == committed_weight`. **Empty scope is not complete**: zero committed units is
  "nothing committed", not "everything accepted", and `0/0` is reported as-is, never divided.
- `uncommitted` exists so uncommitted work is visible **without being counted**; it never enters
  `ratio` or `complete`, accepted or not.
- `baseline` is the current baseline (`MAX(sequence)`), `original_baseline` is `sequence = 1`.
  Both are reported, so re-baselining cannot quietly become the new "original". `null` before any
  baseline is set, and so is `scope_delta`.
- `scope_changes` counters are **since the current baseline** — they answer "how far has scope
  moved since we last agreed it". `GET /{project_id}/activity` keeps the full history.
- `milestones[]` applies the same `complete` rule per milestone, with the same empty-scope rule.

#### Delivery error codes

Every code below is a frozen `Literal` union exported through OpenAPI, so a client branches on
`error.code` instead of matching messages.

| Status | Codes |
|---|---|
| `400` | `IF_MATCH_INVALID`, `IDEMPOTENCY_KEY_REQUIRED`, `IDEMPOTENCY_KEY_INVALID` |
| `409` | `SLUG_TAKEN`, `ALREADY_MEMBER`, `LAST_MANAGER`, `MEMBER_HAS_TASKS`, `MILESTONE_TITLE_TAKEN`, `MILESTONE_NOT_EMPTY`, `ASSIGNEE_NOT_MEMBER`, `INVALID_TRANSITION`, `WEIGHT_IMMUTABLE`, `SCOPE_UNCHANGED`, `CANNOT_UNCOMMIT_ACCEPTED`, `BASELINE_UNCHANGED`, `SELF_ACCEPTANCE_FORBIDDEN`, `TASK_NOT_IN_REVIEW`, `PROJECT_ALREADY_LINKED`, `REPO_ALREADY_LINKED`, `IDEMPOTENCY_KEY_REUSED`, `IDEMPOTENCY_IN_PROGRESS`, `USER_HAS_DELIVERY_HISTORY`, `DOCUMENT_ARCHIVED`, `DOCUMENT_NOT_ARCHIVED`, `DOCUMENT_REVISION_LIMIT_REACHED`, `REVISION_NOT_LATEST`, `REVISION_ALREADY_DECIDED`, `REVISION_ALREADY_LATEST`, `SELF_APPROVAL_FORBIDDEN`, `REVISION_SEQUENCE_CONFLICT`, `EXPORT_EMPTY` |
| `412` | `VERSION_CONFLICT` (with `details.current_version`) |
| `403` | `APPROVAL_REQUIRES_HUMAN_SESSION` — the **only** coded 403; the generic ones keep `HTTP_ERROR` |
| `408` | `ICON_UPLOAD_TIMEOUT`, `DOCUMENT_UPLOAD_TIMEOUT` (with `details.max_seconds`) |
| `413` | `ICON_TOO_LARGE`, `REQUEST_TOO_LARGE`, `DOCUMENT_TOO_LARGE`, `DOCUMENT_REENCODE_TOO_LARGE`, `EXPORT_TOO_LARGE` — `details` names the limit that was breached |
| `415` | `DOCUMENT_TYPE_UNSUPPORTED` (with `details.allowed_media_types`) |
| `422` | `FIELD_NOT_PERMITTED`, `MEMBER_ROLE_NOT_ELIGIBLE`, `WEIGHT_INVALID`, `DOCUMENT_REJECTED` (with `details.reason`), `MULTIPART_INVALID` (with `details.errors`), the icon codes, plus the usual `VALIDATION_ERROR` |
| `503` | `WRITE_CONFLICT_RETRY` (with `Retry-After: 1`) |

**401, the generic 403s and 404 keep the generic `HTTP_ERROR`**, deliberately: an unauthorized
response must not reveal anything through its code either; an unhandled failure on a platform
route is **500 `INTERNAL_ERROR`** with one fixed message. Only refusals about an object the actor can already
read carry a specific code — which is why `SELF_ACCEPTANCE_FORBIDDEN` and `FIELD_NOT_PERMITTED`
are the only two that diverge from the generic 404.

The **published 403 is therefore a union** of `HttpErrorEnvelope` (`code: "HTTP_ERROR"` — a disabled
account, a missing or wrong CSRF token, the password-change gate) and `DeliveryErrorEnvelope` (the
one coded 403), on every delivery operation that declares a 403. OpenAPI gives a status one schema
for every body that arrives with it, so a client branches on `error.code`: the two branches never
both match, because `HTTP_ERROR` is not a member of `DeliveryErrorCode`. 401, 404 and 500 declare no
response at all and stay generic.

A **503 `WRITE_CONFLICT_RETRY`** is not a conflict with the request: it means the project write
lock was contended past three whole-transaction retries. Retry it, after `Retry-After` seconds.

#### One change to a legacy endpoint

`DELETE /api/v1/users/{user_id}` gains one refusal: **409 `USER_HAS_DELIVERY_HISTORY`** when the
account is named by any delivery history column (it created a project, is assigned a task,
submitted or accepted one, reserved a repo link, created a scope baseline, or appears as a
scope-event actor). Disable the account instead (`PATCH active=false`). It also refuses with
**409 `LAST_MANAGER`** when deleting it would leave a project without a manager. The success
contract and response shape are unchanged.

#### The admin user writes recheck the acting credential (W5)

`POST /api/v1/users`, `PATCH /api/v1/users/{user_id}`,
`POST /api/v1/users/{user_id}/reset-password`, `DELETE /api/v1/users/{user_id}`,
`POST /api/v1/auth/change-password` and `POST /api/v1/platform/auth/change-password` now apply the
**same pre-commit credential recheck the delivery writes do**. These routes do not go through the
delivery write runner, so they used to decide authentication once — at the dependency — and then
commit whatever happened in between, and bcrypt alone makes that gap ~600 ms.

- **On SQLite the database write lock is taken before anything is read.** SQLite has no row locks —
  `FOR UPDATE` compiles away — so a revalidating `SELECT` answers from a snapshot nothing is holding,
  and a second connection could commit a disable between the account check and the commit (the r2
  probe got 200 with `active=false` and the new password stored). Every user write now takes the
  engine write lock *first*, with the same two branches `jobs/queue.py` uses: `BEGIN IMMEDIATE` when
  the driver connection has not begun a transaction, and a no-op `UPDATE … WHERE 0` to upgrade one
  that has. Nothing can change the acting account between the revalidation and the commit.
  PostgreSQL keeps its own row modes (`FOR SHARE` on the actor, `FOR UPDATE` on the row the write
  owns) — an engine-wide lock there would undo the `delete_user` deadlock fix. **bcrypt never runs
  while the lock is held:** every hash is computed before it, and a deferred 422 keeps the first
  error a caller sees unchanged (duplicate username `409` and unknown user `404` still come first).
- **The acting account is revalidated under the user lock.** The account must still exist, still be
  `active`, and — for the four `/users` writes — still hold the `admin` role when the write commits.
  A delete or a deactivation landing inside the handler is **401 `Account is disabled`** (the two are
  deliberately one refusal) and a demotion is **403 `Admin access required`**: exactly what
  `DELETE /users/{user_id}` already answered, now applied by every write. `change-password` is not an
  admin write, so a demoted account may still rotate its own password, but a deleted or deactivated
  one may not. The credential recheck below cannot cover this — it treats a missing account as the
  caller's business (the delivery lane answers that with its generic 404) and knows nothing about
  roles.
- **The acting credential must still be live when the write commits.** The session or token the
  request authenticated with is re-resolved from live rows before `commit()`: the `auth_sessions`
  row must still exist, be unrevoked and unexpired; the account's password revision must be the one
  the request authenticated against; and a bearer `exp` is **re-read at the commit boundary**,
  because a row lock protects against other writers and never against a clock. A logout, an admin
  reset of the acting admin, a session expiry and a bearer expiry landing inside the handler are all
  the **401** the auth dependency itself returns (`Invalid session` / `Invalid token`), and
  **nothing is stored** — the refusal is raised before the commit, so the whole transaction is
  discarded. An account put behind the change-password gate mid-request is the ordinary **403**
  with `X-Sigma-Auth-State: password-change-required`.
- **A concurrent logout waits for the commit instead of racing it.** The recheck is a read, and a
  read is no lock, so the session row is also taken with a conditional no-op `UPDATE ... WHERE
  revoked_at IS NULL`. A logout that already committed matches 0 rows (401); one that has not yet
  committed blocks on that row until this write commits, and then applies.
- **`change-password` is the one exception to the gate.** It is reachable *because*
  `must_change_password` is set, so the recheck deliberately does not re-apply that 403 there. Every
  other check still applies, and the other four writes keep the gate.
- **A write never refuses its own effect.** A self password change and an admin resetting its own
  password both retire the credential they are using. Those routes therefore take and verify the
  credential **before** applying that effect, and still re-read expiry before the commit, so the
  write succeeds and the sessions are revoked in the same transaction, exactly as before.
- **`DELETE /users/{user_id}` rechecks on every attempt.** It retries the whole transaction on
  contention, and a retry does not re-run the auth dependency.
- **Lock order is unchanged:** `users` (ascending id) → `delivery_projects` → child delivery rows →
  `auth_sessions`, with the credential lock last. The one change is the *mode* on the acting admin's
  own `users` row: `FOR SHARE`, not `FOR UPDATE`. `FOR SHARE` already blocks every write that could
  move the role, `active` flag or password revision the recheck reads, and it is the difference
  between deadlocking and not — see below. The row a write *owns* (the account being reset, updated
  or deleted) still takes `FOR UPDATE`.

#### `delete_user` no longer deadlocks with a concurrent delivery write

A delivery write holds its actor's `users` row `FOR SHARE` and then needs a foreign-key
`FOR KEY SHARE` on the project creator's `users` row to touch `delivery_projects`. While
`delete_user` held the acting admin's row `FOR UPDATE` — the one row mode that conflicts with
`FOR KEY SHARE` — the two could close a cycle: the delete waited on the target's row (held
`FOR SHARE` by the delivery write) while the delivery write waited on the admin's row. PostgreSQL
broke it and the bounded retry recovered, so both requests still answered 200, but one of the three
whole-transaction retries was spent on it. With the admin row at `FOR SHARE` the foreign-key lock is
granted, the delivery write commits, and the delete proceeds. The retry stays as a backstop for
genuine contention and for the membership-set re-check. SQLite is unaffected: it has no row locks,
and position 1 is a single engine-wide write lock either way.

#### …nor with another `delete_user`

Weakening that one lock mode exposed a second cycle, between two deletions. Cleanup deletes the
membership rows *naming* the account being removed and then nulls `added_by_user_id` on the rows
that account *added* — rows on projects this transaction never locked. So if one target's
membership was added by the other target and vice versa, each deletion holds the row the other
needs and neither can proceed; the two projects have nothing in common, so no per-user or
per-project lock ordering can prevent it. The exclusive actor lock used to hide this, and only when
one admin ran both deletions — two different admins never shared that row at all.

`delete_user` therefore takes a **transaction-scoped PostgreSQL advisory lock** before any row lock,
keyed on the operation rather than on a row, so every deletion queues behind the one in flight
whoever runs it and the lock is released by the commit or by the retry's rollback. Advisory locks
live in their own namespace and conflict with nothing the foreign-key machinery takes, so the
actor's row stays `FOR SHARE` and the fix above is untouched. Ascending-`id` user locking, the
last-admin and authority checks and the bounded retry are all unchanged. SQLite needs nothing: the
one engine-wide write lock already serializes deletions. The user-facing contract does not change —
concurrent deletions were already serialized in effect, by a retry that sometimes spent an attempt
recovering from a deadlock instead of simply waiting.

#### …and the last active admin can no longer be raced away

That same advisory lock now covers `PATCH /api/v1/users/{user_id}` as well, whenever the body could
retire an admin (`role` set to anything but `admin`, or `active: false`). The refusal
**409 `Cannot demote or disable the last active admin`** is counted from the aggregate
`_active_admin_count`, and no row lock can hold an aggregate still: a *self*-demotion or self-disable
locks only the acting admin's own row, so two admins retiring themselves at the same moment held
disjoint rows, both counted two active admins, and both committed — leaving **zero**, with no account
able to reach this route to undo it. Locking every admin row instead would be an unbounded lock set
and still would not cover the row a concurrent `DELETE /users/{user_id}` is removing.

With the lock taken before any row lock, the second such transaction reads the count after the first
has committed and gets the 409 that already existed; a three-way race ends with one admin standing,
and three admins whose removals together cover all three — one of them deleting another while the
two that would be left retire themselves, so the lanes are issued by *different* admins — end with
two successes, one coded refusal (**409**, or **403** once the losing lane's own actor has been
demoted) and one admin standing.
`delete_user` and `update_user` share the one key, so they serialize against each other too. A
request that cannot retire an admin — a rename, or `active: true` — takes nothing extra, because the
decision is read from the payload before anything is locked. SQLite needs nothing here either. The
success contract, the response shape and the 409's message are all unchanged.

#### `POST /api/v1/users` is refused when its credential dies while it waits for a duplicate

Production sessions do not autoflush, so the new account's `INSERT` used to reach the server for the
first time inside `commit()` — *after* the last credential-expiry read. Another transaction holding
an **uncommitted** insert of the same username is invisible to the duplicate lookup, so the handler
proceeded and that first arrival waited on the unique index; a bearer `exp` or a session expiry that
passed during the wait was therefore never seen, and the account was created on a dead credential.
The pending rows are now flushed **before** the expiry check, so the wait happens first and the
request is refused with the usual **401** and stores nothing.

If the other transaction commits its own row, the username really is taken and the flush fails on
the unique index: that is now the same **409 `A user with that username already exists`** the
pre-flush lookup gives, where before it escaped `commit()` as an uncaught 500 with no envelope.
Every other response this route can give — `422`, `403`, `404`, the 409 from the lookup itself — is
decided before the flush and is unchanged.

#### A change-password refused by the recheck no longer spends a login attempt

`POST /api/v1/platform/auth/change-password` charges the per-client login budget (5 failed attempts
per 60s, shared with `POST /api/v1/platform/auth/login`) for a **wrong current password — 400 — only**.
Every `401` raised by `apply_password_change` — that is, every 401 raised after the reservation is
taken — comes from a recheck of the credential the request already authenticated with: the session
was revoked or expired, the acting account was deleted or deactivated, the stored password moved
between authentication and the row read, or the password compare-and-swap lost to an admin reset.
(The 401s raised *before* the reservation — a missing or invalid bearer token, a missing session
cookie, a logged-out session — are the auth dependency's own and never touch the budget either way.)
None of those is a guess, and none is reachable by trying passwords — `get_current_user`
has already accepted the credential before the reservation is taken — so charging them let a
concurrent reset or logout storm spend the budget of everyone behind one NAT, proxy or office
address and lock them all out of signing in. Those refusals now refund their reservation. The `429`
after five wrong current passwords is unchanged, and `POST /api/v1/platform/auth/login` is untouched:
a login that loses the same race is still a failed login and still spends its slot.

#### A double-submitted change-password is a 401, not a charged 400

`apply_password_change` reads the account row (`FOR UPDATE` on PostgreSQL) and then verifies the
typed current password against it. Between the auth dependency accepting the credential and that
read, the stored password can move: a double-submitted form, a second tab, or an admin reset commits
a new hash first. The loser's typed password *was* correct when it authenticated, but it is compared
against the hash the winner wrote, so the route answered **400 `Current password is incorrect`** —
and the 400 is the one status this route charges, so **five double-submits from one address locked
that address out of signing in** for the rest of the 60s window, everyone behind that NAT or proxy
included.

The stored hash is now compared against the revision the credential authenticated with — the same
comparison the pre-commit recheck makes, made here because it has to be decided *before* bcrypt —
and a request whose row has moved is refused with the recheck's own **401 `Invalid session`** (or
`Invalid token` for the legacy bearer route), which refunds its reservation. No lock is taken and no
bcrypt runs for that check: it is a digest compare against the hash already in hand.

A genuinely wrong current password against an **unchanged** stored password is unaffected: five such
attempts still answer **400** and are still charged, and the **sixth** is the **429** — including
when the acting session was revoked in the meantime, because the revocation does not move the
password column.

Which *timing* of the rotation is caught where differs by engine, and only one timing changed. A
rotation that committed **before** the row read was a charged **400 on both engines** — PostgreSQL's
`FOR UPDATE` made the loser read the new hash, and on SQLite that lock-free `SELECT` read it too —
and that is the timing the early digest compare above now refuses, as an unbilled 401. A rotation
that committed **after** the row read is unchanged: on SQLite it is still caught later, by the
pre-commit credential recheck or by the conditional `UPDATE`'s own `password_hash` predicate, and on
PostgreSQL it cannot happen at all, because the row lock the read takes holds until this request
commits, so a competing rotation waits rather than committing inside the window.

#### The legacy change-password route now spends the same budget

`POST /api/v1/auth/change-password` took **no** rate-limit reservation at all, while
`POST /api/v1/platform/auth/change-password` took one — so the limit the platform route enforces
could simply be stepped around. Both routes are reachable with a session cookie (`get_current_user`
accepts a cookie as well as a bearer token), so the very same session the platform route had just
answered `429` to could keep guessing its current password through the legacy path, 400 after 400,
and could still commit a real password change while the platform route stayed throttled. The 401
refund described above could never reach it either, because there was nothing to refund.

Both routes now share one helper, `password_change_budget`, exactly as they already shared
`apply_password_change`: it reserves the slot before the write, answers `429` when the reservation is
refused, charges a slot for a `400` and nothing else, and releases in a `finally`. So on the legacy
route five wrong current passwords answer **400** and the sixth answers
**`429 Too many attempts — try again in a minute`**, in the legacy route's own `{data, meta, error}`
envelope; exhausting either change-password route — or either login — answers `429` on the other; and
a `401` or a success on the legacy route still spends nothing. Nothing else about the legacy route
changes: the request body, the `Envelope[MeOut]` success payload, the 400, the 401s, the session
revocation and the audit entry are all as they were, and the platform route's behaviour is unchanged.

#### Long usernames can be audited

`UserCreate.username` allows 120 characters, and the `/users` writes record the acting account's
username as `audit_logs.actor` and `"user:" + username` as `audit_logs.resource`. Those columns were
`varchar(80)` and `varchar(120)`, so on PostgreSQL a username of 116 characters or more overflowed
the resource with a `StringDataRightTruncation` — a `DataError`, not an `IntegrityError`, so no
handler classified it and `POST /api/v1/users` answered a bare **500**. (SQLite does not enforce
`VARCHAR` lengths, so it answered 200 throughout.)

The columns are now `varchar(120)` and `varchar(125)` — exactly the username and `"user:"` plus the
username — widened on an existing database by migration `0006_audit_log_widths`. Widening a
`varchar` is a catalogue-only change: no rewrite, no revalidation, every stored value untouched. Its
**downgrade refuses** rather than truncating: if any stored `actor` is longer than 80 characters or
any `resource` longer than 120, it names every breach and alters nothing. It takes
`LOCK TABLE audit_logs IN ACCESS EXCLUSIVE MODE` before either length scan and holds it through both
ALTERs, because narrowing without a `USING` clause silently discards excess **trailing spaces** — so
a row inserted between an unlocked scan and the ALTER would be shortened with no error. The ALTERs
take that lock anyway; only the moment it is acquired moves. `UserCreate.username` stays at 120; no
request shape, response shape or status changes.

#### A session whose account is deleted mid-request answers 401, not 500

Every cookie-authenticated request stamps `auth_sessions.last_used_at` between the session lookup and
the route body. `DELETE /api/v1/users/{user_id}` removes the account's session rows in the same
transaction as the account itself, so a request belonging to that account could find its own row gone
and the stamp matched no rows at all — which escaped as a **500**, and as a bare
`Internal Server Error` with **no `{data, meta, error}` envelope** on the legacy `/api/v1` routes;
under the platform prefix, which has its own handler, the same failure was a 500 *in* the envelope
(`INTERNAL_ERROR`). It is now the same **401 `Invalid session`** the session lookup
itself returns when the row is already gone, in the envelope. Only that one condition is converted;
any other database error still surfaces as the platform prefix's `500 INTERNAL_ERROR`, because a
transient fault is not a dead session.

#### Reviews queue (W5) — `GET /api/v1/platform/reviews`

The one cross-project delivery read: every other delivery read is scoped under
`/projects/{project_id}`, so this one sits at the platform root.

| Method | Path | Who | Returns |
|---|---|---|---|
| `GET` | `/api/v1/platform/reviews` | `projects:read` | `{items, total, summary, submitters, submitters_total}` where each item is `{task, project {id, slug, name}, waiting_since}`. Query: `project_id`, `assignee_user_id`, `submitted_by_user_id`, `limit` (1–100, default 50), `offset`. |

- **Only work the caller could actually accept is returned.** Acceptance needs `admin` or
  `manager` authority on the owning project, so a `viewer` — and a manager with no manager-kind
  membership — gets `{"items": [], "total": 0}`. A queue listing items the caller cannot act on
  would be a disclosure channel.
- A `project_id` the caller lacks manager authority on yields an **empty list**, never a 404 that
  would confirm the project exists — byte-identical to a `project_id` that does not exist.
- `task` is the same shape the project task list returns, including `assignee`, `submitted_by`
  and `milestone`.
- `waiting_since` is `delivery_tasks.submitted_at`: the same column, named for the screen. No new
  source.
- Ordering is `submitted_at ASC, id ASC` — oldest waiting first, total-ordered.
- Every id filter is bounded to the 32-bit id range; outside it is a **422**, because no row can
  carry that id. An **unknown or unauthorized** id inside the range yields an **empty list** — never
  a 404 and never a different shape.
- **`summary`** aggregates the same filtered, authorized set as `total`, so it is **independent of
  `limit` and `offset`**: `{total_weight, project_count, self_submitted_count, reopened_count,
  median_wait_seconds, oldest_submitted_at, age_buckets}`. `reopened_count` counts rows with
  `reopen_count > 0`. `median_wait_seconds` is `null` on an empty set and, with an even count, the
  **mean of the two middle values rounded down**. `age_buckets` is
  `[{key, min_seconds, max_seconds, count}]` for `under_1d`, `1d_to_3d`, `3d_to_7d` and `over_7d`,
  with the lower bound **inclusive**, the upper bound **exclusive**, and the last `max_seconds`
  `null`. All ages derive from one request-time `now`, so the median, the oldest row and the
  buckets always agree with each other.
- **`submitters`** is who has work waiting: the distinct submitters in the authorized set under the
  `project_id` and `assignee_user_id` filters but **ignoring `submitted_by_user_id`** — a picker
  narrowed by its own value could only ever offer the value already chosen. Each is
  `{user_id, username, display_name, count}`, ordered by `count` descending then `user_id`, capped
  at 50, with `submitters_total` carrying the uncapped distinct count.
- Neither `summary` nor `submitters` ever counts a row from a project the caller cannot review:
  they run through the same authority predicate as `items` and `total`.
- Codes: 200, 401, 404 (denied area), 422 (bad query, including an id outside the 32-bit range).
  No new error code.

#### One change to `GET /api/v1/platform/home` (W5)

Each `attendance_followup` item in `needs_attention` also carries **`person_display_name`**
(`people.display_name`) and **`person_slug`** (`people.slug`). Home was showing `Person #3` and a
raw record id. This discloses nothing new: every role with `home: read` — `admin`, `manager`,
`viewer` — also has `people: read`, so all three can already read both columns for every person
from `GET /api/v1/platform/people`. Nothing else on the item is widened, and `users_total` keeps
its existing `administration` null-gate.

### Viper ingest (write API)
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/viper/attendance` | Viper | Idempotent upsert of attendance (keyed on person + date); the status is derived server-side. |
| `POST` | `/viper/report` | Viper | Idempotent upsert of a daily report (keyed on person + date). |
| `POST` | `/viper/goal` | Viper | Idempotent upsert of a goal (keyed on `slug`); `progress_log` is appended. |
| `POST` | `/viper/project-condition` | Viper | Idempotent upsert of a topic's condition (keyed on `topic_id`). |
| `POST` | `/viper/evaluation` | Viper | Idempotent upsert of a weekly WHAT/HOW/WHY evaluation (keyed on person + `period_start` + `period_end`); re-posting the same period overwrites the row. |
| `POST` | `/viper/feedback` | Viper | Insert a feedback note (`note`, optional `source`, `grade_adjustment` ∈ `{-1,0,+1}`); the latest in-window note overrides a person's composite band. |

### Google Sheets
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/sheets/sync/attendance` | Admin | Push attendance to the configured HR sheet; returns the sync run status. |
| `GET` | `/google-sheet/preview?sample_rows=` | Admin | Spreadsheet/tab metadata + sample rows to verify the wiring. |
| `POST` | `/google-sheet/import` | Admin | Import rows from tabs with recognizable headers; returns imported/skipped counts. |

## Attendance auto-sync (from the HR sheet)

The Viper/openclaw agent already writes check-in/out + status into the HR Department sheet's
**`Sigma Attendnace`** tab (wide layout: col A = Date; each person occupies a 3-column block
Arrival/Out/Status from column B; names on row 2; data from row 4). The dashboard **pulls** it —
the agent does **not** double-write to the API.

- **Schedule:** every **`SIGMA_SHEET_SYNC_INTERVAL_MINUTES`** (default 10, floored at 1 min;
  toggle with `SIGMA_SHEET_SYNC_ENABLED`). The import also runs immediately on startup, so the
  History view tracks the sheet within minutes. Out-times (~03:00) appear once the sheet has them.
- **Classification:** the sheet's **Status** column is authoritative — its five values map
  straight through (On time → `on_time`, Late → `late`, 15+ Late → `late_15`, No Show →
  `no_show`, Absent → `absent`); the **Arrival time** only sets the minutes-late detail. If the
  Status cell is blank, the status is derived from arrival vs the 18:00 shift (15-min grace:
  on time → `on_time`, within grace → `late`, beyond → `late_15`). There are no charges.
  Re-syncing never overwrites the admin-set **chase state** or notes.
- **Manual trigger:** `POST /api/v1/attendance/import-sheet` runs the same job on demand.
- **Config:** needs `SIGMA_GOOGLE_CREDENTIALS_PATH`, the sheet shared with the service account,
  and `SIGMA_GOOGLE_SHEET_ID` (set explicitly when several sheets share the name "HR Department").
- The older header-based `/google-sheet/import` is a separate generic importer for long-format tabs.

## Errors

| Status | `error.code` | When |
|---|---|---|
| `401` | `HTTP_ERROR` | Missing/invalid admin bearer token or `X-Viper-Token`. |
| `403` | `HTTP_ERROR` | Valid token, wrong subject. |
| `404` | `HTTP_ERROR` | Resource not found (e.g. unknown attendance `record_id`). |
| `422` | `VALIDATION_ERROR` | Request/query validation failed; field errors in `error.details.errors`. |
| `400` | `HTTP_ERROR` | Google Sheet could not be read/imported. |

Each entry in `error.details.errors` carries exactly `type`, `loc` and `msg`. The submitted
value is deliberately **not** included (pydantic's `input`/`ctx` are stripped), so a malformed
login never reflects a password back to the caller.

Changing your own password (`POST /auth/change-password`) or an admin reset
(`POST /users/{user_id}/reset-password`) revokes **every** session of that user in the same
transaction — the caller's own session included on a self-change — so each one must sign in again.

Login rate limit: 5 **failed** attempts per client per 60s; the 6th is `429` (valid credentials
included, until the window passes). Successful logins never spend the budget.

That is **one** budget per client, not one per route: `POST /auth/login`,
`POST /platform/auth/login`, `POST /auth/change-password` and
`POST /platform/auth/change-password` all draw on it, so exhausting any one of them answers `429` on
all four until the window passes. On either change-password route only a **wrong current password**
(`400`) spends a slot — a success and every `401` refund theirs — and the `429` comes back in that
route's usual envelope.
