"""Seed one fresh database with the SYNTHETIC W6 **documents** fixture of §12.1.

Everything here is fake by construction: it runs on top of `scripts/seed_w5_e2e.py`'s
`e2e_*` accounts and projects, and every byte it uploads is generated in code by
`backend/tests/_w6_document_fixtures.py`. Not one file in the repository is a binary
fixture and nothing here reads a real document.

What it writes, on top of the W5 fixture, in **"E2E Atlas"** (where `e2e_manager` is a
manager) — `docs/plans/w6-documents-tests.md` §12.1, exactly:

* **D1** — 3 revisions. `r1` uploaded by `e2e_manager` and **approved** by `e2e_admin`;
  `r2` uploaded by `e2e_manager` and **rejected** (with a note) by `e2e_manager2`; `r3`
  a **restore of r1** — `restored_from_revision_id = r1.id`, the same `sha256`, and
  undecided. Only reachable in that order, because a decision must target the latest
  revision (§5.5). Both deciders differ from the uploader, which is what D5's
  no-self-approval rule requires of anyone but a Global Admin. The document therefore
  ends at **`version = 5` with latest revision r3**, which is the exact starting state
  §12.2's approval race is specified against.
* **D2-D7** — one document per **declared** type, one revision each: `text/plain`,
  `text/markdown`, `application/pdf` (a **PDF 2.0** file, `%PDF-2.0`), `image/png`,
  `image/jpeg` and `image/webp`. All three image families read back `image/png`.
* **D8** — archived, 1 revision.
* Totals, read back and checked rather than assumed: **8 documents, 10 revisions,
  2 approvals, 1 archived document** (`3 + 6 + 1`).

**Every document row is created through the real documents API, in-process.** There is
no ORM or SQL insert of document data anywhere in this file: the FastAPI app is built by
`create_app()` with `get_db`/`get_settings` overridden, exactly as the W5 seed drives the
delivery fixture, so validation (§4), the filename sanitizer (§4.4), idempotency (§5.4),
`If-Match` (§10) and the audit trail (§7) all run for real. Uploads are bearer-token
calls, minted the way `seed_w5_e2e.Api` mints them. **Decisions are not**: §5.5 makes an
approval human-session-only, so the two decisions sign in through
`POST /api/v1/platform/auth/login` with `SIGMA_E2E_PASSWORD`, send `X-CSRF-Token`, and
log out again. Logout *revokes* a session rather than deleting it
(`platform/sessions.py:revoke_session`), so the seeded database keeps two **revoked**
`auth_sessions` rows and **no live session**; the summary reports both numbers and this
script refuses if a live one is left behind.

The **adversarial filenames of §12.1 and of test row 15 are inputs**, never stored
values: §4.4 is mandatory, so each one is sent through the API and the *sanitized*
`original_filename` is read back and checked. They are distributed over the nine uploads
that carry a name (D1 r1, D1 r2 and the first upload of D2-D8 — r3 is a restore and
copies r1's name). Row 15 names nine of them and §12.1 four more, of which only the
300-byte CJK name is shared, so twelve named properties compete for nine slots and some
have to share a name. `ROW15_NAMES` states which slot carries which, asserted rather
than described; the one name that carries five of them is D1 r1's
`evil\\dir\\sow<CR>a"; filename="b<LF>.txt`, which is a backslash, a lone `CR`, a double
quote, row 15's `a"; filename="b` injection attempt and a lone `LF` in one string, and
stores as `sowa; filename=b.txt`. Row 15's `x%0d%0aSet-Cookie:%20y` travels alone, on
D1 r2, and is sent **literally** — the percent signs are characters, not an encoding
this script decodes — so §4.4 drops only the `:` (Windows-reserved) and appends the
stored type's extension: `x%0d%0aSet-Cookie%20y.txt`.

A raw `CRLF` cannot be carried by a quoted `filename` at all — the part's header block is
split on `CRLF`, so the name's own `CRLF` ends the `Content-Disposition` line and the
remainder is a malformed header, which is 422 `MULTIPART_INVALID`. That refusal is driven
here as its own probe and reported; the `CRLF` name itself is carried the way RFC 7578
§4.2 says a client states one, as `filename*=UTF-8''…%0D%0A…` beside a plain ASCII
`filename=` fallback, which also proves the extended form wins.

Row 5's **23 fixture cases over 22 files** are all driven through the real upload route
as `POST …/documents`: the 21 rejections as probes, each asserted to the exact status,
`error.code` and **complete** `details` mapping of §11 — equality against the whole
mapping, not a lookup of the keys that were expected, so a field §11 does not allow is a
failure rather than something the comparison never looked at — **and** asserted to have
written nothing; the four W6 tables and the `delivery.document.*` audit rows are counted
across every one of them. The **two successes are the D5 and D7 documents themselves**:
the real polyglot declared `image/png` *is* D5 (201, stored `image/png`, and the stored
bytes carry no `PK\\x05\\x06` — the re-encode from raw pixels drops the trailer) and the
single-frame WebP *is* D7 (201, stored `image/png` under a `.png` name). That is what
keeps the totals at 8/10/2/1 while still driving both successes through the API: the
documents API cannot delete a document, so a success probe can only be a probe if it is
one of the documents §12.1 already asks for.

The fixtures are loaded from `backend/tests/_w6_document_fixtures.py` **by file path**,
not as a package import: `scripts/seed_w5_e2e.py` is deliberately spec-free of the test
suite, and importing `backend.tests` as a package would put the whole suite's import
graph (and its `conftest`) behind this script. The file's own docstring names the E2E
seed as one of its two readers, so the list is read from there rather than duplicated —
one address for "fixture -> declared type -> expected status/code/reason", loaded the
one way that does not make `backend/tests` importable. A missing file is a clear
refusal, not an `ImportError`.

Usage
-----
::

    SIGMA_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/sigma_e2e \\
    SIGMA_E2E_PASSWORD=... \\
        python scripts/seed_w6_e2e.py

Optionally, `SIGMA_E2E_FIXTURE_DIR=<dir>` writes row 5's 22 fixture **files** into that
directory (§12.1: "they ship as files for the E2E to upload"). The directory is only ever
the one given — there is no default, because nothing in this repository may name a
host-local path — and an unset variable simply writes no files.

Guards
------
All of them are `scripts/seed_w5_e2e.py`'s, reused rather than restated: the target comes
from `SIGMA_DATABASE_URL` alone with no `.env` fallback, the password from
`SIGMA_E2E_PASSWORD` alone, `dashboard.db` is refused as written / as made absolute / as
`realpath` reads it, in-memory and URI-mode SQLite are refused, PostgreSQL must already
be at the Alembic head, and the freshness guard covers **every** table
`backend.app.models` maps. That last one is why this script adds no guard of its own: the
list is read off `Base.metadata.sorted_tables`, so `delivery_documents`,
`delivery_document_revisions`, `delivery_document_revision_contents` and
`delivery_document_approvals` have been guarded since the day they were declared, and a
second run on a seeded database refuses as occupied and writes nothing.

The one thing this file changes about the reused module is the name in its error
messages: `_fail` is rebound on **this process's private copy** of the W5 module (loaded
by path, so it is a distinct module object) to print the `seed_w6_e2e:` prefix. The file
on disk is untouched and `python scripts/seed_w5_e2e.py` is unaffected.

No message ever contains the URL, a database password or the account password — every
one goes out through `_fail`, which scrubs with the W5 module's own `_scrub`.

**Commit granularity, stated rather than implied.** Each API write commits, because
`run_write` commits; that is `seed_w5_e2e`'s behaviour too and this script does not
change it. A run that fails part way therefore leaves the writes that already succeeded,
which is safe but not atomic: the freshness guard refuses the retry, so a half-seeded
database can never be silently seeded on top of — drop it and start again.
"""

