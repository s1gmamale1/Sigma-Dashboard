"""W6 round-2 review fixes: one regression per finding, each red before its fix.

The round-1 independent review (REQUEST_CHANGES, 9 Important + 4 Minor) is the source of
every name below. Findings whose home is an existing suite live there instead and are
named here only so the map is complete:

* **I1** (envelope ceiling per byte position) and **M1** (`title`/`note` capped as they
  stream) — `test_w6_upload_ordering.py`, which already owns the streaming harness.
* **I9** (the approve/reject race and the revocation arms) — `test_w6_races.py`, which
  already owns the barrier and the checkpoint log.
* **M3** (tests that accepted unrelated failures as proof) — fixed in place, in
  `test_w6_immutability.py` and `test_w6_export.py`.

Everything else is here: I2 restore, I3 download auditing, I4 export streaming, I5 UTF-8
filenames, I6 export capability agreement, I7 decision capabilities, I8 containment
ordering, M2 the ZIP overhead bound, plus the two extras the round-2 brief added.

Synthetic data only, as everywhere in this suite: no fixture file is read.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest
from sqlalchemy import func, select

from backend.app import document_storage as storage
from backend.app.db import utc_now
from backend.app.models import (
    AuditLog,
    DeliveryDocumentRevision,
    DeliveryDocumentRevisionContent,
    IdempotencyRecord,
)
from backend.app.platform.documents import limits
from backend.app.platform.documents import routes as documents_routes
from backend.app.platform.documents.headers import UnsanitizedFilename
from backend.tests._w4_helpers import (
    PREFIX,
    add_member,
    data_of,
    envelope,
    headers,
    make_project,
    user_id,
)
from backend.tests._w4_helpers import env as env  # noqa: PLC0414 -- pytest fixture export
from backend.tests._w4_helpers import file_env as file_env  # noqa: PLC0414 -- pytest fixture export
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import (
    create_document,
    multipart,
    read_document,
    restore,
    upload_headers,
    upload_revision,
)


def _audit_actions(db, action: str) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action)).all())


def _receipts(db, key: str) -> int:
    db.expire_all()
    return (
        db.scalar(
            select(func.count()).select_from(IdempotencyRecord).where(IdempotencyRecord.key == key)
        )
        or 0
    )


@pytest.fixture
def fixes_env(env):
    """A project with one text document and a second project to probe containment with."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="fixes")
    other = make_project(client, settings, "admin", slug="fixes-other")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="fx1")
    add_member(client, settings, pid, user_id(db, "viewer"), kind="member", key="fx2")
    created, _ = create_document(client, settings, pid, key="fx-doc")
    return client, db, settings, pid, created["document"], other["id"]


# --------------------------------------------------------------------------- #
# I2 — restore must copy exactly one contents row or commit nothing
# --------------------------------------------------------------------------- #


def _seed_revision(db, document_id: int, *, with_contents: bool) -> int:
    """Insert one revision row straight into the table. `INSERT` is not what §3.4 blocks.

    `with_contents=False` is the fault this finding is about: a revision row whose
    contents row is missing, which no API path can produce and which the restore route
    used to copy into a brand-new revision as **zero** rows while answering 201.
    """
    payload = b"seeded revision bytes"
    next_no = (
        db.scalar(
            select(func.max(DeliveryDocumentRevision.revision_no)).where(
                DeliveryDocumentRevision.document_id == document_id
            )
        )
        or 0
    ) + 1
    author = db.scalar(
        select(DeliveryDocumentRevision.created_by_user_id).where(
            DeliveryDocumentRevision.document_id == document_id
        )
    )
    revision = DeliveryDocumentRevision(
        document_id=document_id,
        revision_no=next_no,
        content_type="text/plain",
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        original_filename="seeded.txt",
        note="",
        created_by_user_id=author,
        created_at=utc_now(),
    )
    db.add(revision)
    db.flush()
    if with_contents:
        db.add(DeliveryDocumentRevisionContent(revision_id=revision.id, data=payload))
    db.commit()
    return revision.id


