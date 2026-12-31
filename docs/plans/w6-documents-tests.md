# W6 — Documents: tests and definition of done

**Status: Spec-only. Nothing in this file exists yet.** This is §12 of
[`docs/plans/w6-documents.md`](w6-documents.md), split out of it verbatim so the test and gate
contract — Raphael's requirements included — has one address that a row can be cited by. Section
numbering is kept (`§12`, `§12.1`, `§12.2`, `§12.3`) and every "row N" in the main plan means a row of
the table below. The plan owns the behaviour; this file owns the proof of it. Where the two disagree,
the plan is wrong until one of them is edited. Every bare `§n` below refers to a section of the main
plan, not of this file.

## 12. Tests and definition of done

All on **PG17 and SQLite**, and the PG half must be *proved* to have run on PG — `requires_pg`
fixtures fall back to SQLite silently, so compare skip counts or probe `db.get_bind().dialect.name`.

| # | Test | DoD line |
|---|---|---|
| 1 | **Mutation through every path.** Enumerate every route in the app, drive each with a document / revision / approval id; assert no revision, content or approval column ever changes and `delivery_documents` changes only `version`, `title`, `archived_at`, `updated_at` | "Revisions immutable, proven by a test that attempts mutation through every available path" |
| 1b | **Raw SQL is blocked by the triggers** (§3.4): `UPDATE` **and** `DELETE` against revisions, contents and approvals (6), plus a `project_id` / `created_by_user_id` update and a `DELETE` on `delivery_documents` (3) = **9 statements × 2 engines**, each raising from the database — PG from the migration, SQLite from `create_all`. Raphael marks a failure here **Critical** | the same line, at schema level |
| 2 | **Idempotent upload replay creates one revision.** *Sequential*: same key + same bytes twice → one row, **semantically identical JSON** (§10), `Idempotency-Replayed: true`, unchanged `version`, same `ETag` on both, and the PDF scan / image decode runs **once in total — exactly 1 `validate_upload` call for the first request and exactly 0 for the replay** (spy on `validate_upload`, asserting the per-request call count, not just the total), proving §5.4's order: fingerprint → `authorized_replay` (step 7) → validation only on a miss (step 8). Same key + a different title, note, filename, declared type or bytes (5 cases) → 409 `IDEMPOTENCY_KEY_REUSED`. Fresh key + stale `If-Match` → 412 | the "retried upload duplicates a revision" risk |
| 2b | **Two CONCURRENT identical uploads under one key** → **exactly one revision**, one **201** and one replay (`Idempotency-Replayed: true`, same `ETag`, semantically identical body), one `platform_idempotency_keys` row, `version` bumped once. Both lanes park at a bounded `threading.Barrier` **before** `lock_users` — after each has rolled back its authorization read, before the runner's first locking statement, a point both engines reach — so both pass the pre-lock lookup before either commits, which is the only interleaving that exercises the in-transaction recheck (`concurrency.py:1050-1068`) and the `(user_id, key)` UNIQUE. The barrier, the checkpoint log and the rule that a `BrokenBarrierError` **fails** the test are §12.2's. PG17 with two sessions; on SQLite the two lanes then serialize on the engine write lock *after* the barrier, and that serialization is asserted from the checkpoint log as the outcome rather than skipped or inferred from an abort | §5.4's replay store |
| 3 | **Authorization before ingestion.** An oversized body (cap + 1) from an unauthenticated / CSRF-less / `viewer` / member-authority caller answers 401 / 403 / 404 / 404, **never 413**, with the body unread | the generic-404 invariant |
| 3b | **Refusal precedence and streaming caps** (§5.4), split the way the rule is — the declared-length gate, then first-observed-wins. **(a) Declared length:** a 25 MiB body sent with an honest `Content-Length` → 413 `REQUEST_TOO_LARGE` (`request_max_bytes` 21037056), asserted to have been refused **before any body byte and before any part header** (the test server records how many body bytes it was asked for; the parser is spied on for zero part-header callbacks). **(b) First observed wins, driven chunked with no `Content-Length`** — the same 25 MiB body answers a *different* code per declared type, which is the whole point: `application/pdf` → 413 `DOCUMENT_TOO_LARGE` (`max_bytes` 20971520) at `20971521` part-body bytes; `text/plain` → 413 `DOCUMENT_TOO_LARGE` (`max_bytes` 1048576) at `1048577`; `application/zip` → **415** `DOCUMENT_TYPE_UNSUPPORTED` after fewer than 64 KiB were read, which is also the ordering proof that the cap comes from the part's own `Content-Type` before its body is consumed. Plus, still chunked: a PDF part of exactly `20971521` bytes in an otherwise small request → `DOCUMENT_TOO_LARGE`, **not** `REQUEST_TOO_LARGE`; a PDF part inside its cap plus >64 KiB of framing/text bytes → 413 `REQUEST_TOO_LARGE` at `21037057` observed bytes with **no** per-type cap exceeded; two `file` parts → 422 `MULTIPART_INVALID`; a complete, in-cap part failing validation → 422 `DOCUMENT_REJECTED`. **(c) Every one of those cases also asserts the refusal stopped the read**: the test server records total body bytes received and the response carries `Connection: close` — a case that drained the remainder, or read materially past the refusal point, **fails**. The old "25 MiB is always `REQUEST_TOO_LARGE`" assertion is gone: it is true only under (a) | §5.4's per-type cap promise and its no-drain rule |
| 4 | **Containment and cross-project denial** (§3.6). For every route naming a revision — download, revision detail, decision, restore — drive (a) a revision of another document **in the same project** and (b) one in **another project**: generic 404 both times, no `ETag`, no version in the body. Plus a document id from project B under project A's path, and a manager of B exporting A | the "export leaks across projects" risk |
| 5 | **Validation fixtures** against `validate_upload`, each asserted to the exact status + code + `details.reason` of §11: zero bytes; cap + 1 for each of the three caps; invalid UTF-8 as `text/plain`; text containing NUL; a PDF-sniffing payload declared `text/plain`; truncated PDF; PDF with no `%%EOF`; PDF with `/JavaScript`; PDF with `/Launch`; encrypted PDF; decode-bomb PNG; 17 MP PNG; animated WebP; a **real polyglot** (valid PNG carrying a valid ZIP central directory) driven **twice** — as `image/png` → **201** with no `PK\x05\x06` in the stored bytes, and as `application/pdf` → 422 `TYPE_MISMATCH`; a JPEG whose PNG re-encode exceeds 20 MiB; a **single-frame WebP** → **201**, stored `image/png` with a `.png` name; **plus Raphael's four PDF-scan fixtures**: a **hex-escaped name** (`/J#61vaScript`) → `PDF_ACTIVE_CONTENT` (proving §4.2 step 2 decodes before matching), **active content inside a FlateDecode `/ObjStm`** → `PDF_ACTIVE_CONTENT` (proving step 4 scans decoded bytes), a **non-`FlateDecode` `/ObjStm`** → `PDF_UNINSPECTABLE`, and an **inflate bomb** (a few KiB inflating past 50 MiB / 100:1) → `PDF_UNINSPECTABLE` with `max_inflated_bytes` — **23 fixture cases over 22 files** (the polyglot is driven under two declared types). Donatello's half | "Uploads validated; malformed fixtures rejected" |
| 5b | **The icon lane is untouched** (§4.3): `normalize_icon(raw)` with default arguments still rejects at 2 MiB, still fits 256 px, and can never raise `ICON_OUTPUT_TOO_LARGE`; existing icon route tests pass unchanged | the shared-helper change |
| 5c | **The PDF scan is bounded by its two numbers.** A 20 MiB PDF of a million tiny objects and a 20 MiB PDF of deeply nested streams each complete with peak memory within a constant factor of `20 MiB + 50 MiB` and allocate no object graph — asserted by `tracemalloc`, not by a clock. Plus: total inflated output never exceeds `52428800` across a file of many streams (a file of 60 × 1 MiB-inflating streams stops at the bound and answers `PDF_UNINSPECTABLE`), and the 100:1 ratio trips per stream independently of the total | §4.2's bounded-cost claim |
| 5d | **Text is byte-exact end to end** (§4.1). Upload a file containing `CRLF`, a lone `CR`, a UTF-8 BOM, a NUL-free NEL and no trailing newline; assert the stored `sha256` equals `sha256(raw)`, `size_bytes == len(raw)`, the download body is `raw` byte for byte and the export member is `raw` byte for byte. Fails if any normalization is reintroduced anywhere in the lane | §4.1's no-normalization rule |
| 6 | **Export round-trip** — the §8 assertions; a **spool-ceiling** case (a bundle that preflights under 500 MiB but spools over it answers 413 with no header sent) — reachable only by **fault injection**, since no fixture both passes the preflight and exceeds the ceiling: monkeypatch `document_storage.build_export_zip` to return a `bytes_written` over the ceiling, which is the one frozen value §8's final spool check reads, and assert the real `bytes_written` was under it first so the preflight is proved to have passed; a **preflight** case with 1000 maximum-length Unicode notes asserting the measured manifest byte length rather than a character estimate; and a **snapshot** case mutating the document from a second session while the export holds its snapshot, asserting the bundle is internally consistent with one point in time | "export round-trips" |
| 6b | **Audited reads** (§7): a forced audit-write failure answers **503 with no body bytes sent and no audit row**; a forced assembly failure writes **no** audit row; a success writes exactly one row whose `bytes` equals the response body length; and the SQLite snapshot is proved to be inside an explicit transaction (`connection.driver_connection.in_transaction`) | the custody trail |
| 7 | **Restore keeps history**: after restoring revision 1 over revision 3, revisions 1–3 are byte-identical, revision 4 exists with `restored_from_revision_id = 1` and the same `sha256`, and revision 1's approval is still attached to revision 1 | "Restore produces a new revision and leaves history intact" |
| 8 | **Audit rows queryable**: every §7 action writes exactly one row with the right `actor_user_id`, `project_id`, `resource` and `detail`; for writes, in the same transaction (a rolled-back write leaves none); "every decision on this document" is one indexed query | "Approvals audited against specific revision ids, queryable" |
| 9 | **The authz matrix**: every §6 row × the seven W4 columns end to end; the `MATRIX_ROUTE_COVERAGE:465` extension; and the **explicit** `test_every_delivery_get_route_is_walked` module-tuple extension, proved non-vacuous by removing one documents GET from the walk and seeing the gate fail | "Unauthorized documents return generic not-found" |
| 10 | **Capability ≡ the write**: for every `allowed_actions` key with a non-null `eligible`, the published `reason` equals the code the real write returns, including a state where two codes of the §5.2 precedence are live at once. **The 500-revision case is covered explicitly**: a document at the cap publishes `revision.restore` → `DOCUMENT_REVISION_LIMIT_REACHED` on a non-latest revision (and `REVISION_ALREADY_LATEST` on the latest) **and `document.upload_revision` → `DOCUMENT_REVISION_LIMIT_REACHED`**, and the real `POST …/restore` and `PUT …/revisions` both answer 409 `DOCUMENT_REVISION_LIMIT_REACHED` — seeded by inserting revisions directly, since 500 uploads is not a test. `document.upload_revision` is **partly decidable** (§5.2), so it carries its own four cases: an archived document publishes `DOCUMENT_ARCHIVED` and the write agrees; archived **and** at the cap publishes `DOCUMENT_ARCHIVED` (the precedence); a document with no standing refusal keeps `eligible: null` *and* accepts a well-formed upload, so `null` is the residual case rather than a missing check; and an unauthorized reader of an archived document still gets `{false, null, null}` | the `allowed_actions` contract |
| 11 | **`delete_user` refuses** an account referenced by a document, a revision or an approval — **3 cases × 2 engines** — with 409 `USER_HAS_DELIVERY_HISTORY`, and fails if any one `_HISTORY_REFERENCES` entry is removed | the `ON DELETE RESTRICT` choice |
| 12 | **Contract in sync**: `contracts/generate.sh`, `check_drift.sh` and `typecheck.sh` green in the same commit as the routes; the `meta.limits` key set pinned exactly; `_data_version` regression — `{"project": …}` still resolves with `version_key=None`, `{"document": …}` only with `version_key="document"` | "OpenAPI drift check green" |
| 13 | **Human-session-only decisions** (§5.5): a bearer JWT held by an admin, by this project's manager and by a non-member all get the identical 403 `APPROVAL_REQUIRES_HUMAN_SESSION` **before any lookup** (driven against a non-existent document id, expecting 403 not 404); a Viper token alone is 401; a cookie session succeeds; a cookie-session receipt **cannot be replayed by a bearer token**. Plus the real bodies of §11 rows 4–7 and 9, each asserted to be `HTTP_ERROR` and not a declared coded envelope | §1.5 / ADR 0005 item 7 |
| 14 | **Archive contract** (§5.8): `archive`/`unarchive` with no `If-Match` → 428, stale → 412, with no `Idempotency-Key` → success; a **repeat `archive` → 409 `DOCUMENT_ARCHIVED`**, the same code every other write on it gets; `unarchive` on an archived document succeeds | §9 |
| 15 | **Download and archive headers** (Raphael): every family answers `Content-Disposition: attachment` + `nosniff`, and `application/pdf` additionally answers `Content-Security-Policy: sandbox`; text answers `Content-Type: text/plain` even when stored as `text/markdown`; a re-encoded image downloads as `.png` with `Content-Type: image/png` and **no EXIF**, asserted on the stored bytes. **Header injection, driven explicitly**: upload names containing `CR`, `LF`, `CRLF`, `"`, `\`, `/`, `a"; filename="b`, `x%0d%0aSet-Cookie:%20y` and a 300-byte CJK name, then assert for each that (a) the response has exactly one `Content-Disposition` header, (b) its raw bytes contain no `0x0D` or `0x0A`, (c) no header the server did not intend is present, and (d) the pair is a valid RFC 6266 `filename*=UTF-8''…` plus a quoted ASCII fallback. **The same nine names are driven against both export routes' archive `Content-Disposition`** (§8), plus a project slug containing the same bytes | the §5.7 / §8 output contract |
| 16 | **UNIQUE handoff** (§10): `test_every_delivery_unique_constraint_is_mapped_to_a_conflict` green with its `structural` set unchanged, and both new mappings reachable — on PG by constraint name, on SQLite by column wording, asserted per engine | the §2.1 item 4 edit |

### 12.1 Seed — `scripts/seed_w6_e2e.py` (Donatello)

All synthetic, created **through the API** with the W5 seed guards, against a database URL read **from
the environment only** — no hard-coded path, no host-local path, in the seed or in this plan.

**8 documents, 10 revisions, 2 approvals, 1 archived document** — and that arithmetic is `3 + 6 + 1`,
checked rather than asserted (the earlier "7 documents, 10 revisions" was wrong: `3 + 5 + 1 = 9`).
**D1** — 3 revisions: r1 `approved`, r2 `rejected`, r3 a **restore of r1**
(`restored_from_revision_id = r1.id`, same `sha256`, undecided), which is Raphael's "≥ 3 revisions
incl. one approved, one rejected, one restored" and is only reachable in that order because a
decision must target the latest revision (§5.5). **D2–D7** — one document per **declared** type, 1
revision each, all six: `text/plain`, `text/markdown`, `application/pdf`, `image/png`, `image/jpeg`
and **`image/webp`** — the WebP one is a **successful upload** of a single-frame WebP, asserted to
store as `image/png` with a `.png` filename, so the only named WebP fixture is no longer the rejected
animation. All three image families read back `image/png`. **D8** — archived, 1 revision, so the
archived-list and archived-write states are reachable.

**Stored `original_filename` values are always sanitized** — §4.4 is mandatory, so no hostile name can
be a stored value. The adversarial names are therefore **inputs sent through the API**, with the
sanitized stored value asserted: `../../etc/passwd` → **`passwd.txt`** when sent as a text upload (no separator, no `..` segment, and §4.4 step 5 *always* sets the extension from the stored type, so a name with none gains one — the earlier `passwd` was wrong); a
300-byte CJK name → ≤ 255 bytes, extension preserved, no split codepoint; `CON.pdf` → `_CON.pdf`;
`photo.jpg` → `photo.png` (extension replaced by the stored type).

Rejection fixtures cannot be seed rows — the API refuses them by design — so they ship as files for
the E2E to upload. They are **exactly the 22 files / 23 cases of row 5 above**, which is the single list
of fixture → declared type → expected status/code/reason; it is not repeated here. Two of those cases
are **successes**, not rejections, and must be asserted as such: the **single-frame WebP** (201,
stored `image/png`, `.png` name) and the **real polyglot** as `image/png` (201, stored bytes carrying
no `PK\x05\x06`, because the re-encode from raw pixels drops the trailer; the same file declared
`application/pdf` is 422 `TYPE_MISMATCH`).

### 12.2 Approval race and revocation (Raphael), with the exact versions

Both engines. The document starts at **`version = 5`** with latest revision r3.

1. **Approve vs reject racing on r3, both holding the same original `If-Match: "5"`.** The two
   requests carry **distinct `Idempotency-Key` values** — they are different requests, and a shared
   key would make the loser a *replay* of the winner and test nothing. The winner's CAS (§10) bumps
   to 6 and answers **200**; the loser's CAS matches 0 rows and answers **412 `VERSION_CONFLICT`**,
   not 409 — §10's ordering puts a stale version ahead of every business refusal. Exactly **1**
   approval row.
2. **409 `REVISION_ALREADY_DECIDED`, tested separately and without a race**: re-read the document
   (now `version = 6`), send a second decision on r3 with the refreshed `If-Match: "6"` → 409, still
   exactly 1 approval row.
3. **409 `REVISION_NOT_LATEST`, tested separately**: upload r4 (`version` → 7), then decide the now
   superseded r3 with the refreshed `If-Match: "7"` → 409 `REVISION_NOT_LATEST`.
4. **Replayed `Idempotency-Key` with a different body** → 409 `IDEMPOTENCY_KEY_REUSED`, no second row.

**Synchronization is deterministic, never a sleep — and a broken barrier is a failure.** Every race
above and every revocation arm below meets at a **bounded `threading.Barrier(2)`** installed by a test
hook, placed at a point consistent with the runner's lock order (`concurrency.py:1030` is position 1;
the arms below name where each one parks). Each lane appends to a shared, mutex-protected
**checkpoint log** of `(lane, event, monotonic_ns)` — `auth.read_rolled_back`,
`barrier.entered`, `write.locks_acquired`, `write.perform_done`, `write.committed`,
`revoke.committed`, `lane.finished(status | exception)` — and **every assertion is made against that
log**, never against elapsed time. A test **fails** on: a `BrokenBarrierError`, any `wait`/`join`
timeout, a lane with no `lane.finished` record, or a checkpoint order other than the one the arm
states. A broken barrier proves neither serialization nor completion, so it can never be read as
"serialized and correct"; where an engine cannot produce an interleaving, the barrier is **moved to a
point that engine does reach** (before `lock_users`) rather than the abort being accepted as evidence.
The barrier is still `abort()`-ed in a `finally` so a failing test cannot hang — that abort is
cleanup, never a result. Threads are `daemon=True`, every `wait`/`join` carries a timeout, and no test
may assert "both were inside at once".

5. **Authorization revoked mid-write** — 4 arms: session logged out, account deactivated, role
   demoted, membership removed. Two barrier positions, and **both positions run on PG17 and on
   SQLite**; expectations differ by engine where the locks differ, and neither engine is skipped.

   **(a) Pre-lock revocation — both engines, same expectation.** The write lane parks **before
   `lock_users`**: its authorization read has rolled back and position 1 is not yet taken, a point
   every engine reaches, so this arm never depends on an interleaving SQLite cannot give. The
   revoking statement commits, the lane releases, takes the locks and re-resolves against the revoked
   state → **401 / 403 / 404** per the recheck contract (`authorize_attempt`), **nothing committed**:
   no revision row, no contents row, no idempotency receipt, `version` unchanged, no audit row. The
   log must show `revoke.committed` before `write.locks_acquired`, and the lane must have a
   `lane.finished` record carrying that status.

   **(b) Late revocation — parked after `perform`, before `lock_credential` (position 4).** What the
   locks already held decide the answer, so the expectation is stated per revocation kind:

   - **Revocations the locks serialize — deactivate, demote, membership removal, on both engines.**
     `lock_users` holds the actor's row `FOR SHARE` on PostgreSQL (`concurrency.py:337`), which blocks
     a role change, an `active` flip and a delete; the project lock serializes membership writes; on
     SQLite both sit behind the engine write lock. The revoking statement therefore **waits until this
     write commits**. Expected outcome: the write **succeeds** (201/200, exactly one revision, exactly
     one audit row, `version` bumped once), the revocation lands immediately after, and the **next**
     request from that caller is 401/403/404. The log must show `write.committed` before
     `revoke.committed`; a revocation that commits first here means the lock does not hold what this
     plan claims, and the test fails rather than adapting.
   - **Logout, on PostgreSQL** — the window `lock_credential` (`concurrency.py:407`) exists to close.
     `POST /platform/auth/logout` writes only `auth_sessions`, which positions 1–3 do not hold, so it
     **can** commit inside this window; the log is expected to show `revoke.committed` before
     `write.committed` is reached. `take_credential_lock`'s conditional no-op `UPDATE` then matches 0
     rows and raises `credential_unauthorized` (`concurrency.py:470`). Expected outcome: **401**, the
     whole transaction rolled back — no revision, no contents row, no receipt, no audit row,
     `version` unchanged.
   - **Logout, on SQLite** — the same logout serializes behind the engine write lock, so it cannot
     commit inside the window at all. Expected outcome: the serialized one — the write **succeeds**
     and the next request is 401. Asserted by dialect (`db.get_bind().dialect.name`), with the PG
     expectation above asserted on PG, so a silent SQLite fallback cannot pass as the PostgreSQL case.
   - A **bearer-credential** lane has no `auth_sessions` row to lock and needs none
     (`lock_credential`'s own reasoning), so its expectation is the serialized one on both engines.

### 12.3 Tab gate (Michelangelo builds, Raphael runs)

- **Every reachable error state has a forceable UI state**: the **43** states of §11 (33 rows minus
  row 27, plus its 11 `DOCUMENT_REJECTED` reasons) at **1440 / 390 / 320 px**, **light and dark** =
  **258 states**, each driven by a mocked response carrying that exact status, code and
  `details.reason`. Row 31's 500 `INTERNAL_ERROR`, row 23b's `REQUEST_TOO_LARGE` and rows 4–9's
  401/403/404 are included: an unexplained blank panel is the failure these prevent.
- **Mobile is read-only** at 390 px and 320 px: no create, upload, restore, archive, approve, reject
  **or export** control rendered or reachable by keyboard (§5.8).
- **The 860/861 px boundary is tested on both sides** (Raphael): at **860 px** the tab is read-only —
  list, history, approval state and single-revision download only, with every write control absent
  from the DOM and unreachable by keyboard — and at **861 px** the same account on the same document
  sees the write controls rendered and focusable. Both widths then drive a real write request with
  the UI bypassed, and **the server answers identically at both** (201/200 when authorized, 404 when
  not): the viewport is a `web/` scope restriction, never an authorization rule, so a read-only
  mobile UI must never be the only thing preventing a write.
- **No-access is indistinguishable from missing**: a document id the caller cannot see and one that
  does not exist produce the same body, headers and query count (asserted server-side).
- `original_filename` is **rendered as escaped text** (D8), never a link target, a path or markup.