import importlib.util
import json
import os
import sys
import types
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: Where the reused guards live, and the fixture list the row-5 probes are driven from.
_W5_SEED = Path("scripts") / "seed_w5_e2e.py"
_W6_FIXTURES = Path("backend") / "tests" / "_w6_document_fixtures.py"

LABEL = "synthetic W6 documents E2E fixture"
PREFIX = "/api/v1/platform/projects"

#: The project §12.1 names. `e2e_manager` is one of its managers, which is the authority
#: every document write here needs (§6).
PROJECT_SLUG = "e2e-atlas"

#: Optional, and with no default on purpose: §12.1's fixture files land only where the
#: caller says, because nothing in this repository may name a host-local path.
FIXTURE_DIR_ENV = "SIGMA_E2E_FIXTURE_DIR"

#: One boundary for every multipart body this script builds. Hand-assembled, like the
#: W6 suite's own builder: `python-multipart` is not installed, and the filename probes
#: need control over the exact bytes of the part's `Content-Disposition`.
BOUNDARY = "seed-w6-boundary-4c1f"


class SeedFailure(RuntimeError):
    """An assertion this seed makes about its own result did not hold.

    Separate from `SeedRefusal` — that one means "the target is not a fresh database"
    and is raised before anything is written. This one means the API answered something
    §12.1 does not describe, which is a bug in the app or in this script.
    """


def _bare_fail(message: str) -> None:
    """`_fail` before the W5 module (and therefore `_scrub`) is available."""
    print(f"seed_w6_e2e: {message}", file=sys.stderr)
    raise SystemExit(2) from None


def _load_by_path(name: str, relative: Path, missing: str) -> types.ModuleType:
    """Import one module by file path, with a clear refusal when it is absent."""
    path = ROOT / relative
    if not path.is_file():
        _bare_fail(missing)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - a readable .py has both
        _bare_fail(f"{relative.as_posix()} could not be loaded as a Python module.")
        raise AssertionError("unreachable")
    module = importlib.util.module_from_spec(spec)
    # Registered before it executes, under a name nothing else uses. `dataclasses`
    # resolves a `from __future__ import annotations` field type by looking its module
    # up in `sys.modules` (`_is_type`), so a module executed outside it cannot declare a
    # frozen dataclass at all — which is exactly what the fixture list is built from.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


W5 = _load_by_path(
    "sigma_seed_w5_e2e_for_w6",
    _W5_SEED,
    f"{_W5_SEED.as_posix()} is missing, and this seed reuses its target, password and"
    " freshness guards rather than restating them. Run from a complete checkout.",
)

URL_ENV = W5.URL_ENV
PASSWORD_ENV = W5.PASSWORD_ENV
SeedRefusal = W5.SeedRefusal


def _fail(message: str) -> None:
    """Clear error, nonzero exit, no fallback — the W5 contract under the W6 name.

    Scrubbed with the W5 module's own `_scrub`, so the account password and any
    credential seen while resolving the target are replaced in every message, in their
    literal, repr-escaped and percent-encoded spellings.
    """
    print(f"seed_w6_e2e: {W5._scrub(message)}", file=sys.stderr)
    raise SystemExit(2) from None


# The reused guards call `_fail` as a module global, so rebinding it here is what makes
# `resolve_target` and `resolve_password` report under this script's name. `W5` is this
# process's own module object (loaded by path above), so `scripts/seed_w5_e2e.py` run on
# its own, and the copy `backend/tests/test_w5_e2e_seed.py` loads, are both unaffected.
W5._fail = _fail


def _require(condition: object, message: str) -> None:
    if not condition:
        raise SeedFailure(message)


# --------------------------------------------------------------------------- #
# The adversarial filename inputs (§12.1 and test row 15).
# --------------------------------------------------------------------------- #

#: Five of row 15's nine in one name, because nine slots carry twelve named properties.
#: `evil\dir\` is the backslash — a path separator to §4.4 step 1, so the stored name is
#: built from the last segment alone; inside that last segment sit a lone `CR`, row 15's
#: `a"; filename="b` injection attempt with its double quote, and a lone `LF`. Neither
#: control ends a part header (the header block is split on `CRLF` only), so both survive
#: transmission and are dropped by §4.4 step 2 along with the quote — which is exactly
#: why the injection attempt cannot reopen the `filename` parameter.
NAME_CR_LF_QUOTE_BACKSLASH = 'evil\\dir\\sow\ra"; filename="b\n.txt'

#: Row 15's `x%0d%0aSet-Cookie:%20y`, sent **literally**: every `%` is a character, not
#: an escape anything here decodes, so the only byte §4.4 removes is the `:` (step 2's
#: Windows-reserved punctuation) and step 5 appends the stored type's extension.
NAME_PERCENT_SET_COOKIE = "x%0d%0aSet-Cookie:%20y"

#: Row 15's `CRLF` name. Carried as `filename*` because a quoted `filename` cannot hold
#: it at all; see the module docstring and `PROBE_RAW_CRLF_NAME`.
NAME_CRLF = "crlf\r\nname.txt"

#: 300 bytes of CJK: 99 characters at 3 bytes each, plus a 3-byte extension. §4.4 step 6
#: truncates the stem to 252 bytes (84 whole characters) so the stored name is exactly
#: 255 bytes with `.md` intact and no split codepoint.
NAME_CJK_300 = "字" * 99 + ".md"

#: §12.1's four, then row 15's. `input` is what is sent; `stored` is what §4.4 must
#: produce and what this script reads back from the API.
FILENAME_EXPECTATIONS: dict[str, str] = {
    "../../etc/passwd": "passwd.txt",
    NAME_CJK_300: "字" * 84 + ".md",
    "CON.pdf": "_CON.pdf",
    "photo.jpg": "photo.png",
    NAME_CR_LF_QUOTE_BACKSLASH: "sowa; filename=b.txt",
    NAME_PERCENT_SET_COOKIE: "x%0d%0aSet-Cookie%20y.txt",
    NAME_CRLF: "crlfname.txt",
    "polyglot-png-zip.png": "polyglot-png-zip.png",
    "single-frame.webp": "single-frame.png",
}