@pytest.fixture
def restore_env(file_env):
    """A real shared database with a **fresh session per request**.

    `env`'s single shared session would hide this finding rather than prove it: an
    uncommitted row is visible to the session that created it, so "nothing was committed"
    can only be asserted from a session that is not the one the request used.
    """
    client, factory, settings = file_env
    project = make_project(client, settings, "admin", slug="restore")
    created, _ = create_document(client, settings, project["id"], key="rs-doc")
    return client, factory, settings, project["id"], created["document"]


def test_i2_a_restore_whose_contents_copy_finds_nothing_commits_nothing(restore_env):
    """`INSERT … SELECT` copies however many rows it found, including none.

    Before the fix this answered **201** with a revision row whose `sha256` named bytes
    that did not exist, and the gap surfaced only on the next download. Now it is a 500
    and the whole attempt is rolled back: no revision, no audit row, no receipt.
    """
    client, factory, settings, pid, document = restore_env
    document_id = document["id"]
    with factory() as seed:
        orphan_id = _seed_revision(seed, document_id, with_contents=False)
        _seed_revision(seed, document_id, with_contents=True)
    with factory() as check:
        before = _revision_count(check, document_id)

    response = client.post(
        f"{PREFIX}/{pid}/documents/{document_id}/revisions/{orphan_id}/restore",
        json={"note": "copy of an orphan"},
        headers=headers(settings, "admin", key="i2-restore", if_match=document["version"]),
    )
    envelope(response, 500, code="INTERNAL_ERROR")

    with factory() as check:
        assert _revision_count(check, document_id) == before, (
            "a refused restore still appended a revision"
        )
        assert _audit_actions(check, "delivery.document.restored") == []
        assert _receipts(check, "i2-restore") == 0
    state, _ = read_document(client, settings, pid, document_id)
    assert state["version"] == document["version"], "the CAS bump outlived the rollback"


def test_i2_a_healthy_restore_still_copies_its_one_row(restore_env):
    """The control: the rowcount check must not refuse the case it is guarding."""
    client, factory, settings, pid, document = restore_env
    document_id = document["id"]
    first = document["latest_revision"]["id"]
    second, _ = upload_revision(
        client, settings, pid, document_id, document["version"], key="i2-rev2"
    )
    restored, _ = restore(
        client,
        settings,
        pid,
        document_id,
        first,
        second["document"]["version"],
        key="i2-ok",
    )
    new_id = restored["revision"]["id"]
    with factory() as check:
        assert (
            check.scalar(
                select(func.count())
                .select_from(DeliveryDocumentRevisionContent)
                .where(DeliveryDocumentRevisionContent.revision_id == new_id)
            )
            == 1
        )


def _revision_count(db, document_id: int) -> int:
    return db.scalar(
        select(func.count())
        .select_from(DeliveryDocumentRevision)
        .where(DeliveryDocumentRevision.document_id == document_id)
    )


# --------------------------------------------------------------------------- #
# I3 — a download's audit row may only name a response that was really prepared
# --------------------------------------------------------------------------- #


def test_i3_a_header_preparation_failure_leaves_no_download_audit_row(
    fixes_env, monkeypatch
):
    """§7 step 3 before step 4. `content_disposition` re-asserts §4.4 and raises on a
    stored name that still carries a control byte, so it is a step that can fail — and
    before the fix it ran *after* the audit had already committed."""
    client, db, settings, pid, document, _other = fixes_env
    revision_id = document["latest_revision"]["id"]

    def exploding(filename):
        raise UnsanitizedFilename("injected: §4.4 did not run")

    monkeypatch.setattr(documents_routes, "content_disposition", exploding)
    response = client.get(
        f"{PREFIX}/{pid}/documents/{document['id']}/revisions/{revision_id}/content",
        headers=headers(settings, "admin"),
    )
    assert response.status_code == 500, response.text
    assert _audit_actions(db, "delivery.document.downloaded") == []


