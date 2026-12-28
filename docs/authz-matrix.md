# Delivery authorization matrix (W4)

**This file is a mirror, not the source.** The source is `MATRIX` in
`backend/tests/test_w4_authz_matrix.py`: every cell below is one parametrized test case,
and `test_the_doc_mirrors_this_table_verbatim` fails if this table drifts from it. Edit
the matrix in the test, re-render, and paste the result here — never the other way round.

Scope: every route under `/api/v1/platform/projects` (31 actions x 7 columns
= 217 asserted cells). Derived from `docs/plans/w4-delivery-core.md` section 4.3.

## Columns

Columns are **object-relative**: they describe this actor's relationship to *this*
project, not their account tier alone.

| Column | Account role | Membership on this project |
|---|---|---|
| Global Admin | `admin` | none needed — a Global Admin has `admin` authority on every project |
| PM (assigned) | `manager` | `kind='manager'` |
| PM (as member) | `manager` | `kind='member'` |
| PM (other) | `manager` | none |
| User (assignee) | `viewer` | `kind='member'`, and the task is assigned to them |
| User (member) | `viewer` | `kind='member'`, task not theirs |
| User (non-member) | `viewer` | none |

## The matrix

`allow` = 2xx. Everything else is the HTTP status, with the stable `error.code` where
the response carries a specific one. A bare **404** is the generic not-found: `error.code`
is `HTTP_ERROR` and `error.message` is `Not found`, identical whether the object is
missing, outside the actor's authority, or in a denied area.

| Action | Global Admin | PM (assigned) | PM (as member) | PM (other) | User (assignee) | User (member) | User (non-member) |
|---|---|---|---|---|---|---|---|
| `project.create` | allow | allow | allow | allow | **404** | **404** | **404** |
| `project.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `project.update` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `member.add` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `member.update` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `member.remove` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `member.list` | allow | allow | allow | **404** | allow | allow | **404** |
| `milestone.create` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `milestone.update` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `milestone.delete` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `milestone.list` | allow | allow | allow | **404** | allow | allow | **404** |
| `task.create` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `task.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `task.list` | allow | allow | allow | **404** | allow | allow | **404** |
| `task.update — manager-only fields` | allow | allow | **404** | **404** | **422** `FIELD_NOT_PERMITTED` | **404** | **404** |
| `task.update — assignee-limited fields` | allow | allow | **404** | **404** | allow | **404** | **404** |
| `task.submit` | allow | allow | **404** | **404** | allow | **404** | **404** |
| `task.accept` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `task.reopen` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `scope.commit` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `scope.uncommit` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `scope.weight_change` | allow | allow | **404** | **404** | **422** `FIELD_NOT_PERMITTED` | **404** | **404** |
| `scope.baseline_set` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `repo_link.create` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `repo_link.delete` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `icon.upload` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `icon.delete` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `icon.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `project.list` | allow | allow | allow | allow | allow | allow | allow |
| `progress.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `activity.read` | allow | allow | allow | **404** | allow | allow | **404** |

## Rules the table encodes

1. **Acceptance is human and never self.** `X-Viper-Token` does not authenticate a
   platform route at all — the allowlist confines it to `/api/v1/viper/*` — so a request
   presenting only that header is **401** and never reaches authorization. No service or
   machine caller can accept. Asserted for every route in the table by
   `test_a_viper_token_alone_is_401_on_every_delivery_route`.
2. **Self-acceptance is 409, not 404.** The actor submitted the task, so they
   demonstrably can see it; hiding it would be theatre and would stop the UI explaining
   *why*. Stable code `SELF_ACCEPTANCE_FORBIDDEN`, asserted for both accepting roles.
3. **Only two refusals diverge from the generic 404** — that one, and **422
   `FIELD_NOT_PERMITTED`** on an assignee's over-reaching `PATCH`. Both fire only on an
   object the actor can already read, so neither discloses existence.
4. **A member-authority actor cannot change scope.** The limit is by *field*, not only by
   object: `title`, `weight`, `milestone_id` and `assignee_user_id` are manager-only, and
   a member-authority assignee sending one gets a 422 **naming the offending fields** —
   never a silent drop.
