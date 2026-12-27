# W3 Core — legacy structure and GoalLog retries

Date: 2026-12-27. Baseline: `072753e`.

## Product truth and boundaries

| Label | Meaning in this document |
| --- | --- |
| **Built** | Code present and inspected in this checkout; local tests are evidence, not deployment proof. |
| **Mocked** | Synthetic fixtures or external-service substitutes; no live integration claim. |
| **Spec-only** | Architecture or future implementation; not an available API or owner decision. |

**Built:** the existing role map in `backend/app/permissions.py`, browser session
handlers in `backend/app/platform/routes.py`, legacy reads in
`backend/app/routes.py`, and the GoalLog retry fix in `backend/app/services.py`.
The role map currently feeds identity responses; legacy enforcement still uses
view/edit/admin dependency tiers. This does not establish W3 area enforcement.

**Spec-only:** W3 Core area guards, navigation capabilities, and the read API
inventory below. They are a plan for separate implementation, not delivered by
this bounded change. Only the GoalLog service, its new test file, and this plan
change here. No schema, platform handler, legacy route, frontend, or web change
is included.

**Mocked:** tests use synthetic goal bodies and disposable databases. The reused
Viper fixture substitutes the external sheet fetch; these tests do not call it.
There is no mock W3 API presented as working product.