def test_i3_a_header_preparation_failure_leaves_no_export_audit_row(
    fixes_env, monkeypatch
):
    """The same ordering on the other audited read."""
    client, db, settings, pid, _document, _other = fixes_env

    def exploding(filename):
        raise UnsanitizedFilename("injected: §4.4 did not run")

    monkeypatch.setattr(documents_routes, "content_disposition", exploding)
    response = client.get(
        f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
    )
    assert response.status_code == 500, response.text
    assert _audit_actions(db, "delivery.document.exported") == []


def test_i3_a_successful_download_still_writes_exactly_one_row(fixes_env):
    """The control, so the reordering cannot have simply stopped auditing."""
    client, db, settings, pid, document, _other = fixes_env
    revision_id = document["latest_revision"]["id"]
    response = client.get(
        f"{PREFIX}/{pid}/documents/{document['id']}/revisions/{revision_id}/content",
        headers=headers(settings, "admin"),
    )
    assert response.status_code == 200, response.text
    rows = _audit_actions(db, "delivery.document.downloaded")
    assert len(rows) == 1
    assert json.loads(rows[0].detail_json)["bytes"] == len(response.content)


# --------------------------------------------------------------------------- #
# I4 — the export streams its spool and never materializes the archive
# --------------------------------------------------------------------------- #


def test_i4_the_export_body_is_a_bounded_streaming_iterator(fixes_env, monkeypatch):
    """The whole point of `SpooledTemporaryFile` was defeated by one `spool.read()`.

    Driven with the chunk size shrunk to 512 bytes, so an ordinary small bundle still
    arrives in several pieces: every chunk is bounded by that number, which is the
    resident cost the fix buys. A single `read()` would show up here as one chunk the
    size of the whole archive.
    """
    client, _db, settings, pid, _document, _other = fixes_env
    monkeypatch.setattr(documents_routes, "EXPORT_STREAM_CHUNK_BYTES", 512)
    seen: list[int] = []
    real = documents_routes._stream_spool

    def recording(spool, chunk_size=None):
        for chunk in real(spool, chunk_size):
            seen.append(len(chunk))
            yield chunk

    monkeypatch.setattr(documents_routes, "_stream_spool", recording)
    response = client.get(
        f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
    )
    assert response.status_code == 200, response.text
    assert seen, "the export body was never streamed"
    assert max(seen) <= 512, seen
    assert len(seen) > 1, "a bundle larger than the chunk size arrived in one piece"
    assert sum(seen) == len(response.content)
    # And it is still a complete, readable archive.
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        assert storage.MANIFEST_MEMBER in bundle.namelist()
        assert bundle.testzip() is None


def test_i4_the_spool_is_closed_once_the_body_has_been_sent(fixes_env, monkeypatch):
    """Cleanup is guaranteed, not hoped for: the generator's `finally` owns the spool."""
    client, _db, settings, pid, _document, _other = fixes_env
    closed: list[bool] = []
    real = documents_routes._stream_spool

    def recording(spool, chunk_size=None):
        try:
            yield from real(spool, chunk_size)
        finally:
            closed.append(getattr(spool, "closed", True))

    monkeypatch.setattr(documents_routes, "_stream_spool", recording)
    response = client.get(
        f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
    )
    assert response.status_code == 200, response.text
    assert closed == [True], closed


# --------------------------------------------------------------------------- #
# I5 — a UTF-8 filename survives the part header, the store and the download
# --------------------------------------------------------------------------- #

UTF8_NAME = "名.txt"