#: Row 15's nine names, each against the upload slot that carries it and the literal that
#: proves it is really in there. Stated as data and checked in `_build`, because the
#: mapping is the only thing that makes "all nine were driven" verifiable: five share one
#: name, and a name that silently lost its `CR` would otherwise read as covered.
#:
#: `needle` is `None` for the CJK name, whose property is its **length** rather than any
#: one substring, and `"\r"`/`"\n"` are checked as *lone* controls — a `CR` inside a
#: `CRLF` does not prove row 15's lone `CR`.
ROW15_NAMES: tuple[tuple[str, str | None, str, str], ...] = (
    ("CR", "\r", NAME_CR_LF_QUOTE_BACKSLASH, "D1 r1 (quoted filename)"),
    ("LF", "\n", NAME_CR_LF_QUOTE_BACKSLASH, "D1 r1 (quoted filename)"),
    ("CRLF", "\r\n", NAME_CRLF, "D8 (filename*=UTF-8'')"),
    ('"', '"', NAME_CR_LF_QUOTE_BACKSLASH, "D1 r1 (quoted filename)"),
    ("\\", "\\", NAME_CR_LF_QUOTE_BACKSLASH, "D1 r1 (quoted filename)"),
    ("/", "/", "../../etc/passwd", "D2 (quoted filename)"),
    ('a"; filename="b', 'a"; filename="b', NAME_CR_LF_QUOTE_BACKSLASH, "D1 r1 (quoted filename)"),
    (
        "x%0d%0aSet-Cookie:%20y",
        "x%0d%0aSet-Cookie:%20y",
        NAME_PERCENT_SET_COOKIE,
        "D1 r2 (quoted filename)",
    ),
    ("a 300-byte CJK name", None, NAME_CJK_300, "D3 (quoted filename)"),
)

#: The name whose raw `CRLF` sits inside a **quoted** `filename`, driven as its own probe
#: so the refusal is recorded rather than faked. See `_crlf_transmission_probe`.
PROBE_RAW_CRLF_NAME = "raw\r\ncrlf.txt"


# --------------------------------------------------------------------------- #
# Multipart, assembled byte by byte.
# --------------------------------------------------------------------------- #


