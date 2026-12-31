"""`scripts/seed_w6_e2e.py`: the synthetic W6 **documents** seed of §12.1.

Runs on SQLite (a file under `tmp_path_factory`, because the seed deliberately refuses an
in-memory target) and, when `SIGMA_TEST_PG_URL` is set, against the session's throwaway
PostgreSQL database at the Alembic head. Which engine is under test is asserted rather
than assumed — `test_the_seeded_database_is_the_engine_under_test` reads the dialect back
off the seeded database, so a PostgreSQL leg that silently fell back to SQLite fails here
instead of passing as a second SQLite run.

**One seeded database per module, per engine.** Seeding costs the W5 fixture (a bcrypt
hash plus ~70 API writes), then ~13 document writes and 23 row-5 probes — one of which
builds and validates the 3000x3000 photographic JPEG. That is worth paying once: the
`seeded` fixture is module-scoped and every assertion below reads the same database. It
is also why this module never requests the function-scoped `db_engine` fixture: on
PostgreSQL that truncates the shared throwaway database before each test, which would
delete the seeded fixture halfway through the module. The engine comes from
`pg_engine`/`pg_test_url` (session-scoped) instead, truncated exactly once at module
setup, so "a fresh database" is still true for the run under test.

What is proved here:

- the summary and the database agree on §12.1's totals — **8 documents, 10 revisions, 2
  approvals, 1 archived**;
- D1 is the approve → reject → restore chain: `r1` approved, `r2` rejected, `r3` a
  restore of `r1` carrying `r1`'s own `sha256` and undecided, with both deciders
  different from the uploader;
- one document per declared type, the three image families all stored as `image/png`, and
  the `application/pdf` one really is a **PDF 2.0** (`%PDF-2.0`, read back out of the
  stored bytes), plus the archived D8;
- the adversarial filenames of §12.1 and test row 15 are stored **sanitized** — and the
  stored set is read off the database, not just off the summary;
- all **nine** of row 15's names were driven as upload inputs, each against the slot that
  carried it, including `x%0d%0aSet-Cookie:%20y` sent literally on D1 r2;
- every one of row 5's 23 cases was driven through the real upload route and matched its
  exact status / `error.code` / `details.reason` and its **complete** `details` mapping —
  equality, so an extra field §11 does not allow fails rather than going unlooked-at,
  which is itself asserted — with the 21 rejections having written nothing;
- the documents were created **through the API**: the `delivery.document.*` audit trail
  carries one `created` row per document with the acting user, and no more;
- a second run refuses as occupied and leaves the first seed untouched;
- `dashboard.db` is refused — spelled directly and reached through a symlink, byte for
  byte untouched either way — as are in-memory SQLite, URI-mode SQLite and a missing
  `SIGMA_DATABASE_URL` or `SIGMA_E2E_PASSWORD`;
- `SIGMA_E2E_PASSWORD` reaches neither stdout nor stderr;
- the four W6 tables are inside the reused freshness guard;
- and the script's source names no host-local path.
"""

import contextlib
import importlib.util
import io
import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.app.db import Base

# `_stored_filename` is §4.4 itself, so the expected stored names below are computed from
# the implementation the stored column came out of, not only restated as constants.
from backend.app.document_storage import _stored_filename
from backend.app.models import (
    AuditLog,
    AuthSession,
    DeliveryDocument,
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
    DeliveryDocumentRevisionContent,
    User,
)
from backend.tests import _w6_document_fixtures as fixtures
from backend.tests._pg_helper import PG_URL_ENV, truncate_all

ROOT = Path(__file__).resolve().parents[2]

#: Synthetic, and long enough for the app's own 6-character minimum. Never a real one.
PASSWORD = "synthetic-w6-e2e-seed-password"

#: The four tables W6 adds, spelled out here as the regression: the guard list is derived
#: from `Base.metadata`, and these are the names it must therefore already cover.
W6_TABLES = (
    "delivery_documents",
    "delivery_document_revisions",
    "delivery_document_revision_contents",
    "delivery_document_approvals",
)