def test_i5_a_utf8_filename_is_preserved_end_to_end(fixes_env):
    """RFC 7578 §5.1: a part's `filename` is UTF-8. Decoding it as latin-1 turned `名.txt`
    into five mojibake codepoints *before* §4.4 ran, and a sanitizer cannot undo a decode.
    """
    client, db, settings, pid, _document, _other = fixes_env
    created, _ = create_document(
        client,
        settings,
        pid,
        title="Unicode name",
        filename=UTF8_NAME,
        key="i5-create",
    )
    revision = created["revision"]
    assert revision["original_filename"] == UTF8_NAME

    # The stored row, not just the response body.
    db.expire_all()
    stored = db.scalar(
        select(DeliveryDocumentRevision.original_filename).where(
            DeliveryDocumentRevision.id == revision["id"]
        )
    )
    assert stored == UTF8_NAME

    # And the download names it in RFC 6266's extended form, byte for byte.
    response = client.get(
        f"{PREFIX}/{pid}/documents/{created['document']['id']}"
        f"/revisions/{revision['id']}/content",
        headers=headers(settings, "admin"),
    )
    assert response.status_code == 200, response.text
    disposition = response.headers["Content-Disposition"]
    assert "filename*=UTF-8''%E5%90%8D.txt" in disposition, disposition


def test_i5_an_extended_filename_parameter_is_honoured(fixes_env):
    """`filename*=UTF-8''…` is the client stating the encoding rather than leaving the
    server to assume one, so RFC 8187 requires it to win over the plain `filename`."""
    client, _db, settings, pid, _document, _other = fixes_env
    body = (
        f"--{'w6-boundary-7f3a'}\r\n"
        'Content-Disposition: form-data; name="title"\r\n\r\n'
        "Extended\r\n"
        f"--{'w6-boundary-7f3a'}\r\n"
        'Content-Disposition: form-data; name="file"; filename="fallback.txt"; '
        "filename*=UTF-8''%E5%90%8D.txt\r\n"
        "Content-Type: text/plain\r\n\r\n"
        "extended name\r\n"
        f"--{'w6-boundary-7f3a'}--\r\n"
    ).encode()
    created = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=body,
            headers=upload_headers(
                settings,
                "admin",
                content_type="multipart/form-data; boundary=w6-boundary-7f3a",
                key="i5-extended",
            ),
        ),
        201,
    )["data"]
    assert created["revision"]["original_filename"] == UTF8_NAME


def test_i5_a_non_utf8_filename_is_not_a_framing_error(fixes_env):
    """A name that is not valid UTF-8 falls back to latin-1 and reaches the sanitizer; it
    is not a malformed envelope, because a filename is not framing."""
    client, _db, settings, pid, _document, _other = fixes_env
    body = (
        b"--w6-boundary-7f3a\r\n"
        b'Content-Disposition: form-data; name="title"\r\n\r\n'
        b"Latin\r\n"
        b"--w6-boundary-7f3a\r\n"
        b'Content-Disposition: form-data; name="file"; filename="caf\xe9.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\n"
        b"latin name\r\n"
        b"--w6-boundary-7f3a--\r\n"
    )
    created = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=body,
            headers=upload_headers(
                settings,
                "admin",
                content_type="multipart/form-data; boundary=w6-boundary-7f3a",
                key="i5-latin",
            ),
        ),
        201,
    )["data"]
    assert created["revision"]["original_filename"].endswith(".txt")


# --------------------------------------------------------------------------- #
# I6 — the export capability and the export endpoint charge the same bytes
# --------------------------------------------------------------------------- #


def _export_bound(db, project_id: int) -> int:
    from backend.app.platform.documents import reads

    facts = reads.project_export_facts(db, project_id)
    return limits.export_size_bound(
        document_count=facts.document_count,
        revision_count=facts.revision_count,
        stored_bytes=facts.stored_bytes,
    )