5. **An assignee can submit but cannot accept**, even their own work, even as the
   project's only member. There is no role, and no combination of membership and account
   tier, under which submit and accept are the same person.
6. **Membership and account role are independent in both directions.** A `viewer`
   holding a stale `kind='manager'` row has **member** authority (authorization re-reads
   the live `users.role`), and a `manager` holding `kind='member'` also has member
   authority. Both are asserted directly.
7. **Authentication alone grants nothing.** Being signed in with a valid session on a
   project you are not a member of is indistinguishable from the project not existing.

## Two cells the table states only one half of

- **`task.update` — assignee-limited fields, PM (as member).** The table's **404** is the
  *not assigned* half: a member-authority actor who is not the assignee gets an
  existence-style refusal. The *assigned* half — any member-authority actor, whatever
  their account tier, may patch `description` and move `todo` to `in_progress` and back —
  is asserted by `test_a_manager_as_member_is_assignee_limited_on_the_same_route` in
  `backend/tests/test_w4_acceptance.py`.
- **`project.list`.** Always 200, because a collection expresses "you cannot tell it
  exists" as an **empty list** rather than a 404: a Global Admin sees every project,
  everyone else sees only the projects they are a member of, and a non-member sees
  `{"items": [], "total": 0}`.

## Area gate

Every route first passes the single server-side role-to-area map in
`backend/app/permissions.py`: `projects` is `read`+`write` for `admin` and `manager`, and
`read` only for `viewer`. A denied area is the same generic 404, so a `viewer` hitting a
write route never sees a 403.

The one deliberate asymmetry: `PATCH /tasks/{task_id}` and `POST /tasks/{task_id}/submit`
gate on **read**, because an assignee with no area write must still be able to update and
submit their own work. Those two routes then authorize at the object level by assignment.

## Path ids (W5)

Every `{..._id}` in a path is checked for **containment and range**, and both failures are
the same generic 404 the table uses:

- **Containment.** A child id that is not this project's is a 404, decided *after* the
  project's own authorization — so the refusal is only ever about existence, never about
  authority. `DELETE /{project_id}/repo-link/{repo_link_id}` joins this rule in W5: the
  delete used to resolve the link by project alone, which let a stale retry release a
  *replacement* reservation, because every new link starts at `version=1`. Naming the link
  makes a stale id a lookup miss; `If-Match` still guards the link the caller did name.
- **Range.** Every id column is a 32-bit `Integer` on both engines, so an id outside
  `[-2**31, 2**31-1]` cannot name a row. It is refused as the generic 404 before any
  dependency runs (`backend/app/platform/ids.py`), on reads and writes alike — PostgreSQL
  previously answered 500 on the cast failure, and a 500 is a signal the 404 exists to
  withhold. A *non-numeric* segment stays FastAPI's 422: that is a malformed request, not
  a lookup for an object. Legacy `/api/v1` routes outside the `platform` prefix are
  unchanged.

## The Reviews queue (W5)

`GET /api/v1/platform/reviews` is the one **cross-project** delivery read, so it has no
`{project_id}` to authorize against and does not appear as a column-wise row above. Its
rule, instead:

- The area gate is the same `require_area("projects")` read gate; a denied area is the
  same generic 404.
- Per row, the queue applies **acceptance authority**: only `admin` or `manager` authority
  on the owning project may accept (see `task.accept` in the matrix), so the queue returns
  only tasks in projects where this actor resolves to `admin` or `manager`. Every other
  caller — a `viewer`, and a PM with no `kind='manager'` row — gets
  `{"items": [], "total": 0}`, the same way `project.list` expresses "you cannot tell it
  exists" as an empty list rather than a 404. A queue that listed work the caller cannot
  act on would be a disclosure channel.
- `project_id` narrows the queue but never confirms existence: a project this actor has no
  manager authority on returns the same **empty list** as a `project_id` that does not
  exist. There is no 404 on this route for an object reason, only for a denied area.
