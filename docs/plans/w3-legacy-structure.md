# W3 Core — legacy structure, authorization, and GoalLog retries

Date: 2026-12-27. Baseline: `072753e` (Wave 2).

## Product truth and boundaries

| Label | Meaning in this document |
| --- | --- |
| **Built** | Code present and verified in this checkout on `wave3`; local SQLite/PG17 tests are evidence, not deployment proof. |
| **Mocked** | Synthetic fixtures or external-service substitutes in tests; no live integration or production-data claim. |
| **Spec-only** | Architecture or future/held scope; not an available API or owner decision. |

**Built:**
- Single server-side `role -> area` capability map (`PLATFORM_AREAS`, `areas_for_role`, `can_access_area`, `require_area`) in `backend/app/permissions.py`.
- Platform identity `areas` payload in `POST /api/v1/platform/auth/login` and `GET /api/v1/platform/auth/session` (`backend/app/platform/routes.py`).
- Eight unconditional W3 Core read endpoints in `backend/app/platform/read_routes.py` (mounted in `backend/app/main.py`).
- `FOR UPDATE`-serialized idempotent `GoalLog` resend deduplication in `upsert_goal` (`backend/app/services.py`).
- W2 auth/Viper carry-forwards: password-hash-bound legacy bearer JWTs (`pwd_fp`), `User` `with_for_update()` lock order in `change_password` / `reset_user_password`, immediate 401 on wrong nonblank `X-Viper-Token` in `require_edit_or_viper`, and the Decision 2 overnight shift timestamp note in `docs/plans/w2-legacy-data.md`.

**Mocked:** tests use synthetic rows and disposable SQLite/PG17 databases. The shared Viper fixture substitutes external sheet fetches. No mock W3 API is presented as live product.

**Spec-only / HELD:** all Decision 5 and 6 gated surfaces listed below, plus production deployment, real-data migration, and legacy cutover (ADR 0004).