def _quote(value: str) -> str:
    """RFC 2616 quoted-string escaping for the one parameter a caller controls."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


#: RFC 5987 `attr-char`. Everything else in a `filename*` value is percent-encoded.
_ATTR_CHAR = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$&+-.^_`|~"
)


def _percent(value: str) -> str:
    """RFC 5987 percent-encoding for a `filename*` value."""
    out: list[str] = []
    for character in value:
        if character in _ATTR_CHAR:
            out.append(character)
        else:
            out.extend(f"%{byte:02X}" for byte in character.encode("utf-8"))
    return "".join(out)


def _text_part(name: str, value: str) -> bytes:
    return (
        f"--{BOUNDARY}\r\n"
        f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
        f"{value}\r\n"
    ).encode()


def multipart(
    file_bytes: bytes,
    *,
    media_type: str,
    filename: str | None = None,
    filename_star: str | None = None,
    title: str | None = None,
    note: str | None = None,
) -> tuple[bytes, str]:
    """One `multipart/form-data` body plus its `Content-Type`.

    `filename` is sent as the quoted `filename=` parameter; `filename_star` adds the
    RFC 5987 `filename*=UTF-8''…` form beside it, which RFC 7578 §4.2 — and
    `multipart._parse_disposition` — prefer when both are present.
    """
    chunks: list[bytes] = []
    if title is not None:
        chunks.append(_text_part("title", title))
    if note is not None:
        chunks.append(_text_part("note", note))
    disposition = 'Content-Disposition: form-data; name="file"'
    if filename is not None:
        disposition += f'; filename="{_quote(filename)}"'
    if filename_star is not None:
        disposition += f"; filename*=UTF-8''{_percent(filename_star)}"
    header = f"--{BOUNDARY}\r\n{disposition}\r\nContent-Type: {media_type}\r\n\r\n"
    chunks.append(header.encode() + file_bytes + b"\r\n")
    chunks.append(f"--{BOUNDARY}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={BOUNDARY}"


# --------------------------------------------------------------------------- #
# The documents driver: the real routes, in process.
# --------------------------------------------------------------------------- #


class Documents:
    """Every document write of §12.1, through the API and nothing else.

    Uploads, restores and archives are bearer-authenticated (`seed_w5_e2e.Api` mints the
    token from the stored hash). Decisions are cookie-session-only by §5.5, so `decide`
    signs in, sends `X-CSRF-Token`, and signs out again — clearing the jar between
    actors, so no two actors ever share a request.
    """

    def __init__(self, api, db, project_id: int, password: str):
        self.api = api
        self.client = api.client
        self.db = db
        self.project_id = project_id
        self._password = password
        self._sessions = 0

    # -- plumbing ---------------------------------------------------------- #

    @property
    def base(self) -> str:
        return f"{PREFIX}/{self.project_id}/documents"

    def _bearer(self, actor: str, label: str, if_match: int | None = None) -> dict:
        return self.api.headers(actor, key=self.api.next_key(f"w6-{label}"), if_match=if_match)

    def _upload_headers(self, actor, label, content_type, if_match=None) -> dict:
        return {**self._bearer(actor, label, if_match), "Content-Type": content_type}

    def error(self, response) -> dict:
        try:
            body = response.json()
        except ValueError:  # pragma: no cover - the app always answers JSON here
            raise SeedFailure(
                f"the documents API answered {response.status_code} with a non-JSON body"
            ) from None
        error = body.get("error")
        if not isinstance(error, dict):
            raise SeedFailure(
                f"the documents API answered {response.status_code} with no error envelope"
            )
        return error

    # -- writes ------------------------------------------------------------- #

    def create(
        self,
        *,
        actor: str,
        title: str,
        file_bytes: bytes,
        media_type: str,
        filename: str | None = None,
        filename_star: str | None = None,
        note: str = "",
        label: str = "create",
    ):
        body, content_type = multipart(
            file_bytes,
            media_type=media_type,
            filename=filename,
            filename_star=filename_star,
            title=title,
            note=note,
        )
        return self.client.post(
            self.base, content=body, headers=self._upload_headers(actor, label, content_type)
        )

    def revision(
        self,
        document_id: int,
        version: int,
        *,
        actor: str,
        file_bytes: bytes,
        media_type: str,
        filename: str | None = None,
        note: str = "",
    ):
        body, content_type = multipart(
            file_bytes, media_type=media_type, filename=filename, note=note
        )
        return self.client.put(
            f"{self.base}/{document_id}/revisions",
            content=body,
            headers=self._upload_headers(actor, "revision", content_type, if_match=version),
        )

    def restore(self, document_id: int, revision_id: int, version: int, *, actor: str, note: str):
        return self.client.post(
            f"{self.base}/{document_id}/revisions/{revision_id}/restore",
            json={"note": note},
            headers=self._bearer(actor, "restore", version),
        )

    def archive(self, document_id: int, version: int, *, actor: str):
        # No body at all: §5.8's archive carries none, and `idempotency="optional"` still
        # resolves the key this sends.
        return self.client.post(
            f"{self.base}/{document_id}/archive",
            headers=self._bearer(actor, "archive", version),
        )

    def decide(
        self,
        document_id: int,
        revision_id: int,
        version: int,
        *,
        actor: str,
        decision: str,
        note: str,
    ):
        """One decision, under a real cookie session, logged out again afterwards.

        §5.5 refuses every bearer credential with 403 before any lookup, so this is the
        only way a seed can write an approval at all. The jar is cleared on both sides of
        the call so a session can never ride along on another actor's request.
        """
        self.client.cookies.clear()
        login = self.client.post(
            "/api/v1/platform/auth/login",
            json={"username": actor, "password": self._password},
        )
        _require(
            login.status_code == 200,
            f"the platform login refused the seeded account {actor}:"
            f" {login.status_code}. The decisions of §12.1 are cookie-session-only.",
        )
        csrf = login.json()["data"]["csrf_token"]
        self._sessions += 1
        try:
            return self.client.post(
                f"{self.base}/{document_id}/revisions/{revision_id}/decision",
                json={"decision": decision, "note": note},
                headers={
                    "X-CSRF-Token": csrf,
                    "Idempotency-Key": self.api.next_key(f"w6-decision-{decision}"),
                    "If-Match": f'"{version}"',
                },
            )
        finally:
            logout = self.client.post(
                "/api/v1/platform/auth/logout", headers={"X-CSRF-Token": csrf}
            )
            _require(
                logout.status_code == 200,
                f"logging {actor} out failed with {logout.status_code}; the seeded"
                " database must hold no live session.",
            )
            self.client.cookies.clear()

    # -- reads -------------------------------------------------------------- #

    def document(self, document_id: int, *, actor: str = "e2e_admin") -> dict:
        return self.api.get(f"{self.base}/{document_id}", actor)

    def revisions(self, document_id: int, *, actor: str = "e2e_admin") -> dict:
        return self.api.get(f"{self.base}/{document_id}/revisions", actor)

    def content(self, document_id: int, revision_id: int, *, actor: str = "e2e_admin") -> bytes:
        response = self.client.get(
            f"{self.base}/{document_id}/revisions/{revision_id}/content",
            headers=self.api.headers(actor),
        )
        _require(
            response.status_code == 200,
            f"downloading revision {revision_id} answered {response.status_code}.",
        )
        return response.content

    def listing(self, *, actor: str = "e2e_admin") -> dict:
        return self.api.get(f"{self.base}?include_archived=true&limit=100", actor)

    # -- expectations -------------------------------------------------------- #

    def written(self, response, expected: int, what: str) -> dict:
        """The `data` of a write that must have succeeded, or a clear failure."""
        if response.status_code != expected:
            error = self.error(response)
            raise SeedFailure(
                f"{what} was refused: {response.status_code} {error.get('code')}"
                f" {json.dumps(error.get('details', {}), sort_keys=True)[:200]}"
            )
        return response.json()["data"]


# --------------------------------------------------------------------------- #
# Counting, so a refusal can be proved to have written nothing.
# --------------------------------------------------------------------------- #

#: The four tables W6 adds, and the audit action prefix every document write uses.
W6_TABLES = (
    "delivery_documents",
    "delivery_document_revisions",
    "delivery_document_revision_contents",
    "delivery_document_approvals",
)
AUDIT_PREFIX = "delivery.document."


def _counts(db) -> dict[str, int]:
    """Row counts for the four W6 tables plus the document audit rows."""
    from sqlalchemy import func, select

    from backend.app.db import Base
    from backend.app.models import AuditLog

    counts = {
        name: db.scalar(select(func.count()).select_from(Base.metadata.tables[name])) or 0
        for name in W6_TABLES
    }
    counts["document_audit_rows"] = (
        db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action.like(f"{AUDIT_PREFIX}%"))
        )
        or 0
    )
    return counts


def _archived_count(db) -> int:
    from sqlalchemy import func, select

    from backend.app.models import DeliveryDocument

    return (
        db.scalar(
            select(func.count())
            .select_from(DeliveryDocument)
            .where(DeliveryDocument.archived_at.is_not(None))
        )
        or 0
    )


def _session_rows(db) -> dict[str, int]:
    from sqlalchemy import func, select

    from backend.app.models import AuthSession

    total = db.scalar(select(func.count()).select_from(AuthSession)) or 0
    live = (
        db.scalar(
            select(func.count())
            .select_from(AuthSession)
            .where(AuthSession.revoked_at.is_(None))
        )
        or 0
    )
    return {"total": total, "revoked": total - live, "live": live}


# --------------------------------------------------------------------------- #
# Row 5: every fixture case, through the real upload route.
# --------------------------------------------------------------------------- #


def _expected_details(case) -> dict[str, Any]:
    """The **complete** `error.details` §11 allows this case — not a subset of it.

    `limits.storage_rejection` renders a 422 `DOCUMENT_REJECTED` as
    `{"reason": <reason>, **<that reason's allowlisted keys>}` and the two 413 codes as
    their limit alone, so the whole mapping is known up front. Spelled out here because
    the comparison is equality: filtering the *actual* details down to the keys that were
    expected is what would let an envelope carrying a field §11 does not allow pass.
    """
    details = dict(case.details)
    if case.code == "DOCUMENT_REJECTED":
        return {"reason": case.reason, **details}
    return details


def _expected_of(case) -> dict[str, Any]:
    return {
        "status": case.status,
        "code": case.code,
        "reason": case.reason,
        "details": _expected_details(case),
    }


def _probe_matches(expected: dict, actual: dict, *, wrote_nothing: bool) -> bool:
    """Exact match on status, code, reason **and the whole details mapping**.

    Shared by the rejection and success probes, and the one place the details contract is
    enforced: `actual["details"]` is the envelope's complete mapping, so an extra key
    makes this false rather than going unseen.
    """
    return (
        actual["status"] == expected["status"]
        and actual["code"] == expected["code"]
        and actual["reason"] == expected["reason"]
        and actual["details"] == expected["details"]
        and wrote_nothing
    )


def _probe_record(case, expected: dict, actual: dict, *, passed: bool, note: str = "") -> dict:
    record = {
        "case": case.name,
        "declared_type": case.declared_type,
        "expected": {k: expected[k] for k in ("status", "code", "reason")},
        "expected_details": expected["details"],
        "actual": actual,
        "pass": passed,
    }
    if note:
        record["note"] = note
    return record


def _run_rejection_probe(docs: Documents, case, index: int) -> dict:
    """One row-5 rejection: the exact §11 answer, and not one row written."""
    before = _counts(docs.db)
    response = docs.create(
        actor="e2e_manager",
        title=f"E2E row-5 probe {index:02d} ({LABEL})",
        file_bytes=case.build(),
        media_type=case.declared_type,
        filename=case.name,
        note=f"{LABEL} — must be refused",
        label=f"probe-{index:02d}",
    )
    expected = _expected_of(case)
    error = docs.error(response) if response.status_code >= 300 else {}
    details = error.get("details") or {}
    actual = {
        "status": response.status_code,
        "code": error.get("code"),
        "reason": details.get("reason"),
        # The **whole** mapping the envelope carried, recorded and compared as it came:
        # §11's details are an allowlist, so an unexpected key is a contract breach and
        # not something to filter out before looking.
        "details": dict(details),
    }
    after = _counts(docs.db)
    wrote_nothing = after == before
    passed = _probe_matches(expected, actual, wrote_nothing=wrote_nothing)
    record = _probe_record(case, expected, actual, passed=passed)
    record["wrote_nothing"] = wrote_nothing
    if not passed:
        raise SeedFailure(
            f"row-5 probe {case.name} as {case.declared_type} did not match §11:"
            f" {json.dumps(record, sort_keys=True)[:600]}"
        )
    return record


def _crlf_transmission_probe(docs: Documents) -> dict:
    """What a raw `CRLF` inside a **quoted** `filename` actually does.

    Driven rather than asserted from the spec, and reported whatever it answers: §12.1
    asks for a `CRLF` name and this is the honest account of the only way a quoted
    `filename` can carry one. The part's header block is split on `CRLF`, so the name's
    own `CRLF` ends the `Content-Disposition` line and leaves `crlf.txt"` as a header
    with no colon — a framing error, 422 `MULTIPART_INVALID`. Nothing is written, which
    is checked here too, so the probe cannot disturb the totals.
    """
    before = _counts(docs.db)
    response = docs.create(
        actor="e2e_manager",
        title=f"E2E raw-CRLF filename probe ({LABEL})",
        file_bytes=b"synthetic text for the raw CRLF filename probe\n",
        media_type="text/plain",
        filename=PROBE_RAW_CRLF_NAME,
        label="probe-raw-crlf",
    )
    error = docs.error(response) if response.status_code >= 300 else {}
    after = _counts(docs.db)
    record = {
        "input_repr": repr(PROBE_RAW_CRLF_NAME),
        "transmitted_as": 'quoted filename="…" with a raw CRLF in it',
        "status": response.status_code,
        "code": error.get("code"),
        "wrote_nothing": after == before,
        "outcome": (
            "refused by the multipart parser: a raw CRLF ends the part's"
            " Content-Disposition line, so the remainder is a malformed header"
        ),
    }
    _require(
        after == before,
        "the raw-CRLF filename probe changed the document tables; it must write nothing.",
    )
    _require(
        response.status_code == 422 and error.get("code") == "MULTIPART_INVALID",
        "the raw-CRLF filename probe answered"
        f" {response.status_code} {error.get('code')}, not 422 MULTIPART_INVALID —"
        " the module docstring's account of it is then wrong and must be corrected"
        " rather than this assertion relaxed.",
    )
    return record


# --------------------------------------------------------------------------- #
# The §12.1 dataset.
# --------------------------------------------------------------------------- #


def _revision_of(data: dict) -> dict:
    """The `{id, revision_no, …}` fragment this script reports per revision."""
    approval = data.get("approval")
    return {
        "id": data["id"],
        "revision_no": data["revision_no"],
        "content_type": data["content_type"],
        "size_bytes": data["size_bytes"],
        "sha256": data["sha256"],
        "original_filename": data["original_filename"],
        "restored_from_revision_id": data["restored_from_revision_id"],
        "decision": None if approval is None else approval["decision"],
        "decided_by": None if approval is None else approval["actor"]["username"],
    }


def _document_record(label: str, declared_type: str, document: dict, revisions: list[dict]) -> dict:
    return {
        "label": label,
        "id": document["id"],
        "title": document["title"],
        "declared_type": declared_type,
        "stored_content_type": document["latest_revision"]["content_type"],
        "stored_filename": document["latest_revision"]["original_filename"],
        "version": document["version"],
        "archived": document["archived_at"] is not None,
        "latest_decision": document["latest_decision"],
        "revision_count": document["revision_count"],
        "approvals_total": document["approvals_total"],
        "revisions": revisions,
    }


def _build_d1(docs: Documents) -> tuple[dict, list[dict]]:
    """D1: r1 approved, r2 rejected, r3 a restore of r1 — in the only order that works.

    A decision must target the **latest** revision (§5.5), so r1 is decided while it is
    latest, r2 is uploaded and decided next, and the restore of r1 comes last. The
    deciders are not the uploader, because D5 forbids self-approval for anyone but a
    Global Admin and because Raphael's fixture is about two *different* people.

    Two of row 15's named slots are here: r1 carries the backslash, lone `CR`, double
    quote, `a"; filename="b` and lone `LF` in one name, and r2 carries
    `x%0d%0aSet-Cookie:%20y` on its own. Both stored names are asserted against §4.4's
    output for their input, right where the upload happened.
    """
    r1_bytes = b"# Statement of work r1\r\nsynthetic W6 E2E document\n"
    r2_bytes = b"# Statement of work r2\nrevised, synthetic\n"

    created = docs.written(
        docs.create(
            actor="e2e_manager",
            title=f"E2E D1 — three revisions ({LABEL})",
            file_bytes=r1_bytes,
            media_type="text/plain",
            filename=NAME_CR_LF_QUOTE_BACKSLASH,
            note=f"{LABEL} — first revision",
            label="d1-r1",
        ),
        201,
        "D1 r1 (create)",
    )
    document, r1 = created["document"], created["revision"]
    _require(
        r1["original_filename"] == FILENAME_EXPECTATIONS[NAME_CR_LF_QUOTE_BACKSLASH],
        f"D1 r1 stored {r1['original_filename']!r}, not the"
        f" {FILENAME_EXPECTATIONS[NAME_CR_LF_QUOTE_BACKSLASH]!r} §4.4 produces from"
        f" {NAME_CR_LF_QUOTE_BACKSLASH!r}.",
    )

    approved = docs.written(
        docs.decide(
            document["id"],
            r1["id"],
            document["version"],
            actor="e2e_admin",
            decision="approved",
            note=f"{LABEL} — approved by a different account than the uploader",
        ),
        200,
        "D1 r1 (approval)",
    )
    document = approved["document"]
    _require(
        approved["approval"]["actor"]["username"] != r1["created_by"]["username"],
        "D1 r1's approver must not be its uploader.",
    )

    second = docs.written(
        docs.revision(
            document["id"],
            document["version"],
            actor="e2e_manager",
            file_bytes=r2_bytes,
            media_type="text/plain",
            filename=NAME_PERCENT_SET_COOKIE,
            note=f"{LABEL} — second revision",
        ),
        200,
        "D1 r2 (upload)",
    )
    document, r2 = second["document"], second["revision"]
    # Row 15's `x%0d%0aSet-Cookie:%20y`, read back out of the API: the `:` is gone (§4.4
    # step 2) and `.txt` was appended (step 5), and nothing decoded the `%` sequences.
    _require(
        r2["original_filename"] == FILENAME_EXPECTATIONS[NAME_PERCENT_SET_COOKIE],
        f"D1 r2 stored {r2['original_filename']!r}, not the"
        f" {FILENAME_EXPECTATIONS[NAME_PERCENT_SET_COOKIE]!r} §4.4 produces from"
        f" {NAME_PERCENT_SET_COOKIE!r}.",
    )

    rejected = docs.written(
        docs.decide(
            document["id"],
            r2["id"],
            document["version"],
            actor="e2e_manager2",
            decision="rejected",
            # A rejection without a note is a 422 by `DecisionCreate` itself.
            note=f"{LABEL} — rejected, and a rejection must explain itself",
        ),
        200,
        "D1 r2 (rejection)",
    )
    document = rejected["document"]
    _require(
        rejected["approval"]["actor"]["username"] != r2["created_by"]["username"],
        "D1 r2's decider must not be its uploader.",
    )

    restored = docs.written(
        docs.restore(
            document["id"],
            r1["id"],
            document["version"],
            actor="e2e_manager",
            note=f"{LABEL} — restore of r1",
        ),
        201,
        "D1 r3 (restore of r1)",
    )
    document, r3 = restored["document"], restored["revision"]
    _require(
        r3["restored_from_revision_id"] == r1["id"] and r3["sha256"] == r1["sha256"],
        "D1 r3 must be a restore of r1 carrying r1's own sha256.",
    )
    _require(r3["approval"] is None, "D1 r3 must be undecided.")

    rows = docs.revisions(document["id"])["items"]
    revisions = [_revision_of(row) for row in sorted(rows, key=lambda row: row["revision_no"])]
    return docs.document(document["id"]), revisions


def _build_typed_documents(
    docs: Documents, fixtures
) -> tuple[list[tuple[str, str, dict, list[dict]]], dict[str, Any]]:
    """D2-D7: one document per declared type, each carrying one adversarial name.

    D5 and D7 are also row 5's two **successes** — the real polyglot as `image/png` and
    the single-frame WebP — which is how both are driven through the API without moving
    the totals: the documents API cannot delete a document, so a success probe is only
    ever one of the documents §12.1 already asks for.

    The second return value is each create's `error` envelope field, kept so the success
    probes can compare the *whole* details mapping the same way the rejections do: on a
    201 the envelope's `error` is `null`, and that is a fact about the response rather
    than something to assume.
    """
    plan: tuple[tuple[str, str, bytes, str | None, str], ...] = (
        (
            "D2",
            "text/plain",
            b"plain text, synthetic\n",
            "../../etc/passwd",
            "a path, not a name",
        ),
        (
            "D3",
            "text/markdown",
            b"# synthetic markdown\n\n- one\n- two\n",
            NAME_CJK_300,
            "a 300-byte CJK name",
        ),
        (
            "D4",
            "application/pdf",
            fixtures.pdf_document(
                b"1 0 obj\n<</Type/Catalog>>\nendobj", header=b"%PDF-2.0"
            ),
            "CON.pdf",
            "PDF 2.0, under a reserved device name",
        ),
        (
            "D5",
            "image/png",
            fixtures.polyglot_png_zip(),
            "polyglot-png-zip.png",
            "row 5's accepted polyglot",
        ),
        (
            "D6",
            "image/jpeg",
            fixtures.jpeg((120, 80)),
            "photo.jpg",
            "an extension the stored type replaces",
        ),
        (
            "D7",
            "image/webp",
            fixtures.webp((120, 80)),
            "single-frame.webp",
            "row 5's accepted single-frame WebP",
        ),
    )
    built: list[tuple[str, str, dict, list[dict]]] = []
    envelopes: dict[str, Any] = {}
    for label, declared_type, file_bytes, filename, why in plan:
        response = docs.create(
            actor="e2e_manager",
            title=f"E2E {label} — {declared_type} ({why})",
            file_bytes=file_bytes,
            media_type=declared_type,
            filename=filename,
            note=f"{LABEL} — {why}",
            label=f"{label.lower()}-create",
        )
        created = docs.written(response, 201, f"{label} ({declared_type}, {why})")
        envelopes[label] = response.json().get("error")
        document, revision = created["document"], created["revision"]
        expected_stored = "image/png" if declared_type.startswith("image/") else declared_type
        _require(
            revision["content_type"] == expected_stored,
            f"{label} stored {revision['content_type']}, expected {expected_stored}.",
        )
        built.append(
            (
                label,
                declared_type,
                docs.document(document["id"]),
                [_revision_of(revision)],
            )
        )
    return built, envelopes


def _build_d8(docs: Documents) -> tuple[dict, list[dict]]:
    """D8: one revision, then archived, so the archived states are reachable.

    Its name is row 15's `CRLF` one, carried as `filename*` beside a plain ASCII
    `filename=` fallback — so a stored name of `crlfname.txt` is also the proof that the
    extended form won, which is what RFC 7578 §4.2 and `_parse_disposition` require.
    """
    created = docs.written(
        docs.create(
            actor="e2e_manager",
            title=f"E2E D8 — archived ({LABEL})",
            file_bytes=b"archived document, synthetic\n",
            media_type="text/plain",
            filename="fallback.txt",
            filename_star=NAME_CRLF,
            note=f"{LABEL} — archived",
            label="d8-create",
        ),
        201,
        "D8 (create)",
    )
    document, revision = created["document"], created["revision"]
    archived = docs.written(
        docs.archive(document["id"], document["version"], actor="e2e_manager"),
        200,
        "D8 (archive)",
    )
    _require(
        archived["document"]["archived_at"] is not None, "D8 must come back archived."
    )
    return docs.document(document["id"]), [_revision_of(revision)]


# --------------------------------------------------------------------------- #
# Orchestration.
# --------------------------------------------------------------------------- #


def _load_fixtures():
    return _load_by_path(
        "sigma_w6_document_fixtures",
        _W6_FIXTURES,
        f"{_W6_FIXTURES.as_posix()} is missing, and it is the single list of row 5's"
        " 23 fixture cases over 22 files (§12.1 says that list is not repeated"
        " anywhere). It is loaded by file path rather than imported as"
        " backend.tests._w6_document_fixtures, because this seed must not put the test"
        " suite's import graph behind it. Run from a complete checkout.",
    )


def _resolve_fixture_dir() -> Path | None:
    """Where §12.1's fixture files go, if anywhere — validated before any write.

    Checked up front rather than at write time so a mistyped variable is a refusal
    instead of a half-seeded database: `seed` calls this before `seed_w5_e2e.seed` and
    writes the files afterwards, when the target has already been accepted as fresh.

    A `SeedRefusal` rather than a `SeedFailure`, because that is what it is: nothing has
    been written yet, so the operator must not be told to drop the database and start
    again — the variable is the thing to fix.
    """
    directory = os.environ.get(FIXTURE_DIR_ENV)
    if not directory or not directory.strip():
        return None
    target = Path(directory)
    if not target.is_dir():
        raise SeedRefusal(
            f"{FIXTURE_DIR_ENV} does not name an existing directory. Row 5's 22 fixture"
            " files are written only where the caller says — there is no default path —"
            " so create the directory first or leave the variable unset."
        )
    return target


def seed_documents(
    engine, password: str, project_id: int, fixtures, fixture_dir: Path | None
) -> dict[str, Any]:
    """Build §12.1's dataset against `engine`, entirely through the documents API."""
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from backend.app import ratelimit
    from backend.app.config import get_settings
    from backend.app.db import get_db
    from backend.app.main import create_app
    from backend.app.models import User

    written_files = None if fixture_dir is None else fixtures.write_fixture_files(fixture_dir)
    settings = W5._settings()

    with Session(engine) as db:
        accounts = {user.username: user for user in db.scalars(select(User))}
        hashes = {name: user.password_hash for name, user in accounts.items()}
        roles = {name: user.role for name, user in accounts.items()}

        ratelimit.reset()
        application = create_app()
        application.dependency_overrides[get_db] = lambda: db
        application.dependency_overrides[get_settings] = lambda: settings
        client = TestClient(application)  # No lifespan: never initialize the runtime DB.
        try:
            api = W5.Api(client, settings, hashes, roles)
            docs = Documents(api, db, project_id, password)
            summary = _build(docs, fixtures)
        finally:
            client.close()
            application.dependency_overrides.clear()
        db.commit()

        summary["sessions"] = _session_rows(db)
        _require(
            summary["sessions"]["live"] == 0,
            "the seed left a live auth session behind; every cookie login must be"
            " logged out again.",
        )
    summary["fixture_files"] = (
        None if written_files is None else sorted(Path(p).name for p in written_files.values())
    )
    return summary


