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
| `member.candidates` | allow | allow | **404** | **404** | **404** | **404** | **404** |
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
Its `member.candidates` row in the table above is `member.add`'s, deliberately — same
`require_area("projects", write=True)` dependency, same `authorize_project_write`, same
generic 404 — and `test_the_read_refuses_exactly_where_the_add_refuses` in
`backend/tests/test_w5_member_candidates.py` asserts the two statuses agree actor by actor.
The reason the read needs write authority at all is that it names **people**: a project
`member` may list the project's existing members (`member.list`, authority ≠ none) but may
not enumerate accounts that are *not* members, which is an account-directory read the
platform otherwise reserves to `admin`.

Two consequences follow from "the read mirrors the write" and are asserted directly:

- An account the write would refuse is **never offered**. Inactive accounts (the write's
  generic 404) and anyone already holding a membership row (409 `ALREADY_MEMBER`) are
  excluded, including a `viewer` holding a stale `kind='manager'` row — excluded by *row*,
  not by resolved authority, because the write refuses by row too.
- `can_manage` is `_eligible_for_manager`, the write's own predicate, so it is `true`
  exactly where `POST /members` with `kind="manager"` returns 201 rather than 422
  `MEMBER_ROLE_NOT_ELIGIBLE` — rule 6 above (membership and account role are independent)
  is what makes that a separate field rather than something a client could infer.

A candidate carries exactly four fields — `user_id`, `username`, `display_name` and
`can_manage` — and no more. `account_role` is **not** among them: the account tier is a
directory fact reserved to `admin`, and `can_manage` already answers the only question
about it a project manager may ask.

## Documents (W6) — **Built**

This section is the authorization half of `docs/plans/w6-documents.md` §6, and the table
below is **rendered from `MATRIX` in `backend/tests/test_w6_authz.py`** — every cell is
one parametrized test driving the real route, and
`test_row9_the_doc_mirrors_this_table_verbatim` asserts this file contains the rendered
table verbatim, so it cannot drift from the enforced behaviour. The three `[Proposed]`
owner decisions the rows depend on (D1 validate-only PDFs, D5 self-approval, D6 audited
downloads) are **built against their defaults**, pending sign-off before merge.

The columns are the same seven as the main table, and the rules are the same rules:
project authority is resolved per request from the live `users.role` **and** the
membership row, and every refusal that is not a business conflict on a visible object is
the generic 404.

| Action | Global Admin | PM (assigned) | PM (as member) | PM (other) | User (assignee) | User (member) | User (non-member) |
|---|---|---|---|---|---|---|---|
| `document.list` | allow | allow | allow | **404** | allow | allow | **404** |
| `document.read` | allow | allow | allow | **404** | allow | allow | **404** |
| `document.revisions` | allow | allow | allow | **404** | allow | allow | **404** |
| `revision.download` | allow | allow | allow | **404** | allow | allow | **404** |
| `document.export` | allow | allow | allow | **404** | allow | allow | **404** |
| `documents.export` (project) | allow | allow | allow | **404** | allow | allow | **404** |
| `document.create` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `document.upload_revision` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `revision.restore` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `document.archive` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `document.unarchive` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `revision.approve` | allow | allow | **404** | **404** | **404** | **404** | **404** |
| `revision.reject` | allow | allow | **404** | **404** | **404** | **404** | **404** |

Read-and-download is the one place documents are **wider** than the W4 writes: any
project member may read, download and export, because a document is evidence the project
carries and a member who cannot read it cannot do the work. Everything that *changes*
custody — create, new revision, restore, archive, approve, reject — needs `can_manage`
(`kind='manager'` **and** a live `users.role` of `admin`/`manager`) or a Global Admin.

`revision.approve` and `revision.reject` carry one further restriction the seven columns
cannot express: they accept a **cookie session only**, so a caller who is `allow` above
but authenticated with a bearer JWT is refused 403 before any row is read (rule 1). The
published `allowed_actions` map says the same thing: both keys answer
`{authorized: false, eligible: null, reason: null}` to a bearer caller whatever the
document's state, because advertising a write that necessarily answers 403 would be a
capability the write cannot honour.

The table is device-independent. Mobile read-only (≤ 860 px) is a `web/` scope
restriction, not an API rule: the delivery API does not distinguish viewports, and
`allowed_actions` plus the write guards enforce the same authority on every screen. The
gate therefore drives **861 px and 860 px** on both sides of the boundary and then issues a
real write with the UI bypassed at each width, asserting the **server answers identically**
— a read-only mobile UI must never be the only thing preventing a write.