def test_i6_eligible_true_is_never_followed_by_a_413(fixes_env, monkeypatch):
    """The boundary probe the review ran, now asserted from both sides.

    With the ceiling set to exactly the published bound, the capability says `eligible:
    true` **and** the export succeeds; one byte below it, the capability says
    `EXPORT_TOO_LARGE` **and** the export answers 413. Before the fix the capability
    charged stored bytes only, so there was a whole band where it said yes and the next
    request said 413 with nothing having changed.
    """
    client, db, settings, pid, _document, _other = fixes_env
    bound = _export_bound(db, pid)

    monkeypatch.setattr(limits, "EXPORT_MAX_BYTES", bound)
    collection = data_of(
        client.get(f"{PREFIX}/{pid}/documents", headers=headers(settings, "admin")), 200
    )
    assert collection["allowed_actions"]["documents.export"] == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }
    assert (
        client.get(
            f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")
        ).status_code
        == 200
    )

    monkeypatch.setattr(limits, "EXPORT_MAX_BYTES", bound - 1)
    collection = data_of(
        client.get(f"{PREFIX}/{pid}/documents", headers=headers(settings, "admin")), 200
    )
    assert collection["allowed_actions"]["documents.export"] == {
        "authorized": True,
        "eligible": False,
        "reason": "EXPORT_TOO_LARGE",
    }
    envelope(
        client.get(f"{PREFIX}/{pid}/documents/export", headers=headers(settings, "admin")),
        413,
        code="EXPORT_TOO_LARGE",
    )


def test_i6_the_bound_dominates_the_measured_manifest(fixes_env):
    """The invariant that makes the two checks consistent: the count-based bound the
    capability publishes is an upper bound on what the preflight measures, so the
    measurement can never refuse a bundle the bound allowed."""
    client, db, settings, pid, document, _other = fixes_env
    from backend.app.models import DeliveryProject
    from backend.app.platform.documents import export as export_mod

    for index in range(3):
        upload_revision(
            client,
            settings,
            pid,
            document["id"],
            document["version"] + index,
            key=f"i6-rev-{index}",
            note="é" * 500,
        )
    db.expire_all()
    plan = export_mod.plan_export(
        db,
        project=db.get(DeliveryProject, pid),
        document_id=None,
        exporter_user_id=user_id(db, "admin"),
        exported_at=utc_now(),
    )
    measured = plan.stored_bytes + len(storage.serialize_manifest(plan.manifest))
    assert measured <= _export_bound(db, pid), (measured, _export_bound(db, pid))


# --------------------------------------------------------------------------- #
# I7 — approve/reject are never advertised to a bearer caller
# --------------------------------------------------------------------------- #


def test_i7_a_bearer_read_never_publishes_an_affirmative_decision_capability(fixes_env):
    """§5.5 is checked before any lookup, so a bearer-held `revision.approve` describes a
    write that necessarily answers 403 — and the same account over a cookie session gets
    the affirmative capability, which is what makes this about the credential and not
    about authority."""
    client, _db, settings, pid, document, _other = fixes_env
    document_id = document["id"]
    revision_id = document["latest_revision"]["id"]

    bearer, _ = read_document(client, settings, pid, document_id, actor="manager")
    for key in ("revision.approve", "revision.reject"):
        assert bearer["latest_revision"]["allowed_actions"][key] == {
            "authorized": False,
            "eligible": None,
            "reason": None,
        }, key
    # `revision.restore` is *not* session-gated, so it must still be affirmative — the
    # gate has to be the decision pair alone.
    assert bearer["latest_revision"]["allowed_actions"]["revision.restore"]["authorized"] is True

    # The real write agrees with what the bearer read published.
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document_id}/revisions/{revision_id}/decision",
            json={"decision": "approved", "note": ""},
            headers=headers(settings, "manager", key="i7-bearer", if_match=document["version"]),
        ),
        403,
        code="APPROVAL_REQUIRES_HUMAN_SESSION",
    )

    cookie_login(client, "manager")
    session = data_of(client.get(f"{PREFIX}/{pid}/documents/{document_id}"), 200)
    for key in ("revision.approve", "revision.reject"):
        assert session["latest_revision"]["allowed_actions"][key] == {
            "authorized": True,
            "eligible": True,
            "reason": None,
        }, key