def _build(docs: Documents, fixtures) -> dict[str, Any]:
    """The dataset, its own totals, the filename mapping and every row-5 probe."""
    records: list[dict] = []

    d1_document, d1_revisions = _build_d1(docs)
    records.append(_document_record("D1", "text/plain", d1_document, d1_revisions))
    typed, envelopes = _build_typed_documents(docs, fixtures)
    for label, declared_type, document, revisions in typed:
        records.append(_document_record(label, declared_type, document, revisions))
    d8_document, d8_revisions = _build_d8(docs)
    records.append(_document_record("D8", "text/plain", d8_document, d8_revisions))

    # ---- the stored names, read back from the API ------------------------- #
    stored_names = {
        revision["original_filename"]
        for record in records
        for revision in record["revisions"]
    }
    filenames = []
    for raw, expected in FILENAME_EXPECTATIONS.items():
        _require(
            expected in stored_names,
            f"no stored original_filename equals {expected!r}, which §4.4 must produce"
            f" from {raw!r}.",
        )
        encoded = expected.encode("utf-8")
        _require(
            len(encoded) <= 255 and not any(byte < 0x20 for byte in encoded),
            f"the stored name {expected!r} is longer than 255 bytes or carries a control"
            " byte, which §4.4 forbids.",
        )
        filenames.append(
            {
                "input_repr": repr(raw),
                "input_bytes": len(raw.encode("utf-8")),
                "stored": expected,
                "stored_bytes": len(encoded),
            }
        )
    # Closure, not just coverage: the nine expectations are the *whole* set of stored
    # names (r3 copies r1's, which is why ten revisions carry nine distinct names), so a
    # tenth name nothing here accounts for is a failure rather than an unnoticed extra.
    _require(
        stored_names == set(FILENAME_EXPECTATIONS.values()),
        "the stored original_filename set is not exactly the nine §4.4 outputs this seed"
        f" accounts for: {sorted(stored_names ^ set(FILENAME_EXPECTATIONS.values()))!r}"
        " is the difference.",
    )

    # ---- row 15's nine names, each against the slot that carries it -------- #
    row15 = []
    for prop, needle, carrier, slot in ROW15_NAMES:
        _require(
            carrier in FILENAME_EXPECTATIONS,
            f"row 15's {prop!r} is mapped to a name this seed never uploads.",
        )
        if needle is None:
            # The CJK name's property is its length, which is what §4.4 step 6 truncates.
            _require(
                len(carrier.encode("utf-8")) == 300,
                f"row 15's {prop} must be 300 bytes; {len(carrier.encode('utf-8'))} were"
                " sent.",
            )
        elif needle == "\r":
            # A *lone* CR: one inside a CRLF would prove row 15's CRLF case instead.
            _require(
                any(
                    character == "\r" and carrier[index + 1 : index + 2] != "\n"
                    for index, character in enumerate(carrier)
                ),
                f"row 15's lone {prop} is not in {carrier!r} outside a CRLF.",
            )
        elif needle == "\n":
            _require(
                any(
                    character == "\n" and carrier[index - 1 : index] != "\r"
                    for index, character in enumerate(carrier)
                ),
                f"row 15's lone {prop} is not in {carrier!r} outside a CRLF.",
            )
        else:
            _require(
                needle in carrier,
                f"row 15's {prop!r} is not in the name {carrier!r} said to carry it.",
            )
        row15.append(
            {
                "property": prop,
                "carried_by": slot,
                "input_repr": repr(carrier),
                "stored": FILENAME_EXPECTATIONS[carrier],
            }
        )
    _require(
        len(row15) == 9 and len({entry["property"] for entry in row15}) == 9,
        f"row 15 names nine filenames; {len(row15)} were accounted for.",
    )

    # ---- row 5's two successes, recorded as the probes they are ------------ #
    by_label = {record["label"]: record for record in records}
    cases = {(case.name, case.declared_type): case for case in fixtures.CASES}
    probes = [
        _success_probe(
            docs,
            cases[("polyglot-png-zip.png", "image/png")],
            by_label["D5"],
            envelopes["D5"],
        ),
        _success_probe(
            docs,
            cases[("single-frame.webp", "image/webp")],
            by_label["D7"],
            envelopes["D7"],
        ),
    ]

    # ---- the totals, before any rejected probe runs ------------------------ #
    counts = _counts(docs.db)
    totals = {
        "documents": counts["delivery_documents"],
        "revisions": counts["delivery_document_revisions"],
        "contents": counts["delivery_document_revision_contents"],
        "approvals": counts["delivery_document_approvals"],
        "archived": _archived_count(docs.db),
        "document_audit_rows": counts["document_audit_rows"],
    }
    expected_totals = {
        "documents": 8,
        "revisions": 10,
        "contents": 10,
        "approvals": 2,
        "archived": 1,
    }
    for key, value in expected_totals.items():
        _require(
            totals[key] == value,
            f"§12.1 wants {value} {key}; the database holds {totals[key]}.",
        )
    listed = docs.listing()
    _require(
        listed["total"] == 8 and len(listed["items"]) == 8,
        f"the API lists {listed['total']} documents, not the 8 §12.1 describes.",
    )

    # ---- the 21 rejections, each proved to have written nothing ------------ #
    rejections = [case for case in fixtures.CASES if case.status != 201]
    for index, case in enumerate(rejections, start=1):
        probes.append(_run_rejection_probe(docs, case, index))
    crlf_probe = _crlf_transmission_probe(docs)

    after = _counts(docs.db)
    _require(
        after == counts and _archived_count(docs.db) == totals["archived"],
        "a refused probe changed the document tables; §12.1's totals must survive"
        " every one of them.",
    )
    _require(
        len(probes) == len(fixtures.CASES) == 23,
        f"row 5 is 23 cases; {len(probes)} were driven.",
    )

    return {
        "label": LABEL,
        "project": {"id": docs.project_id, "slug": PROJECT_SLUG},
        "documents": records,
        "counts": totals,
        "filenames": filenames,
        "row15_names": row15,
        "probes": probes,
        "crlf_filename_probe": crlf_probe,
        "fixture_cases": len(fixtures.CASES),
        "fixture_files_available": len(fixtures.FILES),
    }


