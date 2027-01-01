# W6 — Documents: immutable revisions, approvals, restore and export

**Status: Spec-only. Nothing in this file exists yet.** Written against `main` `a74c770` (W5, PR #21).
Round 4 folds Donatello's agreed 05:09 position (PDF scan, idempotency store), Michelangelo's API
asks, Raphael's gate requirements including his 05:09 additions, and the round-3 Codex review; these
override earlier drafts wherever they conflict. Every `path:line` was re-read in the base tree.
**Built** = exists at `a74c770`; **Spec-only** = planned here; **Proposed** = still needs another
lane's or the owner's agreement.

| Section | State |
|---|---|
| §3 schema, §4 storage | **Agreed** with Donatello (his position, reconciled here) |
| §5 API | **Agreed** with Michelangelo (his asks, reconciled here) |
| §6 authorization | **Proposed** — mirrored into `docs/authz-matrix.md` |
| §7–§11 audit, export, concurrency, limits | **Spec-only** |
| [§12 tests and gate](w6-documents-tests.md) — this plan's test contract, split out | **Spec-only** |
| `run_write`, `icons.py`, `audit_logs`, `permissions.py` | **Built**, reused unchanged except §2.1 |

## 1. Invariants this plan does not get to change

1. **Three roles only** — `admin`, `manager`, `viewer` (`models.py:14`). Project authority
   (`admin | manager | member | none`) is resolved per request from the live `users.role` **and** the
   membership row (`concurrency.py:249-270`). Documents live in the existing `projects` area
   (`permissions.py:83-93`): no new area, no fourth tier.
2. **Generic 404** — denied area, authority `none`, a missing row and a cross-project or
   cross-document id are one indistinguishable response: `code = "HTTP_ERROR"`, `message = "Not found"`.
3. **Envelope is exactly `{data, meta, error}`** (`schemas.py:79`); `details` renders `{}`, never
   null; 422 bodies nest under `error.details.errors`. The binaries of §5.7 and §8 are the only
   non-envelope payloads, as `GET /{project_id}/icon` already is.
4. **ADR 0003 writes.** Every *update* takes `If-Match` (missing → 428 `IF_MATCH_REQUIRED`,
   `concurrency.py:158`; stale → 412 `VERSION_CONFLICT`) and accepts `Idempotency-Key`; creates make
   the key **required** and take no `If-Match` (`delivery/routes.py:1116-1167` never calls
   `parse_if_match`).
5. **Approval stays human** (ADR 0005 item 7), enforced by a credential-kind dependency, not inferred:
   `require_area` resolves through `require_view` → `get_current_user` (`auth.py:199-253`), which
   accepts a user bearer JWT as readily as a cookie, so "no Viper token" is not "human session" (§5.5).
6. **Never fetch a remote URL on a user's behalf**; content arrives as request bytes or not at all.
   **No secrets or PII** beyond user ids and the names W5 already publishes. **Every datetime carries
   a UTC offset**, enforced by the `PlatformModel` base validator.

## 2. Lane ownership (strict OWN ONLY)

| Lane | Paths |
|---|---|
| **Leonardo** — routes, schemas, authz, audit, export assembly, published contract | `backend/app/platform/documents/` (new), `permissions.py`, `contracts/**`, `docs/plans/w6-documents.md`, `docs/authz-matrix.md`, `docs/API.md`, ROADMAP status lines, **plus every edit in §2.1** |
| **Donatello** — tables, migration, validation, seed | `models.py`, `migrations/**` (new **PG-only** revision, upgrade **and** downgrade on a disposable PG17), `icons.py` (§4.3), `document_storage.py` (new), `scripts/seed_w6_e2e.py` (new) |
| **Michelangelo** — the Documents tab | `web/**`, `design/mockups/**` |
| **Raphael** — the gate, on the folded `wave6` tip only | — |

**SQLite is not Alembic.** `migrations/env.py` refuses any non-PG URL and SQLite gets its schema from
`Base.metadata.create_all` (`bootstrap.py:init_db:213`), so the migration is PG17-only and the SQLite
half — tables *and* the triggers of §3.4 — rides `create_all` via
`event.listens_for(<table>, "after_create")` + `DDL(...).execute_if(dialect="sqlite")`. There is **no
existing `after_create` DDL in the tree**: a new pattern, needing its own test on a fresh file-backed
SQLite database.

### 2.1 Shared-file edits — Leonardo's, each outside a routes+schemas+tests allowed-file list

| # | File | Edit |
|---|---|---|
| 1 | `main.py:25` | `_EXPOSED_PLATFORM_HEADERS` gains `Content-Disposition` and `X-Sigma-Manifest-SHA256`. There is no CORSMiddleware; that tuple, applied at `main.py:248`, is the whole mechanism |
| 2 | `schemas.py:115` | the new `DeliveryErrorCode` members of §11 |
| 3 | `delivery/routes.py:110-125` | `DELIVERY_ERROR_RESPONSES` gains **403, 408, 413, 415**; today 400/409/412/422/428/503 only |
| 4 | `delivery/concurrency.py` | the `version_key` ETag hook of §5.2 (threaded `run_write` → `_attempt_write` → `authorized_replay` → `_read_receipt` → `_data_version:648`, used at `:699` and `:1096`); **two** new `_INTEGRITY_CONFLICTS` entries (`:70-121`, §10) |
| 5 | `delivery/cleanup.py:38-56` | `_HISTORY_REFERENCES` gains the three document person-references (§3.6). Without it, SQLite user-deletion protection for document history **does not exist at all** (`models.py:348-351`: SQLite enforces no FKs) |
| 6 | `test_w5_timestamps.py:345,351,361` | the module tuple `(delivery_routes, delivery_tasks)` gains the documents router, in **both** comprehensions |

401, the generic 404 and the 500 are **not** declared in `DELIVERY_ERROR_RESPONSES`: the first two
carry `HTTP_ERROR` (`main.py:169`) and the 500 carries `INTERNAL_ERROR` (`main.py:243`), neither a
member of `DeliveryErrorCode`, so a coded envelope would publish a schema the real response fails.
[test row 13](w6-documents-tests.md) asserts the real bodies.

**403 is the exception, and this section's earlier claim — "the declared 403 therefore describes
only `APPROVAL_REQUIRES_HUMAN_SESSION`" — was wrong** (pre-merge review, 2027-01-01). A status that
declares a response has *one* schema for every body arriving with it, so the generic 403s
(`"Account is disabled"`, `"CSRF token missing or invalid"`, the password-change gate) could not
stay undeclared beneath a coded declaration: on 27 operations, six of them document writes, the
document published a schema those real bodies fail. `DELIVERY_ERROR_RESPONSES[403]` is therefore
`Union[HttpErrorEnvelope, DeliveryErrorEnvelope]` — exactly the shape 422 already carries, for
exactly the same reason. `HttpErrorEnvelope` (`delivery/schemas.py`) is an OpenAPI-only model whose
`code` is `Literal["HTTP_ERROR"]`: nothing constructs it, no response body and no header changed,
and the two branches stay mutually exclusive because `HTTP_ERROR` is not a `DeliveryErrorCode`.
401, 404 and 500 declare no response at all, so they still need no model.

The two **route-enumerating gates** differ.
`test_w4_authz_matrix.py::test_every_delivery_route_is_covered_by_the_matrix:588` walks `app.routes`
filtered on `/api/v1/platform/projects`, so it **does** fail closed and will fail until
`MATRIX_ROUTE_COVERAGE:465` is extended. `test_w5_timestamps.py::test_every_delivery_get_route_is_walked:345`
enumerates **only two named modules** and silently skips a new router — hence edit 6, proved
non-vacuous by [test row 9](w6-documents-tests.md).

## 3. Schema — Donatello's position, reconciled

Four new tables. **No current-revision pointer**: the latest revision is the highest `revision_no`,
which removes a mutable pointer and every race on it. **No `kind` column** (D3 decided: dropped).
Three naming reconciliations, stated once: his `actor_id` is written `actor_user_id` (the repo
convention, cf. `audit_logs.actor_user_id`); his decision values `approve|reject` are stored *and*
published as `approved|rejected`, so no mapping layer exists; free text is `note` on both revisions
and approvals, never "comment".

### 3.1 `delivery_documents` — the only mutable table

| Column | Type | Notes |
|---|---|---|
| `id` | `Integer` PK | `SQLITE_AUTOINCREMENT` (`models.py:43`), as every delivery table |
| `project_id` | FK → `delivery_projects.id` `ON DELETE RESTRICT` | §3.4 makes deleting history impossible, so a cascade would only turn a refusal into a trigger abort |
| `title` | `String(200)` NOT NULL | free text, **not** unique |
| `created_by_user_id` | FK → `users.id` `ON DELETE RESTRICT` | users are **hard-deleted** (`routes.py` `DELETE /users/{id}`), so history references must not be erasable |
| `archived_at` | `DateTime(timezone=True)`, nullable | the soft flag of §9 |
| `version` | `Integer` NOT NULL default 1, CHECK `>= 1` | the `ETag`/`If-Match` token, bumped by every write to the aggregate (`delivery_projects.version:391` semantics) |
| `created_at` / `updated_at` | `TimestampMixin` | |

Index `ix_delivery_documents_project_archived_id` on `(project_id, archived_at, id)` — the default
list filters archived out and orders on a total order ending in `id`.

### 3.2 `delivery_document_revisions` — append-only

| Column | Type | Notes |
|---|---|---|
| `id` | `Integer` PK | |
| `document_id` | FK → `delivery_documents.id` `ON DELETE RESTRICT` | |
| `revision_no` | `Integer` NOT NULL, CHECK `>= 1` | monotonic **per document** from 1, capped at 500 (§11) |
| `content_type` | `String(80)` NOT NULL | CHECK against the **four stored** types of §4.1 |
| `size_bytes` | `Integer` NOT NULL, CHECK `> 0` | of the stored bytes |
| `sha256` | `String(64)` NOT NULL | of the stored bytes, after any re-encode |
| `original_filename` | `String(255)` NOT NULL | the **final stored** name from `validate_upload` (§4.4), ≤ 255 bytes UTF-8 |
| `note` | `Text` NOT NULL default `""` | ≤ 2000 **bytes** UTF-8 |
| `restored_from_revision_id` | `Integer` nullable, FK → self `ON DELETE RESTRICT` | set by §5.6 |
| `created_by_user_id` | FK → `users.id` `ON DELETE RESTRICT` | |
| `created_at` | `DateTime(timezone=True)` NOT NULL | no `updated_at`, no `version`: rows never change |

`UniqueConstraint("document_id", "revision_no", name="uq_delivery_document_revision_number")`; index
`ix_delivery_document_revisions_document` on `(document_id, revision_no)`; precedent
`delivery_scope_baselines` (`models.py:575-611`). `original_filename` and `note` are **Leonardo's two
additions** to Donatello's column list, required by published contracts (§5.1, §5.7) and changing
nothing in his enforcement model.

### 3.3 `delivery_document_revision_contents` — append-only

`revision_id` `Integer` **PK**, FK → `delivery_document_revisions.id` `ON DELETE RESTRICT`; `data`
`LargeBinary` NOT NULL. Bytes live **in the database**, exactly as project icons do: there is **no
filesystem path, no content-addressed blob store, no `storage_key`, no `documents_root` setting and no
static mount** anywhere in W6, and the separate table keeps list and history reads from ever pulling
content. `revision_id` is a primary key, not a `UniqueConstraint`, so the one-to-one adds no new
UNIQUE (§10). A revision row whose contents row is missing is a **500**, not a 404: a system fault,
and 404 would hide it.

### 3.4 Append-only — database triggers on both engines

Code-only enforcement is not acceptable. `UPDATE` **and** `DELETE` are blocked on revisions, contents
and approvals, and `delivery_documents` is restricted:

| Table | PostgreSQL | SQLite |
|---|---|---|
| revisions, contents, approvals | one plpgsql `RAISE EXCEPTION` function + `BEFORE UPDATE OR DELETE … FOR EACH ROW`, created in `upgrade()`, dropped in `downgrade()` | `CREATE TRIGGER … BEFORE UPDATE`/`BEFORE DELETE … BEGIN SELECT RAISE(ABORT,'…'); END;` via §2's `after_create` DDL |
| `delivery_documents` | `BEFORE UPDATE` allows changes to **`version`, `title`, `archived_at`, `updated_at` only** and refuses any change to `id`, `project_id`, `created_by_user_id`; `BEFORE DELETE` refuses every row | the same, as two `RAISE(ABORT)` triggers |

Consequences that are contract, not side effects: every FK above is `RESTRICT`, because a cascade *is*
a DELETE the trigger would abort; and `platform/documents/` contains no `UPDATE` or `DELETE` against
revisions, contents or approvals — no PATCH route, no DELETE route, no admin override — so the
triggers are a backstop for a bug, not the design. [Test rows 1 and 1b](w6-documents-tests.md) prove both.

### 3.5 `delivery_document_approvals` — append-only

`id` PK · `revision_id` FK → revisions `ON DELETE RESTRICT` NOT NULL — **the decision is about a
revision, never "the document"** · `decision` `String(16)` CHECK `in ('approved','rejected')` ·
`actor_user_id` FK → `users.id` `ON DELETE RESTRICT` · `note` `Text` default `""`, ≤ 2000 **bytes**
UTF-8, required non-empty for `rejected` (API-level) · `created_at` NOT NULL.

`UniqueConstraint("revision_id", name="uq_delivery_document_approval_revision")` — one decision per
revision; a second is 409 `REVISION_ALREADY_DECIDED` (a decision is not reversible; a reversal is a
new revision). Index `ix_delivery_document_approvals_revision_created` on
`(revision_id, created_at, id)`. "Every decision on this document" joins through revisions on the
`(document_id, revision_no)` index — there is no denormalized `document_id`, per Donatello's
position. **Supersession is derived, never stored**: a decision is current when its revision is the
highest `revision_no`; nothing is updated when a new revision lands, which is what keeps all three
tables append-only.

### 3.6 Containment and `delete_user`

A revision id is only meaningful inside its document. With no pointer there is **no composite FK and
no containment UNIQUE** — enforcement is the service layer, the only mechanism that behaves
identically on both engines (`models.py:348-351`): every revision is loaded by `WHERE id =
:revision_id AND document_id = :document_id`, never by `id` alone, on **download, decision, restore,
export and every approval reference**, and a miss is the generic 404 ([test row
4](w6-documents-tests.md)).

**Containment is resolved before the precondition and before the body** on every route that names a
document. A missing or cross-project document id answers the generic 404 **before** `If-Match` is
parsed (so it is never a 428 or a 412 confirming the row exists and carrying
`details.current_version`) and, on `PUT …/revisions`, before one byte of the upload is read (so it is
never the 413 or 422 the body would have earned). The pre-body lookup is advisory like every pre-lock
read: `perform` reloads the document under the locks, and that reload is the containment check that
counts.

`_HISTORY_REFERENCES` (`cleanup.py:38-56`) gains exactly three entries —
`delivery_document.created_by_user_id`, `delivery_document_revision.created_by_user_id`,
`delivery_document_approval.actor_user_id` — which is what makes `delete_user` answer 409
`USER_HAS_DELIVERY_HISTORY` (`routes.py:1723`) on both engines. `cleanup_user_delivery_rows` is
**not** extended: nothing here is a membership, a replayable key or a nullable attribution, and
nulling any of it would be the erasure RESTRICT exists to prevent.

## 4. Validation and storage — Donatello's module

### 4.1 Families, limits and stored types

| Family | Declared types | Validation | Stored as | Input cap |
|---|---|---|---|---|
| Text | `text/plain`, `text/markdown` | strict UTF-8 (no BOM-sniff fallback), reject NUL — **no line-ending normalization of any kind** | **byte-exact as uploaded**, declared type preserved | `1048576` (1 MiB) |
| Image | `image/png`, `image/jpeg`, `image/webp` | the icon pipeline (§4.3): magic sniff, header-dimension and bomb checks, single frame, strip metadata, re-encode | **`image/png`** — `icons.py:470` does `clean.save(buffer, format="PNG")` unconditionally, so every image family stores as PNG and metadata is gone by construction | `10485760` (10 MiB), `16000000` px |
| PDF | `application/pdf` | **bounded decoding scan** (§4.2) | **as uploaded** — *validated, not sanitized* (D1) | `20971520` (20 MiB) |

**Six declared types, four stored types.** The `content_type` CHECK of §3.2 is exactly
`('text/plain','text/markdown','application/pdf','image/png')`. Preserving JPEG or WebP on output
would need a new format parameter in `icons.py`; W6 does not add one.

**Text is stored and served byte-exact.** No CRLF→LF, no CR→LF, no BOM strip, no trailing-newline
fix — anywhere, ever; `sha256` and `size_bytes` are over the raw uploaded bytes and a download or an
export member is those same bytes, so a client that hashes what it uploaded gets the digest the API
publishes. (Donatello's position; the earlier "normalize CRLF/CR → LF" wording is withdrawn.) Caps
are enforced **on the streamed bytes as they arrive**, never on `Content-Length`, and the applicable
cap is chosen by the **declared** type read from the file part's own headers before its body is
consumed — so one unambiguous `details.max_bytes` always exists (§11). §5.4 owns the exact ordering,
the outer request-envelope ceiling and the refusal precedence.

### 4.2 PDF — a bounded decoding scan, fail closed

**Validated, not sanitized** (D1). This is a **heuristic gate, not a parser**: it refuses obvious
active content, refuses anything it cannot see into, and rewrites not one byte. Donatello's agreed
05:09 scan, exactly:

1. **Structure** — the header is `%PDF-1.0` through `%PDF-2.0`
   (`document_storage.py:452`, `%PDF-(?:1\.[0-9]|2\.0)`): **2.0 is accepted**, and `%PDF-0.9`,
   `%PDF-2.1` and `%PDF-3.0` are not. `%%EOF` within the last 1024 bytes. A damaged or missing
   trailer, or a version outside that set, is `PDF_MALFORMED`.
2. **Name-escape normalization before matching** — a PDF name may hex-escape any character, so
   `/J#61vaScript` *is* `/JavaScript`. Every **well-formed** `#xx` escape inside a name token is
   decoded **before** the token is compared, on raw and decoded bytes alike. A `#` that is **not**
   followed by two hex digits is not an escape: it **stays the literal bytes it is** and is *not*
   `PDF_MALFORMED` (`document_storage.py:583`). Refusing it would reject every producer that writes
   an XMP namespace URI ending in `#`, and keeping it literal is safe because decoding can only make
   a token *shorter* — a `#` left alone can fail to be a watched name, never hide one.
3. **Bounded inflate** — every `FlateDecode` stream is inflated with stdlib **`zlib`** (no new
   dependency) under two hard bounds per file: **`52428800` (50 MiB) inflated in total** and a
   **100:1** inflated-to-compressed ratio on any single stream. Inflation stops at either bound.
4. **Scan the decoded bytes, including `/ObjStm` contents** — the same normalized scan runs over the
   raw file bytes **and** over every inflated stream, so active content hidden inside a compressed
   object stream is found rather than missed.
5. **Uninspectable ⇒ refuse** — an `/ObjStm` whose filter is not `FlateDecode`, **a filter *chain*
   (`/Filter [/ASCII85Decode /FlateDecode]`), an unknown filter or an indirect `/Filter` reference**
   (`document_storage.py:1000`: only a bare `/FlateDecode`, or a one-element array holding it,
   counts as Flate — a chain answers False and the stream is refused rather than passed over), an
   inflate that fails, or a stream truncated by either bound in 3 → **422 `PDF_UNINSPECTABLE`**.
   Never "parsed as much as we could"; fail closed is the whole point.
6. **Forbidden token classes** — `/JavaScript`, `/JS`, `/Launch`, `/EmbeddedFile`, `/OpenAction`,
   `/AA`, `/RichMedia`, `/XFA`, `/SubmitForm`, `/ImportData` → **422 `PDF_ACTIVE_CONTENT`** with
   `details.found` naming the **key class only**. `/Encrypt` → **422 `PDF_ENCRYPTED`**, refused
   first: an encrypted file cannot be inspected at all.

Cost is bounded by construction, not by a clock: input ≤ 20 MiB (§4.1), inflated output ≤ 50 MiB, no
object graph, no recursion — peak memory stays within a constant factor of those two numbers, so
there is no parse deadline and no threadpool promise beyond §5.4's. The price is false positives: a
benign PDF whose *text* contains the literal `/JavaScript`, and any file whose object streams use a
filter chain this scan will not follow, are refused. A scanner that could tell them apart is the
parser this section exists to avoid. Every PDF download also carries
`Content-Security-Policy: sandbox` (§5.7), because validation is not sanitization.

### 4.3 The image seam — new parameters, icon defaults unchanged

`normalize_icon` rejects over **2 MiB** independently of its caller (`icons.py:42,415`) and always
fits 256 px (`:52,462`). Documents need 10 MiB and no downscale, so three keyword-only parameters are
added whose **defaults reproduce today's icon behaviour exactly**:

```python
def normalize_icon(
    raw: bytes, *,
    max_input_bytes: int = MAX_INPUT_BYTES,   # 2 MiB — icons unchanged
    target_side: int | None = TARGET_SIDE,    # 256 — icons unchanged; None = re-encode, no downscale
    max_output_bytes: int | None = None,      # unbounded — icons unchanged
) -> NormalizedIcon: ...
```

Documents pass `max_input_bytes=10 MiB`, `target_side=None`, `max_output_bytes=20 MiB`.
`MAX_SOURCE_SIDE = 4096` (`:47`) and `MAX_SOURCE_PIXELS = 16_000_000` (`:48`) already bound the
decode and already equal Donatello's 16 MP cap, so neither moves. One new `IconRejected` code,
`ICON_OUTPUT_TOO_LARGE`, fires only when `max_output_bytes` is set and the re-encoded PNG exceeds it
— a real case, since a 10 MiB photographic JPEG can grow as PNG. The icon route passes no new
parameters, so the code is unreachable there and `_ICON_STATUS`/`_ICON_DETAILS`
(`icon_routes.py:83-110`) are **not** edited; [test row 5b](w6-documents-tests.md) asserts
`normalize_icon(raw)` with defaults can never raise it, which matters because `icon_routes.py:154`
maps an unknown code to a bare 422.

### 4.4 The Python interface Leonardo calls — the seam

`backend/app/document_storage.py` touches no network, raises no HTTP, reads no socket and never
commits; the route owns authorization, the byte cap, `If-Match`, the lock, idempotency and the audit.

```python
DECLARED_MEDIA_TYPES: frozenset[str]        # the six of §4.1
MAX_INPUT_BYTES: dict[str, int]             # per declared type: 1 MiB / 10 MiB / 20 MiB
MAX_STORED_BYTES: int                       # 20 MiB, after re-encode

class DocumentRejected(Exception):
    code: str                      # the §11 `details.reason` value
    details: dict[str, int | str]  # ALLOWLISTED KEYS ONLY: max_bytes, max_pixels, max_side,
                                   # max_frames, min_bytes, max_inflated_bytes,
                                   # max_inflate_ratio, found. Never decoder text, a
                                   # filename, or any measurement of the payload.

@dataclass(frozen=True)
class StoredDocument:              # content_type is the STORED type (images become image/png);
    data: bytes                    # filename is the FINAL stored name, extension replaced.
    content_type: str; size_bytes: int; sha256: str; filename: str

def normalize_media_type(declared: str) -> str: ...   # lower-case, parameters stripped
def normalize_filename(raw: str) -> str: ...          # NFC + trim only — fingerprint input, §5.4
def validate_upload(raw: bytes, declared_type: str, filename: str) -> StoredDocument: ...
def read_revision_content(session, revision_id) -> tuple[bytes, str, str]: ...  # bytes, type, sha256
def build_export_zip(entries, manifest, *, spool) -> tuple[int, str]: ...  # (bytes_written, manifest_sha256)
def archive_member_name(filename: str, revision_no: int, *, taken: set[str]) -> str: ...  # §8
```

Two deliberate changes to Donatello's signatures: `validate_upload` gains **`filename`**, because
filename sanitization and extension replacement by stored media type are his to own and cannot be
done without the raw name; and `build_export_zip` writes into a caller-supplied spool instead of
returning `bytes`, because a 500 MiB `bytes` object is what the spool of §8 exists to avoid.
`read_revision_content` is called **only after authorization** and is the one function that touches
the contents table.

**`build_export_zip` ownership split, frozen.** **Leonardo builds the manifest data** — `manifest`
is the already-assembled §8 top-level `dict`, every id, path, digest and approval resolved from the
snapshot in §8's field order — and **Donatello serializes the ZIP**: member order, `manifest.json`
as UTF-8 with `ensure_ascii=False`, `SHA256SUMS`, stored-vs-deflated per §8, all written into
`spool`. He returns exactly **`(bytes_written: int, manifest_sha256: str)`** — the one frozen return
type, used under that name everywhere in this plan: `bytes_written` is what §8's final spool check
and the audit row's `bytes` read, `manifest_sha256` is what `X-Sigma-Manifest-SHA256` and the audit
row's `manifest_sha256` carry. He decides nothing about *what* is in the manifest. `entries` is an
ordered sequence of frozen records, one per revision, each carrying exactly `document_id` int ·
`revision_no` int · `member_path` str (the full `revisions/<document_id>/<name>`, already through
`archive_member_name`) · `content_type` str · `size_bytes` int · `sha256` str · `data` bytes-like,
read lazily per entry and never all at once. `member_path` and the manifest's `path` are the same
string by construction — one producer, so they cannot drift.

**Filename sanitization is `validate_upload`'s.** Its output reaches three contracts
(`original_filename`, `Content-Disposition` in §5.7, ZIP member names in §8) and never a path:
(1) final path segment only, dropping every `/`, `\` and any `..` segment; (2) strip C0/C1 controls
and the Windows-reserved `<>:"|?*`; (3) NFC-normalize, collapse internal whitespace runs to one space,
strip leading/trailing whitespace and dots; (4) prefix `_` to a reserved Windows device stem (`CON`,
`PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`); (5) **set the extension from the stored media
type**, per the frozen mapping below; (6) truncate to **255 UTF-8 bytes** preserving the extension,
never splitting a codepoint; (7) fall back to `document<ext>`.

**The extension mapping, frozen — one rule, no family exceptions.** It is *always* the stored type's:
appended when absent, replaced when different (case-insensitively), lower-cased when it already
matches. `image/png` (every image family) → **`.png`** · `application/pdf` → **`.pdf`** ·
`text/plain` → **`.txt`** · `text/markdown` → **`.md`**. So `report` → `report.txt`, `photo.JPG` →
`photo.png`, and `notes.exe` on a PDF → `notes.pdf`. The stored name therefore never contradicts the
**stored** type — what `original_filename`, `Content-Disposition` (§5.7), the manifest and the ZIP
member names all name. One deliberate consequence, stated so it does not read as a bug: a `.md`
download arrives as `text/plain` (§5.7), while its archive member keeps `.md`, the stored type.

## 5. API contract — Michelangelo's asks, reconciled

New router `backend/app/platform/documents/routes.py`, prefix `/api/v1/platform/projects`,
`route_class=BoundedIdRoute` (`platform/ids.py:88`), registered in `main.py` beside the four delivery
routers. Schemas in `.../documents/schemas.py`, all subclassing `PlatformModel`.

### 5.0 Conventions

- **Reads**: `Depends(require_area("projects"))` then `require_readable_project`
  (`concurrency.py:283`) — generic 404 for authority `none`. Single-object reads carry `ETag` = the
  document's `version`. Lists are `limit` 1–100 default 50, `offset` 0–`MAX_PLATFORM_OFFSET`
  (`ids.py:51`), `total` from a `count(*)` over the same `WHERE`, total order ending in `id`.
- **Writes**: `Depends(require_area("projects", write=True))` then
  `run_write(project_id=…, version_key="document")` (`concurrency.py:843`), which owns the lock
  order, the credential recheck, the receipt, the bounded retry and the commit. `route_authorize` is
  always passed explicitly.
- **Writes return the whole document, including `version` and `allowed_actions`**, so no refetch is
  needed (Michelangelo's ask, accepted). One caveat the client must know: the write body *is* the
  stored receipt, built before the commit, so a **replayed** response carries capabilities as of the
  original write — `Idempotency-Replayed: true` is the signal to refetch if that matters.
- **Hydration**: `user_refs` (`hydrate.py:47`) for every author and actor, one batch `IN` lookup per
  page issued **unconditionally**, so the statement count does not depend on page contents.
- **Limits travel in `meta.limits`** (Michelangelo's ask), on exactly **two** responses: the list
  `GET /{project_id}/documents` and the detail `GET …/documents/{document_id}`. The shape is frozen:

  ```json
  {"limits": {"text/plain": {"max_bytes": 1048576}, "text/markdown": {"max_bytes": 1048576},
              "application/pdf": {"max_bytes": 20971520},
              "image/png":  {"max_bytes": 10485760, "max_pixels": 16000000},
              "image/jpeg": {"max_bytes": 10485760, "max_pixels": 16000000},
              "image/webp": {"max_bytes": 10485760, "max_pixels": 16000000}},
   "request_max_bytes": 21037056, "max_revisions_per_document": 500,
   "max_title_length": 200, "max_note_bytes": 2000}
  ```

  Keys are the **six declared** types of §4.1, not the four stored ones — a client validates what it
  is about to send — each a constant from `document_storage.MAX_INPUT_BYTES`; `max_pixels` is on
  image families only. **Writes carry `meta: {}`**, like every delivery write: `_attempt_write`
  builds `Envelope(data=data, meta={}, …)` (`concurrency.py:1079`) and that envelope **is** the
  stored receipt, so threading a `meta` through the runner would freeze a replay's limits at write
  time for no gain — no runner change is taken, and clients read the limits off either read. Known
  cost: `Envelope.meta` is `dict[str, Any]` (`schemas.py:88`) generating as `[key: string]:
  unknown`, so these get no generated typing — [test row 12](w6-documents-tests.md) pins the key set
  instead. The server stays authority.

### 5.1 Published schemas — frozen

Every field is **required and always present** unless marked nullable; nothing is omitted when empty
(no decision is `"approval": null`, an empty note is `""`). Read models are *subclasses* of write
models with `allowed_actions` added (`ProjectSummary(ProjectOut)` precedent). `UserRef` (Built,
`hydrate.py`): `user_id`, `username`, `display_name`. `ActionState` (Built): `authorized` bool,
`eligible` bool|null, `reason` `DeliveryErrorCode`|null (`delivery/schemas.py:137`).

**`ApprovalOut`** — `id` int · `revision_id` int · `decision` `"approved"|"rejected"` · `actor`
`UserRef` · `note` str (`""` when none) · `created_at` datetime. Nothing nullable.

**`RevisionOut`** / **`RevisionRead(RevisionOut)`** (adds `allowed_actions`):

| Field | Type | Notes |
|---|---|---|
| `id` · `document_id` | int | §3.6 |
| `revision_no` | int | ≥ 1 |
| `content_type` | str | the **stored** type; an uploaded JPEG reads back `image/png` |
| `size_bytes` · `sha256` | int · str | of the stored bytes; 64 lowercase hex characters |
| `original_filename` | str | ≤ 255 bytes, the final stored name (§4.4) |
| `note` | str | `""` default, ≤ 2000 bytes |
| `restored_from_revision_id` | int \| **null** | null unless this revision came from §5.6 |
| `is_latest` | bool | `revision_no == max(revision_no)` — derived, never stored (§3.5) |
| `created_by` · `created_at` | `UserRef` · datetime | |
| `approval` | `ApprovalOut` \| **null** | null when undecided |
| `allowed_actions` | `RevisionActions` | `RevisionRead` only; 4 required keys (§5.2) |

**`DocumentOut`** / **`DocumentRead(DocumentOut)`** (adds `allowed_actions`, retypes
`latest_revision` to `RevisionRead`):

| Field | Type | Notes |
|---|---|---|
| `id` · `project_id` | int | |
| `title` | str | 1–200 characters |
| `archived_at` | datetime \| **null** | null = active |
| `version` | int | ≥ 1; the `ETag`/`If-Match` token |
| `latest_revision_no` · `revision_count` | int | ≥ 1 |
| `approvals_total` | int | ≥ 0; on list items **and** detail, so there is one shape |
| `latest_decision` | `"none"\|"approved"\|"rejected"` | the decision on the latest revision |
| `created_by` · `created_at` · `updated_at` | `UserRef` · datetime · datetime | |
| `latest_revision` | `RevisionOut`/`RevisionRead` | never null — a document always has ≥ 1 revision |
| `allowed_actions` | `DocumentActions` | `DocumentRead` only; 4 required keys (§5.2) |

`DocumentList` = `{items: list[DocumentRead], total, allowed_actions: CollectionActions}`;
`RevisionList` = `{items: list[RevisionRead], total}`. Both travel in `data`, never `meta`. Write
bodies are `{document, revision}`, `{document, approval}` or `{document}`. Every capability model is
**one pydantic model per object with every key a required property and `additionalProperties:
false`**, not `dict[str, ActionState]` — a typed dict protects values, not key names.

### 5.2 `allowed_actions` — the authoritative key map

Every key is **always present**, whatever the caller's authority. `eligible: null` means "not
decidable at read time, because the outcome depends on a body a read does not have";
`authorized: false` **always** carries `reason: null`, so an authority refusal stays
indistinguishable from what project authority already says.

A key can be **partly decidable**: `document.upload_revision` depends on a body, *and* the document
itself can refuse every upload whatever that body is. Those refusals are published; their absence is
`eligible: null`, never `true`, because no read can promise that bytes it has not seen will pass.

| Model | Key | `eligible` | Refusal codes it can publish |
|---|---|---|---|
| `CollectionActions` | `document.create` | `null` (the bytes are the body) | — |
| `CollectionActions` | `documents.export` | decidable | `EXPORT_EMPTY`, `EXPORT_TOO_LARGE` |
| `DocumentActions` | `document.upload_revision` | partly decidable: `false` with a reason when the document refuses regardless of body, else `null` | `DOCUMENT_ARCHIVED`, `DOCUMENT_REVISION_LIMIT_REACHED` |
| `DocumentActions` | `document.archive` | decidable | `DOCUMENT_ARCHIVED` |
| `DocumentActions` | `document.unarchive` | decidable | `DOCUMENT_NOT_ARCHIVED` |
| `DocumentActions` | `document.export` | decidable | `EXPORT_TOO_LARGE` |
| `RevisionActions` | `revision.download` | decidable | — |
| `RevisionActions` | `revision.approve` | decidable | `DOCUMENT_ARCHIVED`, `REVISION_NOT_LATEST`, `REVISION_ALREADY_DECIDED`, `SELF_APPROVAL_FORBIDDEN` |
| `RevisionActions` | `revision.reject` | decidable | the same four |
| `RevisionActions` | `revision.restore` | decidable | `DOCUMENT_ARCHIVED`, `REVISION_ALREADY_LATEST`, `DOCUMENT_REVISION_LIMIT_REACHED` |

Precedence is contract: approve/reject refuse in the order **`DOCUMENT_ARCHIVED` →
`REVISION_NOT_LATEST` → `REVISION_ALREADY_DECIDED` → `SELF_APPROVAL_FORBIDDEN`**; restore in the
order **`DOCUMENT_ARCHIVED` → `REVISION_ALREADY_LATEST` → `DOCUMENT_REVISION_LIMIT_REACHED`** — the
document-level refusal first, then the request that is a no-op, then the capacity refusal, which is
the only one of the three that depends on how much history exists. At 500 revisions
`revision.restore` therefore publishes `{authorized: true, eligible: false, reason:
"DOCUMENT_REVISION_LIMIT_REACHED"}` on every revision except the latest, which keeps
`REVISION_ALREADY_LATEST`. `document.upload_revision` refuses in the order **`DOCUMENT_ARCHIVED` →
`DOCUMENT_REVISION_LIMIT_REACHED`** — the same two, in the same order, from the same function
(`authority.eligible_upload_revision`) the §5.4 write calls after its CAS, so the read and the write
cannot carry two copies of it. [Test row 10](w6-documents-tests.md) drives a state where two codes are
live at once — for all three actions — and asserts the published `reason` equals the write's code.

**There is no band for this key either.** Every published `eligible: false` is a refusal the write
really answers with: an archived document and a document at the cap refuse an upload whatever the
body is. The converse is deliberately weaker — `eligible: null` promises nothing, because the §5.4
body rules (envelope size, part headers and media type, the per-type cap, then the content checks)
run *before* `perform` and refuse a malformed upload with their own code on any document, archived or
not. So a published reason is what a request whose body would otherwise be accepted receives.

**Two things `authorized` depends on beyond project authority, because the write does.**

1. **`revision.approve` / `revision.reject` require a cookie session** (§5.5). Credential kind is
   authentication, not authority, and the decision route checks it *first and uniformly*, before any
   object is looked up — so a bearer caller who is otherwise a project manager gets
   `{authorized: false, eligible: null, reason: null}` on both keys, whatever the revision's state.
   `reason: null` is required rather than incidental: publishing *why* would tell a bearer-holding
   manager and a bearer-holding stranger apart, which is the one thing §5.5's ordering prevents.
2. **`documents.export` / `document.export` are judged by the endpoint's own byte calculation.**
   Both the capability and the §8 preflight call one function over document count, revision count
   and stored bytes, charging the manifest, `SHA256SUMS` and per-member ZIP overhead at their
   per-row ceilings. There is **no band** in which a read publishes `eligible: true` and the next
   request answers 413 `EXPORT_TOO_LARGE` on an unchanged bundle: an earlier draft of this section
   allowed exactly that as a documented exception, and it was wrong — a published capability that
   contradicts its own write is not a capability.

**`ETag` on a `{document, …}` body — the `version_key` hook.** `_data_version`
(`concurrency.py:648-664`) reads only a top-level `version` or a nested `project.version`, so
`{"document": {"version": 4}}` resolves to `None` and a documents write would silently answer with no
`ETag`, on the original (`:1096`) **and** the replay (`:699`). The adaptation is one keyword argument
— `version_key: str | None = None`, default behaviour byte-identical for every existing caller —
threaded through `run_write` → `_attempt_write` → `authorized_replay` → `_read_receipt`. It works for
the live object and the parsed receipt alike, because `_data_version` already handles attribute *and*
dict access.

### 5.3 Routes

| Method + path | Headers | Body / returns |
|---|---|---|
| `GET /{project_id}/documents` | — | query `limit`, `offset`, `include_archived` (default false), `order` (`-updated_at` default, `title`, `created_at`) → `DocumentList` |
| `POST /{project_id}/documents` | `Idempotency-Key` **required**, no `If-Match` | multipart (§5.4) → **201** `{document, revision}`, `ETag: "1"` |
| `GET …/documents/{document_id}` | — | `DocumentRead`, `ETag` = `version` |
| `PUT …/documents/{document_id}/revisions` | `If-Match` + `Idempotency-Key` **required** | multipart minus `title` → **200** `{document, revision}` |
| `GET …/documents/{document_id}/revisions` | — | `RevisionList`, **newest first** (`revision_no DESC, id DESC`), paginated; metadata only, never content |
| `GET …/documents/{document_id}/revisions/{revision_id}` | — | one `RevisionRead`, `ETag` = the **document's** `version` |
| `GET …/revisions/{revision_id}/content` | — | the bytes (§5.7) |
| `POST …/revisions/{revision_id}/decision` | `If-Match` + `Idempotency-Key` **required**, cookie session only | `{"decision": "approved"\|"rejected", "note": "…"}` → **200** `{document, approval}` |
| `POST …/revisions/{revision_id}/restore` | `If-Match` + `Idempotency-Key` **required** | `{"note": "…"}` → **201** `{document, revision}` |
| `POST …/documents/{document_id}/archive` · `/unarchive` | `If-Match` **required** (428/412), `Idempotency-Key` optional | → **200** `{document}` |
| `GET …/documents/{document_id}/export` · `GET /{project_id}/documents/export` | — | the ZIP (§8) |

Every revision route loads by `(document_id, revision_id)` (§3.6). A `document_id` from another
project is the generic 404, decided **after** the project's own authorization, so the refusal is only
ever about existence.

### 5.4 Upload: multipart, ordering, fingerprint

`multipart/form-data`, **exactly one part named `file`** (with its own `Content-Type`), plus text
parts `title` (create only, 1–200) and `note` (optional). A second `file` part, a repeated text part
or any field outside `{file, title, note}` → **422 `MULTIPART_INVALID`** with one `{loc, msg, type}`
per offending field under `error.details.errors`; a missing `file` part or a malformed envelope is
the same code.

**Request ordering is the security property** (the icon route's, generalized). The handler is
`async` with **no body parameter** and `openapi_extra` declaring the multipart body; a FastAPI body
parameter would make the framework buffer the whole upload before any dependency runs, which is what
step 2 forbids. Every blocking step goes through `run_in_threadpool`. [Test row
3](w6-documents-tests.md) is the proof.

1. **Authenticate + CSRF.**
2. **Object authority — before a single byte is read**, ending its own read transaction so nothing is
   held while the body arrives.
3. **Declared-length gate, then a running envelope total.** A declared `Content-Length` over
   `21037056` (20 MiB + 64 KiB of multipart framing slack) is refused **before one body byte is
   read** → **413 `REQUEST_TOO_LARGE`**, `details.request_max_bytes = 21037056`. An absent or
   dishonest `Content-Length` is not trusted: the running total over `request.stream()` is the
   enforcement, and at `21037057` streamed bytes the read aborts with the same code. But a total can
   only be *observed* once those bytes arrive, so it does not outrank a limit observed earlier — see
   the precedence rules below. The whole read sits under one `asyncio.wait_for` total deadline
   (30 s) → 408 `DOCUMENT_UPLOAD_TIMEOUT`.
4. **Incremental multipart parse, part headers before part body.** Chunks from `request.stream()`
   feed a boundary scanner that yields *part headers first*: `Content-Disposition` (part name, raw
   `filename`) and, for the `file` part, its own declared `Content-Type`. A framing error, a second
   `file` part, a repeated text part or an unknown field → 422 `MULTIPART_INVALID`; `title` and
   `note` are capped at their §11 limits as they stream — **at those limits and not at slack above
   them**: a `note` past `2000` bytes or a `title` past `800` (200 characters × the longest UTF-8
   encoding of one codepoint) cannot satisfy the model, so it is refused on the byte that crosses
   its bound, with the **same** 422 `VALIDATION_ERROR` and the same `details.errors` entry the model
   would have produced. The refusal must not change code with how much of the body had arrived.
   The raw `filename` is decoded as **UTF-8** (RFC 7578 §5.1), falling back to latin-1 for bytes
   that are not valid UTF-8, and a `filename*=UTF-8''…` extension parameter wins over the plain
   `filename` when it decodes (RFC 8187) — decoding a part header as latin-1 turns a benign `名.txt`
   into mojibake *before* §4.4 runs, and a sanitizer cannot undo a decode.
5. **Per-type cap on streamed bytes.** The moment the `file` part's headers are read — and **before
   one byte of its body is consumed** — `normalize_media_type(declared)` decides the type: outside
   the six of §4.1 → **415 `DOCUMENT_TYPE_UNSUPPORTED`** with `details.allowed_media_types`, at once,
   and the read **stops** — nothing is drained (below). Otherwise that type selects the cap
   (text `1048576` / image `10485760` / PDF `20971520`) and the part body accumulates chunk by chunk
   against a running total; at **cap + 1** the read aborts → **413 `DOCUMENT_TOO_LARGE`**,
   `details.max_bytes` = that one cap. `document_storage.MAX_INPUT_BYTES` re-checks the same number
   as a backstop for any other caller.
6. **`normalize_filename`, then the fingerprint**, in the threadpool — path params + the raw file
   part's SHA-256 + the normalized declared content type + the normalized filename + `title` +
   `note`, exactly the body below.
7. **`authorized_replay`** (`concurrency.py:777`) — authorization, then the receipt lookup. A hit
   returns the saved response with `Idempotency-Replayed: true` and the request ends here, **with no
   validation at all**.
8. **On a miss only: `validate_upload`** in the threadpool — the one PDF scan / decode / re-encode.
9. **`run_write(version_key="document")`**: early receipt lookup → locks → authorization →
   in-transaction receipt recheck → `perform` (CAS, rows, audit) → commit (§10). That recheck is
   kept exactly as Built; step 7 does not replace it.

**No multipart dependency is added.** `python-multipart` is **not** in `requirements.txt` and is not
installed, so FastAPI's `File`/`Form` are unavailable anyway; the scanner is ~150 lines of stdlib
byte handling in `platform/documents/multipart.py`, accepting exactly the three part names of this
one route. A dependency that parses attacker-controlled framing is the trade §4.2 already refuses.

**Refusal precedence: one declared-length gate, then first-observed-wins.** These are two different
rules, because an incremental parser cannot refuse a request on a total it has not yet received.

**(a) Declared length, before the body.** `Content-Length` greater than `21037056` → **413
`REQUEST_TOO_LARGE`** (`details.request_max_bytes = 21037056`) **before one body byte is read**, so no
part header is ever parsed. This is the only check that refuses on a size the server has not seen.

**(b) While streaming, the first limit actually observed wins** — including for every request with no
`Content-Length` at all (`Transfer-Encoding: chunked`). The parse refuses on whichever of these it
reaches first, in **arrival order**, not in any fixed code order:

1. the running envelope total reaching `21037057` → 413 `REQUEST_TOO_LARGE`. **"First observed" is a
   byte position, not a per-chunk verdict**: only the bytes at or below `21037056` are handed to the
   parser at all, so a part-level refusal carried by a later byte of the same chunk cannot overtake
   an envelope overflow the client had already committed. The observable property is that the answer
   is identical whether the body arrives one byte at a time, in odd chunks or in one piece;
2. a malformed part header, a second `file` part, a repeated or unknown field → 422
   `MULTIPART_INVALID`;
3. the `file` part's declared type outside the six of §4.1 → 415 `DOCUMENT_TYPE_UNSUPPORTED`, decided
   at its part headers, before one byte of its body;
4. the `file` part body reaching its per-type cap + 1 → 413 `DOCUMENT_TOO_LARGE`;
5. content validation, which cannot run until the part is **complete** → 422 `DOCUMENT_REJECTED`.

That list is the order in which these *become observable* for a given request, not a priority: a 415
at the part header wins over an envelope overflow that would have happened 20 MiB later, and the
envelope wins over a per-type cap only when the non-file bytes (framing, over-long part headers,
`title`/`note`) push the total past `21037056` while the file body is still inside its cap.

**(c) A refusal stops the read.** On any refusal the route **stops reading the body** — there is no
drain, no read-and-discard — releases the parser buffers and answers with **`Connection: close`**, so
the unread remainder can never be read as the next request on that connection. The response is
therefore written while the client may still be sending.

**Worked examples.** A **25 MiB body with an honest `Content-Length`** → 413 `REQUEST_TOO_LARGE`
under (a): no body byte read, no part header parsed. The **same 25 MiB chunked, with no
`Content-Length`**, reaches part headers by necessity, and its code is whichever limit it hits first:
declared `application/pdf` → 413 `DOCUMENT_TOO_LARGE` at `20971521` part-body bytes (the envelope
total is still under `21037057` at that moment); declared `text/plain` → 413 `DOCUMENT_TOO_LARGE` at
`1048577`; declared `application/zip` → **415** at the part header, after fewer than 64 KiB. One
chunked body can thus answer three different codes — the one its own first-observed limit names, and
never a drained read. A **PDF part of exactly `20971521` bytes** in an otherwise small request → 413
`DOCUMENT_TOO_LARGE`; the envelope is never reached. A **PDF part inside its cap plus more than
64 KiB of other bytes** → 413 `REQUEST_TOO_LARGE` when the total hits `21037057`, though no per-type
cap was exceeded. A **2 MiB `text/plain` part** → 413 `DOCUMENT_TOO_LARGE` (`max_bytes` `1048576`); a
**2 MiB `application/zip` part** → **415**, never 413. A complete part inside every cap that fails
§4.1/§4.2 → 422 `DOCUMENT_REJECTED`. The honest consequence of an envelope only 64 KiB above the
largest per-type cap is now about *declared* length only: a client that declares honestly sees
`DOCUMENT_TOO_LARGE` for a PDF only in the narrow band `20971521` … `21037056`, while a chunked client
sees it at cap + 1 every time. Both are deliberate — the envelope is the bound that protects the
process, the per-type cap is the bound the part is judged by. Test row 3b in
[w6-documents-tests.md](w6-documents-tests.md) asserts each boundary, both with and without a
declared length.

**The fingerprint is computed before validation**, so a rejected upload cannot poison a key and a
replay resolves without re-validating. It is W4's `request_fingerprint` (`concurrency.py:221`) —
already SHA-256 over `(method, route template, path params, body)` — with this `body`:

```json
{"title": "<stripped>", "note": "<stripped>",
 "media_type": "<normalize_media_type(declared)>",
 "filename": "<normalize_filename(raw name): NFC, trimmed>",
 "file_sha256": "<sha256 of the raw file-part bytes, before any re-encode>"}
```

Donatello's agreed delta is **path params + file sha256 + normalized declared content type +
normalized filename**; `title` and `note` are added on top because for this route they *are* the
request body, and a retry under the same key with a different title must be refused, not replayed.
The media type is the **normalized declared** one (identical UTF-8 bytes may legitimately be
`text/plain` or `text/markdown`; without it the second request replays the first) and the filename
the **normalized raw** one — *not* the final stored name, which exists only after validation. Same
key + any different field → 409 `IDEMPOTENCY_KEY_REUSED` (the existing W4 code, unchanged).

**Replay resolves strictly before validation and strictly before `If-Match`.** Step 7 calls the Built
`authorized_replay` (`concurrency.py:777`) directly — authorization first, always, then
`_read_receipt` (`:671`, the lookup in `platform_idempotency_keys`) — so an identical retry returns
the saved response **without re-validating the bytes**: no second PDF scan, no second decode, and no
refusal under content rules that have since changed. `run_write` then repeats the same cheap lookup
and, critically, **repeats it inside the write transaction after the locks** (`:1050-1068`), which is
what makes two genuinely concurrent duplicates replay instead of double-applying; neither recheck is
removed. Version-first ordering is equally non-negotiable: a successful upload bumps `version`, so an
identical retry necessarily holds a stale validator and an `If-Match`-first order would answer 412 to
a request that already succeeded. A **fresh** key with a stale `If-Match` is 412 — a new key has no
receipt, so the version check decides.

**Where the key, the hash and the response live** — the Built W4 store, reused unchanged (Donatello's
agreed position): `platform_idempotency_keys` / `IdempotencyRecord` (`models.py:700-729`), **UNIQUE
`(user_id, key)`** (`uq_platform_idempotency_user_key`), columns `method`, `route` (the route
*template*, never the concrete path), `request_hash`, `response_status`, `response_body_json`,
`created_at`. The record is `db.add`-ed and **committed in the same transaction as the effect**
(`concurrency.py:1080-1093`), so a receipt can never name an effect that did not land. Scope is
therefore **user + method + route template + path params + body hash**: a key is per account and
cannot replay across users, routes or objects. A replay answers `Idempotency-Replayed: true` with the
original status. **Retention: records are kept, not reaped in W6** — `ix_platform_idempotency_created_at`
(`models.py:711`) exists for a later reaper and a **24 h reaper stays Spec-only**, because deleting a
receipt is how a replay silently becomes a second effect.

### 5.5 Decision route — human sessions only

A dependency `require_human_session(request)` raises **403 `APPROVAL_REQUIRES_HUMAN_SESSION`** when
`request_credential(request).kind != "session"`, before any object is looked up.
`RequestCredential.kind` is `Literal["session", "bearer"]` (`auth.py:67-68`), recorded by the auth
dependency, so this reads what the request actually authenticated with. Ordering is load-bearing: the
check runs **before** project authority is resolved, so a bearer-holding project manager and a
bearer-holding stranger get the identical 403 and membership is not disclosed. **Replays re-check the
kind** at no extra cost: the credential is captured by the route's `route_authorize` closure, which
`authorize_attempt` (`concurrency.py:705,763`) calls on every write attempt **and every replay
exit**, so a cookie-session receipt cannot be replayed by a bearer token. Refusals in §5.2
precedence: 409 `DOCUMENT_ARCHIVED`, 409 `REVISION_NOT_LATEST`, 409 `REVISION_ALREADY_DECIDED`,
409 `SELF_APPROVAL_FORBIDDEN` (D5).

### 5.6 Restore

Creates a **new** revision whose `content_type`, `size_bytes`, `sha256`, `original_filename` and
content row are copied from the named revision — which must belong to this document (§3.6) — with
`revision_no = max + 1` and `restored_from_revision_id = {revision_id}`. **No bytes are re-uploaded
or re-validated**: they already passed §4.1 and are append-only, so the copy is a single
`INSERT … SELECT` into the contents table. History is untouched; the restored-from revision stays
where it was and keeps its approval. Refusals: 409 `DOCUMENT_ARCHIVED`, 409
`REVISION_ALREADY_LATEST`, 409 `DOCUMENT_REVISION_LIMIT_REACHED`.

**That `INSERT … SELECT` must be asserted to have copied exactly one row.** It copies however many
rows its `SELECT` found, including **none** — so a source revision whose contents row is missing
(§3.3: an aggregate this API cannot produce) would otherwise commit a revision whose `sha256` names
bytes that do not exist, answer 201, and surface the gap only on the next download. Anything but one
row is **500 `INTERNAL_ERROR`** and the whole attempt rolls back: no revision row, no contents row,
no audit row and no idempotency receipt. A 404 would be wrong here — the revision row exists and was
contained — for the same reason `DocumentContentMissing` is a 500 on download. **Counted, not read
off `CursorResult.rowcount`**: psycopg reports `-1` for this statement through the ORM session, so a
`rowcount` check refuses every healthy restore on PostgreSQL while passing on SQLite. The check is a
primary-key `COUNT(*)` on the row just written.

### 5.7 Download

```
Content-Type: <revision.content_type>          Content-Length: <revision.size_bytes>
Content-Disposition: attachment; filename="<ascii fallback>"; filename*=UTF-8''<pct-encoded>
X-Content-Type-Options: nosniff                Cache-Control: no-store   (main.py:245)
ETag: "<document.version>"
Content-Security-Policy: sandbox               (application/pdf only)
```

Authorized on every request: no signed URL, no token in a query string, no public path.
`Content-Disposition` follows **RFC 6266** with the **RFC 5987/8187** `filename*` extension and both
halves are specified, because "sanitized" is not an output contract: `filename*` percent-encodes
every byte outside `attr-char`; `filename=` is the ASCII fallback with non-ASCII codepoints dropped
(not transliterated), `"` and `\` backslash-escaped, and `document<ext>` when nothing survives.
**Header injection is refused twice over**: `CR`, `LF`, `"`, `\` and `/` are already gone from the
stored name by §4.4 steps 1–2, and the header builder re-asserts it — any byte below `0x20` reaching
it is a **500**, not a silently stripped character, because a stored name still carrying one means
§4.4 did not run. `Content-Security-Policy: sandbox` is added for `application/pdf` only (§4.2:
validated, not sanitized). The extension is the **stored** one (§4.4 step 5), so the name never
contradicts the stored type and is usable as-is (Michelangelo's ask); [test row
15](w6-documents-tests.md) drives the CR/LF/quote/slash names here **and** on both export routes.
**Text is always served `text/plain` as an attachment**, never `text/markdown` and never inline — an
inline render of stored bytes from the app's own origin is a content channel into the session.
`nosniff` for every family. A missing contents row is a 500 (§3.3). Downloads are **audited** (D6,
proposed yes) under §7's audited-read protocol.

### 5.8 Archive, unarchive, mobile

Archive sets or clears `archived_at`, bumps `version` and writes an audit row. **`unarchive` is
explicitly exempt from the archived-document write refusal** — it is the only write allowed to target
an archived document, or archiving would be irreversible, and the exemption is stated in the guard
itself, not left to reading order. Every other write on an archived document, **including a repeat
`archive`**, is 409 `DOCUMENT_ARCHIVED`; `unarchive` on an active document is 409
`DOCUMENT_NOT_ARCHIVED`. There is no second "already archived" code — one code, used identically in
§5.2, the matrix and [test row 14](w6-documents-tests.md).

Mobile is **read-only at ≤ 860 px** (Michelangelo's ask, Decision 8): list, history, approval state
and single-revision download only. Upload, approve, reject, restore, archive **and export** (D10
decided: hidden) render no control and are unreachable by keyboard. This is a `web/` restriction — the
API does not distinguish devices, and `allowed_actions` plus the write guards enforce the same rules
on every viewport. **No inline preview in W6** (Spec-only).

## 6. Authorization

Roles and columns are W4's and W5's unchanged: Global Admin (`admin`), Project Manager (`manager`),
User (`viewer`), each resolved against this project's membership row and `can_manage`
(`kind='manager'` **and** a live `users.role` of `admin`/`manager`).

| Action | Rule |
|---|---|
| list, detail, revisions, download, export | **project members + admin** (authority ≠ `none`) |
| create, upload revision, restore, archive, unarchive | **project managers (`can_manage`) + admin** |
| approve / reject | the same, **plus cookie session only** (§5.5) and **not the uploader** (D5) |
| everything else | the generic 404 |

Four properties that are not restatements: **authorization is rechecked inside the write
transaction** — `authorize_attempt` (`concurrency.py:705`) re-resolves the credential, the live
account, area authority, project authority and the route's own rule under the locks, and again before
any stored receipt is returned, so the pre-read check of §5.4 is advisory and exists only so an
unauthorized caller's bytes are never read. **Credential kind is authentication, not authority**, so
it is checked first and uniformly and its 403 discloses nothing. **Export is authorized per project**
and re-authorized inside its snapshot from fresh rows (§7); there is no cross-project export route.
**A `viewer` holding a stale `kind='manager'` row has member authority** — it may read and download,
not upload or decide, because the live `users.role` is re-read every request. These rows go into
`docs/authz-matrix.md` as a **new section**, never its main table: that table is rendered from
`MATRIX` in `test_w4_authz_matrix.py` and pinned verbatim by
`test_the_doc_mirrors_this_table_verbatim`, so editing it without the test breaks the gate.

## 7. Audit

| Action | `resource` | `detail` |
|---|---|---|
| `delivery.document.created` | `delivery_document:{id}` | `title`, `revision_id`, `revision_no`, `sha256`, `size_bytes`, `content_type` |
| `delivery.document.revision_added` | `delivery_document_revision:{id}` | `document_id`, `revision_no`, `sha256`, `size_bytes`, `content_type`, `version_before`, `version_after` |
| `delivery.document.decision` | `delivery_document_revision:{id}` | `document_id`, `decision`, `revision_no`, `version_before`, `version_after` |
| `delivery.document.restored` | `delivery_document_revision:{id}` | `document_id`, `restored_from_revision_id`, `revision_no` |
| `delivery.document.archived` / `.unarchived` | `delivery_document:{id}` | `version_before`, `version_after` |
| `delivery.document.exported` | `delivery_document:{id}` or `delivery_project:{id}` | `document_count`, `revision_count`, `manifest_sha256`, `bytes` |
| `delivery.document.downloaded` | `delivery_document_revision:{id}` | `document_id`, `revision_no`, `sha256`, `bytes` |

Writes audit **in the same transaction as their effect**, through the Built `audit()` helper
(`concurrency.py:299`). Approvals, restores and exports are mandatory per the W6 brief; creates and
new revisions are added because a custody trail with a gap at "who put this here" is not one. `note`
text is **not** audited — it is in the tables, and duplicating free text into the audit trail widens
the blast radius of any later audit export. `audit_logs.resource` is `String(125)`
(`models.py:299`) and the longest value above is 37 characters, so no widening is needed — which
matters, because widening a `0001_baseline` column breaks three model/migration drift gates.

**Audited reads (export, and downloads if D6 = yes) record a successfully prepared response**, not an
authorized attempt, in exactly this order:

1. open a **snapshot read transaction** — PostgreSQL `SET TRANSACTION ISOLATION LEVEL REPEATABLE
   READ`; SQLite an **explicit `BEGIN`**, because `db.py:31` sets no `isolation_level` override and
   pysqlite's legacy mode does **not** start a driver transaction on a `SELECT`;
2. **re-resolve authorization from fresh database rows** — `expire_all()` / `populate_existing=True`
   on the account, the membership and the document. `SessionLocal` uses `expire_on_commit=False`
   (`db.py:32`), so a cached ORM object would satisfy the recheck with pre-revocation state; **no
   cached object may be used**;
3. assemble the whole response — the ZIP spool (§8) or the content bytes — **before any header is
   sent, and that includes building the headers themselves**. `Content-Disposition` is not a
   formatting detail: it re-asserts §4.4 on a stored name and is a **500** when that assertion fails
   (§5.7), so it is a step that can fail, and a response object that does not exist yet is not a
   "successfully prepared response". Preparing it after the audit committed left a committed
   `delivery.document.downloaded` row describing bytes nobody ever received;
4. write the audit row **in its own short write transaction**, on SQLite taking the write lock as that
   transaction's *first* statement (`BEGIN IMMEDIATE`, the `jobs/queue.py:_lock_job_row` pattern) and
   never as an upgrade from the read, with up to **3** attempts on `SQLITE_BUSY`;
5. if the audit write still fails, answer **503 `WRITE_CONFLICT_RETRY`** with `Retry-After: 1` and
   **send nothing**. Only then stream the assembled response — **streamed, in bounded chunks, never
   read into one `bytes`**: an export spools precisely so that a bundle up to the 500 MiB ceiling is
   never resident, and a single `spool.read()` before the response is built would give all of that
   memory back.

`bytes` is the **response body byte count** — the spool length for an export, `size_bytes` for a
download. **Failures are not audited as events**: a refused or failed read is logged only, so the
audit table cannot be grown by someone who cannot read anything.

## 8. Export format

```
manifest.json
SHA256SUMS
revisions/<document_id>/<revision_no>-<member-name>
```

`manifest.json` — UTF-8, `ensure_ascii=False`, field order as listed, every field frozen. Top level:
`schema_version` 1 · `exported_at` · `exporter_user_id` · `project {id, slug}` · `documents[]`. Each
document: `id` · `title` · `created_by_user_id` · `created_at` · `updated_at` · `archived_at` ·
`version` · `latest_revision_no` · `revisions[]`. Each revision: `id` · `document_id` · `revision_no` ·
`sha256` · `size_bytes` · `content_type` · `original_filename` · `note` · `created_by_user_id` ·
`created_at` · `restored_from_revision_id` · `path` (e.g. `revisions/7/3-sow-v3.pdf`) · `approval`.
Each approval: `id` · `decision` · `actor_user_id` · `note` · `created_at`, or `null`. Types and
nullability match §5.1 one-for-one with two differences: every `UserRef` collapses to a bare
`*_user_id` integer, and `approval` is the single decision or `null`, never a list. Rules:

- **User ids only** — no usernames, display names or emails. A reader who needs names joins against
  the API they already have authority on.
- **Text exports as the stored bytes, byte for byte** — no normalization anywhere in the lane (§4.1);
  **binaries are the stored bytes** too, so an image is the re-encoded PNG, which is what `sha256`
  names.
- `SHA256SUMS` is `sha256sum`-compatible (`<hex>  <path>`), one line per member **including
  `manifest.json`**. The only member it cannot list is itself, which is why the manifest's digest
  *also* travels in `X-Sigma-Manifest-SHA256`: verifying `manifest.json` against a line in the file
  it would have to trust proves nothing on its own.
- Member names come from `archive_member_name`: §4.4 steps 1–4, then the **final ZIP path component
  capped at 255 bytes** *after* the `<revision_no>-` prefix and any collision suffix, preserving the
  extension. Collisions resolve by numeric suffix (`name.pdf`, `name (2).pdf`) against the `taken`
  set for that document's directory; `revision_no` leads the name, so a collision needs two revisions
  whose sanitized names match after truncation.
- Stored **uncompressed** for already-compressed media (PNG, PDF) and deflated for text — and a
  member is written **STORED whenever DEFLATE would not shrink it**: the serializer compresses, keeps
  whichever is smaller and records the method it used. No member is therefore ever larger than its
  `size_bytes` plus the ZIP per-member overhead, which is what makes the preflight below a true upper
  bound; and a zip bomb cannot be built out of it either way.

**The archive's own `Content-Disposition`, frozen.** Both export routes answer
`attachment; filename="<ascii>"; filename*=UTF-8''<pct-encoded>` built by the same §5.7 builder, over
a name assembled from constants and ids only — never from a document title or a stored filename, so
no user-controlled byte reaches an archive name at all:
`sigma-<project.slug>-documents-<YYYYMMDDTHHMMSSZ>.zip` for the project export and
`sigma-<project.slug>-document-<document_id>-<YYYYMMDDTHHMMSSZ>.zip` for the single-document one,
where `<project.slug>` is the stored slug passed through §4.4 steps 1–2 and the timestamp is
`exported_at` in UTC. The ASCII fallback is identical to `filename*` whenever the slug is ASCII,
which it is for every slug the API accepts; [test row 15](w6-documents-tests.md) drives a hostile slug anyway.

**Size enforcement is two-stage, and the second stage is the guarantee.** The preflight **assumes
zero compression gain, which the STORED-on-expansion rule above makes true rather than optimistic** —
DEFLATE can *expand* incompressible input (a probe during review turned `1048576` bytes into
`1048896`), so "no gain" is only an upper bound because a member that would expand is written STORED
instead. It is stored `SUM(size_bytes)` from the snapshot as if every member were stored
uncompressed, **plus the full metadata** — `len()` of the encoded `manifest.json` bytes (never a
character count: a benign 2000-byte Unicode note can expand to ~6 bytes of JSON per source byte, which
is why the earlier "≈ 2 MiB of metadata" estimate was wrong) **plus the encoded `SHA256SUMS` content
summed over the actual paths**, `Σ (64 + 2 + len(path_utf8) + 1)` across the content members **plus 80
for the `manifest.json` line** — not one path length times the member count, since encoded path
lengths vary by member — plus per-member ZIP local-header and central-directory overhead. That
overhead is **`160 + 2 × len(path_utf8)`** per member, not a flat constant: a ZIP writes the path
into the local file header *and* again into the central directory, so a permitted 255-byte name under
its `revisions/<id>/` prefix needs at least **610** bytes of framing, which the flat `256` an earlier
draft charged understated by more than 350 bytes per member. The 160 covers the two fixed headers
(30 + 46), a data descriptor and a Zip64 extra field in each.

**The preflight's first check is the one `allowed_actions` publishes** (§5.2): a count-based upper
bound over document count, revision count and stored bytes, with every per-row text field charged at
its §11 ceiling and every member path at its longest. The measured-manifest check above runs second
and, because the bound dominates it by construction, can only fire if the bound has stopped being a
bound — it is the measurement that keeps the bound honest, not a second and looser rule.

Over the ceiling → **413 `EXPORT_TOO_LARGE`** before anything is assembled. Then assemble into a
`SpooledTemporaryFile(max_size=…)` and, **before sending any header**, check the spool length: over
**500 MiB** → 413 `EXPORT_TOO_LARGE` and nothing is sent. The spool is then **streamed in bounded
chunks**, never `read()` into one `bytes`: spooling a bundle to disk and then materializing all of it
one line before the response would give the whole point of the spool back. Note caps are **2000 bytes UTF-8**, not
characters. A project with no documents, or a filter selecting none, is 409 `EXPORT_EMPTY` rather than
an empty archive.

**Owner verification procedure** — runnable by anyone holding the bundle, checking `SHA256SUMS`, the
manifest's own digest **and** every manifest entry against the ZIP members:

```sh
unzip -o bundle.zip && cd <extracted>
sha256sum -c SHA256SUMS            # (1) every member, manifest.json included
python3 - <<'PY'
import hashlib, json, os, sys
raw = open("manifest.json","rb").read(); bad=[]; seen=set()
print("manifest sha256:", hashlib.sha256(raw).hexdigest())   # (2) vs X-Sigma-Manifest-SHA256
for d in json.loads(raw)["documents"]:                       # (3) path + sha256 + size per entry
    for r in d["revisions"]:
        p = r["path"]; seen.add(p)
        if not os.path.exists(p): bad.append(("missing", p)); continue
        b = open(p, "rb").read()
        if hashlib.sha256(b).hexdigest() != r["sha256"]: bad.append(("sha256", p))
        if len(b) != r["size_bytes"]: bad.append(("size", p))
bad += [("unlisted", p) for p in sorted(                     # no member outside the manifest
    {os.path.join(dp, f) for dp, _, fs in os.walk("revisions") for f in fs} - seen)]
print("FAIL" if bad else "OK", bad); sys.exit(1 if bad else 0)
PY
```

[Test row 6](w6-documents-tests.md) asserts the same properties, plus: the `SHA256SUMS` line set equals
`{content members} ∪ {manifest.json}` exactly (no missing line, no extra, none for `SHA256SUMS`), and
the `(document_id, revision_no)` set, `latest_revision_no` and every `approval` equal the database.

## 9. Retention

Nothing is deleted in W6: revisions, contents and approvals are append-only (§3.4) — no purge
endpoint, no admin override, no bulk delete, no content garbage collection. **Archive is a soft flag**
(`archived_at`): hidden from the default list, reversible, both directions audited, touching no
revision, content or approval; writes to an archived document are 409 `DOCUMENT_ARCHIVED` **except
`unarchive`** (§5.8), while reads, downloads and exports still work — hiding evidence from the people
who may see it is the opposite of custody. **Purge is Spec-only and an owner decision (D7)**: a purge
path is the one thing that can break every guarantee above, so it is not designed as a side effect.

## 10. Concurrency and idempotency (ADR 0003, W4 §3)

**The runner's lock order is kept exactly as Built; the document CAS goes inside it, not in front of
it.** `_attempt_write` (`concurrency.py:1008-1099`) already fixes the order and W6 changes none of
it: `db.rollback()` to end the auth read transaction → `lock_users` (position 1) → `lock_project`
(position 2) → `db.expire_all()` → `authorize_attempt` under the locks → the in-transaction receipt
recheck → `perform` → `lock_credential` (position 4, last) → commit. The document CAS is therefore
the **first statement inside `perform`**, after authorization and after replay, and the only
statement that reads `If-Match`:

```sql
UPDATE delivery_documents SET version = version + 1, updated_at = :now
 WHERE id = :document_id AND version = :if_match     -- 0 rows → 412 VERSION_CONFLICT
```

**Creates have no CAS** and take no `If-Match` (§1.4): `POST …/documents` inserts with `version = 1`,
so there is no prior version to compare and the project lock is the whole serialization. Every
*update* — new revision, decision, restore, archive, unarchive — runs the CAS above, and the next
`revision_no` is `MAX(revision_no) + 1` read **after** it under the same locks, so the sequence
cannot fork; `uq_delivery_document_revision_number` is the backstop, not the primary guard.

**SQLite serialization is the runner's, described as it actually is.** There is **no `BEGIN
IMMEDIATE` anywhere in `concurrency.py`** — the earlier claim in this plan was wrong and is
withdrawn. `lock_users` satisfies position 1 on SQLite with a **no-op `UPDATE users SET updated_at =
updated_at WHERE id IN (…)`** as the transaction's first statement (`:371-376`), taking the
engine-wide write lock up front rather than at first flush (strictly stronger than a later upgrade,
which would `SQLITE_BUSY`); the self-assignment keeps `TimestampMixin.onupdate` from bumping a
client-visible timestamp. `lock_project` then bumps the internal `write_seq` (`:379-404`). **W6 needs
no change to either and none is assigned to Leonardo**: the write lock is already held before
`perform` runs, so the CAS inside it is already serialized on both engines. The one path that
genuinely needs `BEGIN IMMEDIATE` is §7 step 4, which runs in its own short transaction outside the
runner.

**Two new `_INTEGRITY_CONFLICTS` entries** (`concurrency.py:70-121`, §2.1 item 4), each with **both
engines' wordings** — PostgreSQL names the constraint, SQLite names the columns — so a losing insert
surfaces as a mapped 409 and never a 500:

| Constraint | SQLite wording | → |
|---|---|---|
| `uq_delivery_document_revision_number` | `delivery_document_revisions.document_id, delivery_document_revisions.revision_no` | 409 `REVISION_SEQUENCE_CONFLICT`, "another revision landed first; re-read and retry" |
| `uq_delivery_document_approval_revision` | `delivery_document_approvals.revision_id` | 409 `REVISION_ALREADY_DECIDED`, "that revision already carries a decision" |

**Those two are the complete list of new UNIQUEs.** `MAPPED_UNIQUE_CONSTRAINTS`
(`concurrency.py:129`) picks both up automatically, so
`test_w4_review1_fixes.py:425::test_every_delivery_unique_constraint_is_mapped_to_a_conflict` passes
with **no change to its `structural` set**: W6 adds no UNIQUE a write cannot collide on, because
with no current-revision pointer there is no containment UNIQUE (§3.6) and the contents table's
`revision_id` is a **primary key**, which that gate does not collect (it filters on
`type(constraint).__name__ == "UniqueConstraint"`). **Owner: Leonardo**, in the same commit as the
routes; if Donatello's final schema adds a further UNIQUE he names it in his handoff and Leonardo
either maps it or adds the exemption with a one-line reason. [Test row 16](w6-documents-tests.md)
asserts both.

Three rules unchanged from W4. **Replay** (the store and ordering are §5.4's): the replayed body is
**semantically identical JSON, not byte-identical**, because the receipt is serialized with
`sort_keys=True` (`concurrency.py:1089`) while the original response preserves insertion order, so
tests compare parsed objects; a replay re-runs **authorization**, including the credential kind
(§5.5), and deliberately re-runs **no** version or state precondition — a replayed upload must not be
refused 412 for the stale validator it necessarily carries, nor a replayed restore
`REVISION_ALREADY_LATEST` for the state it itself produced. **Ordering**: a stale version beats every
*business* refusal but never beats *authorization* — a 412 confirms the object exists and returns
`details.current_version`, which is what the generic 404 withholds. **Contention is not conflict**:
`MAX_WRITE_ATTEMPTS = 3` (`concurrency.py:42`), then 503 `WRITE_CONFLICT_RETRY`, `Retry-After: 1`.

## 11. Limits and error codes — the single source of exact numbers

`details` always names **the limit that was breached**, never a measurement of the payload.

| Limit | Exact value | Enforced by |
|---|---|---|
| Upload cap, per **declared** type | text `1048576` (1 MiB) / image `10485760` (10 MiB) / PDF `20971520` (20 MiB) | streamed bytes: route cap + `document_storage.MAX_INPUT_BYTES` backstop. This one value is `details.max_bytes` |
| Max request body (the **envelope**) | `21037056` (20 MiB + 64 KiB multipart slack) | the route; `details.request_max_bytes` on 413 `REQUEST_TOO_LARGE`. **"Enforced first" applies only to the declared-`Content-Length` gate of §5.4(a)** — the one check that refuses on a size the server has not seen. Once the body is streaming, this total is **first-observed-wins** like every other limit (§5.4b): it is observable only as the bytes arrive, so a 415 at a part header or a per-type cap crossed earlier in the byte stream wins over it |
| PDF inflate bounds | `52428800` (50 MiB) total inflated per file · `100`:1 per stream | §4.2 step 3; breach → 422 `PDF_UNINSPECTABLE` |
| Max stored bytes after re-encode | `20971520` (20 MiB) | `max_output_bytes` (§4.3) |
| Image source side / pixels / frames | `4096` / `16000000` / `1` | `icons.py:47,48`, `_check_single_frame` |
| Icon caps (unchanged) | `2097152` bytes, `256` px | `icons.py:42,52` — documents pass new arguments, icons keep defaults |
| Body read deadline | `30.0` s | the route (the icon route's is 15 s for 2 MiB, `icon_routes.py:79`) |
| `title` | 1–`200` characters | API + `String(200)` |
| `note` (revision and approval) | ≤ `2000` **bytes** UTF-8 | API + `Text` |
| `original_filename` | ≤ `255` **bytes** UTF-8 after sanitization | `validate_upload` + `String(255)` |
| ZIP member path component | ≤ `255` **bytes**, after prefix and collision suffix | `archive_member_name` (§8) |
| Revisions per document | `500` | the write (409 `DOCUMENT_REVISION_LIMIT_REACHED`) |
| Export ceiling | `500` documents / `500` revisions / `524288000` bytes (500 MiB) | snapshot preflight **and** the final spool check (§8), D11 |
| Pagination | `limit` 1–`100` default `50`; `offset` 0–`2147483647` (`ids.py:51`) | the route |
| Write attempts | `3`, then 503 with `Retry-After: 1` | `concurrency.MAX_WRITE_ATTEMPTS:42` |

**Every error state W6 can produce.** Codes marked Built already exist; the rest are new
`DeliveryErrorCode` members (§2.1 item 2). Each fires only on an object the actor can already read or
write, so none discloses existence.

| # | Status | `error.code` | Fires when | `details` |
|---|---|---|---|---|
| 1 | 400 | `IF_MATCH_INVALID` (Built) | `If-Match` is a wildcard, a weak validator, a list or anything else that is not an integer (`concurrency.py:149-181`). The helper **strips one optional pair of quotes and accepts an unquoted integer** — `If-Match: 4` and `If-Match: "4"` are both valid — and Unicode digits (`"²"`) are refused here, not at the driver | `{}`, **except** a version over `MAX_VERSION` = `2147483647`, which carries `max_version` |
| 2 | 400 | `IDEMPOTENCY_KEY_REQUIRED` (Built) | a create/update without the header (`:192`) | `{}` |
| 3 | 400 | `IDEMPOTENCY_KEY_INVALID` (Built) | key over 200 characters (`:199`) | `max_length` |
| 4 | 401 | `HTTP_ERROR` (Built) | no or bad credential — `"Invalid session"`, `"Missing bearer token"`, `"Invalid token"` (`auth.py:215-263`) | `{}` |
| 5 | 403 | `HTTP_ERROR` (Built) | `"Account is disabled"` (`auth.py:238,265`) | `{}` |
| 6 | 403 | `HTTP_ERROR` (Built) | `"CSRF token missing or invalid"` — a cookie write without `X-CSRF-Token` (`auth.py:267`) | `{}` |
| 7 | 403 | `HTTP_ERROR` (Built) | `"PASSWORD_CHANGE_REQUIRED: …"` + header `X-Sigma-Auth-State: password-change-required` (`auth.py:283-288`) | `{}` |
| 8 | 403 | `APPROVAL_REQUIRES_HUMAN_SESSION` | a decision route reached with a bearer JWT (§5.5) | `{}` |
| 9 | 404 | `HTTP_ERROR` (Built) | denied area (a `viewer` on any write route, `permissions.py:90`), authority `none`, missing row, cross-project or cross-document id | `{}` |
| 10 | 408 | `DOCUMENT_UPLOAD_TIMEOUT` | the body did not finish arriving in 30 s | `max_seconds` |
| 11 | 409 | `DOCUMENT_ARCHIVED` | any write on an archived document except `unarchive`, **including a repeat `archive`** (§5.8) | `{}` |
| 12 | 409 | `DOCUMENT_NOT_ARCHIVED` | `unarchive` on an active document | `{}` |
| 13 | 409 | `DOCUMENT_REVISION_LIMIT_REACHED` | the 501st revision of one document | `max_revisions` |
| 14 | 409 | `REVISION_NOT_LATEST` | a decision on a superseded revision | `{}` |
| 15 | 409 | `REVISION_ALREADY_DECIDED` | a second decision on one revision (also the mapped UNIQUE, §10) | `{}` |
| 16 | 409 | `REVISION_ALREADY_LATEST` | restore of the latest revision | `{}` |
| 17 | 409 | `SELF_APPROVAL_FORBIDDEN` | the uploader decided their own revision (D5) | `{}` |
| 18 | 409 | `REVISION_SEQUENCE_CONFLICT` | two writers passed the same `MAX(revision_no)` (§10) | `{}` |
| 19 | 409 | `EXPORT_EMPTY` | nothing selected to export | `{}` |
| 20 | 409 | `IDEMPOTENCY_KEY_REUSED` (Built) | same key, different fingerprint (§5.4) | `{}` |
| 21 | 409 | `IDEMPOTENCY_IN_PROGRESS` (Built) | a duplicate with that key is still in flight (`:973`) | `{}` |
| 22 | 412 | `VERSION_CONFLICT` (Built) | stale `If-Match` — the CAS of §10 matched 0 rows | `current_version` |
| 23 | 413 | `DOCUMENT_TOO_LARGE` | the `file` part exceeds the cap **for its declared type**, on streamed bytes (§5.4 step 5) | `max_bytes` (that one cap) |
| 23b | 413 | `REQUEST_TOO_LARGE` | a declared `Content-Length` over `21037056`, refused **before** the body is read, **or** the running total reaching `21037057` with no earlier limit observed (§5.4 step 3 and its precedence rules) | `request_max_bytes` |
| 24 | 413 | `DOCUMENT_REENCODE_TOO_LARGE` | the re-encoded PNG exceeds 20 MiB (§4.3) | `max_bytes` |
| 25 | 413 | `EXPORT_TOO_LARGE` | preflight or the final spool exceeds the ceiling above (§8) | `max_documents`, `max_revisions`, `max_bytes` |
| 26 | 415 | `DOCUMENT_TYPE_UNSUPPORTED` | the declared type is outside the six of §4.1 | `allowed_media_types` |
| 27 | 422 | `DOCUMENT_REJECTED` | the bytes failed validation — see the reason table | `reason`, plus that reason's allowlisted keys |
| 28 | 422 | `MULTIPART_INVALID` | malformed envelope, missing/duplicate `file`, duplicate or unknown field | `errors` (per-field `{loc, msg, type}`) |
| 29 | 422 | `VALIDATION_ERROR` (Built) | pydantic refusals — length, enum, unknown JSON field | `errors` |
| 30 | 428 | `IF_MATCH_REQUIRED` (Built) | an update with no `If-Match` (`concurrency.py:158`) | `{}` |
| 31 | 500 | `INTERNAL_ERROR` (Built) | **any unhandled failure on a platform route** — a revision row whose contents row is missing (§3.3), a ZIP assembly error, a decoder crash. The platform middleware converts it at `main.py:243` with the fixed message `"Something went wrong. Try again."`; the earlier `HTTP_ERROR` claim was wrong, and W6 raises no `HTTPException(500)`, so this is the only 500 it can produce | `{}` |
| 32 | 503 | `WRITE_CONFLICT_RETRY` (Built) | 3 write attempts exhausted, **or** an audited read's audit write failed (§7) | `attempts` |

`DOCUMENT_REJECTED` reasons (`error.details.reason`), the full set of **11**: `EMPTY_FILE`
(+`min_bytes`) · `TYPE_MISMATCH` (the declared type chose the validator; the bytes disagree) ·
`TEXT_NOT_UTF8` · `TEXT_CONTAINS_NUL` · `IMAGE_DECODE_FAILED` · `IMAGE_TOO_MANY_PIXELS` (+`max_side`,
`max_pixels`) · `IMAGE_ANIMATED` (+`max_frames`) · `PDF_MALFORMED` · `PDF_ACTIVE_CONTENT` (+`found`,
key class only) · `PDF_ENCRYPTED` · **`PDF_UNINSPECTABLE`** (§4.2 step 5 — a non-`FlateDecode`
`/ObjStm`, a failed inflate, or either inflate bound hit; `details` carries `max_inflated_bytes` and
`max_inflate_ratio`).

**The count, recomputed.** That is **33 error rows** — 1–32 plus 23b — of which rows 4–7 and 9 are
generic `HTTP_ERROR` states and row 31 is the middleware's `INTERNAL_ERROR`, all of which W6
inherits rather than adds. Row 27 is not itself a UI state: it expands to its **11 reasons**. So the
distinct forceable states are **(33 − 1) + 11 = 43**, which is the number
[§12.3](w6-documents-tests.md) holds the tab to. No W6 code is unreachable: there is no quota code,
because D4 is decided (deferred).

## 12. Tests and definition of done

**Moved — §12 now lives in [`docs/plans/w6-documents-tests.md`](w6-documents-tests.md)**, with its
numbering unchanged: the row table (rows 1–16), §12.1 the seed, §12.2 the approval race and
revocation, §12.3 the tab gate. Raphael's test and gate requirements are all in that file; every
"row N" in this plan means a row of its table. Split out because the test contract is cited by row
from four lanes and from `docs/authz-matrix.md`, and a plan section is a poor address for that. It is
part of this plan and moves with it: a change to behaviour here is not agreed until the matching row
there is updated.

## 13. Sequencing

| Step | Lane | Branch | Output |
|---|---|---|---|
| 0 | all | — | **this plan agreed**: §3 columns, §4.4 signatures, §5.1 schemas, §6 rules, §11 limits, and the §14 owner decisions |
| 1 | Donatello | `wave6-don` | `models.py` + the PG17 revision (upgrade **and** downgrade) + the SQLite trigger DDL on a fresh file-backed database; `document_storage.py` against §4.4; the `icons.py` parameters of §4.3; `scripts/seed_w6_e2e.py` and the [test row 5](w6-documents-tests.md) fixtures |
| 2 | Leonardo | `wave6` | the router, schemas, `allowed_actions`, audit, export assembly, the six shared-file edits of §2.1, `contracts/` regeneration, `docs/API.md`, and [test rows](w6-documents-tests.md) 1, 1b, 2, 2b, 3, 3b, 4, 5d, 6–16 |
| 2′ | Michelangelo | `wave6-fe` | the Documents tab against §5.1 with MSW mocks, switched live once step 2 lands; mobile read-only; lazy-loaded under 500 kB; the [§12.3](w6-documents-tests.md) states; plus the three W5 follow-ups (`draft.tsx` paused `fetchStatus`, Reviews Retry, the Work-board commitment-filter label clip at 1440) |
| 3 | Raphael | `wave6` tip | the gate, on the folded tip only |

Leonardo can start step 2 against the agreed interface before step 1 lands, using a stub
`document_storage` in tests; nothing in the router imports a column §3 does not name. Michelangelo can
start step 2′ immediately, because §5.1 fixes every field name, type and nullability. **Gate**:
Raphael's live signed-in E2E at 1440 / 390 / 320 px, light and dark, keyboard-only, reduced motion,
and a rendered-DOM contrast probe — on the folded tip, not on a lane branch.

## 14. Open decisions

**Decided in this revision**, no longer open: the schema and storage model (§3, §4 — Donatello's
position accepted in full); the API shapes (§5 — Michelangelo's asks accepted); append-only by
triggers on both engines (§3.4); no current-revision pointer (§3.1); **D2** one decision per revision,
not reversible (§3.5); **D3** no `kind` column in W6 — Donatello's schema has none, and a CHECK
constraint would make the vocabulary expensive to change later; **D4** per-project storage quota
**deferred** (Spec-only, not in W6, so no quota error code exists); **D8** `original_filename` is
shown escaped as text in the tab; **D9** no revision diff in W6; **D10** export is **hidden on
mobile**, with mobile read-only per Michelangelo's position.

**For Leo (owner) — these block merging, not writing code.** Each carries a **[Proposed] default** the
rest of this plan is already written against, so no lane is blocked while they are open. Every
section above implements the default; changing one is an edit to a named section, not a redesign.

- **D1 — PDF validate-only.** **[Proposed] default: validate, never re-encode — build against this;
  owner sign-off before merge.** §4.2 validates PDFs and stores them **as uploaded**, a deliberate
  **departure from the ROADMAP W6 wording** ("validate/**re-encode**") and its DoD line, which is why
  it needs sign-off. The alternative, a rewriter, needs a PDF library in the dependency set and is
  itself a parser on attacker-controlled structure; render-and-flatten loses text selection. Images
  *are* re-encoded; **text is stored and served byte-exact** (§4.1), never re-encoded, since
  normalizing UTF-8 means changing bytes the uploader meant to keep — so the family where "validate"
  and "re-encode" actually diverge is the PDF one, and the mitigations are §4.2's fail-closed scan
  plus attachment + `nosniff` + `Content-Security-Policy: sandbox` (§5.7).
- **D5 — may the uploader approve their own revision?** **[Proposed] default: no
  (`SELF_APPROVAL_FORBIDDEN`) unless the approver is a Global Admin — build against this; owner
  sign-off before merge.** Mirrors W4's "an assignee can submit but cannot accept". A single-manager
  project then needs an admin to approve its own documents, which is either the point or a blocker.
- **D6 — are downloads audited?** **[Proposed] default: yes — build against this; owner sign-off
  before merge.** §7's audited-read protocol; the only audit row written by a read, so `audit_logs`
  grows with reads. `ix_audit_logs_project_created` (`models.py:288`) keeps "every event for this
  project" indexed either way.
- **D7 — retention and purge.** **[Proposed] default: no purge in W6 — build against this; owner
  sign-off before merge.** Nothing is deleted (§9); a 24 h idempotency reaper stays Spec-only too
  (§5.4). Is there a legal or contractual obligation to delete, and if so on what trigger?
- **D11 — export ceiling.** **[Proposed] default: 500 documents / 500 revisions / 500 MiB
  (`524288000` bytes) — build against this; owner sign-off before merge.** (§11, §8.) A larger
  ceiling needs a background job and a download link, which is W8 territory.

## 15. Out of scope for W6

Deploy and any environment change. Real data of any kind — the repo is public and every fixture and
seed row is synthetic by construction. Legacy document import. Remote or object storage (bytes live in
the database like icons; moving them later is a `document_storage.py` change behind the §4.4
interface). MCP / API upload clients (W8, blocked on scoped service auth). Purge and hard delete
(§9, D7). Document diffs, comments and threads. Inline preview. Full-text search over content.
Signatures and e-signing. Any cross-project document surface. Per-project storage quota (D4).