Seven rules this surface adds, each of which is a test in the W6 plan's test contract,
`docs/plans/w6-documents-tests.md` §12:

1. **Approval requires a cookie session**, enforced by a named dependency rather than
   inferred. `X-Viper-Token` does not authenticate a platform route at all, but a *user
   bearer JWT* does — `require_area` resolves through `require_view` →
   `get_current_user`, which accepts a bearer token as readily as a cookie — so "no Viper
   token" is **not** "human session". The decision route therefore depends on
   `human_session_user` (`backend/app/platform/documents/routes.py`), which reads
   `RequestCredential.kind` (recorded by the auth dependency itself) and refuses anything
   but `"session"` with **403 `APPROVAL_REQUIRES_HUMAN_SESSION`**. Three properties are
   part of the rule. It depends on `require_view` — authentication and the
   password-change gate — and **not** on the area gate, then re-applies the area's write
   authority itself: otherwise a `viewer` holding a bearer token would be refused 404
   while a `manager` holding one got 403, which would make the refusal depend on the
   caller's role. It runs **before any object is looked up**, so a bearer-holding project
   manager and a bearer-holding stranger get the identical 403 and membership is never
   disclosed. And an idempotent **replay re-checks the kind**, because the credential is
   captured by the route's `route_authorize` closure, which `authorize_attempt` calls on
   every replay exit.
2. **A decision is never the uploader's.** The account that uploaded a revision is
   proposed to be refused **409 `SELF_APPROVAL_FORBIDDEN`** on deciding it, mirroring "an
   assignee can submit but cannot accept". That self-refusal is a 409 and not a 404 for
   the same reason `SELF_ACCEPTANCE_FORBIDDEN` is: the actor demonstrably uploaded the
   revision, so hiding it would be theatre. **It is an open owner decision (plan §14,
   D5), carrying a `[Proposed]` default that is built against pending sign-off: forbidden
   unless the approver is a Global Admin** — otherwise a single-manager project needs an
   admin to approve its own documents.
3. **A decision is about the latest revision.** There is no current-revision pointer —
   the latest revision is the highest `revision_no` — so deciding a superseded revision is
   **409 `REVISION_NOT_LATEST`**, and a revision already carrying a decision is **409
   `REVISION_ALREADY_DECIDED`**: one decision per revision, enforced by a unique
   constraint on `revision_id`. Both fire only on an object the actor can already read.
   A revision is always loaded by `(document_id, revision_id)`, never by `id` alone, so a
   revision belonging to another document — in this project or any other — is the generic
   404 on every route that names one (plan §3.6).
4. **Content is served only by an authorized endpoint.** There is no signed URL, no token
   in a query string and no public path. Document bytes live **in the database**, in a
   `delivery_document_revision_contents` table, exactly as project icons already do —
   there is no filesystem path, no blob store and no static mount to misconfigure. A
   download is authorized on every request, exactly as `GET /{project_id}/icon` is, and it
   always answers `Content-Disposition: attachment` with `nosniff`; text is always served
   as `text/plain`, never `text/markdown` and never inline, because an inline render of
   stored bytes from the app's own origin would be a content channel into the session. A
   PDF additionally answers `Content-Security-Policy: sandbox`, because a PDF is
   **validated, not sanitized** — the scan refuses active content and refuses anything it
   cannot inspect (**422 `PDF_UNINSPECTABLE`**), but it rewrites nothing (plan §4.2, owner
   decision D1, `[Proposed]` default: validate only).
5. **Export is authorized per project, and only per project.** There is no cross-project
   export route. A `document_id` that belongs to another project is the generic 404,
   decided *after* the project's own authorization, so the refusal is only ever about
   existence. Authority is **re-resolved inside the export's read snapshot from fresh
   database rows** — `populate_existing`, never a cached ORM object, because
   `SessionLocal` uses `expire_on_commit=False` — for the same reason writes re-resolve
   under their locks (plan §7). Exports, and downloads if owner decision D6 lands, each
   write one audit row recording a **successfully prepared response**: the row is written
   in its own short write transaction *after* the bytes are assembled and *before* any
   header is sent, and if that write fails the request answers 503 and sends nothing.
   Download auditing is owner decision D6, `[Proposed]` default **yes**, built against.
6. **Archiving hides, it never withholds.** An archived document is dropped from the
   default list and refuses every write with **409 `DOCUMENT_ARCHIVED`** — including a
   repeat `archive`, so there is exactly one archived-document refusal code — **except
   `unarchive`, which is explicitly exempt**, or archiving would be irreversible. Reads,
   downloads and exports still succeed for everyone the table allows: hiding evidence from
   the people who may see it is the opposite of custody. Nothing in W6 deletes a revision,
   its content or an approval; all three tables are append-only at the database level, by
   triggers that block `UPDATE` and `DELETE` on PostgreSQL and on SQLite alike, and
   `delivery_documents` itself may only ever change `version`, `title`, `archived_at` and
   `updated_at` (plan §3.4). Retention and purge are owner decision D7, `[Proposed]`
   default **no purge in W6**, built against.