def _success_probe(docs: Documents, case, record: dict, envelope: object) -> dict:
    """One of row 5's two accepted cases, asserted on the document it became.

    `envelope` is the create response's `error` field, which a 201 renders as `null`.
    Carried in so the details comparison is the same equality the rejections get — read
    off the response rather than assumed empty, so a 201 that somehow shipped an error
    envelope fails here instead of being recorded as `{}`.
    """
    revision = record["revisions"][0]
    error = envelope if isinstance(envelope, dict) else {}
    details = dict(error.get("details") or {})
    actual = {
        "status": 201,
        "code": error.get("code"),
        "reason": details.get("reason"),
        "details": details,
        "stored_content_type": revision["content_type"],
        "stored_filename": revision["original_filename"],
        "document_id": record["id"],
    }
    expected = _expected_of(case)
    _require(
        _probe_matches(expected, actual, wrote_nothing=True),
        f"{case.name} as {case.declared_type} was accepted, but its 201 envelope does not"
        f" match §11: {json.dumps({'expected': expected, 'actual': actual}, sort_keys=True)[:400]}",
    )
    _require(
        revision["content_type"] == case.stored_content_type
        and revision["original_filename"] == case.stored_filename,
        f"{case.name} as {case.declared_type} stored"
        f" {revision['content_type']}/{revision['original_filename']}, not"
        f" {case.stored_content_type}/{case.stored_filename}.",
    )
    if case.name == "polyglot-png-zip.png":
        stored = docs.content(record["id"], revision["id"])
        _require(
            b"PK\x05\x06" not in stored and b"PK\x03\x04" not in stored,
            "the accepted polyglot's stored bytes still carry a ZIP trailer; the"
            " re-encode from raw pixels is what drops it.",
        )
        actual["zip_trailer_in_stored_bytes"] = False
    return _probe_record(
        case,
        expected,
        actual,
        passed=True,
        note=f"driven as {record['label']}, which is how both successes reach the API"
        " without moving §12.1's totals",
    )