def _load_script():
    """Import `scripts/seed_w6_e2e.py` by path: `scripts/` is not a package."""
    spec = importlib.util.spec_from_file_location(
        "sigma_seed_w6_e2e", ROOT / "scripts" / "seed_w6_e2e.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SCRIPT = _load_script()


class Seeded:
    """One seeded database: its manifest, its URL, an engine on it, and the run's output."""

    def __init__(self, summary: dict, url: str, engine, stdout: str, stderr: str):
        self.summary = summary
        self.url = url
        self.engine = engine
        self.stdout = stdout
        self.stderr = stderr

    @property
    def by_label(self) -> dict[str, dict]:
        return {record["label"]: record for record in self.summary["documents"]}

    @contextlib.contextmanager
    def session(self) -> Iterator[Session]:
        with Session(self.engine) as db:
            yield db


def _run_script(url: str, *, password: str | None = PASSWORD) -> tuple[str, str]:
    """Run `main()` in-process with the environment the seed reads, capturing its output.

    `capsys` is function-scoped and the seeded database is module-scoped, so the capture
    is done here rather than through the fixture — which also keeps the password check on
    exactly the two streams the script writes to.
    """
    env = pytest.MonkeyPatch()
    out, err = io.StringIO(), io.StringIO()
    try:
        env.setenv(SCRIPT.URL_ENV, url)
        if password is None:
            env.delenv(SCRIPT.PASSWORD_ENV, raising=False)
        else:
            env.setenv(SCRIPT.PASSWORD_ENV, password)
        # §12.1's fixture *files* are written only where a caller asks; this run asks
        # nowhere, so nothing but the database is touched.
        env.delenv(SCRIPT.FIXTURE_DIR_ENV, raising=False)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            SCRIPT.main()
    finally:
        env.undo()
    stdout, stderr = out.getvalue(), err.getvalue()
    # The one hard output rule: the account password never reaches a log.
    assert password is None or password not in stdout
    assert password is None or password not in stderr
    return stdout, stderr


@pytest.fixture(scope="module")
def seed_url(tmp_path_factory, pg_engine, pg_test_url) -> str:
    """The URL the seed is pointed at: the migrated throwaway PostgreSQL database when
    `SIGMA_TEST_PG_URL` is set, a fresh SQLite **file** otherwise.

    On PostgreSQL the database is truncated once, here, because this module cannot use
    the function-scoped `db_engine` fixture that normally does it — see the module
    docstring.
    """
    if pg_test_url is None:
        return f"sqlite:///{tmp_path_factory.mktemp('w6-e2e-seed') / 'w6-e2e.db'}"
    assert pg_test_url.database
    truncate_all(pg_engine, pg_test_url.database)
    return pg_test_url.render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def seeded(seed_url) -> Iterator[Seeded]:
    """§12.1's dataset, seeded once for the whole module."""
    stdout, stderr = _run_script(seed_url)
    engine = create_engine(seed_url)
    try:
        yield Seeded(json.loads(stdout), seed_url, engine, stdout, stderr)
    finally:
        engine.dispose()


def _counts(db) -> dict[str, int]:
    """§12.1's totals, straight off the database rather than out of the summary."""
    return {
        "documents": db.scalar(select(func.count()).select_from(DeliveryDocument)),
        "revisions": db.scalar(select(func.count()).select_from(DeliveryDocumentRevision)),
        "contents": db.scalar(select(func.count()).select_from(DeliveryDocumentRevisionContent)),
        "approvals": db.scalar(select(func.count()).select_from(DeliveryDocumentApproval)),
        "archived": db.scalar(
            select(func.count())
            .select_from(DeliveryDocument)
            .where(DeliveryDocument.archived_at.is_not(None))
        ),
    }


# --------------------------------------------------------------------------- #
# The seeded fixture.
# --------------------------------------------------------------------------- #


def test_the_seeded_database_is_the_engine_under_test(seeded, pg_test_url):
    """The PostgreSQL leg must really be PostgreSQL.

    Without this the two legs are indistinguishable from a single SQLite run repeated:
    every other assertion here passes on either dialect, which is the point of running
    both and exactly why "which one am I on" is asserted rather than assumed.
    """
    # A set `SIGMA_TEST_PG_URL` must *be* the PostgreSQL leg: without this the whole
    # module would quietly pass as a second SQLite run if the opt-in were ignored.
    assert (pg_test_url is not None) == bool(os.environ.get(PG_URL_ENV))
    expected = "sqlite" if pg_test_url is None else "postgresql"
    assert seeded.engine.dialect.name == expected
    assert seeded.url.startswith("postgresql" if pg_test_url is not None else "sqlite:")


def test_the_summary_and_the_database_agree_on_the_12_1_totals(seeded):
    summary = seeded.summary
    assert summary["label"] == SCRIPT.LABEL
    assert summary["project"]["slug"] == SCRIPT.PROJECT_SLUG
    assert summary["project"]["id"] == summary["w5"]["projects"][SCRIPT.PROJECT_SLUG]

    expected = {"documents": 8, "revisions": 10, "contents": 10, "approvals": 2, "archived": 1}
    assert {key: summary["counts"][key] for key in expected} == expected
    with seeded.session() as db:
        assert _counts(db) == expected
        # The decisions were cookie sessions, and every one of them was logged out: a
        # revoked row is history, a live row would be a credential left in the fixture.
        assert db.scalar(select(func.count()).select_from(AuthSession)) == 2
        assert (
            db.scalar(
                select(func.count())
                .select_from(AuthSession)
                .where(AuthSession.revoked_at.is_(None))
            )
            == 0
        )
    assert summary["sessions"] == {"total": 2, "revoked": 2, "live": 0}

    # Eight documents, with the labels §12.1 names and nothing else.
    assert [record["label"] for record in summary["documents"]] == [f"D{n}" for n in range(1, 9)]


def test_d1_is_approved_then_rejected_then_restored(seeded):
    """The chain §12.2's approval race starts from: r1 approved, r2 rejected, r3 a restore.

    A decision targets the *latest* revision (§5.5), so the order is the dataset: anything
    else and the approval could not have been written at all.
    """
    d1 = seeded.by_label["D1"]
    assert d1["revision_count"] == 3
    assert d1["version"] == 5  # create + decision + revision + decision + restore
    r1, r2, r3 = d1["revisions"]
    assert [revision["revision_no"] for revision in (r1, r2, r3)] == [1, 2, 3]

    assert (r1["decision"], r1["decided_by"]) == ("approved", "e2e_admin")
    assert (r2["decision"], r2["decided_by"]) == ("rejected", "e2e_manager2")
    # r3 is a restore of r1: same bytes, same digest, and nobody has decided it.
    assert r3["restored_from_revision_id"] == r1["id"]
    assert r3["sha256"] == r1["sha256"]
    assert r3["size_bytes"] == r1["size_bytes"]
    assert r3["decision"] is None and r3["decided_by"] is None
    assert d1["latest_decision"] == "none"
    assert d1["approvals_total"] == 2

    with seeded.session() as db:
        uploaders = {
            revision.id: db.get(User, revision.created_by_user_id).username
            for revision in db.scalars(
                select(DeliveryDocumentRevision).where(
                    DeliveryDocumentRevision.document_id == d1["id"]
                )
            )
        }
        deciders = {
            approval.revision_id: db.get(User, approval.actor_user_id).username
            for approval in db.scalars(select(DeliveryDocumentApproval))
        }
        assert deciders == {r1["id"]: "e2e_admin", r2["id"]: "e2e_manager2"}
        # D5's no-self-approval rule, as data: neither decider uploaded what they decided.
        for revision_id, decider in deciders.items():
            assert uploaders[revision_id] != decider
        # The restore copied r1's bytes rather than referring to them.
        stored = {
            revision_id: db.get(DeliveryDocumentRevisionContent, revision_id).data
            for revision_id in (r1["id"], r3["id"])
        }
        assert stored[r1["id"]] == stored[r3["id"]]


def test_every_declared_type_is_present_and_the_images_store_png(seeded):
    """D2-D7, one per declared type, plus the PDF 2.0 and the archived D8."""
    records = seeded.by_label
    declared = {
        label: records[label]["declared_type"]
        for label in ("D2", "D3", "D4", "D5", "D6", "D7")
    }
    assert declared == {
        "D2": "text/plain",
        "D3": "text/markdown",
        "D4": "application/pdf",
        "D5": "image/png",
        "D6": "image/jpeg",
        "D7": "image/webp",
    }
    for label, declared_type in declared.items():
        record = records[label]
        assert record["revision_count"] == 1
        expected = "image/png" if declared_type.startswith("image/") else declared_type
        assert record["stored_content_type"] == expected, label
        assert record["revisions"][0]["content_type"] == expected, label

    with seeded.session() as db:
        # The PDF really is a 2.0 one, read back out of the bytes the API stored (§4.1's
        # header ruling widened to 1.0-2.0, and D4 is the case that proves 2.0 is in).
        pdf = db.get(DeliveryDocumentRevisionContent, records["D4"]["revisions"][0]["id"])
        assert pdf.data.startswith(b"%PDF-2.0")
        # Every image family came back out as a real PNG, whatever went in.
        for label in ("D5", "D6", "D7"):
            content = db.get(DeliveryDocumentRevisionContent, records[label]["revisions"][0]["id"])
            assert content.data.startswith(b"\x89PNG\r\n\x1a\n"), label

        archived = db.scalars(
            select(DeliveryDocument).where(DeliveryDocument.archived_at.is_not(None))
        ).all()
        assert [document.id for document in archived] == [records["D8"]["id"]]
    assert records["D8"]["archived"] is True
    assert [label for label, record in records.items() if record["archived"]] == ["D8"]


def test_the_adversarial_filenames_are_stored_sanitized(seeded):
    """§12.1's four names and row 15's injection attempts, as **inputs**.

    The stored set is read off the database as well as the summary: the mapping is only
    evidence if the sanitized name is what the column holds.
    """
    mapping = {entry["input_repr"]: entry for entry in seeded.summary["filenames"]}
    expected = {
        repr("../../etc/passwd"): "passwd.txt",
        repr(SCRIPT.NAME_CJK_300): "字" * 84 + ".md",
        repr("CON.pdf"): "_CON.pdf",
        repr("photo.jpg"): "photo.png",
        repr(SCRIPT.NAME_CR_LF_QUOTE_BACKSLASH): "sowa; filename=b.txt",
        repr(SCRIPT.NAME_PERCENT_SET_COOKIE): "x%0d%0aSet-Cookie%20y.txt",
        repr(SCRIPT.NAME_CRLF): "crlfname.txt",
        repr("polyglot-png-zip.png"): "polyglot-png-zip.png",
        repr("single-frame.webp"): "single-frame.png",
    }
    assert {key: entry["stored"] for key, entry in mapping.items()} == expected

    # Each of the nine is what §4.4 itself produces from that input, computed here rather
    # than copied: the constants above are the *claim*, and `_stored_filename` is the
    # implementation the stored column actually came out of.
    stored_type = {
        repr("CON.pdf"): "application/pdf",
        repr("photo.jpg"): "image/png",
        repr("polyglot-png-zip.png"): "image/png",
        repr("single-frame.webp"): "image/png",
        repr(SCRIPT.NAME_CJK_300): "text/markdown",
    }
    for raw_repr, stored in expected.items():
        raw = {repr(key): key for key in SCRIPT.FILENAME_EXPECTATIONS}[raw_repr]
        assert _stored_filename(raw, stored_type.get(raw_repr, "text/plain")) == stored, raw_repr

    # Row 15's whole point: no CR, no LF, no control byte and nothing that could reopen a
    # `filename` parameter survives into the stored name.
    for stored in expected.values():
        encoded = stored.encode("utf-8")
        assert len(encoded) <= 255
        assert not any(byte < 0x20 or byte == 0x7F for byte in encoded)
        assert '"' not in stored and "\\" not in stored and "/" not in stored

    # The 300-byte CJK name: truncated on a codepoint boundary, extension intact, and
    # exactly at the cap rather than near it.
    cjk = expected[repr(SCRIPT.NAME_CJK_300)]
    assert len(SCRIPT.NAME_CJK_300.encode("utf-8")) == 300
    assert len(cjk.encode("utf-8")) == 255
    assert cjk.endswith(".md")
    assert cjk.encode("utf-8").decode("utf-8") == cjk  # no split codepoint

    with seeded.session() as db:
        on_disk = set(db.scalars(select(DeliveryDocumentRevision.original_filename)))
    assert set(expected.values()) <= on_disk
    assert all(
        not any(byte < 0x20 or byte == 0x7F for byte in (name or "").encode("utf-8"))
        for name in on_disk
    )

    # And the one name a quoted `filename` cannot carry at all, driven rather than faked.
    crlf = seeded.summary["crlf_filename_probe"]
    assert crlf["status"] == 422
    assert crlf["code"] == "MULTIPART_INVALID"
    assert crlf["wrote_nothing"] is True


def test_all_nine_of_row_15s_names_were_driven_as_upload_inputs(seeded):
    """Row 15's nine names, each against the slot that carried it and its stored value.

    Nine named upload slots carry twelve named properties (row 15's nine plus §12.1's
    four, sharing only the CJK name), so some share a name — which is exactly why the
    mapping is asserted rather than described: a name that silently lost its `CR` would
    otherwise still read as covering it.
    """
    row15 = seeded.summary["row15_names"]
    assert [entry["property"] for entry in row15] == [
        "CR",
        "LF",
        "CRLF",
        '"',
        "\\",
        "/",
        'a"; filename="b',
        "x%0d%0aSet-Cookie:%20y",
        "a 300-byte CJK name",
    ]
    assert {entry["property"]: entry["carried_by"] for entry in row15} == {
        "CR": "D1 r1 (quoted filename)",
        "LF": "D1 r1 (quoted filename)",
        "CRLF": "D8 (filename*=UTF-8'')",
        '"': "D1 r1 (quoted filename)",
        "\\": "D1 r1 (quoted filename)",
        "/": "D2 (quoted filename)",
        'a"; filename="b': "D1 r1 (quoted filename)",
        "x%0d%0aSet-Cookie:%20y": "D1 r2 (quoted filename)",
        "a 300-byte CJK name": "D3 (quoted filename)",
    }
    # Every carrier is a name the seed really uploaded and really read back.
    stored_by_input = {entry["input_repr"]: entry["stored"] for entry in seeded.summary["filenames"]}
    for entry in row15:
        assert entry["input_repr"] in stored_by_input, entry["property"]
        assert entry["stored"] == stored_by_input[entry["input_repr"]], entry["property"]

    # The percent name is the one row-15 property this seed used to omit: sent literally
    # (no `%` is decoded), stored with the `:` gone and `.txt` appended, and in the
    # database rather than only in the summary.
    percent = next(entry for entry in row15 if entry["property"] == "x%0d%0aSet-Cookie:%20y")
    assert percent["input_repr"] == repr("x%0d%0aSet-Cookie:%20y")
    assert percent["stored"] == "x%0d%0aSet-Cookie%20y.txt"
    assert _stored_filename("x%0d%0aSet-Cookie:%20y", "text/plain") == percent["stored"]
    d1_r2 = seeded.by_label["D1"]["revisions"][1]
    assert d1_r2["revision_no"] == 2
    assert d1_r2["original_filename"] == percent["stored"]
    with seeded.session() as db:
        revision = db.get(DeliveryDocumentRevision, d1_r2["id"])
        assert revision.original_filename == "x%0d%0aSet-Cookie%20y.txt"


def test_every_row_5_case_was_driven_and_matched_its_expected_answer(seeded):
    """All 23 cases over 22 files, each against `_w6_document_fixtures`'s own expectation.

    The expectations are re-derived from `CASES` here rather than copied: the summary is
    the script's account of what happened, and this is the independent list it has to
    agree with.
    """
    probes = seeded.summary["probes"]
    assert len(fixtures.CASES) == 23
    assert len(probes) == 23
    assert len(fixtures.FILES) == 22

    expected = {
        (case.name, case.declared_type): case for case in fixtures.CASES
    }
    assert len(expected) == 23  # the polyglot is the one file driven under two types
    assert {(probe["case"], probe["declared_type"]) for probe in probes} == set(expected)

    for probe in probes:
        case = expected[(probe["case"], probe["declared_type"])]
        label = f"{case.name} as {case.declared_type}"
        assert probe["pass"] is True, label
        assert probe["expected"] == {
            "status": case.status,
            "code": case.code,
            "reason": case.reason,
        }, label
        # The **complete** details mapping §11 allows, derived here from the route's own
        # contract (`limits.storage_rejection`: a 422 `DOCUMENT_REJECTED` is
        # `{"reason": …, **allowlisted keys}`; the 413s are their limit alone) rather than
        # read off the script. Equality both ways, so a details field §11 does not allow
        # is a failure instead of something no assertion ever looked at.
        full_details = dict(case.details)
        if case.code == "DOCUMENT_REJECTED":
            full_details = {"reason": case.reason, **full_details}
        assert probe["expected_details"] == full_details, label
        actual = probe["actual"]
        assert actual["status"] == case.status, label
        assert actual["code"] == case.code, label
        assert actual["reason"] == case.reason, label
        assert actual["details"] == full_details, label
        assert set(actual["details"]) == set(full_details), label

        if case.status == 201:
            # The two successes are D5 and D7 themselves — the only way a success probe
            # can run at all without moving §12.1's totals, because the API cannot delete
            # a document.
            assert actual["stored_content_type"] == case.stored_content_type, label
            assert actual["stored_filename"] == case.stored_filename, label
            assert actual["document_id"] in {
                seeded.by_label["D5"]["id"], seeded.by_label["D7"]["id"]
            }, label
        else:
            assert probe["wrote_nothing"] is True, label

    # The accepted polyglot's ZIP trailer did not survive the re-encode from raw pixels.
    polyglot = next(
        probe
        for probe in probes
        if probe["case"] == "polyglot-png-zip.png" and probe["declared_type"] == "image/png"
    )
    assert polyglot["actual"]["zip_trailer_in_stored_bytes"] is False
    with seeded.session() as db:
        stored = db.get(
            DeliveryDocumentRevisionContent, seeded.by_label["D5"]["revisions"][0]["id"]
        )
        assert b"PK\x05\x06" not in stored.data and b"PK\x03\x04" not in stored.data

    # 21 rejections and 2 successes, which is what "wrote nothing" has to hold across.
    assert sum(1 for case in fixtures.CASES if case.status != 201) == 21
    with seeded.session() as db:
        assert _counts(db)["documents"] == 8


@pytest.mark.parametrize(
    ("case_index", "doctored"),
    [
        (0, {"reason": "EMPTY_FILE", "min_bytes": 1, "path": "/srv/uploads/empty.txt"}),
        (1, {"max_bytes": fixtures.TEXT_CAP, "received_bytes": fixtures.TEXT_CAP + 1}),
    ],
)
def test_an_unexpected_details_field_would_fail_the_probe(case_index, doctored):
    """The comparison is equality on the whole mapping, not a lookup of expected keys.

    §11's `details` are an allowlist, so a refusal that smuggled an extra field — a
    filesystem path, how many bytes this caller actually sent — is a contract breach. A
    probe that filtered the actual details down to the keys it expected would have
    reported it as a pass, which is what this asserts cannot happen: the same mapping
    without the extra key passes, and with it fails.
    """
    case = fixtures.CASES[case_index]
    expected = SCRIPT._expected_of(case)
    honest = {
        "status": case.status,
        "code": case.code,
        "reason": case.reason,
        "details": dict(expected["details"]),
    }
    assert SCRIPT._probe_matches(expected, honest, wrote_nothing=True) is True
    assert set(doctored) > set(expected["details"])  # the same answer, plus one field
    smuggled = {**honest, "details": doctored}
    assert SCRIPT._probe_matches(expected, smuggled, wrote_nothing=True) is False
    # And "wrote nothing" is still part of the same verdict.
    assert SCRIPT._probe_matches(expected, honest, wrote_nothing=False) is False


def test_the_documents_were_created_through_the_api(seeded):
    """Audit rows are the proof: no ORM insert writes a `delivery.document.*` row.

    One `created` row per document with its acting user, both decisions under the
    accounts that made them, the restore and the archive — and **no extra** `created`
    row, which is the other half of "every refused probe wrote nothing".
    """
    with seeded.session() as db:
        rows = db.scalars(
            select(AuditLog)
            .where(AuditLog.action.like(f"{SCRIPT.AUDIT_PREFIX}%"))
            .order_by(AuditLog.id)
        ).all()
        actions = [(row.actor, row.action, row.resource) for row in rows]

    created = [row for row in actions if row[1] == "delivery.document.created"]
    assert len(created) == 8
    assert {resource for _actor, _action, resource in created} == {
        f"delivery_document:{record['id']}" for record in seeded.summary["documents"]
    }
    assert {actor for actor, _action, _resource in created} == {"e2e_manager"}

    by_action: dict[str, list[str]] = {}
    for actor, action, _resource in actions:
        by_action.setdefault(action, []).append(actor)
    assert sorted(by_action["delivery.document.decision"]) == ["e2e_admin", "e2e_manager2"]
    assert by_action["delivery.document.revision_added"] == ["e2e_manager"]
    assert by_action["delivery.document.restored"] == ["e2e_manager"]
    assert by_action["delivery.document.archived"] == ["e2e_manager"]
    # 13 writes (8 creates, 1 revision, 2 decisions, 1 restore, 1 archive) plus the one
    # audited download the polyglot's stored bytes were read through.
    assert len(actions) == 14
    assert seeded.summary["counts"]["document_audit_rows"] == 14


def test_a_second_run_refuses_as_occupied_and_leaves_the_seed_untouched(
    seeded, monkeypatch, capsys
):
    """The freshness guard is what makes a half-seeded database un-seedable-on-top-of."""
    with seeded.session() as db:
        before = _counts(db)
        document_ids = sorted(db.scalars(select(DeliveryDocument.id)))

    monkeypatch.setenv(SCRIPT.URL_ENV, seeded.url)
    monkeypatch.setenv(SCRIPT.PASSWORD_ENV, PASSWORD)
    with pytest.raises(SystemExit) as excinfo:
        SCRIPT.main()
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""  # no manifest on a refusal
    assert "seed_w6_e2e:" in captured.err
    assert "refusing to seed" in captured.err
    assert "Nothing was written" in captured.err
    assert PASSWORD not in captured.err

    with seeded.session() as db:
        assert _counts(db) == before
        assert sorted(db.scalars(select(DeliveryDocument.id))) == document_ids


# --------------------------------------------------------------------------- #
# Refusals. Cheap, and none of them needs a seeded database.
# --------------------------------------------------------------------------- #


def _refuse(monkeypatch, capsys, url: str | None, *, password: str | None = PASSWORD) -> str:
    """Run the script against `url`, assert it refused, and return its stderr."""
    if url is None:
        monkeypatch.delenv(SCRIPT.URL_ENV, raising=False)
    else:
        monkeypatch.setenv(SCRIPT.URL_ENV, url)
    if password is None:
        monkeypatch.delenv(SCRIPT.PASSWORD_ENV, raising=False)
    else:
        monkeypatch.setenv(SCRIPT.PASSWORD_ENV, password)

    with pytest.raises(SystemExit) as excinfo:
        SCRIPT.main()
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""  # no manifest on a refusal
    assert "seed_w6_e2e:" in captured.err  # the W6 name, not the reused module's
    if password is not None:
        assert password not in captured.err
    return captured.err


def test_the_bad_targets_are_refused_and_nothing_is_written(tmp_path, monkeypatch, capsys):
    """The reused W5 guards, under the W6 name, with not one file created.

    `chdir` so that even the *relative* URI-mode target would land inside `tmp_path`,
    which is what makes the "nothing was written" assertion cover it.
    """
    monkeypatch.chdir(tmp_path)
    cases: list[tuple[str, str | None, str | None]] = [
        ("url_unset", None, PASSWORD),
        ("sqlite_in_memory", "sqlite://", PASSWORD),
        ("sqlite_memory_literal", "sqlite:///:memory:", PASSWORD),
        ("sqlite_uri_memory", "sqlite:///file::memory:?uri=true", PASSWORD),
        ("sqlite_uri_dashboard_db", "sqlite:///file:dashboard.db?uri=true", PASSWORD),
        ("sqlite_dashboard_db", f"sqlite:///{tmp_path / 'dashboard.db'}", PASSWORD),
        ("password_unset", f"sqlite:///{tmp_path / 'nopass.db'}", None),
    ]
    for label, url, password in cases:
        err = _refuse(monkeypatch, capsys, url, password=password)
        if label == "url_unset":
            assert SCRIPT.URL_ENV in err
        if label == "password_unset":
            assert SCRIPT.PASSWORD_ENV in err
        if "dashboard" in label:
            assert "dashboard.db" in err
        # Every check runs before an engine is built, so no SQLite file was created.
        assert sorted(path.name for path in tmp_path.iterdir()) == [], label


def test_a_fixture_directory_that_does_not_exist_is_refused_before_any_ddl(
    tmp_path, monkeypatch, capsys
):
    """§12.1's fixture files land only where the caller says, and a mistyped `where` is a
    refusal rather than a half-seeded database.

    The check runs before the engine is built, so a fresh SQLite target is not even
    created — `_prepare_schema` would otherwise have stamped the whole schema onto it
    before the directory was ever looked at.
    """
    monkeypatch.setenv(SCRIPT.FIXTURE_DIR_ENV, str(tmp_path / "does-not-exist"))
    err = _refuse(monkeypatch, capsys, f"sqlite:///{tmp_path / 'fixture-dir.db'}")
    assert SCRIPT.FIXTURE_DIR_ENV in err
    assert sorted(path.name for path in tmp_path.iterdir()) == []


def test_a_symlink_to_dashboard_db_is_refused_and_leaves_it_byte_identical(
    tmp_path, monkeypatch, capsys
):
    """`e2e.db -> dashboard.db` opens the app's own database while spelling another name.

    The target is a real `dashboard.db` carrying the app's schema — what a developer
    running the app locally has — and it must come out of the refusal byte for byte.
    """
    real = tmp_path / "dashboard.db"
    engine = create_engine(f"sqlite:///{real}")
    try:
        Base.metadata.create_all(bind=engine)
    finally:
        engine.dispose()
    before = real.read_bytes()
    assert before  # a real file, not a zero-byte placeholder

    link = tmp_path / "e2e.db"
    link.symlink_to(real)

    err = _refuse(monkeypatch, capsys, f"sqlite:///{link}")
    assert "dashboard.db" in err
    # The refusal names the forbidden basename and nothing else: a SQLite URL is still a
    # URL and may carry a query, so the path it was given is never echoed.
    assert str(link) not in err
    assert real.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["dashboard.db", "e2e.db"]


# --------------------------------------------------------------------------- #
# The guard list, and the source itself.
# --------------------------------------------------------------------------- #


def test_the_four_w6_tables_are_inside_the_reused_freshness_guard():
    """The guard is `Base.metadata.sorted_tables` minus two bootstrap tables, so W6's four
    tables have been guarded since the day they were declared — which is why this script
    adds no guard of its own, and why that claim is asserted rather than trusted."""
    guarded = {table.name for table in SCRIPT.W5._guarded_tables()}
    assert set(W6_TABLES) == set(SCRIPT.W6_TABLES)
    assert set(W6_TABLES) <= set(Base.metadata.tables)
    assert set(W6_TABLES) <= guarded
    assert set(SCRIPT.W5._PURE_BOOTSTRAP_TABLES).isdisjoint(W6_TABLES)
    assert guarded | set(SCRIPT.W5._PURE_BOOTSTRAP_TABLES) == set(Base.metadata.tables)


def test_the_script_names_no_host_local_path():
    """Portability, as a grep: a seed that names this box's filesystem is not a tool.

    `SIGMA_E2E_FIXTURE_DIR` has no default for the same reason — §12.1's fixture files
    land only where a caller says.
    """
    source = (ROOT / "scripts" / "seed_w6_e2e.py").read_text(encoding="utf-8")
    for needle in ("/workspace", "/home/", "/tmp", "/Users/", "/var/folders", "C:\\"):
        assert needle not in source, needle
    assert SCRIPT.FIXTURE_DIR_ENV == "SIGMA_E2E_FIXTURE_DIR"