- The authority predicate is expressed in **SQL**, as a join against the caller's
  membership and their live `users.role` — the only place a delivery authorization rule
  exists twice, because a cross-project filter cannot be a Python function. It is pinned by
  `test_the_queue_sql_equals_project_authority` in `backend/tests/test_w5_read_models.py`,
  which asserts the set of project ids the SQL admits equals the set for which
  `project_authority` resolves to `admin` or `manager` — including the stale-row case,
  where a `viewer` holding `kind='manager'` resolves to `member` and sees nothing.

## Project icons (W5)

`/{project_id}/icon` is one path carrying all three verbs, and the only route in this
family that reads a request body which is not JSON. Three rules it adds, all asserted by
`backend/tests/test_w5_icon_routes.py`:

- **Authorization strictly precedes ingestion.** Authentication, CSRF and object authority
  are all settled before a single byte of the upload is read, so an unauthenticated,
  CSRF-less or unauthorized `PUT` carrying a body *larger than the 2 MiB cap* still
  answers 401 / 403 / 404 — never **413**. A project `member` is in that set: `PUT` and
  `DELETE` need `admin` or `manager` authority, so a member gets the generic 404 with
  their body unread.
- **"No icon" and "no access" are one response.** `GET` is authorized on every request —
  no signed URL, no token in a query string, no public path — and a project with no icon
  returns the *identical* generic 404 a non-member gets, with no `ETag`. `DELETE` on a
  project with no icon is the same 404, raised **after** the version check and before any
  update, so it leaves the project's `version` untouched and cannot be used to probe
  whether an icon exists.
- **The icon's validator is the project's.** `PUT` and `DELETE` take `If-Match` on the
  project and bump its `version`; `GET`'s `ETag` is that same version. The icon row's own
  `version` is a replacement counter for cache-busting, never a concurrency token. Because
  a successful `PUT` bumps the project, an identical retry necessarily holds a stale
  validator — so the idempotency receipt is resolved **before** the version check, and the
  refusals that remain (`ICON_*`, all 422 except `413 ICON_TOO_LARGE`) fire only on a
  project the actor can already write, so none discloses existence.

## Member candidates (W5)

`GET /{project_id}/member-candidates` is a **read gated like a write**, and the only one.
It is not a row in the table above because that table's source is `MATRIX` in
`backend/tests/test_w4_authz_matrix.py`; this section states its cells instead, asserted
by `backend/tests/test_w5_member_candidates.py`:

| Action | Global Admin | PM (assigned) | PM (as member) | PM (other) | User (assignee) | User (member) | User (non-member) |
|---|---|---|---|---|---|---|---|
| `member.candidates` | allow | allow | **404** | **404** | **404** | **404** | **404** |

That row is `member.add`'s, copied deliberately — same `require_area("projects", write=True)`
dependency, same `authorize_project_write`, same generic 404 — and
`test_the_read_refuses_exactly_where_the_add_refuses` asserts the two statuses agree actor
by actor. The reason the read needs write authority at all is that it names **people**: a
project `member` may list the project's existing members (`member.list` above is
authority ≠ none) but may not enumerate accounts that are *not* members, which is an
account-directory read the platform otherwise reserves to `admin`.

Two consequences follow from "the read mirrors the write" and are asserted directly:

- An account the write would refuse is **never offered**. Inactive accounts (the write's
  generic 404) and anyone already holding a membership row (409 `ALREADY_MEMBER`) are
  excluded, including a `viewer` holding a stale `kind='manager'` row — excluded by *row*,
  not by resolved authority, because the write refuses by row too.
- `can_manage` is `_eligible_for_manager`, the write's own predicate, so it is `true`
  exactly where `POST /members` with `kind="manager"` returns 201 rather than 422
  `MEMBER_ROLE_NOT_ELIGIBLE` — rule 6 above (membership and account role are independent)
  is what makes that a separate field rather than something a client could infer.

No account field beyond `user_id`, `username`, `display_name`, `account_role` and
`can_manage` is exposed; the candidate payload inherits the `UserRef` allowlist rather than
widening it.
