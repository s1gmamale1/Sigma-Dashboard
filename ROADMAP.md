# Sigma Dashboard — Rebuild Roadmap

**Purpose.** One ordered, reviewable plan for rebuilding the Sigma Dashboard as a single internal
app (legacy night-shift operations + the GitHub-connected delivery platform) with a full redesign.
Each wave below is a contract: goal, deliverables, scope, evidence, risks, and a testable
definition of done. This file is the phase plan; [WISHLIST.md](WISHLIST.md) is the append-only
capture inbox; [docs/adr/](docs/adr/) holds the architecture decisions this plan depends on.

**Status: W1, W2, W3, W4 and W5 Built and merged (W5 = PR #21, squash `a74c770`) · W6 is in progress (build): the schema, migration and storage module are Built on Donatello's lane and the Documents API is Built on Leonardo's; the Documents tab (Michelangelo) and the QA gate (Raphael) are still Spec-only, and three `[Proposed]` owner decisions (D1, D5, D6) are built against their defaults pending sign-off; W7 and later remain Spec-only.**

## Product-truth legend

| Label | Meaning |
|---|---|
| **Built** | Real, working code or output that exists in this repo and was run or inspected. |
| **Mocked** | A stand-in — fake data, stub, static comp, placeholder — not the real thing. |
| **Spec-only** | Described or planned. No implementation. |

Everything in this file is **Spec-only** unless a later wave's merged PR says otherwise. The Nov 17
2026 platform docs describe code that exists only in a private local workspace and was never
committed here (`docs/platform/STATUS.md:7-8`); for this repo it counts as Spec-only.

**Plan Page (authoritative wave table):** the squad's private Plan Page, linked from the W0 PR
(#10). Its URL is kept out of this public file under rule 5.

## Evidence paths used in this file

Citations of the form `path:line` point at:

- Legacy code and docs — this repo's `main` at `108b38f` (byte-identical to the files cited).
  `WISHLIST.md:N` lines refer to the legacy wishlist as it stood at `108b38f`; Wave 0 only appends
  below it, so those line numbers stay valid.
- `docs/platform/*.md` — the Nov 17 2026 platform docs on branch `docs/platform-status-2026-11-17`
  (`16b9b7f`). They are not on `main`.

Every `path:line` below was read or grepped before being written down. New files are marked
**new, proposed path** — nothing is created by this document.

## Rules

1. **One wave unlocked at a time.** Work on W(n+1) does not start until W(n) is merged and wrapped
   up. Opening a later wave's files early is out of scope, not a head start.
2. **Design direction B (full Tuff Designs redesign) is the default W1 target** (Leo, Dec 25
   2026: "execute", full redesign). Leo sees A and B at the W0 PR; if he overrides to A, W1 swaps
   tokens. W1 does not wait for the pick. Hard stops that still need Leo: deploy, data migration
   against real legacy data, releases/tags, anything paid.
3. **WISHLIST.md is append-only** and owned by Donatello. Items are promoted into a wave here; they
   are never edited away there.
4. **Migrations, releases and deploys stop for Leo.** No migration runs against real data, no
   cutover, and no deployment happens without an explicit owner go-ahead for that exact action.
5. **This repo is public: synthetic data only.** No secrets, no live IDs, no App IDs, no real
   attendance rows, no member names in commits, docs or fixtures. Secrets are referred to by name.
6. **One PR per wave**, with `docs/plans/<wave>.md` written before code (new, proposed path).
   Authors ping Raphael with the tip SHA for medium/major work.
7. **Ship gate per wave:** Raphael light gate → sigma-check (fresh reviewer, max 3 rounds, CI green
   on head once W1 adds CI, reported as SKIP before that and never claimed green, no unresolved
   Critical/Important, secret scan clean, not behind `main`) → squash-merge
   → keep the remote wave branch → wrap-up.
8. **Disjoint lanes.** Leonardo owns APIs/auth/data contracts, Donatello systems/schemas/jobs/CI,
   Michelangelo frontend/UX, Raphael the gate and all verdicts. No cross-lane edits.
9. **UI waves verify at 1440 + 390 px**, light and dark, keyboard paths, reduced motion, and a
   rendered-DOM contrast probe.

## Wave 0 (this PR) — plan lock and design proof

Status: in progress · docs only · no code, CI or config touched.

| Deliverable | Owner | Product-truth |
|---|---|---|
| `ROADMAP.md` (this file) + `docs/adr/0001`–`0005` + `docs/adr/README.md` | Leonardo | Docs (this PR) |
| `WISHLIST.md` seeded, append-only | Donatello | Docs (this PR) |
| `design/mockups/**` — before/after comps for directions A and B | Michelangelo | **Mocked** (static comps) |
| Everything those documents describe | — | **Spec-only** |

Gate for W0: Raphael light gate → sigma-check → squash-merge, keep the `wave0/planning-lock`
branch. Done when ROADMAP + WISHLIST are seeded, the five ADRs are drafted, and the before/after
mock-ups are on the branch. Direction B is the default; Leo may override at review.

---

# W1 — Foundation

**Status: Built and merged**
Nov phase mapping: **P0** (baseline, security fixes, tooling).

### Goal

A small base the rest of the rebuild stands on: one real person signs in end to end against a
PostgreSQL-backed session, inside the new shell, on routable URLs — while the legacy dashboard
keeps serving its current traffic unchanged.

### Deliverables

- `backend/app/platform/` — platform package: session store, CSRF, login rate limit (new, proposed path).
- `backend/app/auth/` — session issue/revoke, cookie handling, dependency tiers (new, proposed path).
- `backend/alembic/` + `alembic.ini` — Alembic baseline covering the legacy schema and the new
  session/job tables (new, proposed path).
- `.github/workflows/ci.yml` — lint, types, tests, build, `alembic upgrade`/`downgrade` on a
  disposable PostgreSQL, OpenAPI drift check, secret scan, synthetic seed (new, proposed path).
- `frontend/src/design/tokens.css`, `frontend/src/app/`, `frontend/src/routes/` — tokens
  (light/dark, contrast fixes), app shell with 4 primary destinations, URL routing, login
  (new, proposed paths).
- `backend/tests/contract/viper/` — Viper contract corpus recorded from the legacy API
  (new, proposed path).
- `docs/plans/w1-foundation.md`, `docs/openapi/platform.json` (new, proposed paths).

### Why now

The repo has **zero CI workflows** and **no migrations**: `init_db()` calls
`Base.metadata.create_all` after two hand-rolled SQLite table rebuilds
(`backend/app/bootstrap.py:84-87`, `:13-45`, `:48-81`), which the legacy wishlist already
flags as high/P1 with a live `no such column` error (`WISHLIST.md:84-85`). Browser auth
is a JWT in `localStorage` with an 8-hour lifetime
(`frontend/src/App.tsx:66-74`, `backend/app/config.py:14`,
`WISHLIST.md:77-78`). Views are not linkable because tabs are React state, not routes
(`frontend/src/App.tsx:125`). Every later wave would otherwise be built on an unversioned
schema, an unverified pipeline, and an auth model we have already decided to retire.

### Scope

1. **Donatello** — add CI with the full gate set, including a secret scan, on a repo that has none
   today; add synthetic seed fixtures only (repo is public).
2. **Donatello** — introduce Alembic and author the baseline from the current models
   (`backend/app/models.py:16-220`), including the constraints that must survive
   (`uq_attendance_person_shift` and the status CHECKs at
   `backend/app/models.py:62-66`), and prove `upgrade`/`downgrade` on disposable
   PostgreSQL. No migration touches real data in W1.
3. **Donatello** — parameterize the engine so PostgreSQL is the platform target; the SQLite-only
   `check_same_thread` branch at `backend/app/db.py:23-26` and the SQLite default URL at
   `backend/app/config.py:11` stay valid for the untouched legacy process.
4. **Leonardo** — server-side session table + issue/revoke, HttpOnly Secure SameSite=Lax cookie,
   CSRF token, and login rate limiting reusing the per-client limiter already on
   `/auth/login` (`backend/app/routes.py:203-208`). Carry existing user ids and bcrypt
   hashes; keep the temp-password gate behavior from
   `backend/app/auth.py:87-114` (see ADR 0003).
5. **Leonardo** — map legacy roles to platform roles explicitly. Legacy has three
   (`backend/app/models.py:13`) with area permissions at
   `backend/app/permissions.py:16-24` feeding `/auth/me`
   (`backend/app/permissions.py:36-38`); `manager` does **not** become project lead
   automatically. Keep `Person` (tracked member) distinct from `User` (login)
   (`backend/app/models.py:16-18`).
6. **Leonardo** — record the Viper contract corpus against the legacy API before anything moves:
   the `/api/v1` prefix (`backend/app/routes.py:104`), the `{data, meta, error}` envelope
   (`backend/app/main.py:116-122`, `docs/API.md:15-29`), the `/viper/*` upsert
   endpoints behind `require_viper` (`backend/app/routes.py:741-817`,
   `backend/app/auth.py:117-132`), and the dual-auth
   `/attendance/import-sheet` (`backend/app/routes.py:893-906`,
   `backend/app/auth.py:135-158`). Define the `X-Viper-Token` allowlist here (ADR 0003).
7. **Michelangelo** — tokens (light/dark with the documented contrast substitutions), the app shell
   with 4 primary destinations, URL routing, and the login screen, in direction B (default; A only if Leo overrides).
8. **Donatello + Leonardo** — reverse proxy so frontend and API share one origin, which the
   SameSite cookie requires. The legacy app already serves SPA and API from one process
   (`backend/app/main.py:162-167`), so the proxy preserves, not changes, that property.
9. **All** — confirm the legacy service still runs untouched: launchd `com.sigma.dashboard` on port
   8001 (`config/com.sigma.dashboard.plist:7`, `:17`).

**Not in W1:** moving production data, rebuilding legacy pages, or changing the legacy app.

### Findings + recommendation

- Keep FastAPI + React rather than adopting a PM suite; the Nov analysis already rejected
  OpenProject, GitHub Projects, Plane, Huly and Planka on licensing/authority grounds
  (`docs/platform/ARCHITECTURE.md:7`). React stays on the legacy major in W1 — see **ADR 0001**.
- PostgreSQL + Alembic for platform, sessions and jobs — see **ADR 0002**.
- Cookie sessions + CSRF replace the localStorage JWT for browsers; `X-Viper-Token` survives only
  on an allowlist — see **ADR 0003**.
- The legacy app is not modified in W1 — see **ADR 0004**.
- The W1 security shape matches what the Nov docs recorded as built-and-accepted locally
  (`docs/platform/STATUS.md:23-24`), which is corroboration of the design, not of any code here.

### Risks

| Risk | Mitigation |
|---|---|
| Alembic baseline silently drifts from the live legacy schema (which was reshaped by hand-rolled rebuilds, `backend/app/bootstrap.py:13-81`). | Generate the baseline from a read-only snapshot of the live DB, not only from models; diff models vs snapshot in CI. |
| Cookie auth fails in the browser because API and app are on different origins. | Same-origin reverse proxy is a W1 deliverable, tested by the signed-in E2E, not deferred. |
| Viper breaks later because its contract was never captured. | Record the corpus in W1, while the legacy API is still the only writer. |
| Secret scanning lands after a secret is already committed to a public repo. | Secret scan is in the first CI workflow; W0/W1 PRs are scanned before merge. |
| Design pick slips and W1 stalls. | Backend and CI tracks (tasks 1–6, 8) are specified so they do not depend on the A/B pick; only the UI track does. |

### Definition of done

- CI on the PR head runs and passes: backend lint + types + tests, frontend lint + types + unit +
  production build, `alembic upgrade head` **and** `downgrade` on a disposable PostgreSQL, OpenAPI
  drift check, secret scan.
- One real sign-in works end to end in a browser: cookie set `HttpOnly; Secure; SameSite=Lax`, no
  token in `localStorage`/`sessionStorage`, CSRF rejection proven for a cross-site write, login
  rate limit proven by test.
- Four primary destinations are reachable by URL; a reload lands on the same view.
- Viper contract tests run green against the recorded corpus.
- `curl` against the legacy service on port 8001 returns the same envelope as before the wave.

---

# W2 — Legacy data and Team

**Status: Built and merged — under revised scope.** The wave shipped the Team surfaces and the
legacy read paths; the legacy *import* and the real-data migration this section describes were not
done and remain open under **Decisions 2 and 9**. Read the wave description below as the original
plan, not as what merged.
Nov phase mapping: none directly (the Nov plan retained SQLite instead of migrating) — effort TBD at
wave plan.

### Goal

Legacy attendance and history live in the new storage with a reconciled, repeatable rehearsal, and
the first redesigned Team pages run on them — with production still served by the legacy app.

### Deliverables

- `backend/migrations/legacy_import/` — snapshot → transform → load scripts (new, proposed path).
- `scripts/reconcile_legacy.py` — row counts, checksums, id/FK/null/status comparison, sampled rows
  (new, proposed path).
- `docs/plans/w2-legacy-data.md` and a rehearsal report with reconciliation output (new, proposed paths).
- Legacy-compatibility API layer serving `/api/v1` from the new storage (new, proposed path under
  `backend/app/legacy/`).
- Team pages: Tonight, attendance history, reports (Michelangelo).
- `people ↔ users` linking table (new, proposed path in the Alembic tree).

### Why now

Everything downstream reads this data, and the transform has a known correctness trap: naive
check-in datetimes from the sheet crash the dashboard import path today
(`WISHLIST.md:199-207`), while the stored columns are tz-aware
(`backend/app/models.py:71-72`) against an 18:00→03:00 shift that crosses midnight
(`backend/app/models.py:51-52`). Rehearsing early is the only way to find these before a
cutover window. Doing Team first also validates the redesign against the densest real screens.

### Scope

1. **Donatello** — take a read-only snapshot of the legacy SQLite file; never write to it.
2. **Donatello** — transform into the new schema via the Alembic baseline: naive check-in/out →
   tz-aware with an explicit shift timezone (`backend/app/config.py:10`), overnight shift
   dates attributed to the correct shift day, legacy report ratings already normalized to 0–100 by
   the historical rebuild (`backend/app/bootstrap.py:48-81`) carried as-is.
3. **Donatello** — reconcile: row counts, checksums, ids/FKs/nulls/status vocabularies
   (`backend/app/models.py:9`), and sampled rows per table. Rehearse early and repeat.
4. **Leonardo** — keep `/api/v1` and the `{data, meta, error}` envelope byte-compatible for Viper
   on the new storage (`backend/app/routes.py:104`,
   `backend/app/main.py:116-122`); run the W1 contract corpus against it.
5. **Leonardo** — preserve the upsert idempotency `/viper/*` guarantees today — keyed on
   (person, shift day) and (person, report date) (`backend/app/routes.py:741-777`), backed by
   the unique constraints at `backend/app/models.py:62-66`, `:83-86`.
6. **Leonardo** — close the single-writer question for imports: the dashboard-import path bypasses
   the attendance import lock today and can collide on `uq_attendance_person_shift`
   (`WISHLIST.md:134-141`). On PostgreSQL this becomes a constraint-aware upsert rather
   than a process-local lock.
7. **Michelangelo** — Team Tonight (roster, chase state; chase vocabulary at
   `backend/app/models.py:10`), attendance history grid, reports.
8. **Raphael** — signed-in E2E for Tonight at 1440 and 390 px, light and dark.

### Findings + recommendation

- **ADR 0002** records the open sub-decision this wave turns on: consolidate legacy attendance into
  PostgreSQL (recommended) versus retain SQLite behind an authenticated adapter, which is what the
  Nov plan specified (`docs/platform/ARCHITECTURE.md:12`). W2 cannot be planned in detail until Leo
  picks; the deliverables above assume consolidation and shrink to an adapter boundary if not.
- **ADR 0004** keeps the legacy app serving production throughout this wave.
- Legacy history is preserved, not rewritten, either way (`docs/platform/ARCHITECTURE.md:13`).

### Risks

| Risk | Mitigation |
|---|---|
| Timezone transform corrupts overnight shift attribution. | Shift-day attribution is asserted per row in the reconciliation, with sampled overnight cases as fixtures. |
| Naive-datetime rows from the legacy import path land malformed. | Localize naive values explicitly in the transform; the known bug (`WISHLIST.md:199-207`) becomes a transform test case. |
| Viper breaks on a changed response shape. | Contract corpus from W1 is the merge gate for this wave. |
| Rehearsal is treated as the migration. | Rehearsal runs on a copy; the real migration is W9 and stops for Leo. |
| No access to a legacy DB copy to rehearse against. | Open decision 9 for Leo; without it W2 is blocked, and that is stated rather than worked around with synthetic data. |

### Definition of done

- A rehearsal run reconciles: counts, checksums, ids/FKs/nulls/statuses and sampled rows match the
  snapshot, with the report committed (synthetic or redacted; no real attendance rows in the repo).
- The rehearsal is repeatable: a second run from a fresh snapshot produces the same reconciliation.
- Viper contract tests pass against the new storage.
- Signed-in E2E for Team Tonight passes desktop and mobile, light and dark.
- The legacy app on port 8001 is still unmodified and still serving.

---

# W3 — Rest of legacy in new structure

**Status: Built and merged**
Nov phase mapping: none directly — effort TBD at wave plan.

### Goal

Every kept legacy feature — Home, Performance, Goals, People, Administration, Ask Viper — works
inside the new information architecture, with role-aware navigation, so nothing is left behind on
the old shell.

### Deliverables

- Read APIs for Home, Performance, Goals, People under the new structure (new, proposed paths under
  `backend/app/legacy/` and `backend/app/platform/`).
- Permission checks per destination, driven by one server-side role→area map (new, proposed path
  replacing `backend/app/permissions.py`).
- Sheet-sync jobs on the DB-backed job table (Donatello, new, proposed path `backend/app/jobs/`).
- Pages: Home, Performance, Goals, People, Administration, restyled Ask Viper dock (Michelangelo).
- `docs/plans/w3-legacy-structure.md` (new, proposed path).

### Why now

After W2 the data is in place but most of the product is still only reachable through the legacy
tab shell. Holding this wave would leave two front doors to the same data, which is exactly the
hybrid shell the plan rules out. The sheet importer also needs to become a real job: today it is an
`asyncio` loop inside the web process with exponential backoff on consecutive failures
(`backend/app/main.py:36-57`, started in the lifespan at `:99-104`).

### Scope

1. **Leonardo** — read APIs for the remaining legacy surfaces, preserving envelope and semantics
   (`backend/app/main.py:116-122`).
2. **Leonardo** — one authorization layer for all of them. Legacy enforces three dependency tiers
   (`backend/app/auth.py:95-114`) over seven guardable areas
   (`backend/app/permissions.py:16-24`); the new map must cover every area and be the
   single source for nav gating, as `/auth/me` already is
   (`backend/app/permissions.py:36-38`).
3. **Leonardo** — make goal log appends idempotent; duplicate `GoalLog` rows on resend are a known
   defect (`WISHLIST.md:65-66`) against the append-only relationship at
   `backend/app/models.py:129-139`.
4. **Donatello** — move HR sheet sync to the job table with leases, retries and de-duplication,
   replacing the in-process loop; keep the existing run record shape
   (`backend/app/models.py:199-208`) and the `/sheets/sync/attendance` contract
   (`backend/app/routes.py:820-839`).
5. **Michelangelo** — Home (role-aware "what needs me"), Performance, Goals, People profiles,
   Administration, and the Ask Viper dock restyle. Ask Viper stays admin/manager only and stays
   pointed at the read-only gateway agent by default
   (`backend/app/config.py:31-35`).
6. **Leonardo** — carry HQ forward read-only. Its write actions must stay refused pending Leo's
   sign-off (`WISHLIST.md:150-154`); no control path is wired in this wave.
7. **Raphael** — verify role-aware navigation per role, including that a viewer sees no write
   affordance and gets a generic not-found rather than a 403 on unauthorized objects
   (`docs/platform/ARCHITECTURE.md:26`).

### Findings + recommendation

- Keeping, dropping or restyling HQ, Ask Viper, Goals and the legacy topics view is **open decision
  5 for Leo**; the legacy project-topics import is **decision 6**. W3 builds only what Leo keeps,
  so the scope above is an upper bound.
- **ADR 0003** governs the permission model and the generic-not-found rule.
- **ADR 0004** still applies: the legacy app is untouched and the new structure runs beside it.

### Risks

| Risk | Mitigation |
|---|---|
| Permission drift between nav gating and API enforcement. | One server-side map feeds both; a test asserts every route's required area and every nav item's gate come from it. |
| Moving the sheet importer out of the web process changes import timing or loses runs. | Job table keeps the existing run records and status vocabulary; a replay test compares a job-run import against the loop's behavior. |
| HQ write actions get wired "while we are in there". | Explicitly out of scope; gate checks for any enabled control path. |
| Leo drops features late, wasting built work. | Decisions 5 and 6 are requested before this wave is unlocked. |

### Definition of done

- Every legacy feature Leo kept is reachable and working in the new structure, each on its own URL.
- Role-aware nav verified per role against the server-side map, with unauthorized objects returning
  generic not-found.
- Sheet sync runs as a job with lease, retry and de-dup proven by test; a duplicate goal-log resend
  creates one row.
- HQ control actions still refuse, by test.

---

# W4 — Delivery core

**Status: Built and merged — under the revised scope in the coordinator's W4 brief,** whose owner decisions
override this section in three places: **three account roles only** (`admin`, `manager`, `viewer`),
not the six listed below, with project membership an assignment rather than a role; **legacy project
topics dropped**, with no import or migration of them; and **contract drift checked locally** by
`contracts/check_drift.sh`, with CI still SKIP and `.github/` untouched. QA sign-off and merge are
still pending.
Nov phase mapping: **P1** (data model, authorization, identity) + **P2 backend** (projects, tasks,
milestones, scope, acceptance, progress).

### Goal

The delivery domain exists and is enforceable: projects, tasks, milestones, committed scope,
acceptance and progress, with an authorization matrix that no one can talk their way around.

### Deliverables

- `backend/app/platform/delivery/` — projects, tasks, milestones, scope, acceptance, progress
  (new, proposed path).
- `/api/v1/platform` namespace with `If-Match` optimistic versions and `Idempotency-Key`
  (new, proposed path).
- Alembic migrations for the delivery schema, version columns and idempotency records (Donatello,
  new, proposed path).
- Authorization matrix document + test suite, including self-approval limits (new, proposed path
  `docs/authz-matrix.md`).
- Generated OpenAPI + typed client, drift-checked in CI (new, proposed path).
- `docs/plans/w4-delivery-core.md` (new, proposed path).

### Why now

W5's UI cannot be built against an undecided contract, and the authority rules are the product: a
merged PR is not an accepted task, progress is accepted committed scope ÷ committed scope on fixed
leaf weights with baseline and reopen history, and there is no typed percentage field
(`docs/platform/ARCHITECTURE.md:17-18`). Those rules have to live in the backend before any screen
implies them. The legacy app has no concept of them — its project model is a per-topic rolling
condition with a JSON checklist (`backend/app/models.py:142-167`).

### Scope

1. **Donatello** — delivery schema with optimistic version columns and an idempotency-key store;
   migrations proven up and down on disposable PostgreSQL.
2. **Leonardo** — `/api/v1/platform` endpoints. Writes require `If-Match`; a stale version returns
   **412**; retries carry `Idempotency-Key` (`docs/platform/API-AND-AUTOMATION.md:8`). Legacy
   `/api/v1` keeps its semantics unchanged (`docs/platform/ARCHITECTURE.md:21`).
3. **Leonardo** — roles: company Owner, Admin, project Lead, Contributor, Viewer, and an
   infrastructure Operator who cannot accept business work; self-approval restricted;
   authentication alone grants no write authority (`docs/platform/ARCHITECTURE.md:20`). Map from the
   legacy three (`backend/app/models.py:13`) explicitly — `manager` is not a project lead.
4. **Leonardo** — progress computation as a derived read model: fixed leaf-task weights, shown with
   baseline, scope changes and reopen history, never 100% until every committed unit is accepted
   (`docs/platform/ARCHITECTURE.md:18`).
5. **Leonardo** — one connected repository maps to one project, keyed on the provider's immutable
   ID, reserved now so W7 does not have to migrate it (`docs/platform/ARCHITECTURE.md:19`).
6. **Leonardo** — audit every acceptance and scope change; the legacy audit table is the precedent
   to extend, not to reinvent (`backend/app/models.py:211-220`).
7. **Leonardo + Donatello** — generate OpenAPI and the typed client in CI. The legacy repo already
   shows what skipping this costs: a hand-written `types.ts` beside a dead generated
   `openapi.d.ts` (`WISHLIST.md:95-96`).

### Findings + recommendation

- **ADR 0003** covers the write conventions (`If-Match`/412, `Idempotency-Key`) and the platform
  authorization stance.
- The Nov docs record this backend as built and accepted locally
  (`docs/platform/STATUS.md:26-28`) with "carried concurrency/fencing items" still open
  (`docs/platform/STATUS.md:25`). Treat the design as corroborated and the fencing items as work:
  this repo has none of that code.
- Acceptance stays human here; no evidence source can accept work (ADR 0005).

### Risks

| Risk | Mitigation |
|---|---|
| Concurrency/fencing gaps the Nov work already hit (`docs/platform/STATUS.md:25`). | Version columns and 412 semantics are tested with concurrent writers, not just happy paths. |
| Progress becomes a typed number someone can set. | No free-text percentage field exists in the schema; progress is derived and read-only by construction. |
| Authorization matrix exists as a doc but not as enforcement. | The matrix is a test fixture; every role × action × object pair asserts an outcome, including self-approval refusals. |
| Legacy role mapping quietly grants managers project-lead authority. | Mapping is explicit in code and asserted; manager → lead requires per-project assignment. |

### Definition of done

- Authorization matrix tests pass for every role × action, including self-approval limits and the
  Operator's inability to accept business work.
- Progress rules tested: baseline, scope change, reopen, and the "never 100% until all accepted"
  invariant.
- Concurrent write test: a stale `If-Match` returns 412; a replayed `Idempotency-Key` produces one
  effect.
- OpenAPI drift check green; typed client regenerated in CI.

---

# W5 — Delivery UI

**Status: Built and merged (PR #21, squash `a74c770`). The paragraph below is the pre-merge statement,
kept verbatim: the signed-in E2E QA gate it names was not run before merge, so this wave's QA evidence
is the automated backend and frontend gates, not an end-to-end browser pass.**
Built in phase 1: the delivery read models, the cross-project Reviews queue, server-computed
`allowed_actions`, project icons, and the frontend carry-forward fixes. Built in phase 2, unlocked by
Leo's Dec 28, 2026 decisions (4, 8 and the restyle approval) and folded into `wave5-ui`: the W5
screens with the approved liquid-glass restyle from the Glass Console design, the per-project
`member-candidates` endpoint, and the synthetic E2E seed. Unbuilt areas such as Documents stay
hidden rather than faked. Raphael's signed-in E2E suite is still **Spec-only**: running it is the QA
gate this wave is pending, before merge.
Nov phase mapping: **P2 UI** (portfolio, workspace, board, task detail, review dialogs).

### Goal

A signed-in person can drive a project from creation to accepted work in a real browser on desktop,
and on mobile can act on Reviews and read Projects, without touching an API client.

### Deliverables

- Portfolio and project workspace with sub-navigation cut to five: Overview, Work, Milestones,
  Documents, Activity — **Built** in `web/src/components/delivery/project/`, wired through
  `web/src/app/router.tsx` and `web/src/app/AppShell.tsx` (Michelangelo); unbuilt areas such as
  Documents stay hidden, not faked.
- The approved restyle — the liquid-glass redesign with glowing bubbles, from the Glass Console
  design in Tuff Designs — applied across `web/`: **Built** in `web/src/design/` (tokens and app
  styles) with `web/src/app/BubbleField.tsx` (Michelangelo).
- Board, task detail, review/accept dialogs, scope editor, Reviews queue — **Built** in
  `web/src/components/delivery/work/`, `web/src/components/delivery/reviews/` and
  `web/src/components/delivery/shared/` (dialogs, action controls, mobile read-only guard), with the
  scope editor in `web/src/components/delivery/project/ScopeEditor.tsx`, all reading through the
  delivery data layer `web/src/lib/deliveryApi.ts` (Michelangelo).
- Project icon upload with validation closed: decode, validate, re-encode server-side, serve only
  after authorization — **Built** in `backend/app/platform/delivery/icon_routes.py` on
  `backend/app/icons.py` (Leonardo + Donatello).
- Read models shaped for these screens — people, project lead, task summaries, server-computed
  `allowed_actions` and the cross-project Reviews queue — **Built** in
  `backend/app/platform/delivery/` (`routes.py`, `schemas.py`, `hydrate.py`, `authority.py`,
  `reviews.py`) (Leonardo).
- Signed-in E2E suite, desktop + mobile (Raphael) — **Spec-only, pending**: the deterministic
  synthetic fixture it runs against is Built (`scripts/seed_w5_e2e.py`,
  `backend/tests/test_w5_e2e_seed.py`), but the suite itself is not written and the QA gate has not
  passed.

### Why now

W4 makes the rules enforceable but invisible. This is also where the one known **Needs correction**
item from the Nov work lands: project icons were built but the image-upload validation has a
structural gap and the re-review was interrupted (`docs/platform/STATUS.md:33`). Real signed-in
end-to-end proof was never done for the platform UI at all
(`docs/platform/STATUS.md:32`, `docs/platform/VERIFICATION.md:14`), and it is a release precondition
(`docs/platform/ROADMAP.md:24-26`).

### Scope

1. **Leonardo** — read models for portfolio, workspace, board and task detail; no screen-specific
   business logic in the frontend.
2. **Leonardo + Donatello** — icon and attachment handling: decode and validate server-side,
   re-encode, serve after authorization, never fetch remote URLs on a user's behalf
   (`docs/platform/ARCHITECTURE.md:27`). Close the gap recorded at `docs/platform/STATUS.md:33`.
3. **Michelangelo** — portfolio, project workspace with the five-item sub-nav, board with status
   moves, task detail, review/accept dialogs, scope editor, Reviews queue.
4. **Michelangelo** — evidence and progress surfaces show baseline, scope change and reopen history
   rather than a bare percentage (`docs/platform/ARCHITECTURE.md:18`); unbuilt areas are hidden, not
   faked (`docs/platform/ARCHITECTURE.md:31`).
5. **Raphael** — signed-in E2E for the full project → acceptance path at 1440 px, plus Reviews
   actions, Home, a readable, read-only Projects and Team Tonight's restyled mobile shell at 390 px
   (decision 8) — Team Tonight is checked for its responsive layout and honest empty state, **not**
   for live attendance rows, since it stays Mocked in W5; light and dark, keyboard-only, reduced
   motion, with a rendered-DOM contrast probe including hover/active at both widths.

### Findings + recommendation

- **ADR 0001** fixes the frontend stack (Vite, TypeScript, TanStack Router + Query, Radix
  primitives, plain CSS custom-property tokens).
- Mobile scope is **decided (decision 8, Dec 28, 2026)**: Home, Team Tonight and Reviews are fully
  usable on mobile; Projects is readable and read-only on mobile; anything else on mobile is a
  WISHLIST item. W5's mobile acceptance criteria follow that line, with one product-truth
  reconciliation: the **Team Tonight** screen (`web/src/components/team/TonightView.tsx`) keeps its
  **Mocked** data status in W5 — it is restyled and mobile-responsive, with honest empty states and
  em-dash figures rather than invented numbers, because the live attendance read is out of W5 scope.
  "Fully usable on mobile" therefore means the restyled mobile shell (filters, columns, empty
  states), not live attendance rows.
- Dense-data handling is **decided (decision 4, Dec 28, 2026)**: dense data follows the approved W5
  mockups — glass is for chrome, data sits on solid surfaces, and numbers come with their context,
  with every chart or count tracing to a field the API returns. The Reviews queue and the board are
  where it bites first and are built to that rule.
- The restyle is **approved**: the liquid-glass redesign with glowing bubbles, from the Glass Console
  design in Tuff Designs, applied across `web/`.

### Risks

| Risk | Mitigation |
|---|---|
| Icon upload validation gap repeats (`docs/platform/STATUS.md:33`). | Validation is server-side with malformed/polyglot fixtures in the test suite; the UI never decides acceptability. |
| E2E proof is deferred again, as it was in the Nov work. | The signed-in E2E run is the wave's definition of done, not a follow-up. |
| Board and queue become dense grids the visual direction does not support. | Decision 4 is decided: dense data follows the approved W5 mockups — glass for chrome, data on solid surfaces, numbers with their context — and is not improvised. |
| A chart or count is invented rather than read from the API. | Decision 4 requires every chart or count to trace to a field the API returns; unbuilt areas such as Documents stay hidden, not faked. |
| Mobile scope creeps to every screen. | Decision 8 bounds it to Home, Team Tonight and Reviews fully usable, Projects readable and read-only; anything outside is a WISHLIST item. |

### Definition of done

- Full path project → committed scope → work → review → acceptance → progress completes in a real
  signed-in browser, recorded. Because Projects is read-only on mobile (decision 8), the full
  creation path is proven on **desktop**, and **mobile** proves Reviews actions, Home, a readable
  Projects and Team Tonight's restyled mobile shell. Team Tonight is Mocked in W5, so mobile E2E does
  **not** expect live attendance rows there; the synthetic seed's attendance rows
  (`scripts/seed_w5_e2e.py`) feed `/api/v1/platform/home` instead.
- Icon upload validation closed: malformed and oversized files are rejected server-side with tests.
- Keyboard-only path through board and review dialogs; reduced-motion substitution verified;
  contrast probe clean.

---

# W6 — Documents

**Status: In progress (build) — steps 1 and 2 of the plan's §13 are Built:
`backend/app/models.py` + migration `0007` + `backend/app/document_storage.py` (Donatello) and
`backend/app/platform/documents/` + `contracts/` + `docs/API.md` (Leonardo). Step 2′ (the Documents
tab, Michelangelo) and step 3 (the QA gate, Raphael) are Spec-only, and the `[Proposed]` owner
decisions D1, D5, D6, D7 and D11 are built against their defaults pending sign-off.**
Nov phase mapping: **P3** (immutable document revisions, approval, restore, export).

### Goal

Project documents have custody: every revision is immutable, every approval is audited, restore and
export work, and nothing can be silently rewritten.

### Deliverables

- `backend/app/platform/documents/` — revisions, approvals, restore, download, export and the
  published `allowed_actions` map (Leonardo, **Built**), plus the `contracts/` regeneration and the
  Documents section of `docs/API.md` (**Built**).
- `backend/app/document_storage.py` + models + migration `0007` — upload validation, re-encoding and
  ZIP serialization (Donatello, **Built**).
- Documents tab in the project workspace (Michelangelo, **Spec-only**).
- Retention and export format in `docs/plans/w6-documents.md` §8-§9 (**Built** as implemented;
  purge stays Spec-only per owner decision D7).

### Why now

W5 gives projects a place to point at documents; without custody, approvals are unprovable. It is
also the prerequisite for the owner-requested document uploads over API/MCP, which the Nov docs mark
as blocked on P3 plus scoped service clients (`docs/platform/STATUS.md:38`).

### Scope

1. **Leonardo** — immutable revision model: new revisions append, never mutate, and the latest
   revision is `MAX(revision_no)` rather than a mutable pointer (the plan's §3.1 dropped the
   pointer, which removes every race on it). Approvals are recorded against a specific revision id,
   never against "the document".
2. **Leonardo** — restore creates a new revision that reinstates old content rather than deleting
   history; export produces a verifiable bundle.
3. **Leonardo** — every approval, restore and export is audited with actor, revision and timestamp,
   extending the audit precedent at `backend/app/models.py:211-220`.
4. **Donatello** — storage plus server-side decode/validate/re-encode, served only after
   authorization (`docs/platform/ARCHITECTURE.md:27`).
5. **Leonardo** — unauthorized documents return generic not-found, not 403
   (`docs/platform/ARCHITECTURE.md:26`).
6. **Michelangelo** — Documents tab: revision history, approval state, restore, export.

### Findings + recommendation

- **ADR 0003** supplies the write conventions: document mutations use `If-Match` and
  `Idempotency-Key` like every other platform write, so a retried upload cannot fork history.
- Document approval is business acceptance and stays human (ADR 0005).
- The Nov estimate for P3 is **5–8 person-days** (`docs/platform/ROADMAP.md:10`), for the backend
  scope as specified there; the Documents tab UI is additional.

### Risks

| Risk | Mitigation |
|---|---|
| "Immutable" revisions are editable through a side door (storage or admin path). | Revision rows are append-only at the schema level; a test asserts no update path exists, including admin endpoints. |
| Retried upload creates a duplicate revision. | `Idempotency-Key` on upload; replay test asserts one revision. |
| Upload handling becomes an exfiltration or decode-bomb vector. | Validate/re-encode server-side with malformed fixtures; never fetch remote URLs for users. |
| Export leaks documents across projects. | Export is authorized per project and asserted against a cross-project fixture. |

### Definition of done

- Revisions immutable, proven by a test that attempts mutation through every available path and
  fails.
- Approvals audited against specific revision ids, queryable.
- Restore produces a new revision and leaves history intact; export round-trips.
- Uploads validated and re-encoded; malformed fixtures rejected.

---

# W7 — GitHub evidence

**Status: Spec-only · Locked**
Nov phase mapping: **P4** (GitHub App: repository inventory, PR/review/CI evidence, read-only) +
the owner-requested per-project activity view.

### Goal

Each project shows verified, de-duplicated GitHub evidence — pull requests, reviews, check runs,
releases — that informs humans and never accepts work.

### Deliverables

- GitHub App client + webhook receiver with signature verification and de-duplication (Donatello,
  new, proposed path `backend/app/integrations/github/`).
- Reconciliation sync job on the job table (Donatello, new, proposed path).
- Evidence API: per-project inventory, PRs, reviews, checks, releases (Leonardo, new, proposed path).
- Activity tab with evidence badges (Michelangelo, new, proposed path).
- `docs/plans/w7-github-evidence.md` (new, proposed path).

### Why now

The per-project activity view Leo asked for depends on this wave, and the Nov docs mark it blocked
on P4 (`docs/platform/STATUS.md:37`). The repo link was reserved in W4, so connecting now does not
require a data migration.

### Scope

1. **Donatello** — repoint the **already-registered** GitHub App's callback and webhook URLs — and
   its IP allowlist, if one is set — at the test environment, then connect. Credentials are pulled
   from the vault **by name** at this wave: App ID, private key, webhook secret, client ID, client
   secret. None of them appear in this repo (ADR 0005).
2. **Donatello** — verify every webhook signature, de-duplicate by delivery id, and reconcile with
   periodic full syncs (`docs/platform/API-AND-AUTOMATION.md:14`).
3. **Leonardo** — evidence API: read-only, scoped to owner-selected repositories only
   (`docs/platform/API-AND-AUTOMATION.md:13`). One repo ↔ one project by immutable provider ID
   (`docs/platform/ARCHITECTURE.md:19`).
4. **Leonardo** — evidence is linked to tasks but never accepts them; merge, review, release and
   deployment are separate badges (`docs/platform/API-AND-AUTOMATION.md:15`).
5. **Leonardo + Michelangelo** — no commit, line-of-code or activity leaderboards, and no automatic
   employee evaluation (`docs/platform/API-AND-AUTOMATION.md:16`).
6. **Michelangelo** — Activity tab; unconnected projects show "Not connected" rather than empty or
   faked state (`docs/platform/ARCHITECTURE.md:31`).

### Findings + recommendation

- **ADR 0005**: the App registration is an owner fact, not an open decision. Its integration design
  is Proposed. Accepted at W7: read-only permissions, test-environment URLs first, vault-by-name
  credentials, immutable provider ID keying, merged ≠ accepted.
- The Nov estimate for P4 is **6–10 person-days** (`docs/platform/ROADMAP.md:11`); the activity view
  is an owner addition with no estimate (`docs/platform/ROADMAP.md:18`, `:22`).

### Risks

| Risk | Mitigation |
|---|---|
| Webhook secret or private key lands in the repo or a log. | Vault-by-name at W7; secret scan in CI; no credential value is written to this repo, ever. |
| Duplicate or replayed deliveries double-count evidence. | Signature verification plus delivery-id de-duplication plus reconciliation sync; replay test. |
| Evidence is read as acceptance. | Badges are separate from acceptance in both API and UI; a test asserts evidence cannot transition a task to accepted. |
| Repointing the live App's URLs disturbs an existing integration. | Repoint to the test environment first and confirm with Leo before any production URL change. |
| Write scopes creep in "just for convenience". | Read-only permissions are an ADR constraint; the gate checks requested scopes. |

### Definition of done

- Webhooks verified and de-duplicated, proven by replaying a duplicate delivery.
- Reconciliation sync recovers from a dropped delivery, proven by test.
- Evidence badges never accept work, proven by test.
- Unconnected projects display "Not connected"; no credential value appears anywhere in the repo.

---

# W8 — Automation

**Status: Spec-only · Locked**
Nov phase mapping: **owner-requested additions** — scoped API/MCP clients and evidence-driven
tracking. No size estimate exists in the Nov docs (`docs/platform/ROADMAP.md:19-22`).

### Goal

Agents and services can do bounded, audited work — edit milestones, upload documents, update
readiness evidence — without any shared secret and without ever accepting work.

### Deliverables

- Service-client registry with per-project scopes, rotation and audit (Leonardo, new, proposed path
  `backend/app/platform/clients/`).
- MCP surface for milestone edits and document uploads, using the same commands as the UI
  (Leonardo, new, proposed path).
- Evidence rules + jobs for readiness indicators (Donatello, new, proposed path).
- `docs/plans/w8-automation.md` (new, proposed path).

### Why now

This is the wave that stops adding shared secrets: new work uses scoped clients, and retirement of
the legacy one is planned, not done. Legacy still authenticates its machine writer with one
shared token accepted as either a header or a bearer
(`backend/app/auth.py:117-132`, `:135-158`, configured at
`backend/app/config.py:18`), which means any holder is fully Viper. Scoped clients
replace that. It also arrives after W7 because evidence-driven readiness needs evidence.

### Scope

1. **Leonardo** — service clients with explicit per-project scopes, audited, rotatable; a shared
   admin secret is never accepted and no shell-control endpoint exists
   (`docs/platform/API-AND-AUTOMATION.md:20-21`).
2. **Leonardo** — automation uses the same authorization and commands as the UI, including
   `If-Match` and `Idempotency-Key`, so an agent cannot bypass a rule a human cannot bypass.
3. **Leonardo** — plan the Viper allowlist's retirement path: scoped clients replace
   `X-Viper-Token` for new work; the legacy allowlist narrows rather than widens (ADR 0003).
4. **Donatello** — evidence rules and jobs that may update evidence criteria and readiness
   indicators deterministically (`docs/platform/API-AND-AUTOMATION.md:25`).
5. **Leonardo + Donatello** — keep activity, readiness and accepted progress as three separate
   measures; nobody types a percentage (`docs/platform/API-AND-AUTOMATION.md:26`).
6. **Leonardo** — final business acceptance stays manual unless Leo explicitly enables a separately
   designed, auditable auto-accept policy (`docs/platform/API-AND-AUTOMATION.md:27`). That policy is
   not in this wave.

### Findings + recommendation

- **ADR 0003** governs machine auth: `X-Viper-Token` stays allowlisted to legacy
  `/api/v1/viper/*` plus the dual-auth `/attendance/import-sheet` (see W1 above) and never reaches the platform; scoped clients are the forward path.
- **ADR 0005**: evidence informs, humans accept. W8 does not change that.
- HQ control actions remain a separate, unsigned-off scope (`WISHLIST.md:150-154`) and are
  not part of this wave.

### Risks

| Risk | Mitigation |
|---|---|
| A convenience "admin" client with global scope appears. | Scopes are per project and required; a global scope is unrepresentable in the schema. |
| Automation reaches acceptance by accident. | Accept commands are excluded from every service-client scope; asserted by test. |
| Credentials for service clients get logged or returned. | Issued once, stored hashed, never echoed; log-redaction test. |
| Readiness indicators are read as progress. | Three measures are separately named in API and UI, with a test asserting readiness never feeds accepted progress. |

### Definition of done

- A scoped client can edit a milestone and upload a document only within its project scope; every
  call is audited; an out-of-scope call fails closed.
- No shared admin secret is accepted anywhere; proven by test.
- Acceptance commands are unavailable to every automation path; proven by test.
- Readiness updates are deterministic and replayable from evidence.

---

# W9 — Staging and release

**Status: Spec-only · Locked**
Nov phase mapping: **P5** (staging, data-preserving migration, restore drill, load test, pilot,
owner release decision).

### Goal

Every release precondition is met, demonstrated, and reviewed — and Leo decides on cutover with a
rehearsed rollback in hand.

### Deliverables

- Staging environment definition (Donatello, new, proposed path `docs/ops/staging.md`).
- Migration rehearsal report and restore-drill report, both measured (Donatello, new, proposed path).
- Load test and security/dependency review results (Donatello + Raphael, new, proposed path).
- Cutover runbook with documented rollback, including post-switch writes (new, proposed path
  `docs/ops/cutover.md`).
- Pilot plan and Leo's release decision record (new, proposed path).

### Why now

Nothing is production-ready until these exist; the Nov docs list them as release preconditions, all
open (`docs/platform/ROADMAP.md:24-26`), and record that no staging, rehearsal, restore drill or load
test has ever run (`docs/platform/VERIFICATION.md:15`). The legacy app has been serving untouched
through every prior wave (ADR 0004), so this is the first wave where it changes at all.

### Scope

1. **Donatello** — stand up staging; hosting and budget are **open decision 1 for Leo** (the legacy
   Mac is offline), so this task is blocked until answered.
2. **Donatello** — data-preserving migration rehearsal on a real copy, repeated, with measured
   duration and reconciliation; restore drill measured end to end.
3. **Raphael + Donatello** — load test and security/dependency review.
4. **Leonardo** — cutover sequencing: stop the sheet importer and Viper writes, capture final
   changes, reconcile, switch, ensure **exactly one writer**, then the documented rollback including
   what happens to post-switch writes. The writers that must be quiesced are the sheet loop
   (`backend/app/main.py:36-57`), the on-demand import
   (`backend/app/routes.py:893-906`), the Google Sheet tab import
   (`POST /google-sheet/import`, `backend/app/routes.py:867-880`), the `/viper/*` upserts
   (`backend/app/routes.py:741-817`) and the chase-state writes
   (`PATCH /attendance/{record_id}/chase-state`, `backend/app/routes.py:381-402`).
5. **Leonardo** — the legacy service is stopped only at cutover: launchd `com.sigma.dashboard` on
   port 8001 (`config/com.sigma.dashboard.plist:7`, `:17`).
6. **Leo** — pilot, then the release decision. **Migrations, releases and deploys stop for Leo**;
   cutover timing, downtime and the rollback window are **open decision 7**.

### Findings + recommendation

- **ADR 0004** is the controlling decision: single-writer cutover with rollback, no hybrid shell,
  and the cutover stops for Leo.
- The Nov estimate for P5 is **5–8 person-days** (`docs/platform/ROADMAP.md:12`), excluding the
  owner-requested additions, which carry no estimate (`docs/platform/ROADMAP.md:22`).

### Risks

| Risk | Mitigation |
|---|---|
| Two writers during cutover. | Writers are enumerated and quiesced in order; a test environment rehearsal proves exactly-one-writer before the real window. |
| Rollback is theoretical. | The restore drill is measured, and the runbook states explicitly what happens to writes accepted after the switch. |
| Staging never materializes because hosting is undecided. | Decision 1 is requested now, not at W9; until it lands, W9 is blocked and said to be blocked. |
| Pilot becomes an unannounced production launch. | Pilot scope and the release decision are separate, owner-signed steps. |
| Rehearsal data leaks into the public repo. | Reports are redacted or synthetic; raw evidence stays in receipts outside the repo. |

### Definition of done

- Staging runs the full stack; migration rehearsal and restore drill both pass with measured
  durations and reconciliation output.
- Load test and security/dependency review completed with findings resolved or accepted.
- Cutover runbook rehearsed, rollback demonstrated, exactly-one-writer proven.
- Leo has approved cutover explicitly.

---

## Prerequisites / sequencing

- **W0 before anything:** W0 merges through the gate. W1's UI track builds direction B by default;
  a Leo override to A swaps tokens inside W1, it does not block it.
- **Decision 2 (storage consolidation) before W2 is planned in detail.** Consolidating into
  PostgreSQL and retaining SQLite behind an adapter produce different W2 deliverables (ADR 0002).
- **Decision 9 (access to a legacy DB copy) before W2 can rehearse.** Without it, W2 is blocked;
  synthetic data cannot validate a migration.
- **W1 → W2:** Alembic baseline, session auth and the Viper contract corpus must exist before data
  moves.
- **W2 → W3:** data lands before the remaining legacy features are rebuilt on it.
- **Decisions 5 and 6 (keep/drop features; legacy topics) before W3 is unlocked**, so nothing is
  built to be deleted.
- **W4 → W5:** the contract and authorization matrix precede the UI. Decisions 4 and 8 (dense-data
  extension, mobile scope) were needed before W5's acceptance criteria could be fixed, and both were
  decided on Dec 28, 2026 along with the restyle approval, which unlocks W5 phase 2.
- **W4 → W6:** documents reuse the platform write conventions and the repo↔project key.
- **W7 needs the W4 project↔repo link** and Leo's confirmation to repoint the App's URLs at the
  test environment.
- **W6 + W7 → W8:** scoped clients need documents and evidence to act on.
- **Decision 1 (hosting/budget) before W9 can start**; **decision 7 (cutover window)** before the
  switch. Decision 3 does not block W1 (B is the default; an A override only swaps tokens); the
  rest block the waves named above.
- **Every wave:** `docs/plans/<wave>.md` before code, one PR, Raphael light gate → sigma-check →
  squash-merge, keep the branch, wrap-up.

## Effort and impact

Person-day ranges are the **original Nov 17 2026 planning estimates** for the phase that maps to the
wave (`docs/platform/ROADMAP.md:7-13`) — engineering person-days, not calendar promises
(`docs/platform/ROADMAP.md:3`). Where a Nov phase does not map, or where the Nov estimate bundles
backend and UI together, the entry is **TBD at wave plan**. No number here is invented.

| Wave | Nov phase | Original estimate (person-days) | Impact if shipped | Cost of delay |
|---|---|---|---|---|
| W1 Foundation | P0 | 4–6 | Unblocks every later wave; retires localStorage JWT for browsers; first CI the repo has ever had | All later work builds on an unversioned schema and unchecked pipeline |
| W2 Legacy data and Team | — | TBD at wave plan | Legacy history usable in the new stack; first redesigned screens on real shapes | Migration risk stays unmeasured until the cutover window |
| W3 Rest of legacy in new structure | — | TBD at wave plan | One front door; legacy shell can be retired | Two shells over one dataset |
| W4 Delivery core | P1 + P2 (backend) | P1 5–8; P2 is 7–10 for backend **and** UI together and is not split in the Nov docs — backend share TBD at wave plan | The delivery product becomes enforceable: authority, scope, progress | W5 would be built against an undecided contract |
| W5 Delivery UI | P2 (UI) | Part of the same P2 7–10; UI share not separately estimated — TBD at wave plan | Humans can actually run delivery; first real signed-in E2E proof | Platform stays API-only and unproven, as in the Nov work |
| W6 Documents | P3 | 5–8 | Auditable document custody; unblocks API/MCP uploads | Approvals remain unprovable |
| W7 GitHub evidence | P4 | 6–10 | Verified read-only evidence per project; the activity view Leo asked for | Delivery state stays self-reported |
| W8 Automation | Owner additions | No estimate in the Nov docs (`docs/platform/ROADMAP.md:22`) — TBD at wave plan | Bounded, audited agent work; shared secrets retired | Shared-secret machine auth persists |
| W9 Staging and release | P5 | 5–8 | Release preconditions met; rehearsed cutover and rollback | Nothing can ship |

Nov MVP total for the phases above: **32–50 person-days + 8–13 contingency**
(`docs/platform/ROADMAP.md:13`). That total excludes the owner-requested additions and understates the
remaining work (`docs/platform/ROADMAP.md:22`), and it does not cover W2, W3 or the full redesign,
which had no Nov estimate at all.

## Open decisions for Leo

| # | Decision | Blocks | Where it is recorded |
|---|---|---|---|
| 1 | Hosting and budget — the legacy Mac is offline | W9 (and staging for any earlier rehearsal) | ADR 0004 |
| 2 | Storage: consolidate legacy attendance into PostgreSQL (recommended) vs retain SQLite behind an adapter (Nov plan) | W2 | **ADR 0002 — open sub-decision** |
| 3 | Redesign depth: override default **B** (full Tuff Designs redesign) to **A** (Glass Console evolved)? | W1 token swap only; does not block W1 | ADR 0001 (stack only; visual direction is Michelangelo's W0 comps) |
| 4 | Dense-data extension of the chosen visual direction — **decided Dec 28, 2026** | W5 acceptance criteria (unblocked) | ADR 0001 + W5 wave scope |
| 5 | Keep or drop HQ, Ask Viper, Goals, the legacy topics view | W3 scope | — (wave scope) |
| 6 | Legacy project topics: import, keep, or drop | W3, and the W4 project model | — (wave scope) |
| 7 | Cutover timing, downtime, and rollback window | W9 switch | ADR 0004 |
| 8 | Mobile scope — **decided Dec 28, 2026**: Home, Team Tonight, Reviews fully; Projects readable and read-only | W5 acceptance criteria (unblocked) | — (wave scope) |
| 9 | Access to a legacy DB copy for rehearsal | W2 rehearsal | ADR 0002 |

Decisions 4 and 8 are kept in the table for the record; both were **decided by Leo on Dec 28, 2026**
and no longer block anything. Decision 4: dense data follows the approved W5 mockups — glass is for
chrome, data sits on solid surfaces, and numbers come with their context (no bare percentage;
fraction, baseline and deltas travel with it), and every chart or count must trace to a field the
API returns. Decision 8: Home, Team Tonight and Reviews are fully usable on mobile, Projects is
readable and read-only on mobile, and anything else on mobile is a WISHLIST item. The restyle is
also approved: the liquid-glass redesign with glowing bubbles, from the Glass Console design in Tuff
Designs.

Decision 2 is the only one that stops planning today: it makes W2 unplannable in detail. Decision 3
only swaps W1 tokens if Leo overrides to A.