def test_i7_the_revision_list_and_the_write_body_agree_with_the_detail_read(fixes_env):
    """Every surface that publishes `revision.approve` is gated the same way, or a client
    would get a different answer depending on which read it happened to make."""
    client, _db, settings, pid, document, _other = fixes_env
    listed = data_of(
        client.get(
            f"{PREFIX}/{pid}/documents/{document['id']}/revisions",
            headers=headers(settings, "manager"),
        ),
        200,
    )["items"]
    assert listed[0]["allowed_actions"]["revision.approve"]["authorized"] is False
    # A write response carries the same map, built by the same assembler.
    written, _ = upload_revision(
        client, settings, pid, document["id"], document["version"], key="i7-rev", actor="manager"
    )
    assert written["revision"]["allowed_actions"]["revision.approve"]["authorized"] is False


# --------------------------------------------------------------------------- #
# I8 — containment before `If-Match` and before the body is read
# --------------------------------------------------------------------------- #


def test_i8_a_cross_project_revision_upload_is_404_before_the_body_is_judged(fixes_env):
    """A document from another project, with a body past the `text/plain` cap: the answer
    is the generic 404, not the 413 the body would have earned. Containment is resolved
    before `request.stream()` is touched, so the refusal cannot be told apart from a
    document that does not exist at all."""
    client, _db, settings, pid, _document, other_id = fixes_env
    foreign, _ = create_document(client, settings, other_id, title="Theirs", key="i8-foreign")
    oversized = b"x" * (storage.MAX_INPUT_BYTES["text/plain"] + 1)
    body, content_type = multipart(oversized, filename="big.txt", media_type="text/plain")
    response = client.put(
        f"{PREFIX}/{pid}/documents/{foreign['document']['id']}/revisions",
        content=body,
        headers=upload_headers(
            settings,
            "admin",
            content_type=content_type,
            key="i8-cross",
            if_match=foreign["document"]["version"],
        ),
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "HTTP_ERROR"


def test_i8_a_missing_document_is_404_and_not_412_for_a_stale_validator(fixes_env):
    """A stale `If-Match` against a document the caller cannot see must not confirm the
    document exists: 412 carries `details.current_version`, which is exactly what the
    generic 404 withholds."""
    client, _db, settings, pid, _document, _other_id = fixes_env
    body, content_type = multipart(b"tiny", filename="t.txt", media_type="text/plain")
    response = client.put(
        f"{PREFIX}/{pid}/documents/999999/revisions",
        content=body,
        headers=upload_headers(
            settings, "admin", content_type=content_type, key="i8-stale", if_match=99
        ),
    )
    assert response.status_code == 404, response.text


def test_i8_a_missing_document_is_404_and_not_428_without_an_if_match(fixes_env):
    """Row 14's 428 is for a document the caller can see. Without containment first, a
    stranger could tell "exists, you forgot a validator" from "no such thing"."""
    client, _db, settings, pid, _document, other_id = fixes_env
    foreign, _ = create_document(client, settings, other_id, title="Theirs", key="i8-foreign2")
    for path in (
        f"{PREFIX}/{pid}/documents/999999/archive",
        f"{PREFIX}/{pid}/documents/999999/unarchive",
        f"{PREFIX}/{pid}/documents/{foreign['document']['id']}/archive",
    ):
        response = client.post(path, headers=headers(settings, "admin"))
        assert response.status_code == 404, (path, response.text)
        assert response.json()["error"]["code"] == "HTTP_ERROR", path


def test_i8_a_visible_document_still_answers_428_without_an_if_match(fixes_env):
    """The control: containment-first must not swallow the precondition contract."""
    client, _db, settings, pid, document, _other = fixes_env
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents/{document['id']}/archive",
            headers=headers(settings, "admin"),
        ),
        428,
        code="IF_MATCH_REQUIRED",
    )