Authority: [W3 scope in ROADMAP](../../ROADMAP.md#w3--legacy-structure),
[ADR 0003](../adr/0003-server-side-sessions-csrf-cookie-auth.md), and
[ADR 0004](../adr/0004-legacy-untouched-until-cutover.md). Decisions 5 and 6
remain owner gates; this document does not resolve them.

## One server-side role-to-area map

**Built baseline:** `ROLE_PERMISSIONS` in `backend/app/permissions.py` is the
source for `has_permission`, `permissions_for`, and identity permission payloads.
Its current areas are attendance, reports, performance, goals, projects, sheets,
and users. Its capabilities are:

| Role | Six data areas | Users |
| --- | --- | --- |
| admin | read, write | read, write |
| manager | read, write | none |
| viewer | read | none |

**Spec-only W3 contract:** extend that single map for the new destinations rather
than introducing independent endpoint and navigation matrices. Home and People
need explicit read gates for all three roles; Administration uses the users gate.
Existing area capabilities remain explicit. Unknown roles, areas, and actions
deny access. A read capability never implies write authority. A manager never
becomes a project Lead automatically.

Each new route declares its required area/action and checks it server-side.
Navigation and controls consume the same serialized map through the platform
identity contract; hiding a control does not replace the API check. Home
aggregation must not include data from areas the caller cannot read.

Per ADR 0003, an authenticated caller who cannot access a platform object receives
the same generic **404** and envelope as a missing object, without disclosing its
existence. Authentication failure remains a separate 401 path. Preserve the
existing temporary-password marker and legacy responses; do not change legacy
403 behavior as a side effect of adding platform guards. Platform access never
accepts Viper machine credentials.

## Unconditional W3 Core read APIs

**Spec-only:** these reads can proceed independently of Decisions 5 and 6.
“Unconditional” describes wave scope, not anonymous access or exemption from
authorization. The assignment's eight literal paths were missing from its text;
the following eight-route inventory is a proposed mapping from the repository's
W3 scope, to reconcile with the supervisor's API implementation before handoff.
All paths below use `GET /api/v1/platform` as their prefix.

| Proposed suffix | Area / capability | Read contract and existing source |
| --- | --- | --- |
| `/home` | home / read; filter source areas | Role-aware summary; reuse `dashboard_overview` semantics only for authorized, unconditional data. Do not expose held Goals/topics panels. |
| `/performance` | performance / read | Existing performance rows and inclusive `from`/`to` date window. |
| `/evaluations` | performance / read | Existing overlapping-period evaluations and ordering. |
| `/feedback` | performance / read | Existing dated feedback window and ordering. |
| `/people` | people / read | Roster directory from `Person`; do not equate a tracked person with a login account. |
| `/people/{slug}` | people / read; gate related areas | Person profile; unknown and unauthorized objects both return generic 404. |
| `/users` | users / read | Administration account list; admin only, with the existing safe user output fields. |
| `/capabilities` | authenticated identity | Effective role/area capabilities from the same map used by route guards and navigation. |

Preserve `{data, meta, error}` on success and failure, existing field meanings,
date boundaries, and ordering when reusing legacy reads. No read triggers a sync,
mutates a goal, imports topics, or calls a control action. Dates and query
validation must retain the public validation envelope.

**Spec-only verification gates:** assert the route-to-area inventory, admin /
manager / viewer visibility, unknown-role denial, object 404 equivalence,
capability-to-navigation consistency, envelope compatibility, and rejection of
Viper credentials on every new platform endpoint. W2 Team APIs remain their own
scope. Sheet-sync scheduling belongs to Donatello's job-table work, not this patch.

## Idempotent GoalLog append contract

**Built:** `upsert_goal` is the only GoalLog insertion path in
`backend/app/services.py`. `POST /api/v1/viper/goal` calls it; direct service calls
and the HTTP path share the same behavior. The goal identity is its existing
unique `slug`.

1. Normalize `progress_log` by splitting on whitespace and joining with one
   space. This trims outer whitespace and collapses internal spaces, tabs,
   newlines, and Unicode whitespace. Case and punctuation remain significant.
2. Missing, null, empty, or whitespace-only bodies append nothing. Other goal
   fields still update normally.
3. Compare the normalized body with every existing body for that goal, applying
   the same normalization to historical rows. An existing match appends nothing,
   even after a different update arrived. Identical text for a different goal is
   independent. Reusing identical text intentionally is also suppressed.
4. Store a new normalized body once when it is distinct. Preserve existing log
   IDs, text, and timestamps; do not rewrite or delete old rows or historical
   duplicates. A retry does not move an older body to the end of the timeline.
5. Flush inside the service but leave commit/rollback to the caller. The HTTP
   handler still commits and returns the resolved goal in its existing envelope.
   The goal's other fields retain ordinary upsert semantics, including on retries.

Example: `First milestone` → retry → `Second milestone` → retry produces row
counts **1 → 1 → 2 → 2**. Retrying the first body afterwards leaves **2**.

Evidence: `backend/tests/test_goallog_idempotency.py` exercises the service and
HTTP with both allowlisted Viper authentication forms. It checks exact resends,
distinct updates, normalization, blank/omitted bodies, per-goal isolation, older
retries, legacy whitespace, ordinary field updates, and retries before commit
with autoflush disabled. These are local functional tests, not live-data tests.

**Limit:** this is sequential resend deduplication, not a database uniqueness
constraint or exactly-once guarantee for concurrent transactions. The comparison
reads this goal's history, so cost grows with its log count. Concurrent same-body
writes and atomic goal creation are not strengthened here. A durable concurrent
idempotency mechanism would need separately scoped schema/locking work. Platform
`If-Match` and `Idempotency-Key` write contracts remain W4 scope under ADR 0003.

## Decision 5 and 6 surfaces — HELD

Every row below is **Spec-only / HELD — do not build yet**.

| Surface | Gate | Boundary |
| --- | --- | --- |
| HQ, including read-only carry-forward | Decision 5 | No W3 HQ route or page work before Leo's keep/drop decision. Control actions remain outside authorization. |
| Ask Viper dock restyle | Decision 5 | No dock restyle or new integration. If retained later, admin/manager access and the read-only gateway default remain constraints. |
| Goals UI | Decision 5 | No Goals page or navigation activation. The explicitly assigned GoalLog resend repair is backend correctness work, not a UI keep decision. |
| Legacy project topics | Decisions 5 and 6 | No topics view, import, migration, or assumed conversion into W4 delivery projects. Import/keep/drop needs Leo's decision. |

The older W3 roadmap lists an upper bound of possible features; its list is not
permission to implement any held surface. Read-only HQ is held too.

## Legacy isolation and handoff

**Built local change only:** the GoalLog fix changes rebuild source and is tested
against disposable fixtures. It is not an installation into the legacy process.
Legacy `/api/v1` routes and `frontend/` remain untouched by this patch; the current
`web/` tree and platform handlers are also outside its edit scope.

**Spec-only operational rule:** per ADR 0004 the deployed legacy app, configuration,
and database stay untouched through W1–W8. Run the new application separately;
do not embed legacy pages or write to its database. Keep the legacy `/api/v1`
contract and envelope, and verify the Viper corpus against rebuild storage.
Production migration and the single-writer cutover require their own owner decision.

Local test results do not establish availability or compatibility on live :8001.
No live legacy-host check or deployment is performed in this bounded job. Report
that check as unverified (or blocked on hosting when confirmed), never passed.

The handoff must include the local commit SHA, the three-file diff, exact pytest
counts, and lint results. W3 route and UI completion requires separate evidence
from those implementation lanes; this document alone does not unlock W3 or the
held surfaces.
