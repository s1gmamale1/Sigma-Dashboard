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
own read endpoints. `evaluation.updated_at` and `feedback.created_at` are **naive-UTC** (no `Z`).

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
| `X-Viper-Token` | request | Never authenticates a platform route — the allowlist confines it to `/api/v1/viper/*`. A request presenting only this header is **401**. |

`ETag`, `Idempotency-Replayed`, `Retry-After` and `X-Sigma-Auth-State` are listed in
`Access-Control-Expose-Headers`, so browser JS can read them.

**When a create is retried, send the same `Idempotency-Key`.** When an update is retried, send
the key *and* the original `If-Match`: the key is resolved **first**, so a retry of a request
that already succeeded replays its stored 200 rather than failing the now-stale `If-Match`.

#### Reads

| Method | Path | Who | Returns |
|---|---|---|---|
| `GET` | `/` | `projects:read` | `{items, total}`. Admin sees every project; everyone else sees their memberships, and a non-member gets an empty list. Query: `status`, `limit` (1–100, default 50), `offset`. |
| `GET` | `/{project_id}` | authority ≠ none | The project plus `my_authority`, `repo_link` and `counts {milestones, tasks, committed_tasks, members}`. Carries `ETag`. |
| `GET` | `/{project_id}/members` | authority ≠ none | `{items, total}` — each with `user_id`, `username`, `display_name`, `account_role`, `kind`, `version`. |
| `GET` | `/{project_id}/milestones` | authority ≠ none | `{items, total}`, ordered by `sort_order` then `id`. |
| `GET` | `/{project_id}/tasks` | authority ≠ none | `{items, total}`. Query: `milestone_id`, `status`, `assignee_user_id`, `committed`, `limit`, `offset`. |
| `GET` | `/{project_id}/tasks/{task_id}` | authority ≠ none | One task. Carries `ETag`. |
| `GET` | `/{project_id}/progress` | authority ≠ none | The derived progress payload below. |
| `GET` | `/{project_id}/activity` | authority ≠ none | `{items, total}` of scope and reopen events, newest first. Query: `kind`, `limit`, `offset`. Never truncated by a baseline. |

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

There is **no** task `DELETE`: a task leaves the picture by being uncommitted, which is recorded
as a scope event, not by vanishing.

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
| `409` | `SLUG_TAKEN`, `ALREADY_MEMBER`, `LAST_MANAGER`, `MEMBER_HAS_TASKS`, `MILESTONE_TITLE_TAKEN`, `MILESTONE_NOT_EMPTY`, `ASSIGNEE_NOT_MEMBER`, `INVALID_TRANSITION`, `WEIGHT_IMMUTABLE`, `SCOPE_UNCHANGED`, `CANNOT_UNCOMMIT_ACCEPTED`, `BASELINE_UNCHANGED`, `SELF_ACCEPTANCE_FORBIDDEN`, `TASK_NOT_IN_REVIEW`, `PROJECT_ALREADY_LINKED`, `REPO_ALREADY_LINKED`, `IDEMPOTENCY_KEY_REUSED`, `IDEMPOTENCY_IN_PROGRESS`, `USER_HAS_DELIVERY_HISTORY` |
| `412` | `VERSION_CONFLICT` (with `details.current_version`) |
| `422` | `FIELD_NOT_PERMITTED`, `MEMBER_ROLE_NOT_ELIGIBLE`, `WEIGHT_INVALID`, plus the usual `VALIDATION_ERROR` |
| `503` | `WRITE_CONFLICT_RETRY` (with `Retry-After: 1`) |

**401, 403 and 404 keep the generic `HTTP_ERROR`**, deliberately: an unauthorized response must
not reveal anything through its code either. Only refusals about an object the actor can already
read carry a specific code — which is why `SELF_ACCEPTANCE_FORBIDDEN` and `FIELD_NOT_PERMITTED`
are the only two that diverge from the generic 404.

A **503 `WRITE_CONFLICT_RETRY`** is not a conflict with the request: it means the project write
lock was contended past three whole-transaction retries. Retry it, after `Retry-After` seconds.

#### One change to a legacy endpoint

`DELETE /api/v1/users/{user_id}` gains one refusal: **409 `USER_HAS_DELIVERY_HISTORY`** when the
account is named by any delivery history column (it created a project, is assigned a task,
submitted or accepted one, reserved a repo link, created a scope baseline, or appears as a
scope-event actor). Disable the account instead (`PATCH active=false`). It also refuses with
**409 `LAST_MANAGER`** when deleting it would leave a project without a manager. The success
contract and response shape are unchanged.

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