def test_i8_a_cross_project_restore_is_404_and_not_a_precondition_error(fixes_env):
    client, _db, settings, pid, _document, other_id = fixes_env
    foreign, _ = create_document(client, settings, other_id, title="Theirs", key="i8-foreign3")
    response = client.post(
        f"{PREFIX}/{pid}/documents/{foreign['document']['id']}"
        f"/revisions/{foreign['revision']['id']}/restore",
        json={"note": ""},
        headers=headers(settings, "admin", key="i8-restore"),
    )
    assert response.status_code == 404, response.text


# --------------------------------------------------------------------------- #
# M2 — the per-member ZIP overhead is a real upper bound for a long name
# --------------------------------------------------------------------------- #


def test_m2_the_zip_overhead_covers_a_maximum_length_member_path():
    """A ZIP writes the path into the local file header **and** the central directory, so
    a permitted 255-byte name needs at least 610 bytes of framing — the flat 256 the
    preflight used to charge understated it by more than 350 bytes per member."""
    name = "r" * (storage.MAX_FILENAME_BYTES - 4) + ".txt"
    path = f"revisions/1234/{name}"
    encoded = len(path.encode("utf-8"))
    assert encoded >= 255
    assert limits.zip_member_overhead(encoded) >= 610, limits.zip_member_overhead(encoded)
    # 30 + 46 of fixed header, both copies of the name, and room for the descriptor.
    assert limits.zip_member_overhead(encoded) >= 30 + 46 + 2 * encoded
    # And the bound used where no name is known covers the longest path §8 can produce.
    assert limits.MAX_MEMBER_PATH_BYTES >= encoded


# --------------------------------------------------------------------------- #
# Extra — one key, two objects: never a replay, never a write to the second
# --------------------------------------------------------------------------- #


def test_an_idempotency_key_cannot_replay_across_two_documents(fixes_env):
    """Scope is user + method + **route template + path params** + body hash (§5.4), so
    the same key with the same body on a different document is a *different* request: it
    is 409 `IDEMPOTENCY_KEY_REUSED`, never a replay of the first document's response and
    never a write to the second."""
    client, db, settings, pid, document, _other = fixes_env
    second, _ = create_document(client, settings, pid, title="Second", key="extra-doc2")
    doc_a = document["id"]
    doc_b = second["document"]["id"]

    first = client.post(
        f"{PREFIX}/{pid}/documents/{doc_a}/archive",
        headers=headers(settings, "admin", key="shared-archive", if_match=document["version"]),
    )
    archived = envelope(first, 200)["data"]["document"]
    assert archived["id"] == doc_a
    assert archived["archived_at"] is not None

    reused = client.post(
        f"{PREFIX}/{pid}/documents/{doc_b}/archive",
        headers=headers(
            settings, "admin", key="shared-archive", if_match=second["document"]["version"]
        ),
    )
    body = envelope(reused, 409, code="IDEMPOTENCY_KEY_REUSED")
    assert reused.headers.get("Idempotency-Replayed") is None
    assert str(doc_a) not in str(body["error"]["details"]), body

    # B was not archived, and only one receipt exists under that key.
    state, _ = read_document(client, settings, pid, doc_b)
    assert state["archived_at"] is None
    assert _receipts(db, "shared-archive") == 1


def test_the_same_key_and_body_on_the_same_document_still_replays(fixes_env):
    """The control: the refusal above is about the *object*, not about the key."""
    client, _db, settings, pid, document, _other = fixes_env
    first = client.post(
        f"{PREFIX}/{pid}/documents/{document['id']}/archive",
        headers=headers(settings, "admin", key="same-archive", if_match=document["version"]),
    )
    envelope(first, 200)
    again = client.post(
        f"{PREFIX}/{pid}/documents/{document['id']}/archive",
        headers=headers(settings, "admin", key="same-archive", if_match=document["version"]),
    )
    envelope(again, 200)
    assert again.headers.get("Idempotency-Replayed") == "true"
    assert again.json() == first.json()