def seed(engine, backend: str, password: str) -> dict[str, Any]:
    """The W5 fixture, then §12.1's documents on top of it.

    `seed_w5_e2e.seed` runs first and unchanged — it is what puts the six `e2e_*`
    accounts, the five delivery projects and the memberships in place, and its own
    freshness guard is the one that decides whether anything may be written at all.
    """
    fixtures = _load_fixtures()
    fixture_dir = _resolve_fixture_dir()
    w5 = W5.seed(engine, backend, password)
    project_id = w5["projects"][PROJECT_SLUG]
    summary = seed_documents(engine, password, project_id, fixtures, fixture_dir)
    summary["w5"] = w5
    return summary


def main() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError

    url, backend = W5.resolve_target()
    password = W5.resolve_password()
    try:
        # Resolved here as well as in `seed`, and before the engine exists, so a mistyped
        # directory is refused with nothing created at all — not even the schema
        # `_prepare_schema` would otherwise have stamped onto a fresh SQLite file.
        _resolve_fixture_dir()
    except SeedRefusal as exc:
        _fail(str(exc))
    # Makes the validated URL outrank `.env` for anything downstream that still reads
    # Settings, and keeps the normalized driver (this repo pins psycopg 3, not psycopg2).
    os.environ[URL_ENV] = url

    try:
        engine = create_engine(url)
    except Exception as exc:  # noqa: BLE001 — can quote the connection string
        _fail(
            f"could not initialise the database engine: {type(exc).__name__}."
            f"{W5._WITHHELD_HINT}"
        )

    try:
        W5._prepare_schema(engine, backend)
        manifest = seed(engine, backend, password)
    except SeedRefusal as exc:
        _fail(str(exc))
    except SeedFailure as exc:
        _fail(
            f"the seeded fixture does not match §12.1: {exc} Nothing is rolled back —"
            " each API write commits, as in seed_w5_e2e — so drop this database and"
            " start again rather than seeding on top of it."
        )
    except SQLAlchemyError as exc:
        # Driver and SQLAlchemy errors can quote the connection string, and scrubbing one
        # is a denylist that loses to repr-escaping — so none of the driver's text is
        # quoted. `_fail` drops the exception chain too.
        _fail(f"database error: {type(exc).__name__}.{W5._WITHHELD_HINT}")
    finally:
        engine.dispose()

    # Ids, slugs, codes and digests by construction — no credential, no cookie and no
    # token ever reaches it, so it is printed as-is rather than through `_scrub`, which
    # exists for *foreign* strings and would otherwise be free to mangle a real value.
    print(json.dumps(manifest, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