7. **A capacity refusal is part of the restore contract.** A document is capped at **500
   revisions**, so `revision.restore` — authorized exactly as the table says — can still
   be refused **409 `DOCUMENT_REVISION_LIMIT_REACHED`**, and so can a new revision upload.
   Its precedence is fixed: `DOCUMENT_ARCHIVED` → `REVISION_ALREADY_LATEST` →
   `DOCUMENT_REVISION_LIMIT_REACHED`, the document-level refusal first, then the request
   that is a no-op, then capacity. The read-time `allowed_actions` map publishes exactly
   that code, and row 10 of `docs/plans/w6-documents-tests.md` drives the real write at
   the cap to prove the two agree (plan §5.2, §5.6, §11).

Four mechanical notes, each of which is now a landed edit rather than a plan:

- The table above is deliberately **not** part of the main table at the top of this file.
  That one is rendered from `MATRIX` in `backend/tests/test_w4_authz_matrix.py` and pinned
  verbatim by `test_the_doc_mirrors_this_table_verbatim`, so editing it without editing the
  test breaks the gate. The W6 rows therefore have their own `MATRIX`, their own renderer
  and their own mirror test, in `backend/tests/test_w6_authz.py`.
- A new route under `/api/v1/platform/projects` meets **two** route-enumerating gates, and
  they do not behave alike. `test_every_delivery_route_is_covered_by_the_matrix` walks
  `app.routes` filtered on that prefix, so it **does** fail closed; `MATRIX_ROUTE_COVERAGE`
  has been extended with all thirteen document routes.
  `test_every_delivery_get_route_is_walked` in `backend/tests/test_w5_timestamps.py`
  enumerates **only named modules**, so it does **not** discover a new router and a new read
  route would silently pass it by: that module tuple has been extended with the documents
  router in both of its comprehensions, and
  `test_row9_the_timestamps_walk_extension_is_not_vacuous` proves the extension is real by
  removing one documents GET from the walked set and watching the comparison fail.
- The 403 of rule 1 is the one refusal on these routes that is neither a generic 404 nor a
  business conflict, so `DELIVERY_ERROR_RESPONSES`
  (`backend/app/platform/delivery/routes.py`) — which declared 400/409/412/422/428/503 only
  — has gained 403, alongside the 408/413/415 the upload and export routes add. The 401, the
  generic 404 and the 500 stay **undeclared**: the first two carry `HTTP_ERROR`
  (`backend/app/main.py:169`) and the 500 carries
  **`INTERNAL_ERROR`**, which the platform middleware emits for any unhandled failure
  (`backend/app/main.py:243`) — neither is a member of `DeliveryErrorCode`
  (`backend/app/schemas.py:115`), so declaring a coded envelope for them would publish a
  schema the real response fails.
- The **generic 403s cannot** stay undeclared the same way, because 403 *is* declared and OpenAPI
  gives a status one schema for every body that arrives with it (pre-merge review, 2027-01-01). A
  disabled account and a missing or wrong CSRF token (`backend/app/auth.py:265-267`) carry
  `HTTP_ERROR` through the `HTTPException` handler, and all 27 operations that publish a 403 — six
  of them document writes — published a schema those bodies fail. `DELIVERY_ERROR_RESPONSES[403]`
  is now `Union[HttpErrorEnvelope, DeliveryErrorEnvelope]`, the shape 422 already carries.
  `HttpErrorEnvelope` is declared for OpenAPI only: no response body, code or header changed, and
  the branches are mutually exclusive since `HTTP_ERROR` is not a `DeliveryErrorCode`. The real
  bodies are validated against the published schema in
  `backend/tests/test_w6_final_review_fixes.py`, which also sweeps every 403-declaring operation.
- The two UNIQUE constraints W6 adds — `uq_delivery_document_revision_number` and
  `uq_delivery_document_approval_revision` — are both mapped in
  `_INTEGRITY_CONFLICTS`, with the PostgreSQL constraint name *and* the SQLite column
  wording, so `test_w4_review1_fixes.py`'s mapping gate needs **no new structural
  exemption**. With
  no current-revision pointer there is no containment UNIQUE, and the contents table keys
  on a primary key rather than a `UniqueConstraint`.