Authority: [W3 scope in ROADMAP](../../ROADMAP.md#w3--legacy-structure),
[ADR 0003](../adr/0003-server-side-sessions-csrf-cookie-auth.md), and
[ADR 0004](../adr/0004-legacy-untouched-until-cutover.md). Decisions 5 and 6
remain owner gates; this document does not resolve them.

## One server-side role-to-area map

**Built:** `backend/app/permissions.py` exports `PLATFORM_AREAS = ("home", "team", "performance", "people", "administration")`, `areas_for_role(role)`, `can_access_area(role, area, *, write=False)`, and FastAPI dependency `require_area(area, *, write=False)`.

| Role | `home` | `team` | `performance` | `people` | `administration` |
| --- | --- | --- | --- | --- | --- |
| `admin` | read (`write: false`) | read, write | read, write | read, write | read, write |
| `manager` | read (`write: false`) | read, write | read, write | read, write | none |
| `viewer` | read (`write: false`) | read (`write: false`) | read (`write: false`) | read (`write: false`) | none |
| unknown | none | none | none | none | none |

- Both `POST /api/v1/platform/auth/login` and `GET /api/v1/platform/auth/session` return `"areas": areas_for_role(user.role)` alongside legacy `"permissions"` inside `data`, so navigation and API guards share one server-side source of truth.
- Per ADR 0003, `require_area` raises generic **HTTP 404** (`{"detail": "Not found"}` in the `{data, meta, error}` envelope — never 403) when an authenticated caller lacks access to an area or object.
- Authentication failures remain 401; the `must_change_password` gate remains enforced via `require_view`; platform endpoints never accept `X-Viper-Token`.
- Home aggregation gates admin-only metrics (`users_total` is returned as `null` when `can_access_area(user.role, "administration")` is false).

## Unconditional W3 Core read APIs

**Built:** all eight routes live under `GET /api/v1/platform` in `backend/app/platform/read_routes.py`, use the exact `{data, meta, error}` envelope, require platform session/bearer auth (`require_area(...)`), and return only real database rows/counts (zero invented data):

| Route | Area / capability | Query params & contract |
| --- | --- | --- |
| `GET /api/v1/platform/home` | `home` / read | `{ role, areas, summary: { active_people, pending_attendance_followups, recent_reports_7d, users_total }, needs_attention }` (`users_total` is `null` for non-admin) |
| `GET /api/v1/platform/performance` | `performance` / read | `?person_id=<int>&days=<1..365, default 30>` → `{ items: [{ person_id, slug, display_name, active, evaluation_count, latest_rating, feedback_count }], totals: { people_count, evaluation_count, feedback_count } }` |
| `GET /api/v1/platform/performance/{person_id}` | `performance` / read | Single person summary + real `evaluations` and `feedback` lists; 404 if missing |
| `GET /api/v1/platform/people` | `people` / read | `?active_only=<bool, default false>` → `{ items: [{ id, slug, display_name, active, sort_order, created_at }], total }` |
| `GET /api/v1/platform/people/{person_id}` | `people` / read | Single person profile + real `activity_counts` (`evaluations`, `feedback`, `reports`, `attendance`); 404 if missing |
| `GET /api/v1/platform/administration/overview` | `administration` / read (admin only; 404 otherwise) | `{ users_total, active_users, admins_count, active_sessions_count, role_area_map }` |
| `GET /api/v1/platform/administration/users` | `administration` / read (admin only; 404 otherwise) | `{ items: [{ id, username, display_name, role, active, must_change_password, created_at, last_login_at }], total }` |
| `GET /api/v1/platform/administration/users/{user_id}` | `administration` / read (admin only; 404 otherwise or if missing) | Single safe user record matching the `users` list shape |

No read triggers a sync, mutates state, or exposes held Decision 5/6 panels. Sheet-sync scheduling belongs to Donatello's DB-backed job lane.

## Idempotent GoalLog append contract

**Built:** `upsert_goal` is the only `GoalLog` insertion path in `backend/app/services.py` (called by `POST /api/v1/viper/goal` and service callers).

1. Acquire a row lock on the parent `Goal` via `select(Goal).where(Goal.slug == payload.slug).with_for_update()` before reading `goal_logs` or inserting, so concurrent `progress_log`-only resends on the same existing goal serialize on PostgreSQL.
2. Normalize `progress_log` by splitting on whitespace and joining with a single space. Blank or whitespace-only bodies append nothing while still updating other goal fields normally.
3. Compare the normalized body against existing normalized `GoalLog.body` rows for that goal. Matching bodies append nothing (1 → 1 → 2 → 2 across retry/new/retry) and preserve historical rows untouched.
4. Flush inside `upsert_goal` and leave commit/rollback to the caller.

Evidence: `backend/tests/test_goallog_idempotency.py` verifies sequential resends, whitespace normalization, blank bodies, per-goal isolation, `FOR UPDATE` lock order, and two-thread concurrent resends against live ephemeral PostgreSQL 17. Platform `If-Match` / `Idempotency-Key` write contracts remain W4 scope under ADR 0003.

## Decision 5 and 6 surfaces — HELD

Every row below is **Spec-only / HELD — do not build yet**.

| Surface | Gate | Boundary |
| --- | --- | --- |
| HQ, including read-only carry-forward | Decision 5 | No W3 HQ route or page work before Leo's keep/drop decision. Control actions remain outside authorization. |
| Ask Viper dock restyle | Decision 5 | No dock restyle or new integration. If retained later, admin/manager access and the read-only gateway default remain constraints. |
| Goals UI | Decision 5 | No Goals page or navigation activation. The `GoalLog` resend repair is backend correctness work, not a UI keep decision. |
| Legacy project topics | Decisions 5 and 6 | No topics view, import, migration, or assumed conversion into W4 delivery projects. Import/keep/drop needs Leo's decision. |

## Legacy isolation

Per ADR 0004, the deployed legacy app on `:8001`, `frontend/`, and legacy production database stay untouched through W1–W8. Local SQLite and ephemeral PG17 test results do not constitute live `:8001` verification or deployment approval.
